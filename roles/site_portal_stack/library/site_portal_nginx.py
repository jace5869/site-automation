#!/usr/bin/python
# -*- coding: utf-8 -*-
"""1.143.0: Nginx discovery, Way A transactional include applier (inode-preserving,
auto-rollback), and read-only live after-checks (SA-PORTAL-14..19, 33..36, 41..43, 48).

Python 3.6+ safe; standard library + AnsibleModule only.
"""
from __future__ import absolute_import, division, print_function
__metaclass__ = type

DOCUMENTATION = r'''
module: site_portal_nginx
short_description: Inspect nginx, apply/rollback Way A single-line include, and run live proxy probes
options:
  mode: {type: str, required: true, choices: [inspect, apply, rollback, probe_after]}
  scope: {type: str, default: system}
  nginx_container: {type: str, default: ''}
  nginx_conf: {type: str, default: ''}
  nginx_include_dir: {type: str, default: ''}
  portal_path: {type: str, default: /portal/}
  baseline_url: {type: str, default: ''}
  backup_dir: {type: str, default: ''}
  inc_content: {type: str, default: ''}
  container_conf_path: {type: str, default: ''}
  container_inc_path: {type: str, default: ''}
  public_url: {type: str, default: ''}
  ca_file: {type: str, default: ''}
  app_container: {type: str, default: site-portal-app}
  check_wall: {type: bool, default: true}
  check_stigman: {type: bool, default: true}
  baseline_status: {type: int, default: 0}
  way_used: {type: str, default: A}
  timeout: {type: int, default: 8}
author: site-automation (1.143.0)
'''

import fnmatch
import glob
import hashlib
import json
import os
import re
import ssl
import subprocess
import sys
import traceback

try:
    from urllib.request import Request, urlopen
    from urllib.error import HTTPError, URLError
except ImportError:  # pragma: no cover
    Request = None
    urlopen = None
    HTTPError = Exception
    URLError = Exception

from ansible.module_utils.basic import AnsibleModule

BEGIN_MARKER = "# BEGIN site-portal include (managed by site_portal_stack)"
END_MARKER = "# END site-portal include"
_NGINX_T_HDR_RE = re.compile(r"(?m)^#\s*configuration file\s+(.+?):\s*$")


def _exc_cause(exc):
    tb = traceback.extract_tb(sys.exc_info()[2])
    loc = (" %s:%d" % (os.path.basename(tb[-1].filename), tb[-1].lineno)) if tb else ""
    msg = " ".join(str(exc).splitlines()).strip() or exc.__class__.__name__
    return "%s: %s%s" % (exc.__class__.__name__, msg[:160], loc)


def _cmd_cause(cmd, rc, stderr, stdout=""):
    tail = " ".join(((stderr or "").strip() or (stdout or "").strip()).splitlines()).strip()
    if len(tail) > 160:
        tail = tail[-160:]
    return "%s (rc=%s): %s" % (" ".join(cmd), rc, tail or "failed")


def _run(cmd, timeout=15):
    try:
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
        out, err = p.communicate(timeout=timeout)
        return p.returncode, out or "", err or ""
    except Exception as e:  # noqa: BLE001
        return 127, "", _exc_cause(e)


def _sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path):
    with open(path, "rb") as fh:
        return _sha256_bytes(fh.read())


def _write_inplace(path, data):
    """Write bytes in-place preserving the file's inode number on bind mounts."""
    with open(path, "r+b") as fh:
        fh.seek(0)
        fh.write(data)
        fh.truncate()
        fh.flush()
        os.fsync(fh.fileno())


def _write_atomic_file(path, data, mode=0o644):
    """Write bytes to a hidden temp file in path's dir, fsync, chmod, and os.replace."""
    parent = os.path.dirname(path) or "."
    base = os.path.basename(path)
    tmp_path = os.path.join(parent, ".%s.tmp.%d" % (base, os.getpid()))
    try:
        with open(tmp_path, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
        except Exception:  # noqa: BLE001
            pass
        raise


def _copy_backup_verified(src_path, bak_path):
    """Copy src_path to bak_path outside conf.d, fsync, write .sha256, verify read-back."""
    parent = os.path.dirname(bak_path)
    if parent and not os.path.isdir(parent):
        os.makedirs(parent)
    with open(src_path, "rb") as sf:
        data = sf.read()
    digest = _sha256_bytes(data)
    with open(bak_path, "wb") as bf:
        bf.write(data)
        bf.flush()
        os.fsync(bf.fileno())
    with open(bak_path + ".sha256", "w", encoding="utf-8") as hf:
        hf.write("%s  %s\n" % (digest, os.path.basename(bak_path)))
        hf.flush()
        os.fsync(hf.fileno())
    if _sha256_file(bak_path) != digest:
        raise IOError("backup SHA-256 verification failed for %s" % bak_path)
    return digest


def _strip_nginx_comment(line):
    """Strip unquoted # comment from an nginx config line."""
    in_q = ""
    esc = False
    for i, ch in enumerate(line):
        if esc:
            esc = False
            continue
        if ch == "\\" and in_q:
            esc = True
            continue
        if in_q:
            if ch == in_q:
                in_q = ""
        elif ch in ("'", '"'):
            in_q = ch
        elif ch == "#":
            return line[:i]
    return line


def _map_nginx_include_pattern(pattern, conf_path="", mount_map=None):
    """Map an nginx include pattern (container or relative path) to host glob pattern(s)."""
    pat = str(pattern or "").strip().strip("'\"")
    if not pat:
        return []
    out = []
    if mount_map:
        for dst, src in sorted(mount_map.items(), key=lambda kv: len(kv[0]), reverse=True):
            dst_n = dst.rstrip("/")
            if pat == dst_n or pat.startswith(dst_n + "/"):
                rel = pat[len(dst_n):].lstrip("/")
                mapped = os.path.join(src, rel) if rel else src
                out.append(mapped)
                break
    if os.path.isabs(pat):
        if pat not in out:
            out.append(pat)
    else:
        base_dir = os.path.dirname(conf_path) if conf_path else ""
        if base_dir:
            out.append(os.path.join(base_dir, pat))
        out.append(os.path.join("/etc/nginx", pat))
    return out


def _expand_nginx_includes(text, conf_path="", mount_map=None, _seen=None, _depth=0, _budget=None):
    """Recursively expand nginx include directives on host; returns (expanded_text, unresolved)."""
    if _seen is None:
        _seen = set()
    if _budget is None:
        _budget = [64]
    if conf_path and os.path.isfile(conf_path):
        _seen.add(os.path.realpath(conf_path))
    if _depth >= 8 or _budget[0] <= 0:
        return text, []

    unresolved = []
    out_parts = []
    for raw in str(text or "").splitlines(True):
        code = _strip_nginx_comment(raw)
        m = re.match(r"^\s*include\s+([^;]+);", code)
        if not m:
            out_parts.append(raw)
            continue
        inc_pat = m.group(1).strip().strip("'\"")
        cands = _map_nginx_include_pattern(inc_pat, conf_path=conf_path, mount_map=mount_map)
        matched_files = []
        for cand in cands:
            hits = sorted(glob.glob(cand))
            if hits:
                matched_files.extend([h for h in hits if os.path.isfile(h)])
                break
        if not matched_files:
            # Wildcard globs (like conf.d/*.conf) matching 0 files are valid in nginx, but record
            # concrete unresolvable files (or container-only paths) as unresolved hints.
            if not any(ch in inc_pat for ch in "*?[]"):
                unresolved.append(inc_pat)
            elif not any(os.path.isdir(os.path.dirname(c)) for c in cands if os.path.dirname(c)):
                unresolved.append(inc_pat)
            out_parts.append(raw)
            continue
        out_parts.append(raw)
        for mf in matched_files:
            if _budget[0] <= 0:
                break
            rp = os.path.realpath(mf)
            if rp in _seen:
                continue
            _seen.add(rp)
            _budget[0] -= 1
            try:
                with open(mf, "r", encoding="utf-8", errors="replace") as fh:
                    sub_txt = fh.read()
            except OSError:
                unresolved.append(inc_pat)
                continue
            sub_exp, sub_unres = _expand_nginx_includes(
                sub_txt, conf_path=mf, mount_map=mount_map, _seen=_seen, _depth=_depth + 1, _budget=_budget
            )
            unresolved.extend(sub_unres)
            out_parts.append("\n# included: %s\n%s\n" % (mf, sub_exp))
    return "".join(out_parts), unresolved


VALID_SSL_VERIFY = ("on", "optional", "optional_no_ca")


def _normalize_open_braces(text):
    """Normalize multi-line `server\\n{` or `http\\n{` while preserving exact line numbers."""
    return re.sub(r"\b(server|http)([ \t]*)\r?\n([ \t]*)\{", r"\1 {\2\n\3", str(text or ""))


def _parse_server_directives(cur_server, code_fragment):
    """Parse `;`-delimited server-level directives from a single line fragment."""
    for stmt in str(code_fragment or "").split(";"):
        s = stmt.strip()
        if not s:
            continue
        m_listen = re.match(r"^listen\s+(.+)$", s)
        if m_listen:
            args = m_listen.group(1)
            is_80 = bool(re.search(r"(?:^|[\s:])80(?:\s|$)", args))
            is_443 = bool(re.search(r"(?:^|[\s:])443(?:\s|$)", args))
            is_ssl = bool(re.search(r"\bssl\b", args))
            if is_80:
                cur_server["listen_80"] = True
            if is_443:
                cur_server["listen_443"] = True
            if is_ssl:
                cur_server["listen_443_ssl"] = True
            if is_443 and is_ssl:
                cur_server["listen_443_tls"] = True
            continue
        m_son = re.match(r"^ssl\s+(on|off)$", s)
        if m_son and m_son.group(1).lower() == "on":
            cur_server["ssl_on"] = True
            continue
        if re.match(r"^ssl_certificate\b", s):
            cur_server["ssl_cert"] = True
            continue
        if re.match(r"^ssl_client_certificate\b", s):
            cur_server["ssl_client_certificate"] = True
            continue
        m_ver = re.match(r"^ssl_verify_client\s+([A-Za-z_]+)$", s)
        if m_ver:
            cur_server["ssl_verify_client"] = m_ver.group(1).lower()
            continue
        m_sn = re.match(r"^server_name\s+(.+)$", s)
        if m_sn:
            cur_server["server_names"].extend(m_sn.group(1).split())
            continue
        if re.match(r"^return\s+(?:301|302|303|307|308)\b", s):
            cur_server["is_redirect"] = True
            continue
        if re.match(r"^rewrite\s+.*\b(?:redirect|permanent)\b", s):
            cur_server["is_redirect"] = True
            continue


def _is_mtls_server(srv):
    return bool(
        srv
        and srv.get("listen_443_ssl")
        and srv.get("ssl_verify_client") in VALID_SSL_VERIFY
        and srv.get("ssl_client_certificate")
    )


def _is_way_a_server(srv):
    """Strict Way A eligibility: server listening 443 ssl with client-cert check, never port-80/redirect."""
    return bool(
        srv
        and srv.get("listen_443_tls")
        and not srv.get("listen_80")
        and not srv.get("is_redirect")
        and srv.get("ssl_verify_client") in VALID_SSL_VERIFY
        and srv.get("ssl_client_certificate")
    )


def _select_target_server(servers):
    for srv in servers:
        if srv["location_portal_lines"] and _is_mtls_server(srv):
            return srv
    for srv in servers:
        if srv["location_portal_lines"] and srv["listen_443_ssl"]:
            return srv
    for srv in servers:
        if srv["location_portal_lines"]:
            return srv
    for srv in servers:
        if _is_way_a_server(srv):
            return srv
    for srv in servers:
        if _is_mtls_server(srv):
            return srv
    for srv in servers:
        if srv["listen_443_ssl"]:
            return srv
    return servers[0] if servers else None


def _scan_nginx_blocks(text, bare_portal):
    """Scan nginx config text (possibly expanded or nginx -T dump) for http mTLS and server blocks."""
    lines = _normalize_open_braces(text).splitlines(True)
    servers = []
    depth = 0
    in_http = False
    http_depth = -1
    http_ssl_client_cert = False
    http_ssl_verify = ""
    cur_server = None
    in_location = False
    loc_depth = 0
    cur_root_loc = None

    loc_portal_re = re.compile(r"^\s*location\s+(?:=\s*|\^~\s*|~\*?\s*)?\^?%s(?:/(?:\.\*)?|\s|\{|$)" % re.escape(bare_portal))
    loc_root_re = re.compile(r"^\s*location\s+(?:=\s*|\^~\s*)?/\s*\{")
    redir_re = re.compile(r"\b(?:return\s+(?:301|302|303|307|308)\b|rewrite\s+.*\b(?:redirect|permanent)\b)")

    for idx, raw in enumerate(lines, 1):
        code = _strip_nginx_comment(raw)
        stripped = code.strip()
        opens = code.count("{")
        closes = code.count("}")

        if not in_http and re.search(r"\bhttp\s*\{", code):
            in_http = True
            http_depth = depth

        if cur_server is None and re.search(r"\bserver\s*\{", code):
            cur_server = {
                "start_line": idx,
                "start_depth": depth,
                "listen_443_ssl": False,
                "listen_443_tls": False,
                "listen_443": False,
                "listen_80": False,
                "is_redirect": False,
                "ssl_on": False,
                "ssl_cert": False,
                "ssl_client_certificate": False,
                "ssl_verify_client": "",
                "location_root_lines": [],
                "editable_root_lines": [],
                "location_portal_lines": [],
                "indent": "    ",
                "editable_indent": "",
                "server_names": [],
            }
            in_location = False
            cur_root_loc = None
            after_brace = code.split("{", 1)[1].strip()
            if after_brace:
                _parse_server_directives(cur_server, after_brace.split("{", 1)[0].split("}", 1)[0])
        elif cur_server is not None and depth == cur_server["start_depth"] + 1:
            _parse_server_directives(cur_server, stripped.split("{", 1)[0].split("}", 1)[0])
            if loc_root_re.match(stripped):
                cur_server["location_root_lines"].append(idx)
                m_ws = re.match(r"^(\s*)", raw)
                ws = m_ws.group(1) if m_ws else "    "
                cur_server["indent"] = ws
                cur_root_loc = {
                    "line": idx,
                    "indent": ws,
                    "depth": depth,
                    "is_redirect": bool(redir_re.search(code.split("{", 1)[1])),
                }
            if loc_portal_re.match(stripped):
                cur_server["location_portal_lines"].append(idx)
            if re.match(r"^\s*location\b.*\{", stripped):
                in_location = True
                loc_depth = depth
        elif cur_server is not None and cur_root_loc is not None:
            if redir_re.search(code):
                cur_root_loc["is_redirect"] = True
        elif in_http and cur_server is None and depth == http_depth + 1:
            if re.search(r"^\s*ssl_client_certificate\b", stripped):
                http_ssl_client_cert = True
            m_hver = re.match(r"^\s*ssl_verify_client\s+([A-Za-z_]+)\s*;", stripped)
            if m_hver:
                http_ssl_verify = m_hver.group(1).lower()

        depth += opens - closes
        if cur_server is not None and cur_root_loc is not None and depth <= cur_root_loc["depth"]:
            if not cur_root_loc["is_redirect"]:
                cur_server["editable_root_lines"].append(cur_root_loc["line"])
                if not cur_server["editable_indent"]:
                    cur_server["editable_indent"] = cur_root_loc["indent"]
            cur_root_loc = None
        if cur_server is not None and in_location and depth <= loc_depth:
            in_location = False
        if cur_server is not None and depth <= cur_server["start_depth"]:
            if not cur_server["listen_443_ssl"] and ((cur_server["listen_443"] and cur_server["ssl_on"]) or cur_server["ssl_cert"]):
                cur_server["listen_443_ssl"] = True
            if not cur_server["listen_443_tls"] and cur_server["listen_443"] and (cur_server["ssl_on"] or cur_server["ssl_cert"]):
                cur_server["listen_443_tls"] = True
            cur_server["end_line"] = idx
            servers.append(cur_server)
            cur_server = None
            cur_root_loc = None
        if in_http and depth <= http_depth:
            in_http = False
            http_depth = -1

    for srv in servers:
        if not srv["ssl_client_certificate"] and http_ssl_client_cert:
            srv["ssl_client_certificate"] = True
        if not srv["ssl_verify_client"] and http_ssl_verify:
            srv["ssl_verify_client"] = http_ssl_verify

    return servers


def _norm_nginx_path(path):
    """Normalize an nginx config path and include its realpath when present on disk."""
    s = str(path or "").strip().strip("'\"")
    if not s:
        return ()
    out = [os.path.normpath(s)]
    if os.path.exists(s):
        rp = os.path.realpath(s)
        if rp not in out:
            out.append(rp)
    return tuple(out)


def _extract_managed_include_paths(text, managed_inc_paths=None):
    """Collect normalized file paths referenced inside managed BEGIN/END include blocks."""
    paths = set()
    for mp in (managed_inc_paths or ()):
        paths.update(_norm_nginx_path(mp))

    text_s = str(text or "")
    blk_re = re.compile(re.escape(BEGIN_MARKER) + r"(.*?)" + re.escape(END_MARKER), flags=re.S)
    for m_blk in blk_re.finditer(text_s):
        cur_file = ""
        for hdr in _NGINX_T_HDR_RE.finditer(text_s, 0, m_blk.start()):
            cur_file = hdr.group(1).strip()
        for raw in m_blk.group(1).splitlines():
            code = _strip_nginx_comment(raw)
            m_inc = re.match(r"^\s*include\s+([^;]+);", code)
            if not m_inc:
                continue
            inc = m_inc.group(1).strip().strip("'\"")
            if not inc:
                continue
            if os.path.isabs(inc):
                paths.update(_norm_nginx_path(inc))
            else:
                if cur_file:
                    paths.update(_norm_nginx_path(os.path.join(os.path.dirname(cur_file), inc)))
                paths.update(_norm_nginx_path(os.path.join("/etc/nginx", inc)))
                paths.update(_norm_nginx_path(inc))
    return paths


def _strip_managed_portal_content(text, managed_inc_paths=None):
    """Strip managed BEGIN/END blocks and their nginx -T dumped include file sections."""
    s = str(text or "")
    if not (BEGIN_MARKER in s and END_MARKER in s):
        return s

    managed_paths = _extract_managed_include_paths(s, managed_inc_paths=managed_inc_paths)
    if _NGINX_T_HDR_RE.search(s) and managed_paths:
        kept = []
        skip_section = False
        for raw in s.splitlines(True):
            m_hdr = _NGINX_T_HDR_RE.match(raw.rstrip("\r\n"))
            if m_hdr:
                sec_path = m_hdr.group(1).strip()
                skip_section = any(p in managed_paths for p in _norm_nginx_path(sec_path))
            if not skip_section:
                kept.append(raw)
        s = "".join(kept)

    return re.sub(
        re.escape(BEGIN_MARKER) + r".*?" + re.escape(END_MARKER),
        "",
        s,
        flags=re.S,
    )


def _manual_import_warning(dump, portal_path, cname, mount_map):
    """SA-PORTAL-49 (a warning, never a stop, never an edit): a hand-written /portal/ block in nginx -T (not the managed
    site-portal.inc) through which the Zero Trust import cannot pass. For each import URL nginx picks the exact location,
    else the longest prefix location, as nginx does; that location needs its own client_max_body_size of 16m or more
    (0 = no limit). A location without one inherits the server/http value, which this check cannot see - counted as small."""
    parts = _NGINX_T_HDR_RE.split(_strip_managed_portal_content(dump))
    files = dict(zip(parts[1::2], parts[2::2]))
    if not files:
        return None
    prefix = portal_path.rstrip("/") + "/"
    routes = [prefix + "api/zta/import/" + action for action in ("apply", "preview")]
    servers = []
    # Keep quoted arguments together, including regexes containing braces.
    tokens = re.compile(r"""(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|(?:\\.|\$\{\w+\}|[^\s;{}"'\\])+)|[;{}]""")

    def walk(path, stack, ancestors):
        if path in ancestors or os.path.basename(path) == "site-portal.inc":
            return
        args = []
        content = "\n".join(_strip_nginx_comment(line) for line in files[path].splitlines())
        for token in tokens.findall(content):
            if token not in (";", "{", "}"):
                args.append(token.strip("'\""))
                continue
            server, location = stack[-1]
            if token == "{":
                if args == ["server"]:
                    server = {"locations": []}
                    servers.append(server)
                location = None
                if server and args[:1] == ["location"] and len(args) in (2, 3):
                    kind, where = ("=", args[2]) if args[1] == "=" else (("prefix", args[2]) if args[1] == "^~" else
                                                                       ((None, None) if len(args) == 3 else ("prefix", args[1])))
                    if kind:
                        location = {"file": path, "kind": kind, "path": where, "large": False}
                        server["locations"].append(location)
                stack.append((server, location))
            elif token == "}":
                if len(stack) > 1:
                    stack.pop()
            elif len(args) == 2 and args[0] == "include":
                pattern = os.path.normpath(os.path.join(os.path.dirname(parts[1]), args[1]))
                for child in sorted(fnmatch.filter(files, pattern)):
                    walk(child, stack, ancestors | {path})
            elif location and len(args) == 2 and args[0] == "client_max_body_size":
                size = re.fullmatch(r"(\d+)([kKmMgG]?)", args[1])
                if size:
                    amount = int(size.group(1)) * 1024 ** ("", "k", "m", "g").index(size.group(2).lower())
                    location["large"] = amount == 0 or amount >= 16 * 1024 ** 2
            args = []

    def chosen(server, route):
        exact = [loc for loc in server["locations"] if loc["kind"] == "=" and loc["path"] == route]
        if exact:
            return exact[-1]
        fits = [loc for loc in server["locations"] if loc["kind"] == "prefix" and route.startswith(loc["path"])]
        return max(fits, key=lambda loc: len(loc["path"])) if fits else None

    walk(parts[1], [(None, None)], set())
    for server in servers:
        portal = [loc for loc in server["locations"] if loc["kind"] == "prefix" and loc["path"] == prefix]
        if not portal:
            continue                                    # this server does not serve the portal
        small = [(route, chosen(server, route)) for route in routes]
        small = [(route, loc) for route, loc in small if loc is None or not loc["large"]]
        if not small:
            continue
        path = _map_nginx_include_pattern(portal[0]["file"], mount_map=mount_map)[0]
        cause = ["%s goes to location %s%s without client_max_body_size of at least 16m"
                 % (route, "= " if loc and loc["kind"] == "=" else "", loc["path"] if loc else "(none)") for route, loc in small]
        return {"code": "SA-PORTAL-49", "phase": "before", "status": "warn", "blocking": False,
                "what": "hand-written %s block in %s" % (prefix, path),
                "fix": "the Zero Trust import needs client_max_body_size 25m there; "
                       "a single-file nginx.conf mount needs podman restart %s after editing" % cname,
                "cause": "; ".join(cause)}
    return None


def parse_nginx_conf(text, portal_path="/portal/", conf_path="", mount_map=None, expand_includes=None, managed_inc_paths=None):
    """Parse nginx config text; edit anchors come ONLY from unexpanded text, includes only for read-only checks."""
    bare_portal = portal_path.rstrip("/") or "/portal"
    top_text = str(text or "")
    top_servers = _scan_nginx_blocks(top_text, bare_portal)

    do_expand = bool(conf_path or mount_map) if expand_includes is None else bool(expand_includes)
    if do_expand:
        expanded_text, unresolved = _expand_nginx_includes(top_text, conf_path=conf_path, mount_map=mount_map)
        inspect_servers = _scan_nginx_blocks(expanded_text, bare_portal)
    else:
        expanded_text = top_text
        unresolved = []
        inspect_servers = top_servers

    way_a_top = [s for s in top_servers if _is_way_a_server(s)]
    way_a_all = [s for s in inspect_servers if _is_way_a_server(s)] if do_expand else way_a_top
    way_a_ambiguous = (len(way_a_top) > 1) or (len(way_a_top) == 1 and len(way_a_all) > 1)
    way_a_server_count = max(len(way_a_top), len(way_a_all) if way_a_top else 0)

    edit_server = None
    top_root_lines = []
    if not way_a_ambiguous and len(way_a_top) == 1 and way_a_top[0]["editable_root_lines"]:
        edit_server = way_a_top[0]
        top_root_lines = list(edit_server["editable_root_lines"])

    has_stigman_marker = "Managed by Ansible (stigman_stack)" in expanded_text
    has_managed_include = (BEGIN_MARKER in expanded_text and END_MARKER in expanded_text)

    # Check whether location /portal/ exists outside managed markers (and outside our dumped site-portal.inc)
    unmanaged_text = _strip_managed_portal_content(expanded_text, managed_inc_paths=managed_inc_paths)
    has_unmanaged_portal = bool(
        re.search(
            r"(?m)^\s*location\s+(?:=\s*|\^~\s*|~\*?\s*)?\^?%s(?:/(?:\.\*)?|\s|\{|$)" % re.escape(bare_portal),
            unmanaged_text,
        )
    )
    legacy_manual = has_unmanaged_portal and not has_managed_include
    foreign_conflict = has_unmanaged_portal and has_managed_include

    inspect_target = _select_target_server(inspect_servers)
    if edit_server is not None:
        target_srv = dict(edit_server)
        target_srv["from_include"] = False
    elif not do_expand:
        chosen = _select_target_server(top_servers)
        target_srv = dict(chosen) if chosen is not None else None
        if target_srv is not None:
            target_srv["from_include"] = False
    else:
        target_srv = dict(inspect_target) if inspect_target is not None else None
        if target_srv is not None:
            target_srv["from_include"] = True

    server_in_include = bool(
        do_expand
        and not way_a_ambiguous
        and edit_server is None
        and inspect_target is not None
        and _is_mtls_server(inspect_target)
    )

    return {
        "servers": inspect_servers,
        "top_servers": top_servers,
        "target_server": target_srv,
        "edit_server": edit_server,
        "top_location_root_lines": top_root_lines,
        "way_a_ambiguous": way_a_ambiguous,
        "way_a_server_count": way_a_server_count,
        "server_in_include": server_in_include,
        "unresolved_includes": unresolved,
        "has_stigman_marker": has_stigman_marker,
        "has_managed_include": has_managed_include,
        "legacy_manual": legacy_manual,
        "foreign_conflict": foreign_conflict,
    }


def insert_or_update_include(text, container_inc_path, portal_path="/portal/"):
    """Return (new_text, status, anchor_line) where status is 'unchanged'|'inserted'|'updated'|'error'."""
    parsed = parse_nginx_conf(text, portal_path=portal_path, expand_includes=False)
    if parsed.get("legacy_manual"):
        return text, "error: unmanaged %s block already exists; refusing Way A edit" % portal_path, 0
    if parsed.get("foreign_conflict"):
        return text, "error: foreign %s block conflicts with managed include" % portal_path, 0
    if parsed.get("way_a_ambiguous"):
        return text, "error: ambiguous config (%d 443 ssl mTLS server blocks); refusing Way A edit" % int(parsed.get("way_a_server_count") or 2), 0
    srv = parsed.get("edit_server")
    if not srv:
        if not parsed.get("top_servers"):
            return text, "error: no server {} block found", 0
        return text, "error: no 443 ssl mTLS server {} block with non-redirect location / found in conf file", 0
    root_lines = srv.get("editable_root_lines") or []
    if not root_lines:
        return text, "error: no non-redirect location / {} anchor found in 443 ssl mTLS server block", 0

    indent = srv.get("editable_indent") or srv.get("indent") or "    "
    newline = "\r\n" if "\r\n" in text else "\n"
    block = "%s%s%s%sinclude %s;%s%s%s" % (
        indent, BEGIN_MARKER, newline,
        indent, container_inc_path, newline,
        indent, END_MARKER,
    )

    pat = re.compile(
        r"^[ \t]*%s.*?^[ \t]*%s" % (re.escape(BEGIN_MARKER), re.escape(END_MARKER)),
        re.M | re.S,
    )
    m = pat.search(text)
    if m:
        if m.group(0) == block:
            line_no = text[:m.start()].count("\n") + 1
            return text, "unchanged", line_no
        new_text = text[:m.start()] + block + text[m.end():]
        line_no = text[:m.start()].count("\n") + 1
        return new_text, "updated", line_no

    anchor_line = root_lines[0]
    lines = text.splitlines(True)
    idx = anchor_line - 1
    before = "".join(lines[:idx])
    after = "".join(lines[idx:])
    return before + block + newline + after, "inserted", anchor_line


def remove_managed_include(text):
    """Remove managed BEGIN/END include block cleanly."""
    pat = re.compile(
        r"^[ \t]*%s.*?^[ \t]*%s\r?\n?" % (re.escape(BEGIN_MARKER), re.escape(END_MARKER)),
        re.M | re.S,
    )
    return pat.sub("", text)


def _discover_nginx_container(preferred_name):
    rc, out, _ = _run(["podman", "ps", "--format", "json"])
    if rc != 0:
        return None, []
    try:
        rows = json.loads(out or "[]")
    except Exception:  # noqa: BLE001
        return None, []
    if preferred_name:
        for r in rows:
            names = r.get("Names") or ([r.get("Name")] if r.get("Name") else [])
            if preferred_name in names:
                return r, rows
        return None, rows
    # Prefer container publishing 443 or with nginx in name/image (never our own site-portal-nginx)
    for r in rows:
        names = r.get("Names") or ([r.get("Name")] if r.get("Name") else [])
        if any(str(n) == "site-portal-nginx" for n in names):
            continue
        ports = r.get("Ports") or []
        if any(int(pt.get("host_port") or 0) == 443 or int(pt.get("container_port") or 0) == 443 for pt in ports if isinstance(pt, dict)):
            img = str(r.get("Image") or "")
            if any("nginx" in str(n).lower() for n in names) or "nginx" in img.lower():
                return r, rows
    for r in rows:
        names = r.get("Names") or ([r.get("Name")] if r.get("Name") else [])
        if any(str(n) == "site-portal-nginx" for n in names):
            continue
        if any("nginx" in str(n).lower() for n in names):
            return r, rows
    return None, rows


def _inspect_container_mounts(cname):
    rc, out, err = _run(["podman", "inspect", cname])
    if rc != 0:
        return [], _cmd_cause(["podman", "inspect", cname], rc, err, out)
    try:
        data = json.loads(out or "[]")
        info = data[0] if isinstance(data, list) and data else data
        return info.get("Mounts") or [], ""
    except Exception as e:  # noqa: BLE001
        return [], _exc_cause(e)


def _probe_http(url, ca_file="", timeout=8, send_cert=False):
    if not url:
        return 0, "no URL"
    ctx = ssl.create_default_context(cafile=ca_file if ca_file and os.path.isfile(ca_file) else None)
    if not ca_file and not os.path.isfile("/etc/pki/ca-trust/extracted/pem/tls-ca-bundle.pem"):
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE

    class _NoRedirectHandler(object):
        pass

    try:
        from urllib.request import HTTPRedirectHandler, build_opener, HTTPSHandler

        class _NR(HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None

        opener = build_opener(HTTPSHandler(context=ctx), _NR())
        req = Request(url, method="GET")
        resp = opener.open(req, timeout=int(timeout))
        return int(getattr(resp, "status", None) or resp.getcode()), ""
    except HTTPError as e:
        return int(getattr(e, "code", 0) or 0), str(e)
    except Exception as e:  # noqa: BLE001
        return 0, _exc_cause(e)


def _do_inspect(p):
    checks = []
    scope = p["scope"]
    portal_path = p["portal_path"]

    # Check if site-portal-nginx.service is already active (Way B upgrade safety)
    rc_own, out_own, _ = _run(["systemctl"] + (["--user"] if scope == "user" else []) + ["is-active", "site-portal-nginx.service"])
    own_nginx_active = (rc_own == 0 and out_own.strip() == "active")

    cinfo, _ = _discover_nginx_container(p["nginx_container"])
    cname = ""
    host_nginx = False
    if cinfo:
        names = cinfo.get("Names") or []
        cname = names[0] if names else (cinfo.get("Name") or p["nginx_container"])
        checks.append({"code": "SA-PORTAL-14", "phase": "before", "status": "pass", "blocking": False,
                       "observed": "container %s running" % cname})
    else:
        rc_hn, out_hn, _ = _run(["systemctl", "is-active", "nginx.service"])
        if rc_hn == 0 and out_hn.strip() == "active":
            host_nginx = True
            checks.append({"code": "SA-PORTAL-14", "phase": "before", "status": "pass", "blocking": False,
                           "observed": "host nginx.service active"})
        else:
            msg = "container %s not running" % p["nginx_container"] if p["nginx_container"] else "no running 443/nginx container or nginx.service"
            checks.append({"code": "SA-PORTAL-14", "phase": "before", "status": "fail", "blocking": False,
                           "what": "Existing nginx not found",
                           "fix": "start nginx, set portal_nginx_container, or use Way B/C",
                           "cause": msg,
                           "observed": msg})
            for code in ("SA-PORTAL-15", "SA-PORTAL-16", "SA-PORTAL-17", "SA-PORTAL-18", "SA-PORTAL-19"):
                checks.append({"code": code, "phase": "before", "status": "skip", "blocking": False, "observed": "skipped (no existing nginx)"})
            return {
                "changed": False, "checks": checks, "way_a_ok": False,
                "existing": {"own_nginx_active": own_nginx_active, "managed_include": False, "legacy_manual": False},
                "nginx_kind": "none", "container_name": "", "conf_path": "", "container_conf_path": "",
                "include_dir": "", "container_inc_path": "", "baseline_status": 0,
            }

    # Discover conf_path & writable directory mount
    conf_path = p["nginx_conf"]
    container_conf_path = ""
    include_dir = p["nginx_include_dir"]
    container_inc_dir = ""
    mounts = []
    if cname:
        mounts, m_err = _inspect_container_mounts(cname)
        for m in mounts:
            dst = str(m.get("Destination") or "").rstrip("/")
            src = str(m.get("Source") or "")
            if not src or not dst:
                continue
            if not conf_path and (dst in ("/etc/nginx/conf.d/default.conf", "/etc/nginx/nginx.conf") or (dst.startswith("/etc/nginx/conf.d/") and dst.endswith(".conf"))):
                if os.path.isfile(src):
                    conf_path = src
                    container_conf_path = dst
            if dst in ("/etc/nginx/conf.d", "/etc/nginx/snippets", "/etc/nginx/default.d") and os.path.isdir(src):
                if not include_dir:
                    include_dir = src
                if os.path.realpath(src) == os.path.realpath(include_dir):
                    container_inc_dir = dst
                if not conf_path:
                    for cand in ("default.conf", "stigman.conf"):
                        cp = os.path.join(src, cand)
                        if os.path.isfile(cp):
                            conf_path = cp
                            container_conf_path = dst + "/" + cand
                            break
        # Handle case where override include_dir matches a mount
        if include_dir and not container_inc_dir:
            for m in mounts:
                dst = str(m.get("Destination") or "").rstrip("/")
                src = str(m.get("Source") or "")
                if src and dst and os.path.isdir(src) and os.path.realpath(src) == os.path.realpath(include_dir):
                    container_inc_dir = dst
                    break
        if conf_path and not container_conf_path:
            for m in mounts:
                dst = str(m.get("Destination") or "").rstrip("/")
                src = str(m.get("Source") or "")
                if src and dst and os.path.realpath(conf_path) == os.path.realpath(src):
                    container_conf_path = dst
                    break
                if src and dst and os.path.isdir(src) and os.path.realpath(conf_path).startswith(os.path.realpath(src) + "/"):
                    rel = os.path.relpath(os.path.realpath(conf_path), os.path.realpath(src))
                    container_conf_path = dst + "/" + rel
                    break
    else:
        if not conf_path:
            for cand in ("/etc/nginx/conf.d/default.conf", "/etc/nginx/conf.d/stigman.conf", "/etc/nginx/nginx.conf"):
                if os.path.isfile(cand):
                    conf_path = cand
                    break
        container_conf_path = conf_path
        if not include_dir:
            for cand_dir in ("/etc/nginx/snippets", "/etc/nginx/conf.d"):
                if os.path.isdir(cand_dir):
                    include_dir = cand_dir
                    break
        container_inc_dir = include_dir

    # SA-PORTAL-16: include-path reachability & writability
    inc_ok = bool(include_dir and container_inc_dir and os.path.isdir(include_dir) and os.access(include_dir, os.W_OK))
    if not inc_ok:
        why16 = ("single-file bind mount only (%s); no mounted snippet dir in %s" % (conf_path or "none", cname)
                 if cname and not container_inc_dir
                 else "include_dir %r missing or not writable" % (include_dir,))
        checks.append({"code": "SA-PORTAL-16", "phase": "before", "status": "fail", "blocking": False,
                       "what": "Way A include dir not mounted or writable",
                       "fix": "mount a config/snippet dir in nginx or use Way B/C",
                       "cause": why16,
                       "observed": why16})
    else:
        checks.append({"code": "SA-PORTAL-16", "phase": "before", "status": "pass", "blocking": False,
                       "observed": "%s -> %s/site-portal.inc" % (include_dir, container_inc_dir)})

    # Parse conf_path if readable (plus includes and full `nginx -T` dump when needed)
    mount_map = {}
    for m in mounts:
        dst = str(m.get("Destination") or "").rstrip("/")
        src = str(m.get("Source") or "")
        if dst and src:
            mount_map[dst] = src

    container_inc_path = (container_inc_dir.rstrip("/") + "/site-portal.inc") if container_inc_dir else ""
    host_inc_path = os.path.join(include_dir, "site-portal.inc") if include_dir else ""
    managed_inc_paths = [mp for mp in (container_inc_path, host_inc_path) if mp]

    dump_cmd = ["podman", "exec", cname, "nginx", "-T"] if cname else ["nginx", "-T"]
    rc_d, out_d, _ = _run(dump_cmd)
    warning = _manual_import_warning(out_d, portal_path, cname, mount_map) if cname and rc_d == 0 else None
    if warning:
        checks.append(warning)

    parsed = None
    if not conf_path or not os.path.isfile(conf_path) or not os.access(conf_path, os.R_OK):
        checks.append({"code": "SA-PORTAL-15", "phase": "before", "status": "warn", "blocking": False,
                       "what": "Existing nginx server config unreadable",
                       "fix": "set portal_nginx_conf or keep manual proxy",
                       "cause": "conf_path=%r not readable" % (conf_path,),
                       "observed": "unreadable conf"})
        checks.append({"code": "SA-PORTAL-17", "phase": "before", "status": "skip", "blocking": False, "observed": "skipped"})
        checks.append({"code": "SA-PORTAL-18", "phase": "before", "status": "skip", "blocking": False, "observed": "skipped"})
    else:
        with open(conf_path, "r", encoding="utf-8", errors="replace") as fh:
            conf_text = fh.read()
        parsed = parse_nginx_conf(
            conf_text,
            portal_path=portal_path,
            conf_path=conf_path,
            mount_map=mount_map,
            expand_includes=True,
            managed_inc_paths=managed_inc_paths,
        )
        srv = parsed.get("target_server")
        valid_verify = VALID_SSL_VERIFY
        mtls_confirmed = bool(
            srv and srv["listen_443_ssl"] and srv["ssl_verify_client"] in valid_verify
            and srv["ssl_client_certificate"]
            and (srv["location_root_lines"] or srv["location_portal_lines"])
        )

        # If host-side include expansion left unresolved includes or mTLS/portal is unconfirmed, read `nginx -T`
        if parsed.get("unresolved_includes") or not mtls_confirmed or (not parsed.get("legacy_manual") and not parsed.get("has_managed_include")):
            if rc_d == 0 and out_d and ("server" in out_d) and ("# configuration file" in out_d or "listen" in out_d):
                dump_parsed = parse_nginx_conf(
                    out_d,
                    portal_path=portal_path,
                    expand_includes=False,
                    managed_inc_paths=managed_inc_paths,
                )
                if dump_parsed.get("target_server"):
                    dsrv = dump_parsed["target_server"]
                    parsed["target_server"] = dsrv
                    parsed["servers"] = dump_parsed.get("servers") or parsed["servers"]
                    parsed["legacy_manual"] = bool(parsed["legacy_manual"] or dump_parsed.get("legacy_manual"))
                    parsed["has_managed_include"] = bool(parsed["has_managed_include"] or dump_parsed.get("has_managed_include"))
                    parsed["foreign_conflict"] = bool(parsed["foreign_conflict"] or dump_parsed.get("foreign_conflict"))
                    parsed["has_stigman_marker"] = bool(parsed["has_stigman_marker"] or dump_parsed.get("has_stigman_marker"))
                    srv = dsrv

        mtls_confirmed = bool(
            srv and srv["listen_443_ssl"] and srv["ssl_verify_client"] in valid_verify
            and srv["ssl_client_certificate"]
            and (srv["location_root_lines"] or srv["location_portal_lines"])
        )
        if not os.access(conf_path, os.W_OK) and not parsed["legacy_manual"]:
            checks.append({"code": "SA-PORTAL-15", "phase": "before", "status": "fail", "blocking": False,
                           "what": "Existing nginx server config not writable",
                           "fix": "fix permissions on nginx conf or use Way B/C",
                           "cause": "conf_path=%r not writable (W_OK failed)" % (conf_path,),
                           "observed": "unwritable conf"})
        elif mtls_confirmed and (parsed.get("top_location_root_lines") or parsed["legacy_manual"]):
            if parsed.get("top_location_root_lines"):
                obs15 = "%s L%d (ssl_verify_client %s)" % (conf_path, parsed["top_location_root_lines"][0], srv["ssl_verify_client"])
            else:
                obs15 = "%s (mTLS confirmed in included config; ssl_verify_client %s)" % (conf_path, srv["ssl_verify_client"])
            checks.append({"code": "SA-PORTAL-15", "phase": "before", "status": "pass", "blocking": False,
                           "observed": obs15})
        elif parsed.get("way_a_ambiguous"):
            cnt = int(parsed.get("way_a_server_count") or 2)
            checks.append({"code": "SA-PORTAL-15", "phase": "before", "status": "warn", "blocking": False,
                           "what": "Ambiguous nginx TLS server blocks in %s" % os.path.basename(conf_path),
                           "fix": "set portal_nginx_conf to one server file or use Way C",
                           "cause": "%s has %d 443 ssl mTLS server {} blocks (ambiguous); Way A will not edit, use Way C" % (conf_path, cnt),
                           "observed": "ambiguous (%d 443 ssl mTLS server blocks; no Way A edit, use Way C)" % cnt})
        elif mtls_confirmed:
            checks.append({"code": "SA-PORTAL-15", "phase": "before", "status": "warn", "blocking": False,
                           "what": "TLS/mTLS server block lives in included file",
                           "fix": "set portal_nginx_conf to included TLS file or use Way C",
                           "cause": "%s has no direct 443 ssl mTLS server {} with location / (found in included config); Way A will not edit, use Way C" % conf_path,
                           "observed": "TLS server block in included file (no Way A edit; use Way C)"})
        else:
            missing_parts = []
            if not srv or not srv["listen_443_ssl"]:
                missing_parts.append("SSL listen")
            if not srv or srv["ssl_verify_client"] not in valid_verify:
                missing_parts.append("ssl_verify_client on|optional")
            if not srv or not srv["ssl_client_certificate"]:
                missing_parts.append("ssl_client_certificate")
            if not srv or (not srv["location_root_lines"] and not srv["location_portal_lines"]):
                missing_parts.append("location / or " + portal_path)
            if parsed.get("unresolved_includes"):
                missing_parts.append("unresolved include: " + ", ".join(parsed["unresolved_includes"][:3]))
            why15 = "could not confirm " + ", ".join(missing_parts)
            checks.append({"code": "SA-PORTAL-15", "phase": "before", "status": "warn", "blocking": False,
                           "what": "Existing nginx mTLS not confirmed from config",
                           "fix": "verify ssl_verify_client in included nginx files",
                           "cause": "%s: %s" % (conf_path, why15),
                           "observed": why15})

        # SA-PORTAL-17: /portal/ conflict check
        if parsed["foreign_conflict"]:
            checks.append({"code": "SA-PORTAL-17", "phase": "before", "status": "fail", "blocking": False,
                           "what": "Foreign %s block conflicts with Way A" % portal_path,
                           "fix": "remove duplicate %s block or change portal_path" % portal_path,
                           "cause": "both managed include and unmanaged %s block in %s" % (portal_path, conf_path),
                           "observed": "foreign conflict"})
        elif parsed["legacy_manual"]:
            checks.append({"code": "SA-PORTAL-17", "phase": "before", "status": "pass", "blocking": False,
                           "observed": "existing %s kept (hand-made location detected; nginx untouched)" % portal_path})
        elif parsed["has_managed_include"]:
            checks.append({"code": "SA-PORTAL-17", "phase": "before", "status": "pass", "blocking": False,
                           "observed": "managed Way A include present (idempotent)"})
        else:
            checks.append({"code": "SA-PORTAL-17", "phase": "before", "status": "pass", "blocking": False,
                           "observed": "clean (%s unused)" % portal_path})

        # SA-PORTAL-18: stigman_stack notice (advisory only)
        checks.append({"code": "SA-PORTAL-18", "phase": "before", "status": "pass", "blocking": False,
                       "observed": "stigman_stack managed header present (re-run deploy after STIG Manager deploy)"
                       if parsed["has_stigman_marker"] else "not managed by stigman_stack"})

    # SA-PORTAL-19: baseline nginx -t
    test_cmd = ["podman", "exec", cname, "nginx", "-t"] if cname else ["nginx", "-t"]
    rc_t, out_t, err_t = _run(test_cmd)
    if rc_t != 0:
        checks.append({"code": "SA-PORTAL-19", "phase": "before", "status": "fail", "blocking": False,
                       "what": "Pre-change nginx -t failed",
                       "fix": "fix existing nginx syntax error before Way A",
                       "cause": _cmd_cause(test_cmd, rc_t, err_t, out_t),
                       "observed": "baseline nginx -t failed"})
    else:
        checks.append({"code": "SA-PORTAL-19", "phase": "before", "status": "pass", "blocking": False,
                       "observed": "baseline nginx -t ok"})

    b_status = 0
    if p["baseline_url"]:
        b_status, _ = _probe_http(p["baseline_url"], ca_file=p["ca_file"], timeout=p["timeout"])

    anchor_line = 0
    if parsed and parsed.get("top_location_root_lines"):
        anchor_line = parsed["top_location_root_lines"][0]

    way_a_ok = all(c["status"] == "pass" for c in checks if c["code"] in ("SA-PORTAL-14", "SA-PORTAL-15", "SA-PORTAL-16", "SA-PORTAL-17", "SA-PORTAL-19"))
    if parsed and (parsed["legacy_manual"] or parsed.get("way_a_ambiguous") or not parsed.get("top_location_root_lines")):
        way_a_ok = False

    return {
        "changed": False,
        "checks": checks,
        "way_a_ok": way_a_ok,
        "existing": {
            "own_nginx_active": own_nginx_active,
            "managed_include": bool(parsed and parsed["has_managed_include"]),
            "legacy_manual": bool(parsed and parsed["legacy_manual"]),
        },
        "nginx_kind": "container" if cname else "host",
        "container_name": cname,
        "conf_path": conf_path,
        "container_conf_path": container_conf_path,
        "include_dir": include_dir,
        "container_inc_path": container_inc_path,
        "anchor_line": anchor_line,
        "baseline_status": b_status,
    }


def _do_rollback(conf_path, bak_path, inc_path, inc_prev_path, cname, baseline_url="", ca_file="", timeout=8,
                 proxy_inc_path="", proxy_inc_prev_path=""):
    steps = []
    restored_conf = False
    if bak_path and os.path.isfile(bak_path) and conf_path and os.path.isfile(conf_path):
        with open(bak_path, "rb") as fh:
            bak_bytes = fh.read()
        sha_file = bak_path + ".sha256"
        if os.path.isfile(sha_file):
            with open(sha_file, "r", encoding="utf-8") as sf:
                want = sf.read().split()[0]
            if _sha256_bytes(bak_bytes) != want:
                return False, {"code": "SA-PORTAL-36", "phase": "deploy", "status": "fail", "blocking": True,
                               "what": "Backup SHA-256 mismatch during rollback",
                               "fix": "run manual cp restore from %s" % bak_path,
                               "cause": "sha256 mismatch for %s" % bak_path,
                               "observed": "rollback checksum failed"}, steps
        _write_inplace(conf_path, bak_bytes)
        restored_conf = True
        steps.append("restored %s in-place (inode %d)" % (conf_path, os.stat(conf_path).st_ino))

    if inc_prev_path and os.path.isfile(inc_prev_path) and inc_path:
        with open(inc_prev_path, "rb") as fh:
            prev_bytes = fh.read()
        _write_atomic_file(inc_path, prev_bytes, 0o644)
        steps.append("restored previous %s" % inc_path)
    elif inc_path and os.path.isfile(inc_path):
        os.unlink(inc_path)
        steps.append("removed %s" % inc_path)
    if proxy_inc_prev_path and os.path.isfile(proxy_inc_prev_path) and proxy_inc_path:
        with open(proxy_inc_prev_path, "rb") as fh:
            p_prev_bytes = fh.read()
        _write_atomic_file(proxy_inc_path, p_prev_bytes, 0o644)
        steps.append("restored previous %s" % proxy_inc_path)
    elif proxy_inc_path and os.path.isfile(proxy_inc_path):
        os.unlink(proxy_inc_path)
        steps.append("removed %s" % proxy_inc_path)

    t_cmd = ["podman", "exec", cname, "nginx", "-t"] if cname else ["nginx", "-t"]
    rc_t, out_t, err_t = _run(t_cmd)
    if rc_t != 0:
        return False, {"code": "SA-PORTAL-36", "phase": "deploy", "status": "fail", "blocking": True,
                       "what": "Way A rollback nginx -t failed",
                       "fix": "restore %s manually and reload nginx" % bak_path,
                       "cause": _cmd_cause(t_cmd, rc_t, err_t, out_t),
                       "observed": "rollback nginx -t failed"}, steps

    r_cmd = ["podman", "exec", cname, "nginx", "-s", "reload"] if cname else ["systemctl", "reload", "nginx.service"]
    rc_r, out_r, err_r = _run(r_cmd)
    if rc_r != 0:
        return False, {"code": "SA-PORTAL-36", "phase": "deploy", "status": "fail", "blocking": True,
                       "what": "Way A rollback reload failed",
                       "fix": "reload %s manually" % (cname or "nginx.service"),
                       "cause": _cmd_cause(r_cmd, rc_r, err_r, out_r),
                       "observed": "rollback reload failed"}, steps

    if baseline_url:
        st, p_err = _probe_http(baseline_url, ca_file=ca_file, timeout=timeout)
        if st <= 0 or st >= 500:
            return False, {"code": "SA-PORTAL-36", "phase": "deploy", "status": "fail", "blocking": True,
                           "what": "Way A rollback / probe failed",
                           "fix": "inspect %s and STIG Manager logs" % (cname or "nginx"),
                           "cause": "GET %s returned %s (%s)" % (baseline_url, st, p_err),
                           "observed": "HTTP %s" % st}, steps

    return restored_conf, {"code": "SA-PORTAL-36", "phase": "deploy", "status": "pass", "blocking": False,
                           "observed": "; ".join(steps) + "; nginx reloaded ok"}, steps


def _do_apply(p):
    conf_path = p["conf_path"] if "conf_path" in p else p["nginx_conf"]
    include_dir = p["nginx_include_dir"]
    cname = p["nginx_container"]
    c_conf = p["container_conf_path"] or conf_path
    c_inc = p["container_inc_path"] or (include_dir.rstrip("/") + "/site-portal.inc")
    inc_path = os.path.join(include_dir, "site-portal.inc")
    proxy_content = p.get("proxy_secret_inc_content") or ""
    proxy_inc_path = os.path.join(include_dir, "site-portal-proxy.inc") if proxy_content else ""
    bak_dir = p["backup_dir"]
    bak_path = os.path.join(bak_dir, "nginx.conf.bak")
    inc_prev = os.path.join(bak_dir, "site-portal.inc.prev")
    proxy_inc_prev = os.path.join(bak_dir, "site-portal-proxy.inc.prev")

    if not conf_path or not os.path.isfile(conf_path) or not include_dir or not os.path.isdir(include_dir):
        return {"failed": True, "msg": "SA-PORTAL-33: missing nginx conf or include dir", "checks": [
            {"code": "SA-PORTAL-33", "phase": "deploy", "status": "fail", "blocking": True,
             "what": "Way A target paths invalid", "fix": "verify nginx_conf and include_dir",
             "cause": "conf=%r inc_dir=%r" % (conf_path, include_dir)}]}

    inode_before = os.stat(conf_path).st_ino
    with open(conf_path, "r", encoding="utf-8") as fh:
        orig_text = fh.read()
    sha_before = _sha256_bytes(orig_text.encode("utf-8"))

    new_text, ins_state, anchor_line = insert_or_update_include(orig_text, c_inc, portal_path=p["portal_path"])
    if ins_state.startswith("error:"):
        return {"changed": False, "way_a_ok": False, "rolled_back": False, "checks": [
            {"code": "SA-PORTAL-33", "phase": "deploy", "status": "fail", "blocking": True,
             "what": "Way A could not locate anchor", "fix": "check location / in %s" % conf_path,
             "cause": ins_state}]}

    inc_existed = os.path.isfile(inc_path)
    inc_same = False
    if inc_existed:
        with open(inc_path, "r", encoding="utf-8") as fh:
            inc_same = fh.read() == p["inc_content"]
    proxy_inc_existed = bool(proxy_inc_path) and os.path.isfile(proxy_inc_path)
    proxy_inc_same = not proxy_content
    if proxy_inc_existed:
        with open(proxy_inc_path, "r", encoding="utf-8") as fh:
            proxy_inc_same = fh.read() == proxy_content
    if ins_state == "unchanged" and inc_same and proxy_inc_same:
        # Idempotent second run: verify nginx -t cleanly without modifying any files
        t_cmd = ["podman", "exec", cname, "nginx", "-t"] if cname else ["nginx", "-t"]
        rc_t, out_t, err_t = _run(t_cmd)
        if rc_t != 0:
            return {"changed": False, "rolled_back": False, "way_a_ok": False, "checks": [
                {"code": "SA-PORTAL-34", "phase": "deploy", "status": "fail", "blocking": True,
                 "what": "Way A nginx -t failed", "fix": "fix label or use B",
                 "cause": _cmd_cause(t_cmd, rc_t, err_t, out_t)}]}
        return {
            "changed": False, "way_a_ok": True, "rolled_back": False,
            "inode": inode_before, "sha256_before": sha_before, "sha256_after": sha_before,
            "anchor_line": anchor_line, "backup_path": "", "inc_path": inc_path,
            "checks": [
                {"code": "SA-PORTAL-33", "phase": "deploy", "status": "pass", "blocking": True,
                 "observed": "unchanged (inode %d, L%d)" % (inode_before, anchor_line)},
                {"code": "SA-PORTAL-34", "phase": "deploy", "status": "pass", "blocking": True,
                 "observed": "nginx -t ok"},
                {"code": "SA-PORTAL-35", "phase": "deploy", "status": "pass", "blocking": True,
                 "observed": "unchanged (no reload needed)"},
                {"code": "SA-PORTAL-36", "phase": "deploy", "status": "skip", "blocking": False,
                 "observed": "skipped (Way A succeeded)"},
            ],
        }

    # Precheck write permissions before creating backups or modifying files
    if (ins_state != "unchanged" and not os.access(conf_path, os.W_OK)) or ((not inc_same or not proxy_inc_same) and not os.access(include_dir, os.W_OK)):
        return {"changed": False, "way_a_ok": False, "rolled_back": False, "checks": [
            {"code": "SA-PORTAL-33", "phase": "deploy", "status": "fail", "blocking": True,
             "what": "Way A target path not writable", "fix": "fix permissions or use Way B/C",
             "cause": "W_OK failed (conf=%s inc_dir=%s)" % (os.access(conf_path, os.W_OK), os.access(include_dir, os.W_OK))}]}

    # Back up original nginx.conf and previous site-portal.inc outside conf.d BEFORE editing
    try:
        bak_sha = _copy_backup_verified(conf_path, bak_path)
        if inc_existed:
            _copy_backup_verified(inc_path, inc_prev)
        if proxy_inc_existed:
            _copy_backup_verified(proxy_inc_path, proxy_inc_prev)
    except Exception as e:  # noqa: BLE001
        return {"changed": False, "way_a_ok": False, "rolled_back": False, "checks": [
            {"code": "SA-PORTAL-33", "phase": "deploy", "status": "fail", "blocking": True,
             "what": "Way A backup failed", "fix": "verify portal_backup_dir permissions or use B/C",
             "cause": _exc_cause(e)}]}

    # Write site-portal.inc atomically and update nginx.conf in-place (preserving inode!) with rollback on error
    rb_proxy_prev = proxy_inc_prev if proxy_inc_existed else ""
    try:
        if not proxy_inc_same and proxy_inc_path:
            _write_atomic_file(proxy_inc_path, proxy_content.encode("utf-8"), 0o644)
        if not inc_same:
            _write_atomic_file(inc_path, p["inc_content"].encode("utf-8"), 0o644)
        if ins_state != "unchanged":
            _write_inplace(conf_path, new_text.encode("utf-8"))
    except Exception as e:  # noqa: BLE001
        try:
            rb_ok, rb_chk, rb_steps = _do_rollback(conf_path, bak_path, inc_path, inc_prev if inc_existed else "", cname, p["baseline_url"], p["ca_file"], p["timeout"], proxy_inc_path, rb_proxy_prev)
        except Exception as rb_exc:  # noqa: BLE001
            rb_ok = False
            rb_steps = []
            rb_chk = {"code": "SA-PORTAL-36", "phase": "deploy", "status": "fail", "blocking": True,
                      "what": "Way A rollback failed after write error",
                      "fix": "restore %s manually and reload nginx" % bak_path,
                      "cause": _exc_cause(rb_exc),
                      "observed": "rollback failed"}
        return {"changed": False, "way_a_ok": False, "rolled_back": rb_ok, "backup_path": bak_path, "rollback_steps": rb_steps,
                "inode": os.stat(conf_path).st_ino, "sha256_before": sha_before, "sha256_after": _sha256_file(conf_path),
                "checks": [{"code": "SA-PORTAL-33", "phase": "deploy", "status": "fail", "blocking": True,
                            "what": "Way A write failed", "fix": "verify permissions/disk or use B/C",
                            "cause": _exc_cause(e)}, rb_chk]}

    inode_after = os.stat(conf_path).st_ino
    sha_after = _sha256_file(conf_path)
    checks = []

    # SA-PORTAL-33: verify container visibility & inode preservation
    if inode_after != inode_before:
        rb_ok, rb_chk, rb_steps = _do_rollback(conf_path, bak_path, inc_path, inc_prev if inc_existed else "", cname, p["baseline_url"], p["ca_file"], p["timeout"], proxy_inc_path, rb_proxy_prev)
        return {"changed": False, "way_a_ok": False, "rolled_back": rb_ok, "backup_path": bak_path, "rollback_steps": rb_steps,
                "checks": [{"code": "SA-PORTAL-33", "phase": "deploy", "status": "fail", "blocking": True,
                            "what": "Way A inode changed unexpectedly", "fix": "use in-place edit or Way B/C",
                            "cause": "inode %d -> %d on %s" % (inode_before, inode_after, conf_path)}, rb_chk]}

    if cname:
        vis_cmd = ["podman", "exec", cname, "/bin/sh", "-c",
                   'grep -Fq "site-portal.inc" "$1" && test -r "$2"', "_", c_conf, c_inc]
        rc_v, out_v, err_v = _run(vis_cmd)
        if rc_v != 0:
            rb_ok, rb_chk, rb_steps = _do_rollback(conf_path, bak_path, inc_path, inc_prev if inc_existed else "", cname, p["baseline_url"], p["ca_file"], p["timeout"], proxy_inc_path, rb_proxy_prev)
            return {"changed": False, "way_a_ok": False, "rolled_back": rb_ok, "backup_path": bak_path, "rollback_steps": rb_steps,
                    "checks": [{"code": "SA-PORTAL-33", "phase": "deploy", "status": "fail", "blocking": True,
                                "what": "Way A include not visible inside %s" % cname, "fix": "verify mount/label or use B/C",
                                "cause": _cmd_cause(vis_cmd, rc_v, err_v, out_v)}, rb_chk]}

    checks.append({"code": "SA-PORTAL-33", "phase": "deploy", "status": "pass", "blocking": True,
                   "observed": "%s at L%d (inode %d kept, bak sha256:%s)" % (conf_path, anchor_line, inode_after, bak_sha[:8])})

    # SA-PORTAL-34: nginx -t
    t_cmd = ["podman", "exec", cname, "nginx", "-t"] if cname else ["nginx", "-t"]
    rc_t, out_t, err_t = _run(t_cmd)
    if rc_t != 0:
        rb_ok, rb_chk, rb_steps = _do_rollback(conf_path, bak_path, inc_path, inc_prev if inc_existed else "", cname, p["baseline_url"], p["ca_file"], p["timeout"], proxy_inc_path, rb_proxy_prev)
        return {"changed": False, "way_a_ok": False, "rolled_back": rb_ok, "backup_path": bak_path, "rollback_steps": rb_steps,
                "inode": os.stat(conf_path).st_ino, "sha256_before": sha_before, "sha256_after": _sha256_file(conf_path),
                "checks": checks + [{"code": "SA-PORTAL-34", "phase": "deploy", "status": "fail", "blocking": True,
                                     "what": "Way A nginx -t failed", "fix": "fix label or use B",
                                     "cause": _cmd_cause(t_cmd, rc_t, err_t, out_t)}, rb_chk]}

    checks.append({"code": "SA-PORTAL-34", "phase": "deploy", "status": "pass", "blocking": True, "observed": "nginx -t ok"})

    # SA-PORTAL-35: nginx -s reload & baseline parity
    r_cmd = ["podman", "exec", cname, "nginx", "-s", "reload"] if cname else ["systemctl", "reload", "nginx.service"]
    rc_r, out_r, err_r = _run(r_cmd)
    if rc_r != 0:
        rb_ok, rb_chk, rb_steps = _do_rollback(conf_path, bak_path, inc_path, inc_prev if inc_existed else "", cname, p["baseline_url"], p["ca_file"], p["timeout"], proxy_inc_path, rb_proxy_prev)
        return {"changed": False, "way_a_ok": False, "rolled_back": rb_ok, "backup_path": bak_path, "rollback_steps": rb_steps,
                "inode": os.stat(conf_path).st_ino, "sha256_before": sha_before, "sha256_after": _sha256_file(conf_path),
                "checks": checks + [{"code": "SA-PORTAL-35", "phase": "deploy", "status": "fail", "blocking": True,
                                     "what": "Way A nginx reload failed", "fix": "inspect nginx logs or use B/C",
                                     "cause": _cmd_cause(r_cmd, rc_r, err_r, out_r)}, rb_chk]}

    if p["baseline_url"]:
        st, p_err = _probe_http(p["baseline_url"], ca_file=p["ca_file"], timeout=p["timeout"])
        want = int(p["baseline_status"] or 200)
        if st <= 0 or st >= 500 or (want and st != want):
            rb_ok, rb_chk, rb_steps = _do_rollback(conf_path, bak_path, inc_path, inc_prev if inc_existed else "", cname, p["baseline_url"], p["ca_file"], p["timeout"], proxy_inc_path, rb_proxy_prev)
            return {"changed": False, "way_a_ok": False, "rolled_back": rb_ok, "backup_path": bak_path, "rollback_steps": rb_steps,
                    "inode": os.stat(conf_path).st_ino, "sha256_before": sha_before, "sha256_after": _sha256_file(conf_path),
                    "checks": checks + [{"code": "SA-PORTAL-35", "phase": "deploy", "status": "fail", "blocking": True,
                                         "what": "STIG Manager / changed after reload", "fix": "use B/C",
                                         "cause": "GET %s returned HTTP %s (expected %s): %s" % (p["baseline_url"], st, want, p_err)}, rb_chk]}

    checks.append({"code": "SA-PORTAL-35", "phase": "deploy", "status": "pass", "blocking": True,
                   "observed": "nginx reloaded; baseline / ok"})
    checks.append({"code": "SA-PORTAL-36", "phase": "deploy", "status": "skip", "blocking": False,
                   "observed": "skipped (Way A succeeded)"})

    return {
        "changed": True,
        "way_a_ok": True,
        "rolled_back": False,
        "inode": inode_after,
        "sha256_before": sha_before,
        "sha256_after": sha_after,
        "bak_sha256": bak_sha,
        "anchor_line": anchor_line,
        "backup_path": bak_path,
        "inc_path": inc_path,
        "checks": checks,
    }


def _build_app_probe_script(check_wall=True, default_path=""):
    """Return a multi-line Python probe script for SA-PORTAL-48."""
    paths = ["/static/portal.css", "/reports/"]
    if check_wall:
        paths.append("/wall")
    default_prefix = "/" + str(default_path or "").strip("/")
    if default_prefix == "/":
        default_prefix = ""
    lines = [
        "import json",
        "import os",
        "import sys",
        "import urllib.error",
        "import urllib.parse",
        "import urllib.request",
        "",
        "raw = {}",
        "settings_path = os.environ.get('PORTAL_SETTINGS') or '/etc/site-portal/settings.json'",
        "try:",
        "    with open(settings_path, encoding='utf-8') as fh:",
        "        loaded = json.load(fh)",
        "        if isinstance(loaded, dict):",
        "            raw = loaded",
        "except Exception:",
        "    pass",
        "",
        "listen = str(os.environ.get('PORTAL_LISTEN') or raw.get('PORTAL_LISTEN') or '0.0.0.0:8080').strip()",
        "host, sep, port = listen.rpartition(':')",
        "if not sep or not port.isdigit():",
        "    host, port = '127.0.0.1', '8080'",
        "elif host in ('', '0.0.0.0', '::', '[::]'):",
        "    host = '127.0.0.1'",
        "elif ':' in host and not (host.startswith('[') and host.endswith(']')):",
        "    host = '[%s]' % host",
        "base = 'http://%s:%s' % (host, port)",
        "",
        "raw_prefix = os.environ.get('PORTAL_PATH') or raw.get('PORTAL_PATH') or %r" % default_prefix,
        "prefix = '/' + str(raw_prefix or '').strip('/')",
        "if prefix == '/':",
        "    prefix = ''",
        "",
        "hdrs = {",
        "    'X-SSL-Client-Verify': 'SUCCESS',",
        "    'X-SSL-Client-S-DN': 'CN=TEST.CHECK.0000000001',",
        "}",
        "proxy_secret = os.environ.get('PORTAL_PROXY_SECRET', '').strip()",
        "if proxy_secret:",
        "    hdrs['X-Portal-Proxy-Secret'] = proxy_secret",
        "paths = %r" % paths,
        "out = []",
        "errs = []",
        "",
        "class NoFollow(urllib.request.HTTPRedirectHandler):",
        "    def redirect_request(self, *args, **kwargs):",
        "        return None",
        "",
        "no_follow = urllib.request.build_opener(NoFollow)",
        "",
        "def fetch(url, follow=True):",
        "    req = urllib.request.Request(url, headers=hdrs)",
        "    try:",
        "        with (urllib.request.urlopen(req, timeout=5) if follow else no_follow.open(req, timeout=5)) as resp:",
        "            return resp.status",
        "    except urllib.error.HTTPError as exc:",
        "        # 1.157.0: /wall answers 302 to <portal_path>ops - a path only the proxy maps; on the app's own port it is",
        "        # unknown (404 page). The redirect itself to .../ops is the wall route working: not followed, counted as it is.",
        "        if not follow and exc.code in (301, 302, 303, 307, 308):",
        "            loc = urllib.parse.urlsplit(exc.headers.get('Location') or '').path",
        "            return exc.code if loc.rstrip('/').endswith('/ops') else 'redirect:%s' % loc[:80]",
        "        return exc.code",
        "",
        "for u in paths:",
        "    try:",
        "        code = fetch(base + u, follow=(u != '/wall'))",
        "        if code == 404 and prefix and not u.startswith(prefix + '/'):",
        "            alt = fetch(base + prefix + u, follow=(u != '/wall'))",
        "            if alt != 404:",
        "                code = alt",
        "        out.append('%s=%s' % (u, code))",
        "    except Exception as exc:",
        "        errs.append('%s%s: %s' % (base, u, exc))",
        "        out.append('%s=ERR' % u)",
        "",
        "print(','.join(out))",
        "if errs:",
        "    sys.stderr.write('; '.join(errs) + '\\n')",
        "    sys.exit(1)",
    ]
    return "\n".join(lines) + "\n"


def _do_probe_after(p):
    checks = []
    pub = str(p["public_url"] or "").rstrip("/")
    ca = p["ca_file"]
    timeout = p["timeout"]
    way = str(p["way_used"] or "A").upper()

    # SA-PORTAL-41: URL over TLS with server trust (/portal -> 301 or 200/400/403 from proxy)
    if pub:
        bare = pub
        st_redir, err_r = _probe_http(bare, ca_file=ca, timeout=timeout)
        if st_redir in (301, 302, 200):
            checks.append({"code": "SA-PORTAL-41", "phase": "after", "status": "pass", "blocking": True,
                           "observed": "%s -> HTTP %d" % (bare, st_redir)})
        elif st_redir in (400, 403):
            # Some nginx configs enforce ssl_verify_client before location = /portal redirect
            checks.append({"code": "SA-PORTAL-41", "phase": "after", "status": "pass", "blocking": True,
                           "observed": "%s TLS answered HTTP %d (mTLS handshake active)" % (bare, st_redir)})
        else:
            checks.append({"code": "SA-PORTAL-41", "phase": "after", "status": "fail", "blocking": True,
                           "what": "Portal URL %s did not answer over TLS" % bare,
                           "fix": "check proxy wiring, DNS, and server CA trust",
                           "cause": "GET %s -> HTTP %d (%s)" % (bare, st_redir, err_r),
                           "observed": "HTTP %d" % st_redir})

        # SA-PORTAL-42: Card login path (request without client cert MUST be refused 400/403 or TLS alert, never 200)
        st_nocert, err_nc = _probe_http(pub + "/", ca_file=ca, timeout=timeout)
        if st_nocert in (400, 403) or (st_nocert == 0 and "handshake" in err_nc.lower()):
            checks.append({"code": "SA-PORTAL-42", "phase": "after", "status": "pass", "blocking": True,
                           "observed": "mTLS enforced (no-cert HTTPS -> %s)" % (st_nocert or "TLS alert")})
        elif st_nocert == 200:
            checks.append({"code": "SA-PORTAL-42", "phase": "after", "status": "fail", "blocking": True,
                           "what": "Portal answered 200 without client cert",
                           "fix": "set ssl_verify_client on in nginx server block",
                           "cause": "GET %s/ without client cert returned HTTP 200" % pub,
                           "observed": "no-cert HTTP 200"})
        else:
            checks.append({"code": "SA-PORTAL-42", "phase": "after", "status": "fail", "blocking": True,
                           "what": "Card login mTLS probe failed",
                           "fix": "verify nginx ssl_verify_client and portal TLS",
                           "cause": "GET %s/ -> HTTP %d (%s)" % (pub, st_nocert, err_nc),
                           "observed": "HTTP %d" % st_nocert})
    else:
        checks.append({"code": "SA-PORTAL-41", "phase": "after", "status": "skip", "blocking": True, "observed": "portal_public_url empty"})
        checks.append({"code": "SA-PORTAL-42", "phase": "after", "status": "skip", "blocking": True, "observed": "portal_public_url empty"})

    # SA-PORTAL-43: STIG Manager / parity
    if way in ("A", "C") and p["check_stigman"] and p["baseline_url"]:
        st_root, err_root = _probe_http(p["baseline_url"], ca_file=ca, timeout=timeout)
        want = int(p["baseline_status"] or 200)
        if st_root > 0 and st_root < 500 and (not p["baseline_status"] or st_root == want):
            checks.append({"code": "SA-PORTAL-43", "phase": "after", "status": "pass", "blocking": True,
                           "observed": "STIG / HTTP %d" % st_root})
        else:
            checks.append({"code": "SA-PORTAL-43", "phase": "after", "status": "fail", "blocking": True,
                           "what": "STIG Manager / failed parity check",
                           "fix": "ensure location /portal/ sits cleanly above location /",
                           "cause": "GET %s -> HTTP %d (expected %d): %s" % (p["baseline_url"], st_root, want, err_root),
                           "observed": "HTTP %d" % st_root})
    else:
        checks.append({"code": "SA-PORTAL-43", "phase": "after", "status": "skip", "blocking": True,
                       "observed": "Way B standalone or no baseline URL"})

    # SA-PORTAL-48: wall + reports + static load inside site-portal-app
    app = p["app_container"] or "site-portal-app"
    check_wall = bool(p["check_wall"])
    py_probe = _build_app_probe_script(check_wall=check_wall, default_path=p.get("portal_path", ""))
    cmd48 = [
        "podman", "exec", app, "/bin/sh", "-c",
        'for p in python3.13 python3.12 python3.11 python3.10 python3.9 python3.8 python3; do '
        'command -v "$p" >/dev/null 2>&1 && exec "$p" -c "$1"; done; exit 1',
        "_", py_probe,
    ]
    rc48, out48, err48 = _run(cmd48)
    tokens48 = set(t.strip() for t in out48.strip().split(",") if t.strip())
    wall_ok = (not check_wall) or ("/wall=200" in tokens48) or ("/wall=302" in tokens48)   # 1.157.0: 302 to .../ops
    if rc48 == 0 and "/static/portal.css=200" in tokens48 and "/reports/=200" in tokens48 and wall_ok:
        checks.append({"code": "SA-PORTAL-48", "phase": "after", "status": "pass", "blocking": True,
                       "observed": out48.strip()})
    else:
        checks.append({"code": "SA-PORTAL-48", "phase": "after", "status": "fail", "blocking": True,
                       "what": "Static, reports, or wall check failed",
                       "fix": "check portal_reports_dir, SELinux :z, and app logs",
                       "cause": _cmd_cause(["podman", "exec", app, "probe"], rc48, err48, out48),
                       "observed": out48.strip() or "probe failed"})

    return {"changed": False, "checks": checks}


def main():
    spec = dict(
        mode=dict(type="str", required=True, choices=["inspect", "apply", "rollback", "probe_after"]),
        scope=dict(type="str", default="system"),
        nginx_container=dict(type="str", default=""),
        nginx_conf=dict(type="str", default=""),
        nginx_include_dir=dict(type="str", default=""),
        portal_path=dict(type="str", default="/portal/"),
        baseline_url=dict(type="str", default=""),
        backup_dir=dict(type="str", default=""),
        inc_content=dict(type="str", default=""),
        proxy_secret_inc_content=dict(type="str", default="", no_log=True),
        container_conf_path=dict(type="str", default=""),
        container_inc_path=dict(type="str", default=""),
        public_url=dict(type="str", default=""),
        ca_file=dict(type="str", default=""),
        app_container=dict(type="str", default="site-portal-app"),
        check_wall=dict(type="bool", default=True),
        check_stigman=dict(type="bool", default=True),
        baseline_status=dict(type="int", default=0),
        way_used=dict(type="str", default="A"),
        timeout=dict(type="int", default=8),
    )
    module = AnsibleModule(argument_spec=spec, supports_check_mode=True)
    p = module.params
    mode = p["mode"]

    if mode == "inspect":
        module.exit_json(**_do_inspect(p))
    elif mode == "apply":
        if module.check_mode:
            module.exit_json(changed=False, checks=[])
        res = _do_apply(p)
        if res.get("failed"):
            module.fail_json(**res)
        module.exit_json(**res)
    elif mode == "rollback":
        inc_path = os.path.join(p["nginx_include_dir"], "site-portal.inc") if p["nginx_include_dir"] else ""
        bak_path = os.path.join(p["backup_dir"], "nginx.conf.bak") if p["backup_dir"] else ""
        inc_prev = os.path.join(p["backup_dir"], "site-portal.inc.prev") if p["backup_dir"] else ""
        ok, chk, steps = _do_rollback(p["nginx_conf"], bak_path, inc_path, inc_prev, p["nginx_container"], p["baseline_url"], p["ca_file"], p["timeout"])
        module.exit_json(changed=ok, rolled_back=ok, checks=[chk], rollback_steps=steps)
    elif mode == "probe_after":
        module.exit_json(**_do_probe_after(p))


if __name__ == "__main__":
    main()
