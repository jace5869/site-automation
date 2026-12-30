# -*- coding: utf-8 -*-
"""Read-only Aria Operations client. Keep provisional suite-api settings together for site validation."""
import http.client
import json
import queue
import re
import ssl
import threading
import time
import unicodedata
from urllib.parse import urlencode, urlsplit

API = dict(
    root="/suite-api/api", acquire="/auth/token/acquire", release="/auth/token/release",
    version="/versions/current", resources="/resources", stats="/resources/stats/query",
    headers={"Accept": "application/json", "Content-Type": "application/json"},
    auth="Authorization", schemes=("OpsToken", "vRealizeOpsToken"),
    resource_filter=dict(adapterKind="VMWARE", resourceKind="VirtualMachine"),
    identifiers=dict(uid="VMEntityInstanceUUID", moid="VMEntityObjectID", vc="VMEntityVCID", name="VMEntityName"),
    query=dict(intervalType="MINUTES", intervalQuantifier=5, rollUpType="AVG"),
    # 1.205.0 (review): one kept-alive connection, 50 VMs per statistics request, no per-VM key discovery
    page_size=200, max_resources=200000, batch=50, connect=5, read=30, release_limit=5, limit=1800,
    max_body=32 * 1024 * 1024,
)
# Aria resource ids are UUIDs. Anything else is skipped and counted, never put into a request.
RESOURCE_ID = re.compile(r"\A[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\Z")
HOST = re.compile(r"[A-Za-z0-9.-]{1,253}")

STOPS = {
    1: "Missing credential - attach Aria Operations, VMware vCenter and Report database",
    2: "Address unreachable - check DNS, routing and HTTPS",
    3: "TLS failed - check the certificate and PEM CA",
    4: "Login refused - check the account and authentication source",
    5: "API denied or unsupported - check permissions and version",
    6: "No safe matches - compare vCenter and VM instance UUIDs",
    7: "Unexpected statistics answer - check the suite-api version",
    8: "Database failed - check grants, schema and import lock",
    9: "Time limit or partial read - run again to continue",
    10: "vCenter not read - check the VMware vCenter credential, its permission and certificate",
}
# A reused connection the server closed while it was idle. Reconnected once.
STALE = (http.client.RemoteDisconnected, http.client.CannotSendRequest, BrokenPipeError, ConnectionResetError,
         ConnectionAbortedError)


class Stop(Exception):
    def __init__(self, number, cause, text=None):
        self.number = number
        self.cause = cause
        self.text = STOPS[number] if text is None else text
        super().__init__(self.message(()))

    def message(self, secrets):
        return "SA-ARIA-%02d: %s. See docs/VMWARE.md#aria-troubleshooting" % (self.number, display(self.text, secrets))


class _Stale(Exception):
    pass


def redactions(values):
    """Include secrets reflected without their padding."""
    forms = {s for value in values for s in (value, value.strip()) if s}
    return sorted(forms, key=len, reverse=True)


def scalar(value):
    """Keep invalid values out of both display text and matching keys."""
    if isinstance(value, str):
        return value
    if type(value) is int:
        return str(value)
    return None


def case_key(value):
    """One key for every letter-case form of a text (upper, lower, swapped, title, folded)."""
    return value.upper().casefold()


def base_key(value):
    """Base letters only, one case: accents and dots a language adds or drops with the case do not count."""
    text = unicodedata.normalize("NFKD", case_key(unicodedata.normalize("NFKD", value)))
    return case_key("".join(c for c in text if not unicodedata.category(c).startswith("M")))


def contains_secret(value, secrets):
    """Upper and lower case can match even when casefold does not."""
    folded, upper, lower, key = value.casefold(), value.upper(), value.lower(), case_key(value)
    base = base_key(value)
    return any(s.casefold() in folded or s.upper() in upper or s.lower() in lower or case_key(s) in key or
               (base_key(s) and base_key(s) in base) for s in secrets)


def redact(value, secrets):
    return "[redacted]" if contains_secret(value, secrets) else value


def display(value, secrets, pattern=None):
    """Check the original scalar before formatting."""
    text = scalar(value)
    if text is None or (pattern and not pattern.fullmatch(text)):
        return "[not shown]"
    return redact(text, secrets)


def redirect(location, own, secrets):
    """Say the redirect target's host only: never its path or query."""
    forms = redactions(secrets)
    host = "[not shown]"
    if isinstance(location, str) and location and not re.search(r"[\r\n\t]", location) and not contains_secret(location, forms):
        try:
            target = urlsplit(location).hostname if "//" in location else own
        except ValueError:
            target = None
        if target and HOST.fullmatch(target) and not contains_secret(target, forms):
            host = target
    return "the address answered with a redirect to %s - enter the Aria server's own name" % host


class Client:
    def __init__(self, env, deadline, secrets):
        address = env["ARIA_ADDRESS"].strip()
        try:
            url = urlsplit(address if "://" in address else "https://" + address)
            if (url.scheme != "https" or not url.hostname or url.username is not None or url.port == 0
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
        self.secrets = secrets            # the module's no_log set: the token joins it before any use
        self.token = ""
        self.scheme, self.known = API["schemes"][0], False
        self.conn = None

    def _once(self, method, path, body, headers, deadline):
        # Socket timeouts alone cannot bound DNS, multiple addresses or a trickling response.
        # A late connect must never send credentials after the job has given up.
        events, gone = queue.Queue(), threading.Event()
        conn, self.conn = self.conn, None
        connect_by = min(deadline, time.monotonic() + API["connect"])

        def send(conn):
            reused = connected = conn is not None
            keep = False
            try:
                if conn is None:
                    conn = http.client.HTTPSConnection(self.host, self.port, context=self.context, timeout=API["connect"])
                    conn.connect()
                    if time.monotonic() >= connect_by:
                        return
                    connected = True
                events.put(None)
                conn.sock.settimeout(API["read"])
                conn.request(method, path, body, headers)
                response = conn.getresponse()
                data = response.read(API["max_body"] + 1)
                if len(data) > API["max_body"]:
                    events.put(Stop(5, "Answer larger than %d MB" % (API["max_body"] >> 20)))
                    return
                if response.length:
                    events.put(Stop(9, "Answer shorter than Content-Length"))
                    return
                keep = not response.will_close
                events.put((response.status, data, response.getheader("Location"), conn if keep else None))
            except ssl.SSLError:
                events.put(Stop(3, "TLS failed"))
            except STALE:
                events.put(_Stale() if reused else Stop(9 if connected else 2, "Connection closed"))
            except Exception:
                events.put(Stop(9 if connected else 2, "Request failed" if connected else "Connection failed"))
            finally:
                if conn and (not keep or gone.is_set()):
                    conn.close()

        def wait(until, code):
            try:
                event = events.get(timeout=max(0, until - time.monotonic()))
            except queue.Empty:
                gone.set()
                raise Stop(code, "Connection timed out" if code == 2 else "Request timed out")
            if isinstance(event, Exception):
                raise event
            return event

        threading.Thread(target=send, args=(conn,), daemon=True).start()
        wait(connect_by, 2 if connect_by < deadline else 9)
        status, data, location, self.conn = wait(min(deadline, time.monotonic() + API["read"]), 9)
        return status, data, location

    def _exchange(self, method, path, body, headers, deadline):
        for attempt in range(2):
            try:
                return self._once(method, path, body, headers, deadline)
            except _Stale:
                pass
        raise Stop(9, "Connection closed twice")

    def request(self, operation, payload=None, suffix=""):
        path = API["root"] + API[operation] + suffix
        # 1.205.0 (review): an empty body on release; the scheme that worked is kept for every later call
        body = b"" if operation == "release" else json.dumps(payload).encode() if payload is not None else None
        schemes = [self.scheme] if self.known or not self.token else list(API["schemes"])
        for scheme in schemes:
            if operation == "release":    # its own short limit, also after the job's own has passed
                deadline = time.monotonic() + API["release_limit"]
            else:
                deadline = self.deadline - API["connect"]
                if time.monotonic() >= deadline:
                    raise Stop(9, "Job deadline reached")
            headers = API["headers"].copy()
            if self.token:
                headers[API["auth"]] = scheme + " " + self.token
            status, data, location = self._exchange("GET" if body is None else "POST", path, body, headers, deadline)
            if type(status) is not int:
                raise Stop(5, "%s HTTP [not shown]" % operation)
            if status == 401 and self.token and scheme != schemes[-1]:
                continue
            if not 200 <= status < 300:
                cause = "%s HTTP %s" % (operation, display(status, redactions(self.secrets)))
                if 300 <= status < 400:    # never forward the token
                    raise Stop(5, cause, text=redirect(location, self.host, self.secrets))
                login = operation == "acquire" and status in (400, 401, 403)
                raise Stop(4 if login else 5, cause)
            if self.token:
                self.scheme, self.known = scheme, True
            if operation == "release":
                return None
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
        self.secrets.add(token)
        self.token = token

    def release(self):
        try:
            if self.token:
                self.request("release")
        finally:
            if self.conn:
                self.conn.close()
                self.conn = None

    def resources(self):
        """Only a short or empty page ends the list. Totals are neither needed nor trusted."""
        seen, total = set(), 0
        page_cap = API["max_resources"] // API["page_size"] + 1
        for page in range(page_cap):
            reply = self.request("resources", suffix="?" + urlencode(dict(API["resource_filter"], page=page,
                                                                          pageSize=API["page_size"])))
            rows = reply.get("resourceList")
            if not isinstance(rows, list):
                raise Stop(5, "No resource list")
            total += len(rows)
            if total > API["max_resources"]:
                raise Stop(9, "More than %d resources" % API["max_resources"])
            if any(not isinstance(r, dict) for r in rows):
                raise Stop(9, "Incomplete resource list")
            ids = {r["identifier"].lower() for r in rows
                   if isinstance(r.get("identifier"), str) and RESOURCE_ID.match(r["identifier"])}
            if len(rows) >= API["page_size"] and not ids - seen:
                raise Stop(9, "Incomplete resource list: no new identifier")
            seen |= ids
            yield from rows
            if len(rows) < API["page_size"]:
                return
            del reply, rows
        raise Stop(9, "More than %d resource pages" % page_cap)

    def stats(self, ids, keys, start):
        """One whole UTC day [start, start + 24 h) in seconds. Aria takes milliseconds, its end inclusive."""
        return self.request("stats", dict(API["query"], resourceId=list(ids), statKey=list(keys),
                                          begin=start * 1000, end=(start + 86400) * 1000 - 1))
