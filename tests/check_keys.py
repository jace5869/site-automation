#!/usr/bin/env python3
"""No private key and no AWS access key in the tracked files (vendor/ has its own check).

A key header alone is not a finding: the tests carry made-up keys ("fixture-key"). A header followed by real key
content is: 40 or more base64 characters in a row before the END line - on the next line, after the Proc-Type and
DEK-Info lines, indented, or after a written \\n. Prints file:line only, never the key."""
import os
import re
import subprocess
import sys

KEY = re.compile(rb"-----BEGIN [A-Z ]*PRIVATE KEY-----(?:(?!-----END )[\s\S]){0,400}?[A-Za-z0-9+/]{40}")
AWS = re.compile(rb"AKIA[0-9A-Z]{16}")


def findings(data):
    return sorted(data.count(b"\n", 0, m.start()) + 1 for rx in (KEY, AWS) for m in rx.finditer(data))


def self_test():
    begin, end, body = b"-----BEGIN RSA PRIVATE " + b"KEY-----", b"-----END RSA PRIVATE KEY-----", b"MIIEpAIBAAKCAQEA" * 4
    for real in (b"\n" + body + b"\n", b"\r\n    " + body + b"\r\n", b"\\n" + body + b"\\n",
                 b"\nProc-Type: 4,ENCRYPTED\nDEK-Info: AES-256-CBC,0011223344556677\n\n" + body + b"\n"):
        assert findings(b"a\n" + begin + real + end) == [2], real
    assert findings(b"AKIA" + b"A" * 16) == [1]
    for sample in (b"\\nfixture-key\\n", b"\nplaceholder\n"):
        assert findings(begin + sample + end + b"\n" + body) == [], sample


def main():
    self_test()
    top = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
    names = subprocess.check_output(["git", "ls-files", "-z", "--", ".", ":!vendor"], cwd=top).split(b"\0")
    bad = 0
    for name in filter(None, names):
        path = os.path.join(os.fsencode(top), name)
        if os.path.islink(path) or not os.path.isfile(path):
            continue
        with open(path, "rb") as f:
            for line in findings(f.read()):
                print("FAIL: key content in %s:%d" % (os.fsdecode(name), line))
                bad = 1
    print("FAILED" if bad else "ok: no private key and no access key in %d files" % (len(names) - 1))
    return bad


if __name__ == "__main__":
    sys.exit(main())
