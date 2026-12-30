"""In-memory suite-api at the HTTPSConnection boundary. No sockets or real credentials."""
import json
import time
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

PASSWORD = "test-only-aria-password"
TOKEN = "test-only-opaque-token"
ENV = dict(ARIA_ADDRESS="aria.corp.example.mil", ARIA_USERNAME="reader", ARIA_PASSWORD=PASSWORD,
           ARIA_AUTH_SOURCE="SITEA", VMWARE_HOST="vc.corp.example.mil", VMWARE_USER="reader",
           VMWARE_PASSWORD="test-only-vc-password", REPORT_DB_HOST="192.0.2.1",
           REPORT_DB_USER="writer", REPORT_DB_PASSWORD="test-only-db-password")


def resource(rid="r0", uid="vm-0", moid="0", vc="vc", name="app0000"):
    fields = dict(VMEntityInstanceUUID=uid, VMEntityObjectID=moid, VMEntityVCID=vc, VMEntityName=name)
    ids = [dict(identifierType=dict(name=k), value=v) for k, v in fields.items() if v is not None]
    return dict(identifier=rid, resourceKey=dict(name=name, resourceIdentifiers=ids))


class Suite:
    def __init__(self):
        self.rows = [resource()]
        self.keys = {"cpu|usage_average": ("%", 12.34), "cpu|usagemhz_average": ("MHz", 2400),
                     "mem|usage_average": ("PERCENT", 20.25), "cpu|other": ("%", 10)}
        self.scheme = "OpsToken"
        self.refuse = False
        self.connect_error = None
        self.connect_delay = self.read_delay = 0
        self.step = 300000
        self.calls = []
        self.queries = []
        self.pages = []
        self.version = "8.18"
        self.partial = False
        self.fail_batch = None

    def connection(self, host, port, context, timeout):
        api = self

        class Connection:
            def connect(self):
                if api.connect_delay:
                    time.sleep(api.connect_delay)
                if api.connect_error:
                    raise api.connect_error
                self.sock = SimpleNamespace(settimeout=lambda t: None)

            def request(self, method, path, body, headers):
                self.args = (method, path, json.loads(body) if body else None, headers)

            def getresponse(self):
                status, obj = api.reply(*self.args)
                return SimpleNamespace(status=status, read=lambda: json.dumps(obj).encode())

            def close(self):
                pass
        return Connection()

    def reply(self, method, url, body, headers):
        assert url.startswith("/suite-api/api/")
        assert headers["Accept"] == headers["Content-Type"] == "application/json"
        path = urlsplit(url).path[len("/suite-api/api"):]
        self.calls.append(path)
        if path == "/auth/token/acquire":
            assert method == "POST" and body == dict(username="reader", password=PASSWORD, authSource="SITEA")
            return (401, dict(message=PASSWORD)) if self.refuse else (200, dict(token=TOKEN))
        if headers.get("Authorization") != self.scheme + " " + TOKEN:
            return 401, dict(message=TOKEN)
        if path == "/auth/token/release":
            assert method == "POST"
            return 204, {}
        if path == "/versions/current":
            time.sleep(self.read_delay)
            return 200, dict(version=self.version)
        if path == "/resources":
            q = parse_qs(urlsplit(url).query)
            assert q["adapterKind"] == ["VMWARE"] and q["resourceKind"] == ["VirtualMachine"]
            assert q["pageSize"] == ["200"] and method == "GET"
            page = int(q["page"][0])
            self.pages.append(page)
            return 200, dict(resourceList=self.rows[page*200:(page+1)*200],
                             pageInfo=dict(page=page, totalCount=len(self.rows)))
        if path.startswith("/resources/") and path.endswith("/statkeys"):
            assert method == "GET"
            return 200, {"stat-key": [dict(key=k, unit=v[0]) for k, v in self.keys.items()]}
        if path == "/resources/stats/query":
            self.queries.append(body)
            assert method == "POST" and body["intervalType"] == "MINUTES" and body["intervalQuantifier"] == 5
            assert body["rollUpType"] == "AVG" and 0 < len(body["resourceId"]) <= 25
            assert body["end"] - body["begin"] == 86400000
            if body["begin"] == self.fail_batch:
                return 503, dict(message=TOKEN + PASSWORD)
            stamps = list(range(body["begin"] + self.step, body["end"] + 1, self.step))
            stats = [dict(statKey=dict(key=k), timestamps=stamps, data=[self.keys[k][1]] * len(stamps))
                     for k in body["statKey"]]
            return 200, dict(values=[] if self.partial else [
                {"resourceId": rid, "stat-list": {"stat": stats}} for rid in body["resourceId"]])
        return 404, {}
