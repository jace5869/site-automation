#!/usr/bin/python
# -*- coding: utf-8 -*-
"""Old copies of ACT on a host (1.53.0): an `act` someone put by hand (/usr/local/bin/act) runs instead of the one the
jobs install (/opt/act/act), with its own ~/.config/act/config.json. Python 3.6 and newer (the managed nodes)."""
from __future__ import absolute_import, division, print_function
__metaclass__ = type

DOCUMENTATION = r"""
module: site_act_old_copies
short_description: Find old copies of ACT; link, delete or report them; report the users' saved models
description:
  - Each path in I(paths) - missing, or a link to I(target) or into its folder - is left alone.
  - Anything else (an old file, a link elsewhere) is linked to I(target), deleted, or only reported (I(action)).
    Before a link or a delete the old one is kept in I(backup_dir) (0700) as act.<UTC time>.<sha256, first 8>.
  - Root's and each /home user's ~/.config/act/config.json is read for genai.model only; never the key, never printed.
    With I(fix_user_model) that one key is rewritten (a backup beside it, the file's mode and owner kept).
  - When I(target) is there, is a file and differs from the ACT the jobs carry (I(source_sha256)), it is updated (1.70.1):
    the old one is kept in I(backup_dir) as above, the new one (I(staged), put on the host by the task) takes its place (0755).
  - Check mode changes nothing and says what it would do.
options:
  paths: {description: The places an old act may be., type: list, elements: str, default: [/usr/local/bin/act]}
  action: {description: link, delete or report., type: str, default: link, choices: [link, delete, report]}
  target: {description: The installed ACT., type: str, default: /opt/act/act}
  backup_dir: {description: Where the old ones are kept., type: str, default: /opt/act/old}
  job_model: {description: The model the jobs pass (genai); a saved one that differs is reported., type: str, default: ''}
  fix_user_model: {description: Rewrite a user's genai.model to job_model (with a backup)., type: bool, default: false}
  homes: {description: The home folders looked in., type: list, elements: str, default: [/root, /home/*]}
  apply: {description: false = only decide (nothing changed, as check mode)., type: bool, default: true}
  source_sha256: {description: The sha256 of the ACT the jobs carry; empty = the installed ACT is not compared., type: str, default: ''}
  source_version: {description: Its ACT_VERSION (for the report)., type: str, default: ''}
  staged: {description: The new ACT, put on the host by the task (a real run); moved over I(target) when it differs., type: path}
  detail: {description: Report the installed state and other act paths., type: bool, default: false}
  installing: {description: The installed ACT is put in place just before (a check run did not put it)., type: bool, default: false}
  install: {description: "Install missing ACT and repair missing or dangling links. For old ACT files delete acts like link.", type: bool, default: false}
"""

import datetime
import errno
import glob
import hashlib
import itertools
import json
import os
import pwd
import re
import shutil
import stat
import subprocess

from ansible.module_utils.basic import AnsibleModule

VERSION_RE = re.compile(r'^ACT_VERSION\s*=\s*["\']([^"\']+)["\']', re.M)


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(65536), b""):
            h.update(block)
    return h.hexdigest()


def act_version(path):
    """The ACT_VERSION line of an act script ('' when there is none, or it cannot be read)."""
    try:
        with open(path, "rb") as f:
            return read_version(f)
    except (IOError, OSError):
        return ""


def read_version(f):
    head = f.read(2 * 1024 * 1024).decode("utf-8", "replace")
    m = VERSION_RE.search(head)
    return m.group(1) if m else ""


def inspect(path, target):
    """What is at path: missing, ours (a link to target or into its folder), file, link (elsewhere), other."""
    if not os.path.lexists(path):
        return {"path": path, "kind": "missing"}
    keep = os.path.dirname(os.path.realpath(target)) + os.sep
    if os.path.islink(path):
        dest = os.readlink(path)
        real = os.path.realpath(path)
        if real == os.path.realpath(target) or real.startswith(keep):
            return {"path": path, "kind": "ours", "points_to": dest}
        return {"path": path, "kind": "link", "points_to": dest,
                "version": act_version(real) if os.path.isfile(real) else ""}
    if os.path.isfile(path):
        return {"path": path, "kind": "file", "version": act_version(path)}
    return {"path": path, "kind": "other"}


def decide(found, action, target, target_there, python_ok):
    """What to do with one path: none, link, delete, report - and why (a short reason when it is not done)."""
    kind = found["kind"]
    if kind in ("missing", "ours"):
        return "none", ""
    if kind == "other":
        return "report", "not a file or a link: left alone"
    if action == "report":
        return "report", ""
    if action == "link":
        if not python_ok[0]:
            return "report", python_ok[1]
        if not target_there:
            return "report", "the installed ACT (%s) is not there: not linked" % target
    return action, ""


def python3_ok():
    """Typing `act` runs it with the python3 on PATH; the new ACT needs 3.6 or newer."""
    env = dict(os.environ, PATH="/usr/local/bin:/usr/bin:/bin")
    try:
        p = subprocess.Popen(["python3", "-c", "import sys; print('%d.%d' % sys.version_info[:2])"],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
        out, _ = p.communicate()
        ver = out.decode().strip()
    except (OSError, ValueError):
        return False, "no python3 on this host: not linked (the new ACT needs Python 3.6 or newer)"
    try:
        ok = tuple(int(x) for x in ver.split(".")) >= (3, 6)
    except ValueError:
        ok = False
    if ok:
        return True, ""
    return False, ("python3 here is %s: not linked, as typing act would fail (the new ACT needs 3.6 or newer)"
                   % (ver or "unknown"))


def unsafe(target, backup_dir):
    """Why nothing is changed: the install folder or the backup folder is a link (it could lead anywhere)."""
    for d in (os.path.dirname(target), backup_dir):
        if os.path.islink(d):
            return "%s is a link: nothing was changed there" % d
    return ""


DIR_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)


class RefusedFolder(OSError):
    """A folder that is a link, not a folder or not the running user's: nothing is changed there (a line, not a failure)."""


def open_dir(path, dir_fd=None):
    """A folder opened once, never through a link (the last name), and checked on the open fd: a folder, root's or the
    running user's. Everything after is done relative to the fd, so a swap for a link afterwards leads nowhere."""
    try:
        fd = os.open(path, DIR_FLAGS, dir_fd=dir_fd)
    except OSError as e:
        if e.errno in (errno.ELOOP, errno.ENOTDIR):
            raise RefusedFolder("%s is a link or not a folder: nothing was changed there" % path)
        raise
    try:
        st = os.fstat(fd)
        if not stat.S_ISDIR(st.st_mode) or st.st_uid not in (0, os.geteuid()):
            raise RefusedFolder("%s is not a folder of root or this user: nothing was changed there" % path)
    except BaseException:
        os.close(fd)
        raise
    return fd


def open_or_make_dir(path, install=False):
    """The folder at path opened by its fd, made (0755) when it is not there, as makedirs did: from / down, each name opened
    with open_dir from its parent's fd (no link followed, no folder of another owner), made and opened again on ENOENT.
    No path is searched or followed anywhere."""
    cur = os.open(os.sep, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    so_far = ""
    try:
        for part in [x for x in os.path.abspath(path).split(os.sep) if x]:
            so_far += os.sep + part
            try:
                nxt = open_dir(part, cur)
            except RefusedFolder:
                raise
            except OSError as e:
                if e.errno != errno.ENOENT:
                    raise OSError(e.errno, "cannot open the folder %s: %s" % (so_far, e.strerror))
                made = False
                try:
                    os.mkdir(part, 0o755, dir_fd=cur)
                    made = True
                except OSError as e2:
                    if e2.errno != errno.EEXIST:
                        raise OSError(e2.errno, "cannot make the folder %s: %s" % (so_far, e2.strerror))
                nxt = open_dir(part, cur)
                if install and made:
                    try:
                        os.fchmod(nxt, 0o755)
                    except BaseException:
                        os.close(nxt)
                        raise
            os.close(cur)
            cur = nxt
        return cur
    except BaseException:
        os.close(cur)
        raise


def check_dir_chain(path, must_exist=False):
    """Walk path from / with open_dir without creating anything; return '' when safe, else a short reason."""
    cur = os.open(os.sep, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    so_far = ""
    try:
        for part in [x for x in os.path.abspath(path).split(os.sep) if x]:
            so_far += os.sep + part
            try:
                nxt = open_dir(part, cur)
            except RefusedFolder as e:
                return str(e)
            except OSError as e:
                if e.errno == errno.ENOENT:
                    return ("%s does not exist" % so_far) if must_exist else ""
                raise
            os.close(cur)
            cur = nxt
        return ""
    finally:
        os.close(cur)


def open_existing_dir(path):
    """Walk path from / with open_dir without creating anything; raise RefusedFolder if any part is missing or unsafe."""
    cur = os.open(os.sep, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    so_far = ""
    try:
        for part in [x for x in os.path.abspath(path).split(os.sep) if x]:
            so_far += os.sep + part
            try:
                nxt = open_dir(part, cur)
            except RefusedFolder:
                raise
            except OSError as e:
                if e.errno == errno.ENOENT:
                    raise RefusedFolder("%s does not exist" % so_far)
                raise
            os.close(cur)
            cur = nxt
        return cur
    except BaseException:
        os.close(cur)
        raise


def sha_of(f):
    """The sha256 of an open binary file, from its start."""
    f.seek(0)
    h = hashlib.sha256()
    for block in iter(lambda: f.read(65536), b""):
        h.update(block)
    f.seek(0)
    return h.hexdigest()


def backup(path, backup_dir, now, src=None):
    """Keep the old one: act.<UTC time>.<sha256 first 8> in backup_dir (0700), made new (never over a file that is there;
    a number is added when the name is taken), and checked against the original. A link is kept as a link. src: the
    original already open (a binary file object); else path is opened here, never through a link. The folders are opened
    once and used by their fds (1.70.1)."""
    parent = open_or_make_dir(os.path.dirname(backup_dir) or ".")
    bfd = None
    try:
        name = os.path.basename(backup_dir)
        try:
            os.mkdir(name, 0o700, dir_fd=parent)
        except OSError as e:
            if e.errno != errno.EEXIST:
                raise OSError(e.errno, "cannot make the folder %s: %s" % (backup_dir, e.strerror))
        try:
            bfd = open_dir(name, parent)
        except RefusedFolder as e:
            raise RefusedFolder("%s is a link, not a folder, or not root's or this user's: nothing was changed there" % backup_dir)
        except OSError as e:
            raise OSError(e.errno, "cannot open the folder %s: %s" % (backup_dir, e.strerror))
        os.fchmod(bfd, 0o700)
        if src is None and os.path.islink(path):
            dest = os.readlink(path)
            base = "act.%s.%s" % (now, hashlib.sha256(dest.encode("utf-8")).hexdigest()[:8])
            for n in range(1000):
                one = base if n == 0 else "%s.%d" % (base, n)
                try:
                    os.symlink(dest, one, dir_fd=bfd)
                    return os.path.join(backup_dir, one)
                except OSError as e:
                    if e.errno != errno.EEXIST:
                        raise
            raise OSError("no free name for the backup in %s" % backup_dir)
        own = src is None
        if own:
            src = os.fdopen(os.open(path, os.O_RDONLY | NOFOLLOW), "rb")
        try:
            want = sha_of(src)
            base = "act.%s.%s" % (now, want[:8])
            for n in range(1000):
                one = base if n == 0 else "%s.%d" % (base, n)
                try:
                    fd = os.open(one, os.O_RDWR | os.O_CREAT | os.O_EXCL | NOFOLLOW, 0o600, dir_fd=bfd)
                except OSError as e:
                    if e.errno == errno.EEXIST:
                        continue
                    raise
                try:
                    with os.fdopen(fd, "r+b") as out:
                        shutil.copyfileobj(src, out)
                        out.flush()
                        os.fsync(out.fileno())
                        if sha_of(out) != want:
                            raise OSError("the copy kept in %s differs from %s" % (backup_dir, path))
                        st = os.fstat(src.fileno())
                        os.fchmod(out.fileno(), stat.S_IMODE(st.st_mode))
                except BaseException:
                    try:
                        os.unlink(one, dir_fd=bfd)
                    except OSError:
                        pass
                    raise
                return os.path.join(backup_dir, one)
            raise OSError("no free name for the backup in %s" % backup_dir)
        finally:
            if own:
                src.close()
    finally:
        if bfd is not None:
            os.close(bfd)
        os.close(parent)


def link(path, target):
    """ln -sf target path, in one step (a link made beside it, then renamed over it)."""
    tmp = "%s.site-act-%d" % (path, os.getpid())
    if os.path.lexists(tmp):
        os.unlink(tmp)
    os.symlink(target, tmp)
    os.rename(tmp, path)


def in_full(path):
    """True for a path written the way it is on the server: from /, no ".", "..", doubled or trailing slash."""
    return os.path.abspath(path) == path and not path.startswith("//")


def same_place(path, target):
    """True when path is the very name the target has in its folder, also through a second mount of that folder."""
    if os.path.realpath(path) == os.path.realpath(target):
        return True
    if os.path.basename(path) != os.path.basename(target):
        return False
    try:
        return os.path.samefile(os.path.dirname(path), os.path.dirname(target))
    except OSError:
        return False


def dangling(name, dir_fd=None):
    """Only ENOENT is a missing destination. A loop or an unreadable target is not."""
    try:
        os.stat(name, dir_fd=dir_fd)
    except FileNotFoundError:
        return True
    except OSError:
        pass
    return False


def remove_temp(dfd, name, made):
    """Leave a name alone if it no longer refers to our temporary file."""
    try:
        if os.path.samestat(made, os.stat(name, dir_fd=dfd, follow_symlinks=False)):
            os.unlink(name, dir_fd=dfd)
    except FileNotFoundError:
        pass


def check_previous(dfd, name, previous):
    """Only finish a repair of the same old ACT or still-dangling link."""
    current = os.stat(name, dir_fd=dfd, follow_symlinks=False)
    if (not os.path.samestat(current, previous) or current.st_ctime_ns != previous.st_ctime_ns
            or (stat.S_ISLNK(previous.st_mode) and not dangling(name, dfd))):
        raise FileExistsError


def link_in_dir(pfd, name, target, previous):
    """Create missing links without replacement. Recheck a repair just before rename."""
    if previous is None:
        os.symlink(target, name, dir_fd=pfd)
        return
    tmp = "%s.site-act-%s" % (name, os.urandom(12).hex())
    os.symlink(target, tmp, dir_fd=pfd)
    made = os.stat(tmp, dir_fd=pfd, follow_symlinks=False)
    if not stat.S_ISLNK(made.st_mode) or os.readlink(tmp, dir_fd=pfd) != target:
        raise FileExistsError
    try:
        check_previous(pfd, name, previous)
        os.replace(tmp, name, src_dir_fd=pfd, dst_dir_fd=pfd)
    except BaseException:
        remove_temp(pfd, tmp, made)
        raise


def homes(patterns):
    out = []
    for p in patterns:
        out.extend(sorted(glob.glob(p)) if any(c in p for c in "*?[") else [p])
    return [h for h in out if os.path.isdir(h)]


ACT_DIRS = ("/usr/local/sbin", "/usr/local/bin", "/usr/sbin", "/usr/bin")
MAX_ACT_HOMES = 1000


def other_act(folder, install):
    """Read only a regular file. A link can be reported by name, never opened, even in a user's home."""
    fd = os.open(os.sep, DIR_FLAGS)
    try:
        for part in os.path.abspath(folder).split(os.sep):
            if part:
                child = os.open(part, DIR_FLAGS, dir_fd=fd)
                os.close(fd)
                fd = child
        mode = os.stat("act", dir_fd=fd, follow_symlinks=False).st_mode
        if stat.S_ISLNK(mode):
            dest = os.path.abspath(os.path.join(folder, os.readlink("act", dir_fd=fd)))
            if dest.startswith(install + os.sep):
                return None
            return "unknown"
        if stat.S_ISREG(mode):
            with os.fdopen(os.open("act", os.O_RDONLY | NOFOLLOW | os.O_NONBLOCK, dir_fd=fd), "rb") as f:
                if stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                    version = read_version(f)
                    return version if re.fullmatch(r"[a-zA-Z0-9._+-]{1,64}", version) else "unknown"
    finally:
        os.close(fd)


def other_copies(params, home_dirs):
    managed = {os.path.abspath(p) for p in [p for p in params["paths"] if in_full(p)] + [params["target"]]}
    install = os.path.dirname(os.path.abspath(params["target"]))
    folders = list(ACT_DIRS)
    for home in itertools.islice(home_dirs, MAX_ACT_HOMES):
        folders.extend([os.path.join(home, "bin"), os.path.join(home, ".local", "bin")])
    for folder in folders:
        path = os.path.abspath(os.path.join(folder, "act"))
        if path in managed or same_place(path, params["target"]):      # the installed ACT, also through a second mount
            continue
        managed.add(path)
        try:
            version = other_act(folder, install)
        except OSError:     # absent, unreadable, or a link in the folder chain
            continue
        if version:
            yield {"path": path, "version": version}


def user_of(home, st):
    try:
        return pwd.getpwuid(st.st_uid).pw_name
    except KeyError:
        return os.path.basename(home.rstrip("/")) or home


def read_model(cfg):
    """genai.model of an ACT config ('' when not set); None when the file is not JSON. Only that key is kept."""
    try:
        with open(cfg) as f:
            data = json.load(f)
    except (IOError, OSError, ValueError):
        return None
    g = data.get("genai") if isinstance(data, dict) else None
    m = g.get("model") if isinstance(g, dict) else None
    return m if isinstance(m, str) else ""


def fix_model(cfg, model, now):
    """Rewrite genai.model only. A backup beside it (the same mode and owner); the file's mode and owner kept."""
    st = os.stat(cfg)
    with open(cfg) as f:
        data = json.load(f)
    data.setdefault("genai", {})["model"] = model
    bak = "%s.%s.bak" % (cfg, now)
    shutil.copy2(cfg, bak)
    os.chown(bak, st.st_uid, st.st_gid)
    tmp = "%s.site-act-%d" % (cfg, os.getpid())
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, st.st_mode & 0o7777)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, indent=2)
        f.write("\n")
    os.chown(tmp, st.st_uid, st.st_gid)
    os.chmod(tmp, st.st_mode & 0o7777)
    os.rename(tmp, cfg)
    return bak


def say_copy(r):
    if r.get("why", "").startswith("SA-ACT-"):
        return r["why"]
    if r["kind"] in ("missing", "dangling"):
        tpath = r.get("target_path") or r["target"]
        if r["action"] == "link":
            return ("%s would be linked to %s." if r["would"] else "%s linked to %s.") % (r["path"], tpath)
        return "%s not linked: %s." % (r["path"], (r.get("why") or "left as it is").rstrip("."))
    v = (" (ACT %s)" % r["version"]) if r.get("version") else ""
    what = ("an old copy%s" % v) if r["kind"] == "file" else ("a link to %s%s" % (r.get("points_to", ""), v))
    if r["kind"] == "other":
        what = "something that is not a file or a link"
    act, would = r["action"], r["would"]
    if act == "link":
        done = ("would be linked to %s (the old one kept in %s)" if would else "linked to %s, the old one kept at %s") % (
            r["target"], r.get("backup") or r["backup_dir"])
    elif act == "delete":
        done = ("would be deleted (the old one kept in %s)" if would else "deleted, the old one kept at %s") % (
            r.get("backup") or r["backup_dir"])
    else:
        done = "left as it is" + ((": " + r["why"]) if r.get("why") else " (site_act_old_bin: report)")
    return "%s was %s: %s." % (r["path"], what, done)


def put_in_place(dfd, staged, tname, create=False, previous=None):
    """Check a new file in the same folder. Publish without replacement for a first install."""
    want = sha_of(staged)
    install = create or previous is not None
    tmp = "%s.site-act-new.%s" % (tname, os.urandom(12).hex() if install else os.getpid())
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | NOFOLLOW, 0o755, dir_fd=dfd)
    made = None
    try:
        with os.fdopen(fd, "wb") as out:
            if install:
                made = os.fstat(fd)
            shutil.copyfileobj(staged, out)
            out.flush()
            os.fchmod(out.fileno(), 0o755)
            os.fsync(out.fileno())
        with os.fdopen(os.open(tmp, os.O_RDONLY | NOFOLLOW, dir_fd=dfd), "rb") as chk:
            if made and not os.path.samestat(made, os.fstat(chk.fileno())):
                raise FileExistsError
            if sha_of(chk) != want:
                raise OSError("the copy of the new ACT differs from it")
        if previous is not None:
            check_previous(dfd, tname, previous)
        if create:
            os.link(tmp, tname, src_dir_fd=dfd, dst_dir_fd=dfd, follow_symlinks=False)
        else:
            os.replace(tmp, tname, src_dir_fd=dfd, dst_dir_fd=dfd)
            tmp = None
    finally:
        if tmp and made:
            remove_temp(dfd, tmp, made)
        elif tmp and not install:
            try:
                os.unlink(tmp, dir_fd=dfd)
            except OSError:
                pass


def update_one(target, params, now):
    """The real update, by the open folder: the installed file read through it, kept, replaced by the staged one. The staged
    file is the job's own private copy (a folder of its own, 0700), opened here without following a link; only a stage that
    is not there (none given, or ENOENT) is "not put on the host" - any other error (EIO, EACCES, ...) is the module's failure."""
    staged = params.get("staged")
    if not staged:
        return None
    dfd = open_dir(os.path.dirname(target))
    try:
        tname = os.path.basename(target)
        try:
            sf = os.fdopen(os.open(staged, os.O_RDONLY | NOFOLLOW), "rb")
        except OSError as e:
            if e.errno == errno.ENOENT:
                return None
            raise
        with sf:
            if not stat.S_ISREG(os.fstat(sf.fileno()).st_mode) or sha_of(sf) != params["source_sha256"]:
                return None
            previous = None
            with os.fdopen(os.open(tname, os.O_RDONLY | NOFOLLOW, dir_fd=dfd), "rb") as inst:
                if params.get("install"):
                    previous = os.fstat(inst.fileno())
                    if not read_version(inst):
                        raise RefusedFolder("SA-ACT-02: %s changed - check the file." % target)
                kept = backup(None, params["backup_dir"], now, src=inst)
            if previous is None:
                put_in_place(dfd, sf, tname)
            else:
                try:
                    put_in_place(dfd, sf, tname, previous=previous)
                except (FileExistsError, FileNotFoundError):
                    raise RefusedFolder("SA-ACT-02: %s changed or name taken - check the path." % target)
        if not params.get("install") and os.path.dirname(os.path.abspath(staged)) == os.path.dirname(os.path.abspath(target)):
            try:
                os.unlink(os.path.basename(staged), dir_fd=dfd)       # a stage beside the target: removed with it
            except OSError:
                pass
        return kept
    finally:
        os.close(dfd)


def update_target(target, params, apply, now, lines):
    """The installed ACT is a file that differs from the one the jobs carry: keep it, put the new one in its place."""
    want = params.get("source_sha256") or ""
    if not want or os.path.islink(target) or not os.path.isfile(target) or sha256(target) == want:
        return None
    old = act_version(target) or "unknown"
    new = params.get("source_version") or "the jobs' ACT"
    u = {"path": target, "from": old, "to": new, "would": not apply, "report": False}
    bad = unsafe(target, params["backup_dir"])
    if bad:
        u.update(would=True, report=True, reason=bad)
        lines.append("%s is ACT %s, not %s: not updated, %s." % (target, old, new, bad))
    elif params.get("action") == "report":
        u.update(would=True, report=True, reason="site_act_old_bin is report")
        lines.append("would update %s %s -> %s (report only)." % (target, old, new))
    elif not apply:
        lines.append("would update %s %s -> %s (the old one kept in %s)." % (target, old, new, params["backup_dir"]))
    else:
        try:
            kept = update_one(target, params, now)
        except RefusedFolder as e:
            u.update(would=True, reason=str(e))
            if params.get("install") and str(e).startswith("SA-ACT-"):
                u["report"] = True
                lines.append(str(e))
            else:
                lines.append("%s is ACT %s, not %s: not updated (%s)." % (target, old, new, e))
        else:
            if kept is None:
                u.update(would=True, reason="the staged file is missing or has the wrong checksum")
                lines.append("%s is ACT %s, not %s: could not be updated (the new one was not put on the host)." % (target, old, new))
            else:
                u["backup"] = kept
                lines.append("updated %s %s -> %s, the old one kept at %s." % (target, old, new, kept))
    return u


def install_one(target, params):
    """Install the staged, verified project ACT into target (0755) through open directory fds."""
    staged = params.get("staged")
    if not staged:
        return False
    try:
        sf = os.fdopen(os.open(staged, os.O_RDONLY | NOFOLLOW), "rb")
    except OSError as e:
        if e.errno == errno.ENOENT:
            return False
        raise
    dest_dir = os.path.dirname(os.path.abspath(target))
    tname = os.path.basename(target)
    with sf:
        if not stat.S_ISREG(os.fstat(sf.fileno()).st_mode) or sha_of(sf) != params["source_sha256"]:
            return False
        dfd = open_or_make_dir(dest_dir, install=True)
        try:
            put_in_place(dfd, sf, tname, create=True)
        except FileExistsError:
            raise RefusedFolder("SA-ACT-02: name taken installing %s - check the path." % target)
        finally:
            os.close(dfd)
    return True


def install_target(target, params, apply, lines):
    """When install mode is on and target is missing, install the project's ACT using the staged, checked path."""
    if not os.path.islink(target) and os.path.isfile(target) and act_version(target):
        return None
    dest_dir = os.path.dirname(target)
    ver = params.get("source_version") or ""
    label = ("ACT %s" % ver) if ver else "ACT"
    to_ver = ver or "the jobs' ACT"
    if os.path.lexists(target):
        reason = "SA-ACT-02: %s is not a regular file with an ACT version - check the path." % target
        lines.append(reason)
        return {"path": target, "dir": dest_dir, "to": to_ver, "would": True, "report": True, "reason": reason}
    want = params.get("source_sha256") or ""
    if not want:
        reason = "no project ACT checksum was given"
        lines.append("%s not installed in %s: %s." % (label, dest_dir, reason))
        return {"path": target, "dir": dest_dir, "to": to_ver, "would": True, "report": True, "reason": reason}
    bad = check_dir_chain(dest_dir, must_exist=False)
    if bad:
        lines.append("%s not installed in %s: %s." % (label, dest_dir, bad.rstrip(".")))
        return {"path": target, "dir": dest_dir, "to": to_ver, "would": True, "report": True, "reason": bad}
    if not apply:
        lines.append("%s would be installed in %s." % (label, dest_dir))
        return {"path": target, "dir": dest_dir, "to": to_ver, "would": True, "report": False}
    try:
        done = install_one(target, params)
    except RefusedFolder as e:
        lines.append(str(e))
        return {"path": target, "dir": dest_dir, "to": to_ver, "would": True, "report": True, "reason": str(e)}
    if not done:
        reason = "the staged file is missing or has the wrong checksum"
        lines.append("%s could not be installed in %s (the new one was not put on the host)." % (label, dest_dir))
        return {"path": target, "dir": dest_dir, "to": to_ver, "would": True, "report": True, "reason": reason}
    lines.append("%s installed in %s." % (label, dest_dir))
    return {"path": target, "dir": dest_dir, "to": to_ver, "would": False, "report": False}


def installed_state(params, update, version, apply, installed=None):
    """The state concerns the jobs' ACT. Other paths and saved models are details of the same host."""
    target = params["target"]
    new = params.get("source_version") or "unknown"
    if not installed and os.path.islink(target):
        return dict(state="link", version="", reason="%s is a link to %s (left alone)" % (target, os.readlink(target)),
                    fix="Check where the link points. Use a regular file there to allow updates.")
    if update:
        if update.get("reason"):
            fix = "Check the install and backup folders, then run again."
            if update["reason"] == "site_act_old_bin is report":
                fix = "Set site_act_old_bin to link and run again."
            elif "staged" in update["reason"]:
                fix = "Check site_act_stage_dir and free space, then run again."
            return dict(state="not updated", version=update["from"], reason=update["reason"], fix=fix)
        return {"state": "updated" if apply else "would update", "version": new if apply else update["from"],
                "from": update["from"], "to": new}
    if installed:
        if installed.get("reason"):
            if "not a regular file" in installed["reason"]:
                fix = "Check the path and put a regular ACT file there."
            elif "staged" in installed["reason"]:
                fix = "Check site_act_stage_dir and free space, then run again."
            else:
                fix = "Check the install folder, then run again."
            return dict(state="not installed", version="", reason=installed["reason"], fix=fix)
        return {"state": "installed" if apply else "would install", "version": new if apply else "",
                "from": "not installed", "to": new}
    if params.get("installing") and (not apply or os.path.isfile(target)):
        return {"state": "updated" if apply else "would update", "version": new if apply else "",
                "from": "not installed", "to": new}
    if os.path.isfile(target):
        return dict(state="up to date", version=version or new)
    if os.path.lexists(target):
        return dict(state="not updated", version="", reason="%s is not a regular file" % target,
                    fix="Check the path and put a regular ACT file there.")
    return dict(state="no ACT on this server", version="")


def run(params, check_mode, now=None, python_check=python3_ok):
    try:
        return run_host(params, check_mode, now, python_check)
    except OSError as e:
        if not params.get("detail"):
            raise
        reason = "old copies of ACT: %s" % e
        target = params["target"]
        version = act_version(target) if not os.path.islink(target) and os.path.isfile(target) else ""
        return dict(changed=False, state="failed", version=version, reason=reason, lines=["failed: " + reason])


def run_host(params, check_mode, now, python_check):
    now = now or datetime.datetime.utcnow().strftime("%Y%m%dT%H%M%SZ")
    target = params["target"]
    apply = params["apply"] and not check_mode
    changed = False
    copies, lines = [], []
    # a check run did not put the installed ACT in place; a real run must find it there
    detail = params.get("detail")
    install_mode = bool(params.get("install"))
    linked = detail and os.path.islink(target)
    install_lines = [] if detail else lines
    installed = install_target(target, params, apply, install_lines) if install_mode else None
    if installed and not installed["would"]:
        changed = True
    will_install = bool((installed and not installed.get("report") and not apply)
                        or (params.get("installing") and not apply))
    target_there = os.path.isfile(os.path.realpath(target)) or will_install
    update_lines = [] if detail else lines
    # A refused install must never fall through to an update of the file that won the race.
    updated = None if installed else update_target(target, params, apply, now, update_lines)
    if updated and not updated["would"]:
        changed = True
    refused = (installed and installed["report"]) or (updated and updated.get("reason", "").startswith("SA-ACT-"))
    if refused:
        target_there = False
    new = act_version(target) if not refused and not linked and os.path.isfile(target) else ""
    py = None
    for path in params["paths"]:
        if not in_full(path):
            # "..", "." or an extra slash can name another file than the path reads as: never worked on.
            why = "SA-ACT-02: %s left alone - write the full path, without '.', '..' or extra slashes." % path
            copies.append(dict(path=path, kind="other", action="report", why=why, would=not apply))
            lines.append(why)
            continue
        if install_mode:
            try:
                previous = os.lstat(path)
            except OSError as e:
                if e.errno not in (errno.ENOENT, errno.ENOTDIR, errno.ELOOP):
                    raise
                previous = None
        found = inspect(path, target)
        # The place ACT is installed in is never an "old copy": linking it would leave ACT as a link to itself.
        if found["kind"] in ("file", "missing") and same_place(path, target):
            if found["kind"] == "file" or (will_install and not apply):     # Check says what the run will say
                why = "%s is the installed ACT: left as it is - take it out of site_act_old_bins." % path
                copies.append(dict(found, action="report", why=why, would=not apply))
                lines.append(why)
            continue
        if install_mode:
            if found["kind"] == "ours" and os.path.realpath(path) == os.path.realpath(target):
                copies.append(dict(found, action="none", why="", would=not apply))
                continue
            if found["kind"] in ("ours", "link") and dangling(path):
                found["kind"] = "dangling"
            old = found["kind"] == "file" and bool(found.get("version"))
            if (previous is None) != (found["kind"] == "missing"):
                todo, why = "report", "SA-ACT-02: %s changed - check the path." % path
            elif not old and found["kind"] not in ("missing", "dangling"):
                todo, why = "report", "SA-ACT-02: %s left alone - check the file or link." % path
            elif refused:
                continue  # the server already has the reason the target cannot be used
            elif old and params["action"] == "report":
                todo, why = "report", ""
            else:
                # With install + delete, keep the old ACT and link it on the first run.
                if py is None:
                    py = python_check()
                parent = os.path.dirname(os.path.abspath(path))
                pbad = check_dir_chain(parent, must_exist=True)
                if not py[0]:
                    todo, why = "report", py[1]
                elif not target_there:
                    todo, why = "report", "the installed ACT (%s) is not there: not linked" % target
                elif pbad:
                    todo, why = "report", pbad
                elif old and unsafe(target, params["backup_dir"]):
                    todo, why = "report", unsafe(target, params["backup_dir"])
                else:
                    todo, why = "link", ""
                if todo == "report" and ("python3" in why) and new:
                    why += " (the installed ACT is %s)" % new
            r = dict(found, action=todo, why=why, would=not apply, backup_dir=params["backup_dir"],
                     target=target + ((" (ACT %s)" % new) if new else ""), target_path=target)
            if todo == "link" and apply:
                try:
                    pfd = open_existing_dir(parent)
                    try:
                        if old:
                            r["backup"] = backup(path, params["backup_dir"], now)
                        link_in_dir(pfd, os.path.basename(path), target, previous)
                        changed = True
                    finally:
                        os.close(pfd)
                except RefusedFolder as e:
                    r.update(action="report", why=str(e))
                except (FileExistsError, FileNotFoundError):
                    r.update(action="report", why="SA-ACT-02: %s changed or name taken - check the path." % path)
            copies.append(r)
            lines.append(say_copy(r))
            continue
        if found["kind"] == "missing":
            continue
        if found["kind"] in ("file", "link") and params["action"] == "link" and py is None:
            py = python_check()
        todo, why = decide(found, params["action"], target, target_there, py or (True, ""))
        if todo in ("link", "delete") and unsafe(target, params["backup_dir"]):
            todo, why = "report", unsafe(target, params["backup_dir"])
        if todo == "report" and ("python3" in why) and new:
            why += " (the installed ACT is %s)" % new
        r = dict(found, action=todo, why=why, would=not apply, backup_dir=params["backup_dir"],
                 target=target + ((" (ACT %s)" % new) if new else ""))
        if todo in ("link", "delete") and apply:
            try:
                r["backup"] = backup(path, params["backup_dir"], now)
            except RefusedFolder as e:
                r.update(action="report", why="not changed: %s" % e)
            else:
                if todo == "link":
                    link(path, target)
                else:
                    os.unlink(path)
                changed = True
        copies.append(r)
        if todo != "none":
            lines.append(say_copy(r))
    users = []
    home_dirs = homes(params["homes"])
    for home in home_dirs:
        cfg = os.path.join(home, ".config", "act", "config.json")
        if not os.path.isfile(cfg):
            continue
        st = os.stat(cfg)
        who = user_of(home, st)
        model = read_model(cfg)
        u = {"user": who, "file": cfg}
        if model is None:
            u["state"] = "unreadable"
            lines.append("user %s's ACT settings (%s) are not JSON: not read." % (who, cfg))
        elif not model or not params["job_model"] or model == params["job_model"]:
            u["state"] = "ok"
            u["model"] = model
        else:
            u["model"] = model
            u["state"] = "differs"
            if params["fix_user_model"]:
                if apply:
                    u["backup"] = fix_model(cfg, params["job_model"], now)
                    changed = True
                    lines.append("user %s's saved model was %s: now %s (the old file kept at %s)."
                                 % (who, model, params["job_model"], u["backup"]))
                else:
                    lines.append("user %s's saved model is %s: it would be set to %s (site_act_fix_user_model)."
                                 % (who, model, params["job_model"]))
            else:
                lines.append("user %s's saved model is %s: `act` uses it when typed; the jobs pass their own."
                             % (who, model))
        users.append(u)
    result = {"changed": changed, "copies": copies, "users": users, "lines": lines,
              "update": updated, "updating": bool(updated and not updated.get("report")),
              "target_there": target_there, "target_version": new}
    if install_mode:
        result.update(installed=installed, needs_install=bool(installed and not installed.get("report")))
    if detail:
        # A dangling link or a directory must not trigger the initial install task.
        result["target_present"] = os.path.lexists(target)
        result.update(installed_state(params, updated, new, apply, installed=installed))
        if installed and not installed.get("reason"):
            result["transition"] = install_lines[0]
        elif updated and not updated.get("reason"):
            result["transition"] = update_lines[0]
        result["others"] = list(other_copies(params, home_dirs))
        result["needs_look"] = bool(result["others"] or any(c["action"] == "report" for c in copies)
                                    or any(u["state"] != "ok" and not u.get("backup") for u in users))
        for other in result["others"]:
            lines.append("another act at %(path)s (ACT %(version)s): add it to site_act_old_bins to have it replaced" % other)
    return result


def main():
    module = AnsibleModule(
        argument_spec=dict(
            paths=dict(type="list", elements="str", default=["/usr/local/bin/act"]),
            action=dict(type="str", default="link", choices=["link", "delete", "report"]),
            target=dict(type="str", default="/opt/act/act"),
            backup_dir=dict(type="str", default="/opt/act/old"),
            job_model=dict(type="str", default=""),
            fix_user_model=dict(type="bool", default=False),
            homes=dict(type="list", elements="str", default=["/root", "/home/*"]),
            apply=dict(type="bool", default=True),
            detail=dict(type="bool", default=False),
            installing=dict(type="bool", default=False),
            install=dict(type="bool", default=False),
            source_sha256=dict(type="str", default=""),
            source_version=dict(type="str", default=""),
            staged=dict(type="path", default=None),
        ),
        supports_check_mode=True,
    )
    try:
        result = run(module.params, module.check_mode)
    except (IOError, OSError) as e:
        module.fail_json(msg="old copies of ACT: %s" % e)
    module.exit_json(**result)


if __name__ == "__main__":
    main()
