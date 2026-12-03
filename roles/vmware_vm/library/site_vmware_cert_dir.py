#!/usr/bin/python
# -*- coding: utf-8 -*-
"""Read and write VMware host CSRs, request metadata (request.json), and PKI-issued certificates
in a directory on the AAP side or on a Windows file share over SMB (smbprotocol; no mount, using
the 'Windows file share' credential SMB_SHARE_USERNAME / SMB_SHARE_PASSWORD)."""
from __future__ import absolute_import, division, print_function
__metaclass__ = type

DOCUMENTATION = r'''
module: site_vmware_cert_dir
short_description: Manage VMware CSRs and issued certificates in a local folder or SMB share
description:
  - C(check_access) - verify directory or SMB share access and write permissions without leaving files behind.
  - C(check_pending) - check <dest>/<host>/request.json for pending CSRs (read-only).
  - C(write) - write <dest>/<host>/<host>.csr and <dest>/<host>/request.json (check mode verifies access only).
  - C(stage_bundle) - stage a bulk ZIP in an existing local directory for email delivery.
  - C(read_issued) - read <dest>/<host>/ for an issued certificate (.cer/.crt/.pem/.p7b/.zip), match its
    public key against request.json / <host>.csr, and verify SANs/CN, validity, and CA chain against ca_bundle.
options:
  action: {description: Check and write outputs or manage pending request records., type: str, choices: [check_access, check_pending, write, stage_bundle, read_issued, reserve, begin, save, delivered, release], required: true}
  dest: {description: Local folder path or SMB UNC (\\\\server\\share\\folder)., type: str, required: true}
  items: {description: Per-host items to check, write, or read., type: list, elements: dict, default: []}
  bundle: {description: Optional ZIP to write at the destination root with the individual CSRs., type: dict, default: {}}
  replace: {description: Allow deliberate replacement of an existing pending CSR., type: bool, default: false}
  discover: {description: Discover host subdirectories under dest when items is empty (read_issued)., type: bool, default: false}
  auth: {description: SMB authentication protocol., type: str, choices: [negotiate, kerberos, ntlm], default: negotiate}
  encrypt: {description: Require SMB 3 encryption., type: bool, default: false}
  port: {description: SMB TCP port., type: int, default: 445}
  timeout: {description: SMB connection timeout in seconds., type: int, default: 30}
  exts: {description: Certificate file extensions to inspect., type: list, elements: str, default: [cer, crt, pem, der, p7b, p7c, p7, cert, zip, txt]}
  max_bytes: {description: Maximum certificate file size in bytes., type: int, default: 1048576}
  ca_bundle: {description: Path to DoD / site PKI CA bundle (.p7b or .pem)., type: str, default: ''}
  trust_check: {description: Require complete CA chain anchored to ca_bundle (when set)., type: bool, default: true}
  min_days: {description: Minimum remaining validity days., type: int, default: 30}
  fewer_names: {description: Allow fewer SANs than the pending CSR / old cert., type: bool, default: false}
  verify_name: {description: Verify SANs/CN match the target host., type: bool, default: true}
author: site automation
'''

import base64
import datetime
import errno
import json
import os
import re
import stat
import time
import uuid

from ansible.module_utils.basic import AnsibleModule

try:
    from ansible.module_utils.site_cert_request_pem import split_csr_pem
    from ansible.module_utils.site_vmware_cert_verify import (
        HAS_CRYPTO,
        certs_in,
        coded_error,
        csr_meta,
        describe_cert,
        is_ca,
        load_ca_bundle,
        spki_sha256,
        utcnow,
        verify_cert_for_host,
    )
except ImportError:
    import sys
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "..", "plugins", "module_utils"))
    from site_cert_request_pem import split_csr_pem
    from site_vmware_cert_verify import (  # type: ignore
        HAS_CRYPTO,
        certs_in,
        coded_error,
        csr_meta,
        describe_cert,
        is_ca,
        load_ca_bundle,
        spki_sha256,
        utcnow,
        verify_cert_for_host,
    )

BAD_SMB = re.compile(r'[<>:"|?*\x00-\x1f]')
BAD_HOST = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
WAIT = (0.5, 1, 2, 3, 4)

NO_SPACE = "free space on the share's disk, or raise the account's quota there"
FULL_STATUS = (0xC000007F, 0xC0000044, 0xC0000802)
STATUS_CODES = dict(
    [(x, ("SA-VMCERT-09", NO_SPACE)) for x in FULL_STATUS]
    + [
        (0xC000006D, ("SA-VMCERT-09", 'wrong user name or password, or account locked in "Windows file share" credential (user@YOURDOMAIN.MIL)')),
        (0xC0000022, ("SA-VMCERT-09", "grant the share account Modify permission on the folder (share and NTFS)")),
    ]
)


class DirFail(Exception):
    def __init__(self, code, detail):
        self.code = code
        self.detail = detail
        super(DirFail, self).__init__(coded_error(code, detail))


def validate_host_segment(host):
    h = str(host or "").strip()
    if not h or h in (".", "..") or BAD_HOST.search(h) or ".." in h.split(".") and not h.replace(".", ""):
        raise DirFail("SA-VMCERT-09", "unsafe or invalid host folder name '%s'" % host)
    if "/" in h or "\\" in h:
        raise DirFail("SA-VMCERT-09", "host folder name '%s' must not contain path separators" % host)
    return h


def smb_path(dest):
    """Parse \\\\server\\share\\folder, //server/share/folder, or smb://server/share/folder -> (server, UNC) or None."""
    d = str(dest or "").strip()
    m = re.match(r"(?i)^smb:/+(.+)$", d)
    if m:
        if "#" in m.group(1) or "?" in m.group(1):
            raise DirFail("SA-VMCERT-09", "the share address contains a URL fragment/query (# or ?)")
        d = "//" + m.group(1)
    if not (d.startswith("\\\\") or d.startswith("//")):
        return None
    parts = [x for x in re.split(r"[\\/]+", d) if x]
    if parts and "@" in parts[0]:
        raise DirFail("SA-VMCERT-09", "the share address must not embed credentials (user@server); attach 'Windows file share'")
    if len(parts) < 2:
        raise DirFail("SA-VMCERT-09", "the share address must be \\\\server\\share\\folder")
    if not re.match(r"^[A-Za-z0-9._-]+\Z", parts[0]) or any(BAD_SMB.search(x) or x in (".", "..") for x in parts[1:]):
        raise DirFail("SA-VMCERT-09", "the share address contains invalid Windows share or folder characters")
    return parts[0], "\\\\" + "\\".join(parts)


def _smb_in_use(e):
    low = str(e).lower()
    return any(w in low for w in ("sharing_violation", "sharing violation", "0xc0000043", "access_denied", "access is denied",
                                  "0xc0000022", "delete_pending", "0xc0000056", "being used by another"))


def _again(what, retry):
    for pause in tuple(WAIT) + (None,):
        try:
            return what()
        except Exception as e:
            if pause is None or not retry(e):
                raise
            time.sleep(pause)


def _fips_enabled():
    try:
        with open("/proc/sys/crypto/fips_enabled") as flag:
            return flag.read().strip() == "1"
    except OSError:
        return False


def why_smb(what, e, auth, port, secret=""):
    text = str(e)
    if secret:
        text = text.replace(secret, "[redacted]")
    low = re.sub(r"'[^']*'|\"[^\"]*\"|\\\\\S+", " ", text).lower()
    line = "%s: %s (auth=%s)" % (what, text.splitlines()[0][:240] if text else type(e).__name__, auth)
    status = getattr(e, "ntstatus", None) or getattr(e, "status", None)
    status = status if isinstance(status, int) else None
    if status in STATUS_CODES:
        return "SA-VMCERT-09", "%s (%s)" % (line, STATUS_CODES[status][1])
    if getattr(e, "errno", None) in (errno.ENOSPC, errno.EDQUOT):
        return "SA-VMCERT-09", "%s (%s)" % (line, NO_SPACE)
    if "logon_failure" in low or "logon failure" in low or "status_logon" in low or "invalid credentials" in low:
        return "SA-VMCERT-09", "%s (wrong user name/password or locked account)" % line
    if "access_denied" in low or "access is denied" in low:
        return "SA-VMCERT-09", "%s (account lacks Modify permission on share/NTFS)" % line
    if "bad_network_name" in low or "0xc00000cc" in low:
        return "SA-VMCERT-09", "%s (share name does not exist on server)" % line
    if "digital envelope routines" in low or "md4" in low or "unsupported hash" in low or low.strip() == "unsupported":
        return "SA-VMCERT-09", (
            "%s (FIPS blocked NTLM: use the server's FQDN in the path (not a short name) "
            "and user@REALM (capitals) in the Windows file share credential; keep auth negotiate)"
        ) % line
    if "default realm" in low or "server not found in kerberos database" in low or "invalid token" in low:
        return "SA-VMCERT-09", "%s (use user@YOURDOMAIN.MIL, FQDN server name, and auth=negotiate)" % line
    if "failed to connect" in low or "timed out" in low or "refused" in low or "name or service" in low:
        return "SA-VMCERT-09", "%s (check TCP %d firewall and server name)" % (line, port)
    return "SA-VMCERT-09", line


class SmbFolder(object):
    """SMB 2/3 folder via smbprotocol (no OS mount), using 'Windows file share' credentials."""

    def __init__(self, dest, auth="negotiate", encrypt=False, port=445, timeout=30, user="", password="", require_root=True):
        self.server, self.root = smb_path(dest)
        self.auth, self.port = auth, port
        try:
            import smbclient
        except ImportError:
            raise DirFail("SA-VMCERT-09", "smbprotocol is not installed in this execution environment")
        self.smb = smbclient
        self.cache = {}
        user = user or os.environ.get("SMB_SHARE_USERNAME") or os.environ.get("REPORT_WEB_USERNAME") or ""
        self.secret = password or os.environ.get("SMB_SHARE_PASSWORD") or os.environ.get("REPORT_WEB_PASSWORD") or ""
        if auth not in ("negotiate", "ntlm", "kerberos"):
            raise DirFail("SA-VMCERT-09", "share auth must be negotiate, kerberos, or ntlm (got '%s')" % auth)
        if "\\" in user and _fips_enabled():
            raise DirFail("SA-VMCERT-09", r"share login uses DOMAIN\user under FIPS; use user@YOURDOMAIN.MIL with negotiate")
        if not user and auth != "kerberos":
            raise DirFail("SA-VMCERT-09", "no login for SMB share %s; attach 'Windows file share' credential" % self.root)
        self.kw = {
            "port": port,
            "connection_cache": self.cache,
            "username": user or None,
            "password": self.secret or None,
            "encrypt": encrypt or None,
            "auth_protocol": auth,
            "connection_timeout": timeout,
        }
        try:
            try:
                smbclient.register_session(self.server, **self.kw)
            except Exception as e:
                raise DirFail(*why_smb("logging in to %s" % self.server, e, auth, port, self.secret))
            if require_root:
                try:
                    ok = smbclient.path.isdir(self.root, **self.kw)
                except Exception as e:
                    raise DirFail(*why_smb("opening %s" % self.root, e, auth, port, self.secret))
                if not ok:
                    raise DirFail("SA-VMCERT-09", "share folder %s does not exist (create it once on the share)" % self.root)
        except DirFail:
            self.close()
            raise

    def path(self, rel=""):
        rel_clean = str(rel or "").strip("\\/").replace("/", "\\")
        return self.root + ("\\" + rel_clean if rel_clean else "")

    def isdir(self, rel=""):
        try:
            return bool(self.smb.path.isdir(self.path(rel), **self.kw))
        except Exception as e:
            raise DirFail(*why_smb("checking %s" % self.path(rel), e, self.auth, self.port, self.secret))

    def listdir(self, rel=""):
        try:
            return sorted(list(self.smb.listdir(self.path(rel), **self.kw)))
        except Exception as e:
            low = str(e).lower()
            if getattr(e, "errno", None) == 2 or "object_name_not_found" in low or "0xc0000034" in low or "no such file" in low:
                return []
            raise DirFail(*why_smb("listing %s" % self.path(rel), e, self.auth, self.port, self.secret))

    def read(self, rel):
        try:
            with self.smb.open_file(self.path(rel), mode="rb", **self.kw) as f:
                return f.read()
        except Exception as e:
            low = str(e).lower()
            if getattr(e, "errno", None) == 2 or "object_name_not_found" in low or "0xc0000034" in low or "no such file" in low:
                return None
            raise DirFail(*why_smb("reading %s" % self.path(rel), e, self.auth, self.port, self.secret))

    def write(self, rel, body):
        p = self.path(rel)
        folder = p.rsplit("\\", 1)[0]
        tmp = "%s\\.%s.%s.tmp" % (folder, p.rsplit("\\", 1)[1], uuid.uuid4().hex)
        data = body.encode("utf-8") if isinstance(body, str) else body
        try:
            if folder != self.root:
                self.smb.makedirs(folder, exist_ok=True, **self.kw)
            with self.smb.open_file(tmp, mode="xb", **self.kw) as f:
                f.write(data)
            _again(lambda: self.smb.replace(tmp, p, **self.kw), _smb_in_use)
        except Exception as e:
            try:
                self.smb.remove(tmp, **self.kw)
            except Exception:
                pass
            raise DirFail(*why_smb("writing %s" % p, e, self.auth, self.port, self.secret))

    def mkdir(self, rel, parents=False):
        try:
            if parents:
                self.smb.makedirs(self.path(rel), exist_ok=True, **self.kw)
            else:
                self.smb.mkdir(self.path(rel), **self.kw)
            return True
        except Exception as e:
            if getattr(e, "errno", None) == errno.EEXIST:
                return False
            raise DirFail(*why_smb("creating %s" % self.path(rel), e, self.auth, self.port, self.secret))

    def remove(self, rel, directory=False):
        try:
            remove = self.smb.rmdir if directory else self.smb.remove
            remove(self.path(rel), **self.kw)
        except Exception as e:
            raise DirFail(*why_smb("removing %s" % self.path(rel), e, self.auth, self.port, self.secret))

    def check_access(self, check_mode=False):
        probe_folder(self, "", check_mode)


    def close(self):
        for conn in list(self.cache.values()):
            try:
                conn.disconnect(True)
            except Exception:
                pass
        self.cache.clear()


class LocalFolder(object):
    """Local filesystem folder on the AAP controller / execution node."""

    def __init__(self, dest, require_root=False):
        raw = str(dest or "").strip()
        if not raw:
            raise DirFail("SA-VMCERT-09", "directory path is empty")
        self.root = os.path.abspath(os.path.expanduser(raw))
        if os.path.exists(self.root) and not os.path.isdir(self.root):
            raise DirFail("SA-VMCERT-09", "path '%s' exists and is not a directory" % self.root)
        if require_root and not os.path.isdir(self.root):
            raise DirFail("SA-VMCERT-09", "directory '%s' does not exist" % self.root)

    def path(self, rel=""):
        rel_clean = str(rel or "").strip("/\\")
        if not rel_clean:
            return self.root
        joined = os.path.realpath(os.path.join(self.root, rel_clean))
        root = os.path.realpath(self.root)
        if os.path.commonpath([joined, root]) != root:
            raise DirFail("SA-VMCERT-09", "path '%s' escapes directory '%s'" % (rel, self.root))
        return joined

    def isdir(self, rel=""):
        return os.path.isdir(self.path(rel))

    def listdir(self, rel=""):
        p = self.path(rel)
        if not os.path.isdir(p):
            return []
        try:
            return sorted(os.listdir(p))
        except OSError as e:
            raise DirFail("SA-VMCERT-09", "cannot list directory '%s': %s" % (p, e))

    def read(self, rel):
        p = self.path(rel)
        if not os.path.exists(p):
            return None
        try:
            with open(p, "rb") as f:
                return f.read()
        except OSError as e:
            raise DirFail("SA-VMCERT-09", "cannot read file '%s': %s" % (p, e))

    def write(self, rel, body):
        p = self.path(rel)
        folder = os.path.dirname(p)
        tmp = os.path.join(folder, ".%s.%s.tmp" % (os.path.basename(p), uuid.uuid4().hex))
        data = body.encode("utf-8") if isinstance(body, str) else body
        try:
            os.makedirs(folder, exist_ok=True)
            with open(tmp, "xb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, p)
        except OSError as e:
            try:
                if os.path.exists(tmp):
                    os.unlink(tmp)
            except OSError:
                pass
            raise DirFail("SA-VMCERT-09", "cannot write file '%s': %s" % (p, e))

    def check_access(self, check_mode=False):
        """Verify local path (or nearest existing ancestor) is a writable directory without creating missing folders."""
        cur = self.root
        while True:
            if os.path.exists(cur):
                if not os.path.isdir(cur):
                    raise DirFail("SA-VMCERT-09", "path '%s' exists and is not a directory" % cur)
                ancestor = cur
                break
            parent = os.path.dirname(cur)
            if parent == cur:
                raise DirFail("SA-VMCERT-09", "no existing parent directory for '%s'" % self.root)
            cur = parent
        try:
            st = os.stat(ancestor)
        except OSError as e:
            raise DirFail("SA-VMCERT-09", "cannot stat directory '%s': %s" % (ancestor, e))
        if (stat.S_IMODE(st.st_mode) & 0o222) == 0 or not os.access(ancestor, os.W_OK | os.X_OK):
            raise DirFail("SA-VMCERT-09", "directory '%s' is not writable" % ancestor)
        if check_mode:
            return
        probe = os.path.join(ancestor, ".sa-vmcert-probe-%s.tmp" % uuid.uuid4().hex)
        fd = None
        try:
            fd = os.open(probe, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            os.close(fd)
            fd = None
        except OSError as e:
            raise DirFail("SA-VMCERT-09", "cannot write in directory '%s': %s" % (ancestor, e))
        finally:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
            try:
                if os.path.exists(probe):
                    os.unlink(probe)
            except OSError:
                pass

    def mkdir(self, rel, parents=False):
        try:
            if parents:
                os.makedirs(self.path(rel), exist_ok=True)
            else:
                os.mkdir(self.path(rel))
            return True
        except FileExistsError:
            return False
        except OSError as e:
            raise DirFail("SA-VMCERT-09", "cannot create '%s': %s" % (self.path(rel), e))

    def remove(self, rel, directory=False):
        try:
            remove = os.rmdir if directory else os.unlink
            remove(self.path(rel))
        except OSError as e:
            raise DirFail("SA-VMCERT-09", "cannot remove '%s': %s" % (self.path(rel), e))

    def close(self):
        pass


def open_folder(dest, auth="negotiate", encrypt=False, port=445, timeout=30, require_root=False):
    if smb_path(dest) is not None:
        return SmbFolder(dest, auth=auth, encrypt=encrypt, port=port, timeout=timeout, require_root=True)
    return LocalFolder(dest, require_root=require_root)


def require_persistent(folder, check_mounts=None):
    """Only accept SMB or a real, persistent filesystem mounted into the execution environment."""
    if not isinstance(folder, LocalFolder):
        return
    root = os.path.realpath(folder.root)
    ephemeral = ("/tmp", "/var/tmp", "/runner", "/run", "/dev")
    if check_mounts is None:
        try:
            with open("/proc/self/mountinfo", encoding="utf-8") as fh:
                check_mounts = fh.readlines()
        except OSError:
            check_mounts = []
    matches = []
    for line in check_mounts:
        mount, fs = line.split(" - ", 1)
        fields = mount.split()
        path = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), fields[4])
        if os.path.commonpath([root, path]) == path:
            matches.append((path, fs.split()[0], fields[3]))
    local = any(os.path.commonpath([root, d]) == d for d in ephemeral)
    if matches and not local:
        path, fs, origin = max(matches, key=lambda match: len(match[0]))
        if path != "/" and fs not in ("tmpfs", "ramfs", "overlay", "rootfs") and not any(
            origin == d or origin.startswith(d + "/") for d in ephemeral
        ):
            return
    raise DirFail("SA-VMCERT-21", "no persistent mount covers %s" % root)


def probe_folder(folder, rel, check_mode=False):
    """Exercise folder creation and the same temporary-file replacement as delivery."""
    probe = "%s.sa-vmcert-probe-%s" % (rel + "/" if rel else "", uuid.uuid4().hex)
    if check_mode:
        folder.listdir(rel)
        return
    if not rel:
        # Missing host folders will be created beneath the root.
        if not folder.mkdir(probe):
            raise DirFail("SA-VMCERT-09", "probe folder already exists: %s" % folder.path(probe))
        folder.remove(probe, directory=True)
    file_probe = probe + ".tmp"
    folder.write(file_probe, b"")
    try:
        folder.write(file_probe, b"")
    finally:
        folder.remove(file_probe)


def check_access(folder, items, check_mode=False):
    for it in items:
        host = validate_host_segment(it.get("host") or it.get("name"))
        if folder.isdir(host):
            if isinstance(folder, LocalFolder):
                LocalFolder(folder.path(host)).check_access(check_mode=True)
            probe_folder(folder, host, check_mode)
        elif host in folder.listdir():
            raise DirFail("SA-VMCERT-09", "%s is not a directory" % folder.path(host))
    if isinstance(folder, LocalFolder):
        folder.check_access(check_mode=True)
        if not check_mode:
            folder.mkdir("", parents=True)
    probe_folder(folder, "", check_mode)


def _request_doc(folder, base):
    raw = folder.read(base + "/request.json")
    if raw is None:
        return None
    try:
        doc = json.loads(raw.decode("utf-8"))
        if isinstance(doc, dict):
            return doc
    except (ValueError, UnicodeError):
        pass
    return {}


def pending_entry(folder, base, it, embedded=False):
    """A missing or inconsistent half of the record blocks replacement."""
    host = validate_host_segment(it.get("host") or it.get("name"))
    req = _request_doc(folder, base) if folder.isdir(base) else None
    csr_file = "%s.csr" % host
    csr_data = None
    if not embedded:
        candidates = [f for f in folder.listdir(base) if f.lower().endswith(".csr")]
        preferred = (req or {}).get("csr_file", csr_file)
        if preferred in candidates:
            csr_file = preferred
        elif len(candidates) == 1:
            csr_file = candidates[0]
        if len(candidates) > 1:
            return {"summary": "%s (multiple CSRs)" % folder.path(base)}
        if candidates or (req is not None and folder.isdir(base)):
            csr_data = folder.read("%s/%s" % (base, csr_file))
    if req is None and csr_data is None:
        return None
    req = req or {}
    entry = {
        "host": host, "csr_file": csr_file, "request": req, "ritm": "" if req.get("ritm") == "-" else req.get("ritm", ""),
        "summary": "%s (%s)" % (folder.path(base), req.get("date") or "pending"),
    }
    try:
        csr = req.get("csr", "") if embedded else (csr_data or b"").decode("ascii")
        meta = csr_meta(csr)
        # Old writers hashed their input before adding the final newline.
        if req.get("csr_sha256") != meta["csr_sha256"]:
            if not csr.endswith("\n"):
                return entry
            csr = csr[:-1]
            meta = csr_meta(csr)
            if req.get("csr_sha256") != meta["csr_sha256"]:
                return entry
        if req.get("public_key_sha256") != meta["public_key_sha256"]:
            return entry
    except (ValueError, TypeError, UnicodeError):
        return entry
    active = it.get("public_key_sha256")
    old_sha = str(it.get("old_sha256") or "").lower()
    req_old_sha = str(req.get("old_cert_sha256") or "").lower()
    if active and active == meta["public_key_sha256"] and old_sha and req_old_sha and old_sha != req_old_sha:
        return None
    # Legacy callers without the installed SPKI can recognize a changed certificate.
    if not embedded and not active and old_sha and req_old_sha and old_sha != req_old_sha and not it.get("kind"):
        return None
    entry.update(meta, csr=csr)
    return entry


def check_pending(folder, items):
    """Read each delivery folder conservatively, including interrupted writes."""
    pending = {}
    pending_by_id = {}
    for it in items:
        host = validate_host_segment(it.get("host") or it.get("name"))
        entry = pending_entry(folder, host, it)
        if entry is not None:
            pending[host] = entry
            if it.get("id"):
                pending_by_id[it["id"]] = entry
    return pending, pending_by_id


def ledger_path(it):
    host = validate_host_segment(it.get("name")).lower()
    kind = it.get("kind")
    if kind not in ("esxi", "vcenter"):
        raise DirFail("SA-VMCERT-09", "invalid pending request target type %s" % kind)
    return ".sa-vmcert-pending/%s-%s" % (kind, host)


def reserve_requests(folder, items, replace=False, check_mode=False):
    """Acquire each host's exclusive lock before reading or reserving its pending record."""
    rows = []
    try:
        for it in items:
            base = ledger_path(it)
            lock = base + "/lock"
            if not check_mode:
                folder.mkdir(base, parents=True)
            if (folder.isdir(lock) if check_mode else not folder.mkdir(lock)):
                rows.append(dict(it, pending={"summary": "%s (locked by a request job)" % folder.path(base)}))
                continue
            row = dict(it, locked=not check_mode)
            rows.append(row)
            pending = pending_entry(folder, base, it, embedded=True)
            external = it.get("external_pending") or {}
            if not replace and (pending or external):
                row["pending"] = pending or external
                # A legacy, verified directory CSR can be imported for retries.
                if not pending and external.get("csr") and not check_mode:
                    try:
                        save_pending(folder, row, external["csr"])
                    except (ValueError, TypeError):
                        row["pending"] = {"summary": external["summary"]}
                    else:
                        row["pending"] = pending_entry(folder, base, it, embedded=True)
                continue
            row["earlier_ritm"] = (pending or {}).get("ritm") or external.get("ritm", "")
            row["generate"] = True
        return rows
    except Exception:
        for row in rows:
            if row.get("locked"):
                folder.remove(ledger_path(row) + "/lock", directory=True)
        raise


def begin_requests(folder, items):
    """Record the attempt before the VMware API can replace a key."""
    for it in items:
        if it.get("locked") and it.get("generate"):
            save_pending(folder, it)


def save_pending(folder, it, csr=""):
    csr = split_csr_pem(csr)[0] or csr
    doc = {"old_cert_sha256": it.get("old_sha256"), "date": utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
           "vcenter": it["vcenter"], "csr": csr, "delivered": [],
           "ritm": (it.get("external_pending") or {}).get("ritm", "") if not it.get("generate") else ""}
    if csr:
        doc.update(csr_meta(csr))
    folder.write(ledger_path(it) + "/request.json", json.dumps(doc) + "\n")


def update_requests(folder, items, action):
    for it in items:
        if not it.get("locked"):
            continue
        base = ledger_path(it)
        if action == "release":
            if it.get("discard_pending") and folder.read(base + "/request.json") is not None:
                folder.remove(base + "/request.json")
            folder.remove(base + "/lock", directory=True)
        elif action == "save":
            save_pending(folder, it, it["csr"])
        elif action == "delivered":
            doc = _request_doc(folder, base)
            # Older ledgers may have saved a valid PEM without its final newline.
            pem, _ = split_csr_pem(it["csr"])
            if not doc or not pem or not doc.get("csr"):
                continue
            if doc.get("csr_sha256") == csr_meta(doc["csr"])["csr_sha256"] and split_csr_pem(doc["csr"])[0] == pem:
                doc["delivered"] = sorted(set(doc["delivered"]) | set(it["deliveries"]))
                if it.get("clear_receipt"):
                    doc.pop("receipt", None)
                    doc["ritm"] = ""
                elif isinstance(it.get("ritm"), dict):
                    doc["receipt"] = it["ritm"]
                    doc["ritm"] = it["ritm"]["number"]
                elif it.get("ritm"):
                    doc["ritm"] = it["ritm"]
                folder.write(base + "/request.json", json.dumps(doc) + "\n")


def write_requests(folder, items, check_mode=False, now=None, replace=False):
    """Write <dest>/<host>/<host>.csr and <dest>/<host>/request.json."""
    now = now or utcnow()
    now_iso = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    written = []
    for it in items or []:
        host = validate_host_segment(it.get("host") or it.get("name"))
        csr_text = str(it.get("csr") or "")
        csr_file = "%s.csr" % host
        if check_mode:
            meta = csr_meta(csr_text) if csr_text.strip() else {
                "csr_sha256": "", "public_key_sha256": "", "subject": it.get("subject", ""),
                "key": it.get("key", ""), "sans": list(it.get("sans") or []),
            }
            req_doc = {
                "host": host,
                "vcenter": it.get("vcenter", ""),
                "kind": it.get("kind", "esxi"),
                "csr_file": csr_file,
                "csr_sha256": meta["csr_sha256"],
                "public_key_sha256": meta["public_key_sha256"],
                "subject": meta["subject"] or it.get("subject", ""),
                "key": meta["key"] or it.get("key", ""),
                "sans": meta["sans"] or list(it.get("sans") or []),
                "old_cert_expires": it.get("old_expires", ""),
                "old_cert_sha256": it.get("old_sha256", ""),
                "date": now_iso,
                "ritm": it.get("ritm", ""),
                "aap_job_id": str(it.get("aap_job_id", "")),
            }
            if it.get("earlier_request_note"):
                req_doc["earlier_request_note"] = it["earlier_request_note"]
            written.append({
                "host": host,
                "status": "would write",
                "dir": folder.path(host),
                "csr_file": csr_file,
                "request_file": "request.json",
                "request": req_doc,
            })
            continue
        if not csr_text.strip():
            continue
        csr_text = csr_text if csr_text.endswith("\n") else csr_text + "\n"
        meta = csr_meta(csr_text)
        req_doc = {
            "host": host,
            "vcenter": it.get("vcenter", ""),
            "kind": it.get("kind", "esxi"),
            "csr_file": csr_file,
            "csr_sha256": meta["csr_sha256"],
            "public_key_sha256": meta["public_key_sha256"],
            "subject": meta["subject"] or it.get("subject", ""),
            "key": meta["key"] or it.get("key", ""),
            "sans": meta["sans"] or list(it.get("sans") or []),
            "old_cert_expires": it.get("old_expires", ""),
            "old_cert_sha256": it.get("old_sha256", ""),
            "date": now_iso,
            "ritm": it.get("ritm", ""),
            "aap_job_id": str(it.get("aap_job_id", "")),
        }
        if it.get("earlier_request_note"):
            req_doc["earlier_request_note"] = it["earlier_request_note"]
        status = "written"
        existing = pending_entry(folder, host, it) or {}
        saved = existing.get("request") or {}
        current = existing.get("csr")
        same_csr = current and current.rstrip("\n") == csr_text.rstrip("\n")
        if same_csr:
            if req_doc["ritm"] not in ("", "-") and req_doc["ritm"] != saved.get("ritm"):
                saved["ritm"] = req_doc["ritm"]
                folder.write("%s/request.json" % host, json.dumps(saved, indent=2) + "\n")
            else:
                status = "exists"
            req_doc, csr_file = saved, existing["csr_file"]
        else:
            if existing and not replace:
                raw = folder.read("%s/%s" % (host, csr_file))
                repair = not current and (
                    saved.get("csr_sha256") == meta["csr_sha256"]
                    or (not saved and raw and raw.rstrip(b"\n") == csr_text.encode("utf-8").rstrip(b"\n"))
                )
                if not repair:
                    raise DirFail("SA-VMCERT-19", "another pending or incomplete CSR exists in %s" % folder.path(host))
            folder.write("%s/request.json" % host, json.dumps(req_doc, indent=2) + "\n")
            folder.write("%s/%s" % (host, csr_file), csr_text)
        written.append({
            "host": host,
            "status": status,
            "dir": folder.path(host),
            "csr_file": csr_file,
            "request_file": "request.json",
            "request": req_doc,
        })
    return written


_CSR_BUNDLE_NAME = re.compile(r"[a-zA-Z0-9_-]+-csr-bundle-[0-9]{8}-[0-9]{4}\.zip")


def read_issued(
    folder,
    items,
    exts,
    max_bytes,
    bundle_cas,
    trust_check=True,
    min_days=30,
    fewer_names=False,
    verify_name=True,
    discover=False,
    now=None,
):
    """Read issued certificates from <dest>/<host>/, verify against request.json / .csr, SANs, expiry, and CA chain."""
    now = now or utcnow()
    allowed = set(e.lower().lstrip(".") for e in (exts or ["cer", "crt", "pem", "der", "p7b", "p7c", "p7", "cert", "zip", "txt"]))
    work_items = list(items or [])
    if work_items and discover:
        work_items = [
            it for it in work_items
            if folder.isdir(validate_host_segment(it.get("host") or it.get("name")))
        ]
    elif not work_items and discover:
        for entry in folder.listdir(""):
            if entry.startswith(".") or not folder.isdir(entry):
                continue
            host = validate_host_segment(entry)
            work_items.append({"key": host, "host": host})

    # Optional top-level CA files in <dest>/
    top_cas = []
    for fname in folder.listdir(""):
        if fname.startswith(".") or _CSR_BUNDLE_NAME.fullmatch(fname) or folder.isdir(fname):
            continue
        ext = fname.rpartition(".")[2].lower() if "." in fname else ""
        if ext in allowed and ext != "csr" and fname != "request.json":
            raw = folder.read(fname)
            if raw and len(raw) <= max_bytes:
                top_cas.extend(c for c in certs_in(raw) if is_ca(c))

    out = []
    for it in work_items:
        host = validate_host_segment(it.get("host") or it.get("name"))
        host_dir = folder.path(host)
        rec = {
            "key": it.get("key") or host,
            "host": host,
            "status": "",
            "code": "",
            "reason": "",
            "ritm": "",
            "ritm_sys_id": "",
            "csr_file": "",
            "read": [],
            "others": [],
            "problems": [],
            "expected_pubkey_sha256": "",
            "expected_sans": [],
            "old_expires": it.get("expires", ""),
            "old_sha256": it.get("old_sha256", ""),
            "dir": host_dir,
        }

        if not folder.isdir(host):
            rec.update(
                status="waiting",
                code="SA-VMCERT-11",
                reason=coded_error("SA-VMCERT-11", "directory '%s' does not exist" % host_dir),
            )
            out.append(rec)
            continue

        files = [f for f in folder.listdir(host) if not f.startswith(".")]
        req_doc = {}
        req_raw = folder.read("%s/request.json" % host) if "request.json" in files else None
        if req_raw is not None:
            try:
                req_doc = json.loads(req_raw.decode("utf-8"))
                if not isinstance(req_doc, dict):
                    req_doc = {}
            except (ValueError, UnicodeDecodeError) as e:
                rec.update(
                    status="failed",
                    code="SA-VMCERT-09",
                    reason=coded_error("SA-VMCERT-09", "request.json in %s is invalid JSON (%s)" % (host_dir, e)),
                )
                out.append(rec)
                continue

        csr_names_list = [f for f in files if f.lower().endswith(".csr")]
        pref_csr = req_doc.get("csr_file") or ("%s.csr" % host)
        csr_fname = pref_csr if pref_csr in csr_names_list else (csr_names_list[0] if csr_names_list else "")
        csr_info = {}
        if csr_fname:
            csr_raw = folder.read("%s/%s" % (host, csr_fname))
            if csr_raw is not None:
                try:
                    csr_info = csr_meta(csr_raw)
                    rec["csr_file"] = csr_fname
                except Exception as e:
                    rec.update(
                        status="failed",
                        code="SA-VMCERT-12",
                        reason=coded_error("SA-VMCERT-12", "pending CSR %s in %s cannot be parsed (%s)" % (csr_fname, host_dir, e)),
                    )
                    out.append(rec)
                    continue

        req_pk = str(req_doc.get("public_key_sha256") or "").strip().lower()
        csr_pk = str(csr_info.get("public_key_sha256") or "").strip().lower()
        if req_pk and csr_pk and req_pk != csr_pk:
            rec.update(
                status="failed",
                code="SA-VMCERT-12",
                reason=coded_error(
                    "SA-VMCERT-12",
                    "request.json public_key_sha256 (%s) disagrees with %s (%s) in %s" % (req_pk, csr_fname, csr_pk, host_dir),
                ),
            )
            out.append(rec)
            continue

        expected_pk = csr_pk or req_pk
        if not expected_pk:
            rec.update(
                status="failed",
                code="SA-VMCERT-12",
                reason=coded_error(
                    "SA-VMCERT-12",
                    "neither request.json nor a .csr file was found in %s to verify the issued certificate's public key" % host_dir,
                ),
            )
            out.append(rec)
            continue

        rec["expected_pubkey_sha256"] = expected_pk
        rec["expected_sans"] = list(it.get("names") or req_doc.get("sans") or csr_info.get("sans") or [])
        rec["ritm"] = "" if req_doc.get("ritm") == "-" else str(req_doc.get("ritm") or "")
        if req_doc.get("old_cert_expires"):
            rec["old_expires"] = str(req_doc["old_cert_expires"])
        if req_doc.get("old_cert_sha256"):
            rec["old_sha256"] = str(req_doc["old_cert_sha256"])

        cands = []
        for fname in files:
            if fname == "request.json" or fname.lower().endswith(".csr") or _CSR_BUNDLE_NAME.fullmatch(fname):
                continue
            ext = fname.rpartition(".")[2].lower() if "." in fname else ""
            if ext not in allowed:
                continue
            data = folder.read("%s/%s" % (host, fname))
            if data is None:
                continue
            if len(data) > max_bytes:
                rec["read"].append("%s (skipped: %d bytes > max_bytes)" % (fname, len(data)))
                continue
            got = certs_in(data)
            rec["read"].append("%s (%d certificate(s))" % (fname, len(got)) if got else "%s (no certificate)" % fname)
            if got:
                cands.append((fname, got))

        all_cas = list(top_cas) + [c for _, got in cands for c in got if is_ca(c)]
        leaves = [(fname, c) for fname, got in cands for c in got if not is_ca(c)]

        if not leaves:
            rec.update(
                status="waiting",
                code="SA-VMCERT-11",
                reason=coded_error("SA-VMCERT-11", "no issued certificate file (.cer/.crt/.pem/.p7b) found in %s" % host_dir),
            )
            out.append(rec)
            continue

        matched_leaf, matched_src = None, ""
        other_pks = []
        for fname, c in leaves:
            pk = spki_sha256(c).lower()
            if pk == expected_pk:
                if matched_leaf is None:
                    matched_leaf, matched_src = c, fname
            else:
                subj = c.subject.rfc4514_string()
                note = "%s (%s, public_key_sha256 %s)" % (subj, fname, pk)
                if note not in rec["others"]:
                    rec["others"].append(note)
                other_pks.append("%s (%s)" % (pk, fname))

        if matched_leaf is None:
            msg = "public key mismatch in %s: certificate(s) [%s] do not match CSR public_key_sha256 %s" % (
                host_dir, "; ".join(other_pks), expected_pk
            )
            rec.update(
                status="held",
                code="SA-VMCERT-12",
                reason=coded_error("SA-VMCERT-12", msg),
                problems=[coded_error("SA-VMCERT-12", msg)],
            )
            out.append(rec)
            continue

        ver = verify_cert_for_host(
            matched_leaf,
            host,
            expected_pubkey_sha256=expected_pk,
            expected_sans=rec["expected_sans"],
            extra_cas=all_cas,
            bundle_cas=bundle_cas,
            trust_check=trust_check,
            min_days=min_days,
            fewer_names=fewer_names,
            verify_name=verify_name,
            now=now,
        )
        rec.update(
            status="issued",
            cert=ver["cert"],
            chain=ver["chain"],
            source="%s (%s)" % (matched_src, host_dir),
            problems=ver["problems"],
            code=ver["code"],
        )
        if not trust_check:
            rec["chain"] = [dict(describe_cert(c, now), from_bundle=False) for c in all_cas]
        if ver["problems"]:
            rec["reason"] = "; ".join(ver["problems"])
        out.append(rec)
    return out


_BUNDLE_WRITE_INFO = "INFO SA-CERTREQ-04: Could not save the CSR ZIP. Fix: check the destination path and write access."


def write_bundle(folder, bundle):
    name = bundle.get("filename", "")
    try:
        if not _CSR_BUNDLE_NAME.fullmatch(name):
            raise ValueError("invalid bundle filename")
        folder.write(name, base64.b64decode(bundle["b64"], validate=True))
    except (DirFail, OSError, ValueError, KeyError):
        return ""
    return folder.path(name)


def main():
    m = AnsibleModule(
        argument_spec=dict(
            action=dict(type="str", choices=["check_access", "check_pending", "write", "stage_bundle", "read_issued", "reserve", "begin", "save", "delivered", "release"], required=True),
            bundle=dict(type="dict", default={}),
            dest=dict(type="str", required=True),
            replace=dict(type="bool", default=False),
            items=dict(type="list", elements="dict", default=[]),
            discover=dict(type="bool", default=False),
            auth=dict(type="str", choices=["negotiate", "kerberos", "ntlm"], default="negotiate"),
            encrypt=dict(type="bool", default=False),
            port=dict(type="int", default=445),
            timeout=dict(type="int", default=30),
            exts=dict(type="list", elements="str", default=["cer", "crt", "pem", "der", "p7b", "p7c", "p7", "cert", "zip", "txt"]),
            max_bytes=dict(type="int", default=1048576),
            ca_bundle=dict(type="str", default=""),
            trust_check=dict(type="bool", default=True),
            min_days=dict(type="int", default=30),
            fewer_names=dict(type="bool", default=False),
            verify_name=dict(type="bool", default=True),
        ),
        supports_check_mode=True,
    )
    if not HAS_CRYPTO:
        m.fail_json(msg="the Python library cryptography is not in this execution environment")
    p = m.params
    bundle_cas = []
    bpath = str(p["ca_bundle"] or "").strip()
    if bpath:
        try:
            bundle_cas = load_ca_bundle(bpath)
        except (IOError, OSError) as e:
            m.fail_json(msg=coded_error("SA-VMCERT-15", "cert_install_ca_bundle %s cannot be read (%s)" % (bpath, e)))
        if not bundle_cas:
            m.fail_json(msg=coded_error("SA-VMCERT-15", "cert_install_ca_bundle %s holds no CA certificates" % bpath))

    folder = None
    try:
        if p["action"] == "stage_bundle":
            path = ""
            if not m.check_mode:
                try:
                    path = write_bundle(LocalFolder(p["dest"], require_root=True), p["bundle"])
                except (DirFail, OSError):
                    pass
            m.exit_json(changed=bool(path), bundle_path=path,
                        bundle_info=_BUNDLE_WRITE_INFO if not path and not m.check_mode else "")
        if not p["dest"].strip() and p["action"] != "read_issued":
            raise DirFail("SA-VMCERT-21", "configure vmware_cert_pending_dir before requesting a CSR")
        req_root = p["action"] == "read_issued"
        folder = open_folder(
            p["dest"], auth=p["auth"], encrypt=p["encrypt"], port=p["port"], timeout=p["timeout"], require_root=req_root
        )
        if p["action"] != "read_issued":
            require_persistent(folder)
        if p["action"] == "check_access":
            check_access(folder, p["items"], m.check_mode)
            m.exit_json(changed=False, dest=folder.root, msg="directory access verified (%s)" % folder.root)
        elif p["action"] == "reserve":
            rows = reserve_requests(folder, p["items"], p["replace"], m.check_mode)
            m.exit_json(changed=any(r.get("locked") for r in rows), rows=rows)
        elif p["action"] in ("begin", "save", "delivered", "release"):
            if not m.check_mode:
                if p["action"] == "begin":
                    begin_requests(folder, p["items"])
                else:
                    update_requests(folder, p["items"], p["action"])
            m.exit_json(changed=bool(p["items"]) and not m.check_mode)
        elif p["action"] == "check_pending":
            pending, by_id = check_pending(folder, p["items"])
            m.exit_json(changed=False, pending=pending, pending_by_id=by_id, dest=folder.root)
        elif p["action"] == "write":
            res = write_requests(folder, p["items"], check_mode=m.check_mode, replace=p["replace"])
            changed = (not m.check_mode) and any(r["status"] == "written" for r in res)
            save_bundle = bool(p["bundle"]) and not m.check_mode
            bundle_path = write_bundle(folder, p["bundle"]) if save_bundle else ""
            m.exit_json(changed=changed or bool(bundle_path), written=res, dest=folder.root, bundle_path=bundle_path,
                        bundle_info=_BUNDLE_WRITE_INFO if save_bundle and not bundle_path else "")
        else:
            issued = read_issued(
                folder,
                p["items"],
                p["exts"],
                p["max_bytes"],
                bundle_cas,
                trust_check=p["trust_check"],
                min_days=p["min_days"],
                fewer_names=p["fewer_names"],
                verify_name=p["verify_name"],
                discover=p["discover"],
            )
            m.exit_json(changed=False, issued=issued, dest=folder.root)
    except DirFail as e:
        m.fail_json(msg=str(e), code=e.code)
    except ValueError as e:
        m.fail_json(msg=str(e))
    finally:
        if folder is not None:
            folder.close()


if __name__ == "__main__":
    main()
