"""In-memory suite-api at the HTTPSConnection boundary. No sockets or real credentials.

The answer shapes are this project's reading of the suite-api documentation, not a recording of a real Aria.
Variants: no unit fields (always), a VM missing from the answer, short series, capped paging without totals,
401 mid-run, a redirect, a connection the server closed while idle."""
import http.client
import io
import json
import os
import ssl
import time
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

PASSWORD = "test-only-aria-password"
TOKEN = "test-only-opaque-token"
ENV = dict(ARIA_ADDRESS="aria.corp.example.mil", ARIA_USERNAME="reader", ARIA_PASSWORD=PASSWORD,
           ARIA_AUTH_SOURCE="SITEA", VMWARE_HOST="vc.corp.example.mil", VMWARE_USER="reader",
           VMWARE_PASSWORD="test-only-vc-password", REPORT_DB_HOST="192.0.2.1",
           REPORT_DB_USER="writer", REPORT_DB_PASSWORD="test-only-db-password")
# Per key: the value of every sample (units as the suite-api documents them: MHz, KB, percent, vCPUs).
VALUES = {"cpu|usagemhz_average": 2400, "mem|active_average": 2097152, "mem|consumed_average": 6291456,
          "cpu|usage_average": 12.34, "mem|usage_average": 20.25, "cpu|corecount_provisioned": 4,
          "mem|guest_provisioned": 8388608}


def rid(i=0):
    return "6f1c0000-0000-4000-8000-%012d" % i


def resource(ident=None, uid="vm-0", moid="0", vc="vc", name="app0000"):
    fields = dict(VMEntityInstanceUUID=uid, VMEntityObjectID=moid, VMEntityVCID=vc, VMEntityName=name)
    ids = [dict(identifierType=dict(name=k), value=v) for k, v in fields.items() if v is not None]
    return dict(identifier=rid() if ident is None else ident, resourceKey=dict(name=name, resourceIdentifiers=ids))


class Suite:
    def __init__(self):
        self.rows = [resource()]
        self.values = dict(VALUES)
        self.per_vm = {}             # resource id -> {key: value} overrides
        self.expect = dict(host="aria.corp.example.mil", port=443, verify=ssl.CERT_REQUIRED, check_hostname=True)
        self.scheme = "OpsToken"
        self.refuse = False
        self.connect_error = None
        self.connect_delay = self.read_delay = self.release_delay = 0
        self.calls, self.queries, self.pages = [], [], []
        self.connections = 0
        self.version = "8.18"
        self.missing = set()         # resource ids left out of every statistics answer
        self.samples = None          # {resource id: number of samples per day} - the first slots only
        self.offset = 0              # milliseconds added to every timestamp
        self.twice = False           # every sample twice, the second one 60 s later and 10 higher
        self.page_rows = None        # serve this many rows per page, without totals
        self.expire_after = None     # 401 on statistics after this many queries
        self.redirect = None         # Location of a 302 on the version call
        self.drop_next = False       # the next request on a reused connection finds it closed
        self.fail_day = None         # begin (ms) of a day whose statistics answer 503
        self.bad_batch = None        # statistics request number returning an empty object
        self.slot_ranges = {}        # key -> slice of the day's samples
        self.short_version = False
        self.statkeys = 0
        # Units only for running these tests against the first build, whose discovery required them.
        self.units = bool(os.environ.get("ARIA_FAKE_UNITS"))

    def connection(self, host, port, context=None, timeout=None):
        assert (host, port) == (self.expect["host"], self.expect["port"]), (host, port)
        assert (context.verify_mode, context.check_hostname) == (self.expect["verify"], self.expect["check_hostname"])
        assert 0 < timeout <= 30
        api = self
        api.connections += 1

        class Connection:
            sock = None
            used = False

            def connect(self):
                if api.connect_delay:
                    time.sleep(api.connect_delay)
                if api.connect_error:
                    raise api.connect_error
                self.sock = SimpleNamespace(settimeout=lambda t: None)

            def request(self, method, path, body, headers):
                if self.used and api.drop_next:
                    api.drop_next = False
                    raise http.client.RemoteDisconnected("closed while idle")
                self.used = True
                self.args = (method, path, json.loads(body) if body else None, headers, body)

            def getresponse(self):
                status, obj, location = api.reply(*self.args)
                data = json.dumps(obj).encode() if obj is not None else b""
                if api.short_version and self.args[1].endswith("/versions/current"):
                    raw = b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % (len(data) + 1) + data
                    response = http.client.HTTPResponse(SimpleNamespace(makefile=lambda mode: io.BytesIO(raw)))
                    response.begin()
                    return response
                return SimpleNamespace(status=status, will_close=False, length=0,
                                       getheader=lambda n, d=None: location if n == "Location" else d,
                                       read=lambda amt=None: data[:amt] if amt else data)

            def close(self):
                pass
        return Connection()

    def reply(self, method, url, body, headers, raw):
        assert url.startswith("/suite-api/api/")
        assert headers["Accept"] == headers["Content-Type"] == "application/json"
        path = urlsplit(url).path[len("/suite-api/api"):]
        self.calls.append(path)
        if path == "/auth/token/acquire":
            assert method == "POST" and body == dict(username="reader", password=PASSWORD, authSource="SITEA")
            return ((401, dict(message=PASSWORD), None) if self.refuse else (200, dict(token=TOKEN), None))
        if headers.get("Authorization") != self.scheme + " " + TOKEN:
            return 401, dict(message=TOKEN), None
        if path == "/auth/token/release":
            assert method == "POST"
            time.sleep(self.release_delay)
            self.released = raw
            return 200, None, None
        if path == "/versions/current":
            time.sleep(self.read_delay)
            if self.redirect:
                return 302, None, self.redirect
            return 200, dict(version=self.version), None
        if path == "/resources":
            q = parse_qs(urlsplit(url).query)
            assert q["adapterKind"] == ["VMWARE"] and q["resourceKind"] == ["VirtualMachine"] and method == "GET"
            page, size = int(q["page"][0]), int(q["pageSize"][0])
            self.pages.append(page)
            if self.page_rows:
                return 200, dict(resourceList=self.rows[page * self.page_rows:(page + 1) * self.page_rows]), None
            return 200, dict(resourceList=self.rows[page * size:(page + 1) * size],
                             pageInfo=dict(page=page, pageSize=size, totalCount=len(self.rows))), None
        if path.startswith("/resources/") and path.endswith("/statkeys"):
            self.statkeys += 1
            return 200, {"stat-key": [dict(key=k, unit=self.unit(k)) for k in self.values]}, None
        if path == "/resources/stats/query":
            self.queries.append(body)
            assert method == "POST" and body["intervalType"] == "MINUTES" and body["intervalQuantifier"] == 5
            assert body["rollUpType"] == "AVG" and 0 < len(body["resourceId"]) <= 50
            if self.expire_after is not None and len(self.queries) > self.expire_after:
                return 401, dict(message=TOKEN), None
            if self.fail_day in (body["begin"], "all"):
                return 503, dict(message=TOKEN + PASSWORD), None
            if len(self.queries) == self.bad_batch:
                return 200, {}, None
            out = []
            for r in body["resourceId"]:
                if r in self.missing:
                    continue
                values = dict(self.values, **self.per_vm.get(r, {}))
                n = (self.samples or {}).get(r, 288)
                stamps = [body["begin"] + i * 300000 + self.offset for i in range(n)]
                stamps = [t for t in stamps if t <= body["end"]]
                stats = []
                for k in body["statKey"]:
                    if k not in values:
                        continue
                    t = stamps[self.slot_ranges.get(k, slice(None))]
                    d = [values[k]] * len(t)
                    if self.twice:
                        t = sorted(t + [x + 60000 for x in stamps])
                        d = [values[k] + (10 if i % 2 else 0) for i in range(len(t))]
                    stats.append(dict(statKey=dict(key=k), timestamps=t, data=d, **({"unit": self.unit(k)} if self.units else {})))
                out.append({"resourceId": r, "stat-list": {"stat": stats}})
            return 200, dict(values=out), None
        return 404, {}, None

    def unit(self, key):
        return "MHz" if "mhz" in key else "KB" if key.startswith("mem|") and "usage" not in key else "%"
