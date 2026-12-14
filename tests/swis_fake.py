"""Shared HTTPS fixture for SolarWinds tests."""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time

import site_swis as sw

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PW = 'ro&"<test>9'

CERTS = tempfile.mkdtemp()


def certs():
    """A CA and a server certificate for 127.0.0.1 (the fake SWIS speaks HTTPS: the reader refuses anything else)."""
    ca, key, crt = (os.path.join(CERTS, n) for n in ("ca.pem", "srv.key", "srv.pem"))
    if not os.path.exists(crt):
        q = dict(stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subprocess.check_call(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=Test CA",
                               "-keyout", os.path.join(CERTS, "ca.key"), "-out", ca, "-addext", "basicConstraints=critical,CA:TRUE",
                               "-addext", "keyUsage=critical,keyCertSign"], **q)
        subprocess.check_call(["openssl", "req", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN=127.0.0.1", "-keyout", key,
                               "-out", os.path.join(CERTS, "srv.csr")], **q)
        with open(os.path.join(CERTS, "ext.cnf"), "w") as fh:
            fh.write("subjectAltName=IP:127.0.0.1\nbasicConstraints=CA:FALSE\n")
        subprocess.check_call(["openssl", "x509", "-req", "-in", os.path.join(CERTS, "srv.csr"), "-CA", ca, "-CAkey",
                               os.path.join(CERTS, "ca.key"), "-CAcreateserial", "-days", "2", "-out", crt, "-extfile",
                               os.path.join(CERTS, "ext.cnf")], **q)
    return ca, crt, key


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class Fake(object):
    """One fake SWIS (a process) with its fixture, log and state file."""

    def __init__(self, tmp, env=None):
        # a fresh name each time: id() is reused once an object is freed, and a reused name read the last fake's log (CI flake)
        Fake.made = getattr(Fake, "made", 0) + 1
        self.port, self.log, self.state = free_port(), os.path.join(tmp, "swis-%d.log" % Fake.made), os.path.join(tmp, "state-%d.json" % Fake.made)
        self.fx = os.path.join(tmp, "fx.json")
        if not os.path.exists(self.fx):
            subprocess.check_call([sys.executable, os.path.join(ROOT, "tests", "solarwinds", "fixture.py"), self.fx, "1500", "svc_swis_ro", PW],
                                  stdout=subprocess.DEVNULL)
        e = dict(os.environ, FAKE_SWIS_STATE=self.state, **(env or {}))
        self.ca, crt, key = certs()
        self.p = subprocess.Popen([sys.executable, os.path.join(ROOT, "tests", "solarwinds", "fake_swis.py"), str(self.port), self.fx, self.log, crt, key], env=e)
        for _ in range(50):
            try:
                socket.create_connection(("127.0.0.1", self.port), 0.2).close()
                break
            except OSError:
                time.sleep(0.1)
        self.url = "https://127.0.0.1:%d" % self.port

    def client(self, password=PW, **kw):
        return sw.Client(self.url, "svc_swis_ro", password, ca_path=self.ca, **kw)

    def set_state(self, d):
        with open(self.state, "w") as fh:
            json.dump(d, fh)

    def lines(self):
        return open(self.log).read().splitlines() if os.path.exists(self.log) else []

    def stop(self):
        self.p.kill()
        self.p.wait()
