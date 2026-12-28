"""One Sources request on stdin. The collector shares the file reader and destination policy."""
import fcntl
import json
import os
import re
import socket
import ssl
import sys
import tempfile
import time

import wall_live as live


SECRET = "wall-source-logins.json"
LIST = "ops-sources.json"
PICKS = "ops-source-logins.json"
KINDS = ("vcenter", "ontap")
LIMIT = 8 * 1024 * 1024
MISSING = "Login missing - Test again"
ERRORS = {
    1: "Name not found from the portal server - check the name or DNS.",
    2: "No answer on port 443 in 10 s - check the firewall.",
    3: "Login refused - check account and password. Nothing was saved.",
    4: "Not a vCenter 7.0+ / ONTAP cluster - give the vCenter or cluster name.",
    5: "Certificate not trusted - add the CA to portal_trust_host_cas, run Site portal - deploy.",
    7: "Live logins are stopped - fix the named login, run Site portal - deploy.",
    9: "The portal container gave no answer - run Site portal - deploy.",
    10: "Credential type missing or wrong for this kind - see aap/credential_types/README.md.",
    12: "Test is old or does not match - test again, then Add.",
}


def dns(value):
    name = value.lower()
    name = name[:-1] if name.endswith(".") else name
    if (len(name) > 253 or not value.isascii() or re.fullmatch(r"[0-9.]+", name) or
            not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", x) for x in name.split("."))):
        return ""
    return name


def domains():
    return [d for d in (dns(x.strip()) for x in os.environ.get("PORTAL_SOURCES_DOMAINS", "").split(",")) if "." in d]


def allowed(name):
    return "." in name and name == dns(name) and any(name == d or name.endswith("." + d) for d in domains())


def read_sources(directory, filename):
    try:
        raw = live._read_regular(os.path.join(directory, filename), LIMIT)
    except FileNotFoundError:
        return {}
    doc = json.loads(raw, object_pairs_hook=live._strict_pairs, parse_constant=live._no_constant)
    if type(doc["schema"]) is not int or doc["schema"] != 1 or not isinstance(doc["sources"], list):
        raise ValueError()
    result = {}
    fields = ("id", "kind", "name", "user", "password") if filename == SECRET else (
        "id", "kind", "name", "user", "cred_id", "cred_name", "version", "uuid", "by", "at", "job")
    for row in doc["sources"]:
        item = {k: row[k] for k in fields}
        key = item["id"]
        if (key in result or item["kind"] not in KINDS or key != item["kind"] + ":" + item["name"] or
                not item["name"] or item["name"] != dns(item["name"]) or "." not in item["name"] or
                not isinstance(item["user"], str) or not item["user"]):
            raise ValueError()
        if filename == SECRET and (not isinstance(item["password"], str) or not item["password"]):
            raise ValueError()
        result[key] = item
    return result


def write(directory, filename, doc):
    data = json.dumps(dict(doc, schema=1), allow_nan=False).encode("utf-8")
    if len(data) > LIMIT:
        raise ValueError()
    fd, path = tempfile.mkstemp(dir=directory)
    try:
        with os.fdopen(fd, "wb") as stream:
            os.fchmod(fd, 0o600)
            stream.write(data)
            stream.flush()
            os.fsync(fd)
        os.replace(path, os.path.join(directory, filename))
        dfd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    finally:
        if os.path.exists(path):
            os.unlink(path)


def source(row, timeout=30):
    cls = live.VcenterSource if row["kind"] == "vcenter" else live.OntapSource
    return cls(row["name"], row["user"], row["password"], verify=True,
               cafile=os.environ.get("SSL_CERT_FILE") or None, timeout=timeout)


def fail(answer, code, text=None):
    answer.update(ok=False, code="SA-SRC-%02d" % code, text=text or ERRORS[code])
    return answer


def check(row, answer):
    """Use the same verified connection for the checks and login. Never join the live collector's journal."""
    checks = answer["checks"] = [dict(id=k, ok=None, code="") for k in ("dns", "port", "cert", "login", "version")]
    src = None
    try:
        src = source(row, timeout=10)
        if row["kind"] == "vcenter":
            src._login()
            version = src.about["version"]
            uuid = src.instance_uuid
            valid = int(version.split(".")[0]) >= 7 and src.about.get("apiType") == "VirtualCenter"
        else:
            cluster = src._get("/api/cluster?fields=name,version")
            ver = cluster["version"]
            version = ver.get("full") or "%d.%d" % (ver["generation"], ver["major"])
            uuid = cluster.get("uuid", "")
            valid = cluster.get("name") and not cluster.get("error") and not cluster.get("errors")
        if not valid or not isinstance(version, str) or not isinstance(uuid, str):
            raise ValueError()
        if row["password"] in version or row["password"] in uuid:
            raise ValueError()
        if len(uuid) > 128 or re.search(r"[\x00-\x1f\x7f]", version + uuid):
            raise ValueError()
        answer.update(version=version[:128], uuid=uuid)
        for c in checks:
            c["ok"] = True
        return True
    except live.AuthError:
        index, code = 3, 3
    except (live.NotSent, OSError) as exc:
        cause = exc.__cause__ or exc
        if isinstance(cause, socket.gaierror):
            index, code = 0, 1
        elif isinstance(cause, ssl.SSLError) or src is None:
            index, code = 2, 5
        else:
            index, code = 1, 2
    except Exception:
        index, code = 4, 4
    finally:
        if src is not None:
            src.close()
    for c in checks[:index]:
        if c["id"] != "login" or (src is not None and src.login_ok):
            c["ok"] = True
    fail(answer, code)
    checks[index].update(ok=False, code=answer["code"])
    return False


def stopped(data):
    try:
        return live._parse_journal(live._read_regular(os.path.join(data, "wall-backoff.json"), live.JOURNAL_MAX))["stopped"]
    except (OSError, ValueError):
        return True


def configured(kind, name):
    try:
        login = json.loads(os.environ.get("PORTAL_WALL_%s_LOGIN" % kind.upper(), "{}"))
    except ValueError:
        return False
    if not isinstance(login, dict):
        return False
    for entry in live._hosts(login.get("hosts" if kind == "vcenter" else "clusters")):
        try:
            if live._endpoint(entry) == (name, 443):
                return True
        except ValueError:
            continue
    return False


def apply(request, answer, public, secrets, data):
    op, kind, name = answer["op"], answer["kind"], answer["name"]
    key = kind + ":" + name
    if op == "logins":
        answer.update(ok=True, text="Logins read.")
        return
    if kind not in KINDS or op not in ("test", "again", "add", "remove"):
        return fail(answer, 10)
    if configured(kind, name) or (key in public and op in ("test", "add")):
        return fail(answer, 6, "Already read as %s - nothing to add." % name)
    if op in ("again", "remove") and key not in public:
        return fail(answer, 12)
    if op == "remove":
        secrets.pop(key, None)
        del public[key]
        answer.update(ok=True, text="Source removed.")
        return
    if not allowed(name):
        return fail(answer, 13, "Name is outside the allowed domains (%s) - use a name in these domains, or add the domain "
                    "to portal_sources_domains and run Site portal - deploy." % ", ".join(domains()))
    if op in ("test", "add") and stopped(data):
        return fail(answer, 7)
    if op == "again" and public[key]["cred_id"] != answer["cred_id"]:
        return fail(answer, 12)
    if (type(answer["cred_id"]) is not int or answer["cred_id"] <= 0 or
            not all(isinstance(request[k], str) and request[k] for k in ("user", "password"))):
        return fail(answer, 10)
    row = dict(id=key, kind=kind, name=name, user=answer["user"], password=request["password"])
    if not check(row, answer):
        return
    if op != "test":
        if op == "add" and stopped(data):
            return fail(answer, 7)
        secrets[key] = row
        public[key] = dict(id=key, by=request["by"], at=int(time.time()), job=request["job"],
                           **{k: answer[k] for k in ("kind", "name", "cred_id", "cred_name", "user", "version", "uuid")})
    answer.update(ok=True, text="Login checked." if op == "test" else "Source saved.")


def run(request):
    data = os.environ.get("PORTAL_DATA", "/data")
    directory = os.environ.get("PORTAL_SOURCES_SECRET_DIR", "/app/sources-secret")
    answer = dict(op=request["op"], kind=request["kind"], name=dns(request["name"]), cred_id=request["cred_id"],
                  cred_name=request["cred_name"], user=request["user"], version="", uuid="", checks=[], code="", ok=False)
    if os.environ.get("PORTAL_SOURCES") != "1":
        return fail(answer, 9)
    os.makedirs(directory, mode=0o700, exist_ok=True)
    os.chmod(directory, 0o700)
    fd = os.open(os.path.join(directory, ".lock"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        public = read_sources(data, LIST)
        secrets = {k: v for k, v in read_sources(directory, SECRET).items() if k in public}
        apply(request, answer, public, secrets, data)
        for key in public.keys() - secrets.keys():
            public[key]["state"] = MISSING
        items = [{k: c[k] for k in ("id", "name", "kind", "user")} for c in request["logins"]
                 if c["kind"] in KINDS]
        # Job 1 lists before creating. Include its new credential only if the test kept it.
        if answer["ok"] and answer["op"] == "test" and not any(c["id"] == answer["cred_id"] for c in items):
            items.append(dict(id=answer["cred_id"], name=answer["cred_name"], kind=answer["kind"], user=answer["user"]))
        write(directory, SECRET, {"sources": list(secrets.values())})
        write(data, LIST, {"sources": list(public.values())})
        write(data, PICKS, dict(at=int(time.time()), items=items))
    return answer


def main():
    try:
        request = json.load(sys.stdin)
        answer = run(request)
        line = json.dumps(answer)
    except Exception:
        print(json.dumps(fail(dict(op="", checks=[], name="", kind="", cred_id=0, cred_name="", user="", version="", uuid=""), 9)))
        return 1
    print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
