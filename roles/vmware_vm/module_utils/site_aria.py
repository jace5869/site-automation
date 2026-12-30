# -*- coding: utf-8 -*-
"""Read-only Aria Operations client. Keep provisional suite-api settings together for site validation."""
import http.client
import json
import queue
import ssl
import threading
import time
from urllib.parse import quote, urlencode, urlsplit

API = dict(
    root="/suite-api/api", acquire="/auth/token/acquire", release="/auth/token/release",
    version="/versions/current", resources="/resources", keys="/resources/{}/statkeys",
    stats="/resources/stats/query", headers={"Accept": "application/json", "Content-Type": "application/json"},
    auth="Authorization", schemes=("OpsToken", "vRealizeOpsToken"),
    resource_filter=dict(adapterKind="VMWARE", resourceKind="VirtualMachine"),
    identifiers=dict(uid="VMEntityInstanceUUID", moid="VMEntityObjectID", vc="VMEntityVCID", name="VMEntityName"),
    keys_default=dict(cpu="cpu|usage_average", mhz="cpu|usagemhz_average", mem="mem|usage_average"),
    alternative_prefixes=("cpu", "mem"),
    query=dict(intervalType="MINUTES", intervalQuantifier=5, rollUpType="AVG"),
    page_size=200, batch=25, workers=2, connect=5, read=30, limit=1800,
)

STOPS = {
    1: "Missing credential - attach Aria Operations, VMware vCenter and Report database",
    2: "Address unreachable - check DNS, routing and HTTPS",
    3: "TLS failed - check the certificate and PEM CA",
    4: "Login refused - check the account and authentication source",
    5: "API denied or unsupported - check permissions and version",
    6: "No safe matches - inspect vCenter and VM identifiers",
    7: "Incompatible statistics - check keys, units and five-minute interval",
    8: "Database failed - check grants, schema and import lock",
    9: "Time limit or partial read - retry a smaller range",
}


class Stop(Exception):
    def __init__(self, number, cause):
        super().__init__("SA-ARIA-%02d: %s. See docs/VMWARE.md#aria-troubleshooting" % (number, STOPS[number]))
        self.cause = cause


class Client:
    def __init__(self, env, deadline):
        address = env["ARIA_ADDRESS"].strip()
        try:
            url = urlsplit(address if "://" in address else "https://" + address)
            if (url.scheme != "https" or not url.hostname or url.username is not None
                    or url.path.strip("/") or url.query or url.fragment):
                raise ValueError()
            self.host, self.port = url.hostname, url.port or 443
        except ValueError:
            raise Stop(2, "Invalid HTTPS address")
        try:
            self.context = ssl.create_default_context(cafile=env.get("ARIA_CA_PATH", "").strip() or None)
            if env.get("ARIA_VERIFY", "").strip().lower() in ("0", "false", "no", "off"):
                self.context.check_hostname = False
                self.context.verify_mode = ssl.CERT_NONE
        except (OSError, ValueError):
            raise Stop(3, "Could not load CA file")
        self.deadline = deadline
        self.token = ""
        self.scheme = API["schemes"][0]

    def _exchange(self, path, body, headers, deadline):
        # Socket timeouts alone cannot bound DNS, multiple addresses or a trickling response.
        # A late connect must never send credentials after the job has given up.
        events = queue.Queue()
        connect_by = min(deadline, time.monotonic() + API["connect"])

        def send():
            conn = None
            connected = False
            try:
                conn = http.client.HTTPSConnection(self.host, self.port, context=self.context, timeout=API["connect"])
                conn.connect()
                if time.monotonic() >= connect_by:
                    return
                connected = True
                events.put(None)
                conn.sock.settimeout(API["read"])
                conn.request("GET" if body is None else "POST", path, body, headers)
                response = conn.getresponse()
                events.put((response.status, response.read() if 200 <= response.status < 300 else b""))
            except ssl.SSLError as exc:
                events.put(Stop(3, type(exc).__name__))
            except Exception as exc:
                events.put(Stop(9 if connected else 2, type(exc).__name__))
            finally:
                if conn:
                    conn.close()

        def wait(until, code):
            try:
                event = events.get(timeout=max(0, until - time.monotonic()))
            except queue.Empty:
                raise Stop(code, "Connection timed out" if code == 2 else "Request timed out")
            if isinstance(event, Stop):
                raise event
            return event

        threading.Thread(target=send, daemon=True).start()
        wait(connect_by, 2 if connect_by < deadline else 9)
        return wait(min(deadline, time.monotonic() + API["read"]), 9)

    def request(self, operation, payload=None, suffix="", rid=""):
        path = API["root"] + API[operation].format(quote(rid, safe="")) + suffix
        body = json.dumps(payload).encode() if payload is not None else None
        headers = API["headers"].copy()
        for attempt in range(2):
            # Reserve the last seconds for logout even after an incomplete scan.
            deadline = self.deadline if operation == "release" else self.deadline - API["connect"]
            if time.monotonic() >= deadline:
                raise Stop(9, "Job deadline reached")
            scheme = self.scheme
            if self.token:
                headers[API["auth"]] = scheme + " " + self.token
            status, data = self._exchange(path, body, headers, deadline)
            if status == 401 and self.token and not attempt and scheme == API["schemes"][0]:
                self.scheme = API["schemes"][1]
                continue
            if not 200 <= status < 300:
                login = operation == "acquire" and status in (400, 401, 403)
                raise Stop(4 if login else 5, "%s HTTP %d" % (operation, status))
            if operation == "release":
                return
            try:
                result = json.loads(data)
            except ValueError:
                raise Stop(5, "%s did not return JSON" % operation)
            if not isinstance(result, dict):
                raise Stop(5, "Unexpected %s response" % operation)
            return result

    def login(self, env):
        result = self.request("acquire", dict(username=env["ARIA_USERNAME"], password=env["ARIA_PASSWORD"],
                                              authSource=env["ARIA_AUTH_SOURCE"]))
        token = result.get("token")
        if not isinstance(token, str) or not token or "\r" in token or "\n" in token:
            raise Stop(4, "No usable token")
        self.token = token

    def resources(self):
        page, count = 0, 0
        previous = None
        while True:
            query = dict(API["resource_filter"], page=page, pageSize=API["page_size"])
            reply = self.request("resources", suffix="?" + urlencode(query))
            rows = reply.get("resourceList")
            if not isinstance(rows, list):
                raise Stop(5, "No resource list")
            info = reply.get("pageInfo") or {}
            total = info.get("totalCount")
            if info.get("page", page) != page or (rows and rows == previous):
                raise Stop(9, "Resource page repeated or skipped")
            yield from rows
            count += len(rows)
            if count == total or (total is None and len(rows) < info.get("pageSize", API["page_size"])):
                return
            if not rows or (total is not None and count > total):
                raise Stop(9, "Incomplete resource list")
            page += 1
            previous = rows

    def stats(self, ids, keys, start, end):
        return self.request("stats", dict(API["query"], resourceId=ids, statKey=keys,
                                          begin=start * 1000, end=end * 1000))
