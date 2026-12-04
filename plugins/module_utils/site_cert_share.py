# -*- coding: utf-8 -*-
"""The folder a VMware certificate job writes to and reads from: a directory on the AAP side or a Windows file share
over SMB (smbprotocol, no mount; the "Windows file share" credential SMB_SHARE_USERNAME / SMB_SHARE_PASSWORD).
Shared by site_vmware_cert_dir (<host>/<host>.csr + request.json, the pending ledger) and, since 1.157.0,
site_vmware_esxi_ssh_share (the ESXi-over-SSH runs: <run>/<host>.csr, request.json, the zip, the inbox)."""
from __future__ import absolute_import, division, print_function
__metaclass__ = type

import errno
import os
import re
import stat
import sys
import time
import uuid

try:
    from ansible.module_utils.site_vmware_cert_verify import coded_error
except ImportError:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from site_vmware_cert_verify import coded_error  # type: ignore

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
