"""Unit tests for finding the issued certificate on its catalog request (roles/servicenow/library/site_cert_issued.py):
every way a PKI hands a certificate back (PEM, DER, PKCS7 - text or binary -, a zip, base64 without its BEGIN line,
pasted into a work note), the chain, the names, and a run against the fake ServiceNow (tests/servicenow/snmock.py).
    python3 tests/test_cert_issued.py
The whole install, through the playbooks: tests/certs/run_cert_install_test.sh"""
import base64
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
import zipfile

here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(here, "..", "roles", "servicenow", "library"))
import site_cert_issued as m  # noqa: E402
from cryptography import x509  # noqa: E402

W = tempfile.mkdtemp(prefix="sa-issued-")


def ossl(*args, data=None):
    r = subprocess.run(["openssl"] + list(args), cwd=W, input=data, capture_output=True)
    if r.returncode:
        raise RuntimeError("openssl %s: %s" % (" ".join(args), r.stderr.decode()))
    return r.stdout


def read(name):
    with open(os.path.join(W, name), "rb") as fh:
        return fh.read()


def setUpModule():
    # a root, an intermediate it signs, and leaves the intermediate signs - one from a CSR (the renewal's)
    ossl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", "root.key", "-out", "root.crt", "-days", "400",
         "-subj", "/C=US/O=U.S. Government/OU=DoD/OU=PKI/CN=TEST ROOT CA 3",
         "-addext", "keyUsage=critical,keyCertSign,cRLSign")
    ossl("req", "-new", "-newkey", "rsa:2048", "-nodes", "-keyout", "int.key", "-out", "int.csr",
         "-subj", "/C=US/O=U.S. Government/OU=DoD/OU=PKI/CN=TEST ID CA-70")
    with open(os.path.join(W, "ca.ext"), "w") as fh:
        fh.write("basicConstraints=critical,CA:TRUE,pathlen:0\nkeyUsage=critical,keyCertSign,cRLSign\n")
    ossl("x509", "-req", "-in", "int.csr", "-CA", "root.crt", "-CAkey", "root.key", "-CAcreateserial", "-days", "300",
         "-out", "int.crt", "-extfile", "ca.ext")
    ossl("req", "-new", "-newkey", "rsa:3072", "-nodes", "-keyout", "web.key", "-out", "web.csr",
         "-subj", "/C=US/O=U.S. Government/CN=web01.example.mil",
         "-addext", "subjectAltName=DNS:web01.example.mil,DNS:web.example.mil,IP:192.0.2.3")
    ossl("x509", "-req", "-in", "web.csr", "-CA", "int.crt", "-CAkey", "int.key", "-CAcreateserial", "-days", "365",
         "-out", "web.crt", "-copy_extensions", "copy")
    # the same names, another key (someone else's request); one missing a name; one valid for 10 days
    ossl("req", "-new", "-newkey", "rsa:2048", "-nodes", "-keyout", "other.key", "-out", "other.csr",
         "-subj", "/C=US/O=U.S. Government/CN=web01.example.mil", "-addext", "subjectAltName=DNS:web01.example.mil")
    ossl("x509", "-req", "-in", "other.csr", "-CA", "int.crt", "-CAkey", "int.key", "-CAcreateserial", "-days", "365",
         "-out", "other.crt", "-copy_extensions", "copy")
    ossl("req", "-new", "-key", "web.key", "-out", "few.csr", "-subj", "/C=US/O=U.S. Government/CN=web01.example.mil",
         "-addext", "subjectAltName=DNS:web01.example.mil")
    ossl("x509", "-req", "-in", "few.csr", "-CA", "int.crt", "-CAkey", "int.key", "-CAcreateserial", "-days", "10",
         "-out", "few.crt", "-copy_extensions", "copy")
    ossl("x509", "-in", "web.crt", "-outform", "DER", "-out", "web.der")
    ossl("crl2pkcs7", "-nocrl", "-certfile", "web.crt", "-certfile", "int.crt", "-certfile", "root.crt", "-out", "web.p7b")
    ossl("crl2pkcs7", "-nocrl", "-certfile", "web.crt", "-certfile", "int.crt", "-outform", "DER", "-out", "web-der.p7b")
    # a CA bundle (as the DoD PKI's): the intermediate and the root, DER PKCS7; a CA of the intermediate's name but
    # another key (never taken: its signature is not on the leaf); one of the name, expired
    ossl("crl2pkcs7", "-nocrl", "-certfile", "int.crt", "-certfile", "root.crt", "-outform", "DER", "-out", "bundle.p7b")
    ossl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", "fake.key", "-out", "fake.crt", "-days", "300",
         "-subj", "/C=US/O=U.S. Government/OU=DoD/OU=PKI/CN=TEST ID CA-70",
         "-addext", "keyUsage=critical,keyCertSign,cRLSign")
    ossl("crl2pkcs7", "-nocrl", "-certfile", "fake.crt", "-certfile", "root.crt", "-outform", "DER", "-out", "fake-bundle.p7b")
    old_int()


def old_int():
    """The intermediate's name and key, signed by the root, expired yesterday (old.crt) - cryptography, as openssl
    before 3.4 cannot back-date one."""
    import datetime
    from cryptography.hazmat.primitives import hashes, serialization
    key = serialization.load_pem_private_key(read("int.key"), None)
    root_key = serialization.load_pem_private_key(read("root.key"), None)
    root = x509.load_pem_x509_certificate(read("root.crt"))
    now = datetime.datetime.now(datetime.timezone.utc)
    c = (x509.CertificateBuilder().subject_name(x509.load_pem_x509_certificate(read("int.crt")).subject)
         .issuer_name(root.subject).public_key(key.public_key()).serial_number(x509.random_serial_number())
         .not_valid_before(now - datetime.timedelta(days=400)).not_valid_after(now - datetime.timedelta(days=1))
         .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
         .sign(root_key, hashes.SHA256()))
    with open(os.path.join(W, "old.crt"), "wb") as fh:
        fh.write(c.public_bytes(serialization.Encoding.PEM))


def tearDownModule():
    shutil.rmtree(W, ignore_errors=True)


def csr_key(name):
    return m.spki(x509.load_pem_x509_csr(read(name)))


class Formats(unittest.TestCase):
    def leaf_of(self, data):
        got = m.certs_in(data)
        want = csr_key("web.csr")
        return got, [c for c in got if m.spki(c) == want]

    def test_pem(self):
        got, leaf = self.leaf_of(read("web.crt"))
        self.assertEqual((len(got), len(leaf)), (1, 1))

    def test_pem_bundle_with_text_around(self):
        data = b"Here is your certificate:\r\n" + read("web.crt").replace(b"\n", b"\r\n") + b"\r\n" + read("int.crt") + b"thanks\n"
        got, leaf = self.leaf_of(data)
        self.assertEqual((len(got), len(leaf)), (2, 1))

    def test_der(self):
        got, leaf = self.leaf_of(read("web.der"))
        self.assertEqual((len(got), len(leaf)), (1, 1))

    def test_base64_without_begin_line(self):
        body = base64.encodebytes(read("web.der"))
        got, leaf = self.leaf_of(body)
        self.assertEqual(len(leaf), 1)

    def test_p7b_text_and_binary(self):
        for name, n in (("web.p7b", 3), ("web-der.p7b", 2)):
            got, leaf = self.leaf_of(read(name))
            self.assertEqual((len(got), len(leaf)), (n, 1), name)

    def test_zip(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("certs/web01.cer", read("web.der"))
            z.writestr("certs/chain.p7b", read("web.p7b"))
            z.writestr("readme.txt", b"from the PKI")
        got, leaf = self.leaf_of(buf.getvalue())
        self.assertEqual((len(got), len(leaf)), (4, 2))

    def test_nothing(self):
        self.assertEqual(m.certs_in(b"%PDF-1.4 not a certificate"), [])
        self.assertEqual(m.certs_in(b""), [])
        self.assertEqual(m.certs_in(b"PK\x03\x04broken zip"), [])

    def test_windows_csr_header(self):
        """certreq writes NEW CERTIFICATE REQUEST: the module reads it as the renewal's CSR."""
        text = read("web.csr").decode().replace("CERTIFICATE REQUEST", "NEW CERTIFICATE REQUEST")
        k = m.spki(x509.load_pem_x509_csr(text.replace("NEW CERTIFICATE REQUEST", "CERTIFICATE REQUEST").encode()))
        self.assertEqual(k, csr_key("web.csr"))

    def test_journal(self):
        note = "2026-10-24 09:00:00 - PKI Admin (Work notes)\nIssued:\n" + read("web.crt").decode() + "\n"
        self.assertEqual(len(m.journal_pem(note)), 1)
        self.assertEqual(m.journal_pem("nothing here"), [])


class GroupedVMware(unittest.TestCase):
    def test_two_host_request_selects_by_identity_and_key_beyond_first_page(self):
        hosts = ["web.example.mil", "web01.example.mil", "esx03.example.mil"]
        ritm = dict(sys_id="ritm", number="RITM01", state="1")
        files = [dict(sys_id=host, file_name=host + "-12345678-exp20261114.csr", table_sys_id="ritm") for host in hosts]
        files += [dict(file_name="request.csr")] * 97
        files += [dict(sys_id=stem, file_name=stem + ".crt") for stem in ("other", "web")]

        class ServiceNow:
            def get(self, path, params=None, raw=False):
                if raw:
                    sid = path.split("/")[-2]
                    if sid in hosts:
                        return read("other.csr" if sid == hosts[1] else "web.csr")
                    return read(sid + ".crt")
                if path.endswith("/attachment"):
                    offset = int(params["sysparm_offset"])
                    return files[offset:offset + 100]
                if path.endswith("/sc_req_item"):
                    return [ritm]
                if path.endswith("/ritm"):
                    return ritm.copy()
                return []

        sn = ServiceNow()
        self.assertEqual([t["name"] for t in m.ritm_targets(sn, "RITM01")], hosts)
        params = dict(exts=["crt"], journal=False, max_bytes=1000000, reorder_states=[], min_days=0, fewer_names=True)
        for host, source in zip(hosts, ["web.crt", "other.crt", None]):
            result = m.find_one(sn, params, dict(host=host, stem=host + "-", ritm="RITM01", match_host=True,
                                                 csr_from_request=True), m.utcnow())
            self.assertEqual(result["status"], "issued" if source else "waiting")
            self.assertEqual(result.get("source"), source)
        alias = hosts[-1]
        result = m.find_one(sn, params, dict(host=alias, stem=alias + "-", ritm="RITM01", match_host=False,
                                             csr_from_request=True), m.utcnow())
        self.assertEqual((result["status"], result["source"]), ("issued", "web.crt"))


class Chain(unittest.TestCase):
    def test_order_from_the_issuer_up(self):
        leaf = m.certs_in(read("web.crt"))[0]
        cas = m.certs_in(read("root.crt")) + m.certs_in(read("int.crt"))
        chain = m.chain_for(leaf, cas)
        self.assertEqual([c.subject.rfc4514_string() for c in chain],
                         ["CN=TEST ID CA-70,OU=PKI,OU=DoD,O=U.S. Government,C=US", "CN=TEST ROOT CA 3,OU=PKI,OU=DoD,O=U.S. Government,C=US"])
        d = [m.describe(c) for c in chain]
        self.assertEqual([x["self_signed"] for x in d], [False, True])

    def test_no_chain(self):
        leaf = m.certs_in(read("web.crt"))[0]
        self.assertEqual(m.chain_for(leaf, []), [])


class Bundle(unittest.TestCase):
    """cert_install_ca_bundle: the chain the request lacks, from a CA bundle in the repository."""
    def leaf(self):
        return m.certs_in(read("web.crt"))[0]

    def subjects(self, links):
        return [(c.subject.rfc4514_string().split(",")[0], b) for c, b in links]

    def test_only_the_cer_sent(self):
        bundle = m.load_bundle(os.path.join(W, "bundle.p7b"))
        self.assertEqual(len(bundle), 2)
        self.assertEqual(self.subjects(m.chain_for(self.leaf(), [], bundle)),
                         [("CN=TEST ID CA-70", True), ("CN=TEST ROOT CA 3", True)])

    def test_the_request_first_the_bundle_after(self):
        bundle = m.load_bundle(os.path.join(W, "bundle.p7b"))
        self.assertEqual(self.subjects(m.chain_for(self.leaf(), m.certs_in(read("int.crt")), bundle)),
                         [("CN=TEST ID CA-70", False), ("CN=TEST ROOT CA 3", True)])

    def test_a_ca_of_the_name_with_another_key_is_not_taken(self):
        bundle = m.load_bundle(os.path.join(W, "fake-bundle.p7b"))
        self.assertEqual(m.chain_for(self.leaf(), [], bundle), [])

    def test_an_expired_ca_is_not_taken(self):
        self.assertEqual(m.chain_for(self.leaf(), [], m.certs_in(read("old.crt"))), [])
        # the expired one first in the bundle, the good one after it: the good one
        both = m.certs_in(read("old.crt")) + m.load_bundle(os.path.join(W, "bundle.p7b"))
        self.assertEqual(self.subjects(m.chain_for(self.leaf(), [], both)), [("CN=TEST ID CA-70", True), ("CN=TEST ROOT CA 3", True)])

    def test_forms(self):
        """The .p7b in PEM, a .pem of certificates, the zip as downloaded; a leaf in it is not a CA: left out."""
        z = io.BytesIO()
        with zipfile.ZipFile(z, "w") as f:
            f.writestr("Certificates_PKCS7_v5_14_TEST/Certificates_PKCS7_v5_14_TEST.der.p7b", read("bundle.p7b"))
            f.writestr("Certificates_PKCS7_v5_14_TEST/README.txt", "not a certificate")
        for name, data in (("b.pem.p7b", ossl("pkcs7", "-inform", "DER", "-in", "bundle.p7b")),
                           ("b.pem", read("int.crt") + read("root.crt") + read("web.crt")), ("b.zip", z.getvalue())):
            with open(os.path.join(W, name), "wb") as fh:
                fh.write(data)
            self.assertEqual(len(m.load_bundle(os.path.join(W, name))), 2, name)

    def test_p7_split(self):
        """Each certificate of a PKCS7 read on its own (the DoD bundle has one the library's PKCS7 reader refuses)."""
        got = m.p7_split(read("bundle.p7b"))
        self.assertEqual([c.subject.rfc4514_string().split(",")[0] for c in got], ["CN=TEST ID CA-70", "CN=TEST ROOT CA 3"])
        with self.assertRaises(ValueError):
            m.p7_split(read("web.der"))


class Names(unittest.TestCase):
    def test_both_renewals(self):
        self.assertEqual([m.norm_name(x) for x in ["DNS:Web01.example.mil", "IP:192.0.2.3", "email:a@b", "URI:https://x"]],
                         ["dns:web01.example.mil", "ip:192.0.2.3", "email:a@b", "uri:https://x"])
        self.assertEqual([m.norm_name(x) for x in ["dns=web01.example.mil", "ipaddress=192.0.2.3", "url=https://x"]],
                         ["dns:web01.example.mil", "ip:192.0.2.3", "uri:https://x"])
        # the Windows renewal's info file: the values alone
        self.assertEqual([m.norm_name(x) for x in ["Web01.example.mil", "192.0.2.3", "2001:db8:0:0:0:0:0:1", "a@example.mil", "https://x"]],
                         ["dns:web01.example.mil", "ip:192.0.2.3", "ip:2001:db8::1", "email:a@example.mil", "uri:https://x"])
        self.assertEqual(m.norm_name("IP:2001:DB8:0:0:0:0:0:1"), "ip:2001:db8::1")
        self.assertEqual(m.norm_name("ipaddress=2001:db8:0:0:0:0:0:1"), "ip:2001:db8::1")

    def test_described(self):
        d = m.describe(m.certs_in(read("web.crt"))[0])
        self.assertEqual(d["names"], ["dns:web01.example.mil", "dns:web.example.mil", "ip:192.0.2.3"])
        self.assertEqual(d["key"], "RSA 3072-bit")
        self.assertEqual(len(d["sha1"]), 40)
        self.assertTrue(d["sha1"].isupper())
        self.assertFalse(d["ca"])


class Problems(unittest.TestCase):
    def now(self):
        return int(time.time())

    def test_good(self):
        d = m.describe(m.certs_in(read("web.crt"))[0])
        self.assertEqual(m.problems_of(d, ["DNS:web01.example.mil", "IP:192.0.2.3"], 30, False, self.now()), [])

    def test_fewer_names_and_short(self):
        d = m.describe(m.certs_in(read("few.crt"))[0])
        p = m.problems_of(d, ["DNS:web01.example.mil", "DNS:web.example.mil"], 30, False, self.now())
        self.assertEqual(len(p), 2, p)
        self.assertIn("valid only", p[0])
        self.assertIn("lacks: dns:web.example.mil", p[1])
        self.assertEqual(len(m.problems_of(d, ["DNS:web.example.mil"], 5, True, self.now())), 0)

    def test_expired_and_future(self):
        d = m.describe(m.certs_in(read("web.crt"))[0])
        self.assertIn("expired", m.problems_of(dict(d, days=-1), [], 30, False, self.now())[0])
        self.assertIn("not valid yet", m.problems_of(d, [], 30, False, d["not_before_epoch"] - 7200)[0])


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class FakeModule(object):
    def __init__(self, port, **kw):
        self.params = dict(url="http://127.0.0.1:%d" % port, username="api", password="goodpw", validate_certs=False,
                           ca_path=None, timeout=10, reorder_states=["4", "7"],
                           exts=["cer", "crt", "pem", "der", "p7b", "p7c", "p7", "cert", "zip", "txt"],
                           max_bytes=1048576, journal=True, min_days=30, fewer_names=False)
        self.params.update(kw)


class AgainstTheFakeServiceNow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.port = free_port()
        cls.log = os.path.join(W, "sn.jsonl")
        cls.p = subprocess.Popen([sys.executable, os.path.join(here, "servicenow", "snmock.py"), str(cls.port)],
                                 env=dict(os.environ, SNMOCK_LOG=cls.log), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(50):
            try:
                socket.create_connection(("127.0.0.1", cls.port), 0.2).close()
                break
            except OSError:
                time.sleep(0.1)

    @classmethod
    def tearDownClass(cls):
        cls.p.kill()

    def call(self, method, path, body=None, raw=None, ctype="application/json"):
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        r = urllib.request.Request("http://127.0.0.1:%d%s" % (self.port, path), data=data, method=method,
                                   headers={"Authorization": "Basic " + base64.b64encode(b"api:goodpw").decode(), "Content-Type": ctype})
        return json.loads(urllib.request.urlopen(r).read() or b"{}").get("result")

    def order(self, stem, csr):
        """What the renewal does: the CSR uploaded for the item's question, the order, the file moved to the RITM."""
        up = self.call("POST", "/api/now/attachment/file?table_name=ZZ_YYsc_cart_item&table_sys_id=x&file_name=%s-exp20261114.csr" % stem,
                       raw=csr, ctype="text/plain")
        res = self.call("POST", "/api/sn_sc/servicecatalog/items/%s/order_now" % ("c0ffee" + "0" * 26),
                        {"variables": {"requested_for": "u1", "contact_method": "email", "csr_file": up["sys_id"]}})
        ritm = [r for r in self.call("GET", "/api/now/table/sc_req_item?sysparm_query=request=%s" % res["sys_id"]) or []]
        return ritm[0] if ritm else None

    def pending(self, stem, csr="web.csr", names=("DNS:web01.example.mil", "DNS:web.example.mil", "IP:192.0.2.3")):
        return {"key": "web01|" + stem, "host": "web01.example.mil", "stem": stem, "expires": "2026-11-14 10:00 UTC",
                "csr": read(csr).decode(), "names": list(names)}

    def find(self, item, **kw):
        mod = FakeModule(self.port, **kw)
        return m.find_one(m.Sn(mod), mod.params, item, m.utcnow())

    def test_not_ordered(self):
        r = self.find(self.pending("nothing.example.mil-00000000"))
        self.assertEqual(r["status"], "not ordered", r)

    def test_waiting_then_issued(self):
        ritm = self.order("web01.example.mil-aaaa1111", read("web.csr"))
        r = self.find(self.pending("web01.example.mil-aaaa1111"))
        self.assertEqual((r["status"], r["ritm"]), ("waiting", ritm["number"]), r)
        # someone else's certificate on it first: listed, never taken
        self.call("POST", "/api/now/attachment/file?table_name=sc_req_item&table_sys_id=%s&file_name=other.cer" % ritm["sys_id"],
                  raw=read("other.crt"), ctype="application/octet-stream")
        r = self.find(self.pending("web01.example.mil-aaaa1111"))
        self.assertEqual(r["status"], "waiting", r)
        self.assertIn("not for this key", r["reason"])
        # the PKI attaches it to the REQ, binary, and the chain as a p7b on the RITM
        self.call("POST", "/api/now/attachment/file?table_name=sc_request&table_sys_id=%s&file_name=web01.cer" % ritm["request"],
                  raw=read("web.der"), ctype="application/pkix-cert")
        self.call("POST", "/api/now/attachment/file?table_name=sc_req_item&table_sys_id=%s&file_name=chain.p7b" % ritm["sys_id"],
                  raw=read("web.p7b"), ctype="application/x-pkcs7-certificates")
        r = self.find(self.pending("web01.example.mil-aaaa1111"))
        self.assertEqual(r["status"], "issued", r)
        self.assertEqual(r["problems"], [])
        self.assertEqual(r["cert"]["names"], ["dns:web01.example.mil", "dns:web.example.mil", "ip:192.0.2.3"])
        self.assertEqual([c["subject"].split(",")[0] for c in r["chain"]], ["CN=TEST ID CA-70", "CN=TEST ROOT CA 3"])
        self.assertTrue(any("web01.example.mil-aaaa1111" not in x for x in r["read"]))
        self.assertFalse(any(x.startswith("web01.example.mil-aaaa1111") for x in r["read"]), r["read"])   # our CSR: not read

    def test_pasted_into_a_work_note(self):
        ritm = self.order("web01.example.mil-bbbb2222", read("web.csr"))
        self.call("PATCH", "/api/now/table/sc_req_item/%s" % ritm["sys_id"], {"work_notes": "Issued by DISA:\n" + read("web.crt").decode()})
        r = self.find(self.pending("web01.example.mil-bbbb2222"))
        self.assertEqual((r["status"], r["source"]), ("issued", "its work notes"), r)
        r = self.find(self.pending("web01.example.mil-bbbb2222"), journal=False)
        self.assertEqual(r["status"], "waiting", r)

    def test_on_its_catalog_task(self):
        """The PKI team works the SCTASK under the RITM: the certificate attached there, or pasted in its notes."""
        ritm = self.order("web01.example.mil-ffff6666", read("web.csr"))
        task = self.call("POST", "/api/now/table/sc_task", {"request_item": ritm["sys_id"], "short_description": "Issue the certificate"})
        self.call("POST", "/api/now/attachment/file?table_name=sc_task&table_sys_id=%s&file_name=web01.cer" % task["sys_id"],
                  raw=read("web.der"), ctype="application/pkix-cert")
        r = self.find(self.pending("web01.example.mil-ffff6666"))
        self.assertEqual((r["status"], r["source"]), ("issued", "web01.cer"), r)
        ritm2 = self.order("web01.example.mil-ffff7777", read("web.csr"))
        task2 = self.call("POST", "/api/now/table/sc_task", {"request_item": ritm2["sys_id"], "short_description": "Issue the certificate"})
        self.call("PATCH", "/api/now/table/sc_task/%s" % task2["sys_id"], {"work_notes": "Here:\n" + read("web.crt").decode()})
        r = self.find(self.pending("web01.example.mil-ffff7777"))
        self.assertEqual((r["status"], r["source"]), ("issued", task2["number"] + "'s work notes"), r)

    def test_csr_from_the_request(self):
        """vCenter and an ESXi host keep their key and CSR: the CSR is read from the request (named stem + 8 hex + -exp...),
        and a certificate file named like the host is read all the same."""
        ritm = self.order("esx01.example.mil-1a2b3c4d", read("web.csr"))
        item = {"key": "vc01|esxi|esx01.example.mil", "host": "esx01.example.mil", "stem": "esx01.example.mil-",
                "expires": "2026-11-14 10:00 UTC", "csr": "", "csr_from_request": True, "names": []}
        r = self.find(item)
        self.assertEqual((r["status"], r["csr_file"]), ("waiting", "esx01.example.mil-1a2b3c4d-exp20261114.csr"), r)
        self.call("POST", "/api/now/attachment/file?table_name=sc_req_item&table_sys_id=%s&file_name=esx01.example.mil-issued.cer" % ritm["sys_id"],
                  raw=read("web.der"), ctype="application/pkix-cert")
        r = self.find(item)
        self.assertEqual((r["status"], r["source"]), ("issued", "esx01.example.mil-issued.cer"), r)
        self.assertEqual(r["cert"]["subject"], "CN=web01.example.mil,O=U.S. Government,C=US")
        # without csr_from_request an empty CSR is an error, as before (a Linux or Windows renewal always has its CSR)
        self.assertEqual(self.find(dict(item, csr_from_request=False))["status"], "failed")

    def test_one_request_by_its_number(self):
        """VMware - certificate install from one request: that RITM's own CSR, whatever expiry the item gives; a number
        ServiceNow does not have: not found."""
        ritm = self.order("esx02.example.mil-2b3c4d5e", read("web.csr"))
        self.call("PATCH", "/api/now/table/sc_req_item/%s" % ritm["sys_id"], {"work_notes": "Issued:\n" + read("web.crt").decode()})
        item = {"key": "vc01|esxi|esx02.example.mil", "host": "esx02.example.mil", "stem": "esx02.example.mil-",
                "expires": "2031-01-01 00:00 UTC", "csr": "", "csr_from_request": True, "names": [], "ritm": ritm["number"].lower()}
        r = self.find(item)
        self.assertEqual((r["status"], r["ritm"], r["csr_file"]), ("issued", ritm["number"], "esx02.example.mil-2b3c4d5e-exp20261114.csr"), r)
        self.assertEqual(self.find(dict(item, ritm=""))["status"], "not ordered", "by name and expiry: 2031 is not what it was ordered for")
        r = self.find(dict(item, ritm="RITM9999999"))
        self.assertEqual(r["status"], "not found", r)

    def by_hand(self):
        """A request a person opened by hand: no CSR of the renewal on it, any name."""
        req = self.call("POST", "/api/now/table/sc_request", {"short_description": "Certificate"})
        return self.call("POST", "/api/now/table/sc_req_item", {"request": req["sys_id"], "short_description": "Certificate for web01"})

    def test_a_request_named_opened_by_hand(self):
        """cert_install_ritm (Linux, Windows): the request named is read as it is - no CSR of the renewal on it, any
        expiry - and the certificate there whose public key is the host's CSR's is the one; on its catalog task too."""
        ritm = self.by_hand()
        item = self.pending("web01.example.mil-abab1212")
        self.assertEqual(self.find(item)["status"], "not ordered", "by the CSR's name: nothing carries it")
        r = self.find(dict(item, ritm=ritm["number"]))
        self.assertEqual((r["status"], r["ritm"]), ("not on it", ritm["number"]), r)
        task = self.call("POST", "/api/now/table/sc_task", {"request_item": ritm["sys_id"], "short_description": "Issue it"})
        self.call("POST", "/api/now/attachment/file?table_name=sc_task&table_sys_id=%s&file_name=other.cer" % task["sys_id"],
                  raw=read("other.crt"), ctype="application/octet-stream")
        r = self.find(dict(item, ritm=ritm["number"]))
        self.assertEqual(r["status"], "not on it", r)
        self.assertIn("not for this key", r["reason"], r)
        self.call("POST", "/api/now/attachment/file?table_name=sc_task&table_sys_id=%s&file_name=issued.cer" % task["sys_id"],
                  raw=read("web.der"), ctype="application/octet-stream")
        r = self.find(dict(item, ritm=" %s , RITM9999999" % ritm["number"].lower()))
        self.assertEqual((r["status"], r["ritm"], r["source"]), ("issued", ritm["number"], "issued.cer"), r)
        self.assertEqual(r["problems"], [], r)

    def test_a_request_named_that_is_not_there(self):
        r = self.find(dict(self.pending("web01.example.mil-cdcd3434"), ritm="RITM9999998, RITM9999999"))
        self.assertEqual(r["status"], "not found", r)
        self.assertIn("RITM9999998, RITM9999999", r["reason"])

    def test_a_request_named_is_read_once(self):
        """Every renewal of every host looks at the same request: one read of each record."""
        ritm = self.by_hand()
        self.call("PATCH", "/api/now/table/sc_req_item/%s" % ritm["sys_id"], {"work_notes": "Issued:\n" + read("web.crt").decode()})
        mod = FakeModule(self.port)
        sn = m.Sn(mod)
        before = self.logged()
        got = [m.find_one(sn, mod.params, dict(self.pending("web01.example.mil-efef%04d" % n), ritm=ritm["number"]), m.utcnow())
               for n in range(5)]
        self.assertEqual([g["status"] for g in got], ["issued"] * 5, got)
        reads = self.logged() - before
        self.assertTrue(0 < reads < 10, "%d reads for 5 renewals of one request" % reads)

    def logged(self):
        if not os.path.exists(self.log):
            return 0
        with open(self.log) as f:
            return sum(1 for _ in f)

    def test_ritm_numbers(self):
        self.assertEqual(m.ritm_numbers(" ritm0012345, RITM0012346;RITM0012345 "), ["RITM0012345", "RITM0012346"])
        self.assertEqual(m.ritm_numbers(["ritm1", "", None]), ["RITM1"])
        self.assertEqual(m.ritm_numbers(""), [])

    def test_closed_incomplete(self):
        ritm = self.order("web01.example.mil-cccc3333", read("web.csr"))
        self.call("PATCH", "/api/now/table/sc_req_item/%s" % ritm["sys_id"], {"state": "4"})
        r = self.find(self.pending("web01.example.mil-cccc3333"))
        self.assertEqual(r["status"], "closed", r)
        self.assertIn("Closed Incomplete", r["reason"])

    def test_fewer_names_held(self):
        ritm = self.order("web01.example.mil-dddd4444", read("web.csr"))
        self.call("POST", "/api/now/attachment/file?table_name=sc_req_item&table_sys_id=%s&file_name=web01.pem" % ritm["sys_id"],
                  raw=read("few.crt"), ctype="text/plain")
        r = self.find(self.pending("web01.example.mil-dddd4444"))
        self.assertEqual(r["status"], "issued", r)
        self.assertEqual(len(r["problems"]), 2, r["problems"])

    def test_too_big_and_other_types_not_read(self):
        ritm = self.order("web01.example.mil-eeee5555", read("web.csr"))
        self.call("POST", "/api/now/attachment/file?table_name=sc_req_item&table_sys_id=%s&file_name=form.pdf" % ritm["sys_id"],
                  raw=b"%PDF", ctype="application/pdf")
        self.call("POST", "/api/now/attachment/file?table_name=sc_req_item&table_sys_id=%s&file_name=web01.cer" % ritm["sys_id"],
                  raw=read("web.crt"), ctype="text/plain")
        r = self.find(self.pending("web01.example.mil-eeee5555"), max_bytes=100)
        self.assertEqual(r["status"], "waiting", r)
        self.assertTrue(any("over cert_install_max_bytes" in x for x in r["read"]), r["read"])
        self.assertFalse(any("form.pdf" in x for x in r["read"]), r["read"])

    def test_chain_from_the_ca_bundle(self):
        """Only the .cer on the request: the chain from cert_install_ca_bundle, said in what was read."""
        ritm = self.order("web01.example.mil-ffff6666", read("web.csr"))
        self.call("POST", "/api/now/attachment/file?table_name=sc_req_item&table_sys_id=%s&file_name=web01.cer" % ritm["sys_id"],
                  raw=read("web.der"), ctype="application/pkix-cert")
        r = self.find(self.pending("web01.example.mil-ffff6666"))
        self.assertEqual((r["status"], r["chain"]), ("issued", []), r)
        r = self.find(self.pending("web01.example.mil-ffff6666"), _bundle=m.load_bundle(os.path.join(W, "bundle.p7b")))
        self.assertEqual([(c["subject"].split(",")[0], c["from_bundle"], c["self_signed"]) for c in r["chain"]],
                         [("CN=TEST ID CA-70", True, False), ("CN=TEST ROOT CA 3", True, True)])
        self.assertTrue(any(x.startswith("cert_install_ca_bundle (2 CA certificate(s))") for x in r["read"]), r["read"])

    def test_bad_password(self):
        mod = FakeModule(self.port, password="wrong")
        with self.assertRaises(m.SnError) as e:
            m.find_one(m.Sn(mod), mod.params, self.pending("x-1"), m.utcnow())
        self.assertIn("HTTP 401", str(e.exception))


if __name__ == "__main__":
    unittest.main(verbosity=1)
