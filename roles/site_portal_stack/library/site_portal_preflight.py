#!/usr/bin/python
# -*- coding: utf-8 -*-
"""1.143.0: Read-only preflight verification module for Site portal (SA-PORTAL-01..08, 11..13, 24, 25).
Python 3.6+ safe; standard library + AnsibleModule only.
"""
from __future__ import absolute_import, division, print_function
__metaclass__ = type

DOCUMENTATION = r'''
module: site_portal_preflight
short_description: Read-only preflight checks for Site portal deploy and check
options:
  scope: {type: str, default: system}
  portal_image: {type: str, default: ''}
  portal_nginx_image: {type: str, default: ''}
  pull_images: {type: bool, default: false}
  config_dir: {type: str, default: /etc/site-portal}
  backup_dir: {type: str, default: /var/backups/site-portal}
  quadlet_dir: {type: str, default: /etc/containers/systemd}
  min_free_mb: {type: int, default: 512}
  trust_host_cas: {type: bool, default: true}
  reports_dir: {type: str, default: /srv/reports}
  reports_mount: {type: str, default: 'ro,z'}
  logo_path: {type: str, default: ''}
  logo_dest_path: {type: str, default: ''}
  logo_src_valid: {type: bool, default: false}
  logo_src_observed: {type: str, default: ''}
  logo_src_error: {type: str, default: ''}
  logo_search_dirs: {type: list, elements: str, default: []}
  portal_network: {type: str, default: ''}
  portal_port: {type: int, default: 443}
  aap_url: {type: str, default: ''}
  aap_token: {type: str, default: '', no_log: true}
  aap_validate_certs: {type: bool, default: true}
  aap_timeout: {type: int, default: 10}
  check_aap: {type: bool, default: true}
  check_nginx_image: {type: bool, default: true}
author: site-automation (1.143.0)
'''

import getpass
import json
import os
import re
import socket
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

_SECRET_RE = (
    (re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9._~+/=-]{4,}"), r"\1<REDACTED>"),
    (re.compile(r"(?i)\b(bind_pw|password|passwd|oauth_token|token|secret)\s*([=:])\s*([^\s,;\")'\]]+)"),
     r"\1\2<REDACTED>"),
)


def _redact(text):
    s = str(text or "")
    for pat, repl in _SECRET_RE:
        s = pat.sub(repl, s)
    return " ".join(s.splitlines()).strip()


def _exc_cause(exc):
    tb = traceback.extract_tb(sys.exc_info()[2])
    loc = ""
    if tb:
        last = tb[-1]
        loc = " %s:%d" % (os.path.basename(last.filename), last.lineno)
    msg = _redact(str(exc)) or exc.__class__.__name__
    return "%s: %s%s" % (exc.__class__.__name__, msg[:180], loc)


def _cmd_cause(cmd, rc, stderr, stdout=""):
    tail = _redact((stderr or "").strip() or (stdout or "").strip())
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


def _parse_version_tuple(v):
    nums = [int(x) for x in re.findall(r"\d+", str(v or ""))[:3]]
    while len(nums) < 2:
        nums.append(0)
    return tuple(nums)


def _check_os_podman(scope):
    rc, out, err = _run(["podman", "version", "--format", "{{.Client.Version}}"])
    if rc != 0:
        return {"code": "SA-PORTAL-01", "phase": "before", "status": "fail", "blocking": True,
                "what": "Podman not found or unusable",
                "fix": "install Podman >= 4.4 on RHEL 8.8+/9.2+",
                "cause": _cmd_cause(["podman", "version"], rc, err, out),
                "observed": "podman missing"}
    ver = out.strip()
    if _parse_version_tuple(ver) < (4, 4):
        return {"code": "SA-PORTAL-01", "phase": "before", "status": "fail", "blocking": True,
                "what": "Podman %s lacks Quadlet (< 4.4)" % ver,
                "fix": "upgrade to RHEL 8.8+/9.2+ with Podman >= 4.4",
                "cause": "podman client version %s < 4.4" % ver,
                "observed": "podman " + ver}
    if scope == "user":
        user = getpass.getuser()
        rc_l, out_l, err_l = _run(["loginctl", "show-user", user, "-p", "Linger", "--value"])
        if rc_l == 0 and out_l.strip().lower() not in ("yes", "true", "1"):
            return {"code": "SA-PORTAL-01", "phase": "before", "status": "fail", "blocking": True,
                    "what": "Rootless linger disabled for %s" % user,
                    "fix": "run loginctl enable-linger %s" % user,
                    "cause": "loginctl show-user %s Linger=%s" % (user, out_l.strip() or "no"),
                    "observed": "podman %s; linger=%s" % (ver, out_l.strip())}
    return {"code": "SA-PORTAL-01", "phase": "before", "status": "pass", "blocking": True,
            "observed": "podman %s (%s)" % (ver, scope)}


def _check_systemd_quadlet(scope, quadlet_dir):
    cmd = ["systemctl"] + (["--user"] if scope == "user" else []) + ["is-system-running"]
    rc, out, err = _run(cmd)
    state = (out or "").strip().lower()
    # Only running/degraded/starting confirm an active systemd manager; rc=1 with empty stdout is failure
    if state not in ("running", "degraded", "starting"):
        return {"code": "SA-PORTAL-02", "phase": "before", "status": "fail", "blocking": True,
                "what": "Systemd manager unreachable",
                "fix": "ensure systemd session and become/user bus work",
                "cause": _cmd_cause(cmd, rc, err, out),
                "observed": state or "systemd unreachable"}
    # Check quadlet_dir or nearest existing parent is writable
    probe = quadlet_dir
    while probe and not os.path.exists(probe):
        parent = os.path.dirname(probe)
        if parent == probe:
            break
        probe = parent
    if not probe or not os.access(probe, os.W_OK):
        return {"code": "SA-PORTAL-02", "phase": "before", "status": "fail", "blocking": True,
                "what": "Quadlet dir not writable (%s)" % quadlet_dir,
                "fix": "run with sudo/become or fix permissions on %s" % quadlet_dir,
                "cause": "os.access(%r, W_OK) returned False" % probe,
                "observed": "unwritable " + str(probe)}
    return {"code": "SA-PORTAL-02", "phase": "before", "status": "pass", "blocking": True,
            "observed": "systemd=%s, quadlet=%s writable" % (state or "ok", quadlet_dir)}


def _check_image(code, var_name, image, pull_images, blocking):
    if not image:
        return {"code": code, "phase": "before", "status": "fail", "blocking": blocking,
                "what": "%s is empty" % var_name,
                "fix": "set %s to loaded container image" % var_name,
                "cause": "%s is empty" % var_name,
                "observed": "empty"}
    cmd = ["podman", "image", "exists", image]
    rc, out, err = _run(cmd)
    if rc == 0:
        return {"code": code, "phase": "before", "status": "pass", "blocking": blocking,
                "observed": "%s present locally" % image}
    if pull_images:
        return {"code": code, "phase": "before", "status": "pass", "blocking": blocking,
                "observed": "%s not local yet (portal_pull_images=true)" % image}
    return {"code": code, "phase": "before", "status": "fail", "blocking": blocking,
            "what": "%s missing locally" % var_name,
            "fix": "podman load %s or set portal_pull_images: true" % var_name,
            "cause": _cmd_cause(cmd, rc, err or "image not known", out),
            "observed": "missing " + image}


def _check_disk(paths, min_free_mb):
    short = []
    seen = []
    for p in paths:
        if not p:
            continue
        cur = p
        while cur and not os.path.exists(cur):
            nxt = os.path.dirname(cur)
            if nxt == cur:
                break
            cur = nxt
        if not cur or not os.path.exists(cur):
            continue
        try:
            st = os.statvfs(cur)
            free_mb = int((st.f_bavail * st.f_frsize) // (1024 * 1024))
            free_inodes = int(st.f_favail)
            seen.append("%s:%dMiB" % (cur, free_mb))
            if free_mb < min_free_mb or (st.f_files > 0 and free_inodes < 500):
                short.append("%s has %d MiB / %d inodes free (need >= %d MiB)" % (cur, free_mb, free_inodes, min_free_mb))
        except Exception as e:  # noqa: BLE001
            short.append("%s: %s" % (cur, _exc_cause(e)))
    if short:
        return {"code": "SA-PORTAL-05", "phase": "before", "status": "fail", "blocking": True,
                "what": "Low disk space or inodes",
                "fix": "free space or extend LV (>= %d MiB)" % min_free_mb,
                "cause": "; ".join(short),
                "observed": "; ".join(short)}
    return {"code": "SA-PORTAL-05", "phase": "before", "status": "pass", "blocking": True,
            "observed": ", ".join(seen) or "ok"}


def _check_ca_selinux(trust_host_cas):
    rc_se, out_se, _ = _run(["getenforce"])
    se_mode = out_se.strip() if rc_se == 0 else "unknown"
    if not trust_host_cas:
        return {"code": "SA-PORTAL-06", "phase": "before", "status": "skip", "blocking": True,
                "observed": "portal_trust_host_cas=false (SELinux=%s)" % se_mode}, se_mode
    bundle = "/etc/pki/ca-trust/extracted/pem/tls-ca-bundle.pem"
    if not os.path.isfile(bundle) or os.path.getsize(bundle) == 0:
        return {"code": "SA-PORTAL-06", "phase": "before", "status": "fail", "blocking": True,
                "what": "Host CA trust bundle missing",
                "fix": "place CAs in /etc/pki/ca-trust/source/anchors and run update-ca-trust extract",
                "cause": "%s missing or empty (SELinux=%s)" % (bundle, se_mode),
                "observed": "missing " + bundle}, se_mode
    return {"code": "SA-PORTAL-06", "phase": "before", "status": "pass", "blocking": True,
            "observed": "CA bundle ok (%d bytes); SELinux=%s" % (os.path.getsize(bundle), se_mode)}, se_mode


def _check_reports(reports_dir, reports_mount, se_mode):
    if not reports_dir or not os.path.isabs(reports_dir) or not os.path.isdir(reports_dir):
        c7 = {"code": "SA-PORTAL-07", "phase": "before", "status": "fail", "blocking": True,
              "what": "Report folder missing",
              "fix": "create %s or update portal_reports_dir" % (reports_dir or "/srv/reports"),
              "cause": "%r is not an existing directory" % (reports_dir,),
              "observed": "missing " + str(reports_dir)}
        c8 = {"code": "SA-PORTAL-08", "phase": "before", "status": "skip", "blocking": True,
              "observed": "skipped (report dir missing)"}
        return c7, c8
    if not os.access(reports_dir, os.R_OK):
        c7 = {"code": "SA-PORTAL-07", "phase": "before", "status": "fail", "blocking": True,
              "what": "Report folder unreadable",
              "fix": "fix permissions on %s" % reports_dir,
              "cause": "os.access(%r, R_OK) returned False" % reports_dir,
              "observed": "unreadable"}
    else:
        c7 = {"code": "SA-PORTAL-07", "phase": "before", "status": "pass", "blocking": True,
              "observed": "%s readable dir" % reports_dir}

    mount_opts = [tok.strip().lstrip(":") for tok in str(reports_mount or "").lower().split(",")]
    if se_mode.lower() not in ("enforcing", "permissive") or "z" not in mount_opts:
        return c7, {"code": "SA-PORTAL-08", "phase": "before", "status": "skip", "blocking": True,
                    "observed": "SELinux=%s mount=%s" % (se_mode, reports_mount)}

    rc, out, err = _run(["ls", "-dZ", reports_dir])
    if rc == 0:
        # Private :Z MCS categories look like system_u:object_r:container_file_t:s0:c123,c456
        m = re.search(r":s0:(c\d+,c\d+)\b", out)
        if m:
            return c7, {"code": "SA-PORTAL-08", "phase": "before", "status": "fail", "blocking": True,
                        "what": "Report dir has private :Z SELinux label",
                        "fix": "change other container mount from :Z to :z",
                        "cause": "ls -dZ %s shows MCS %s (private :Z)" % (reports_dir, m.group(1)),
                        "observed": out.strip()}
    return c7, {"code": "SA-PORTAL-08", "phase": "before", "status": "pass", "blocking": True,
                "observed": (out.strip() if rc == 0 else "SELinux shared label ok")}


def _validate_logo_file(path, used_host_logo=False, observed_prefix=""):
    try:
        sz = os.path.getsize(path)
    except OSError as e:
        return {"code": "SA-PORTAL-11", "phase": "before", "status": "fail", "blocking": True,
                "what": "Portal logo file unreadable",
                "fix": "fix read permissions on logo file or run with become",
                "cause": "%s: %s" % (path, _exc_cause(e)),
                "observed": "unreadable logo"}
    if sz > 1024 * 1024 or sz == 0:
        return {"code": "SA-PORTAL-11", "phase": "before", "status": "fail", "blocking": True,
                "what": "Portal logo size invalid (%d bytes)" % sz,
                "fix": "use an image file <= 1 MiB",
                "cause": "%s size=%d bytes (allowed 1..1048576)" % (path, sz),
                "observed": "%d bytes" % sz}
    try:
        with open(path, "rb") as fh:
            hdr = fh.read(16)
    except OSError as e:
        return {"code": "SA-PORTAL-11", "phase": "before", "status": "fail", "blocking": True,
                "what": "Portal logo file unreadable",
                "fix": "fix read permissions on logo file or run with become",
                "cause": "%s: %s" % (path, _exc_cause(e)),
                "observed": "unreadable logo"}
    ok_magic = (
        hdr.startswith(b"\x89PNG\r\n\x1a\n")
        or hdr.startswith(b"\xff\xd8\xff")
        or hdr.startswith((b"GIF87a", b"GIF89a"))
        or (hdr[:4] == b"RIFF" and hdr[8:12] == b"WEBP")
    )
    if not ok_magic:
        return {"code": "SA-PORTAL-11", "phase": "before", "status": "fail", "blocking": True,
                "what": "Portal logo not PNG/JPEG/GIF/WebP",
                "fix": "convert logo to PNG, JPEG, GIF, or WebP",
                "cause": "%s magic bytes=%r" % (path, hdr[:8]),
                "observed": "invalid image header"}
    obs = ("%s (%d bytes)" % (observed_prefix, sz)) if observed_prefix else ("%s (%d bytes)" % (path, sz))
    return {"code": "SA-PORTAL-11", "phase": "before", "status": "pass", "blocking": True,
            "observed": obs, "used_host_logo": bool(used_host_logo)}


def _check_logo(logo_path, logo_dest_path="", logo_src_valid=False, logo_src_observed="", logo_src_error="", search_dirs=None):
    logo_path = str(logo_path or "").strip()
    logo_dest_path = str(logo_dest_path or "").strip()
    if logo_src_valid:
        return {"code": "SA-PORTAL-11", "phase": "before", "status": "pass", "blocking": True,
                "observed": str(logo_src_observed or logo_path or "controller logo ok"),
                "used_host_logo": False}
    if logo_src_error:
        return {"code": "SA-PORTAL-11", "phase": "before", "status": "fail", "blocking": True,
                "what": "Portal logo file invalid",
                "fix": "provide valid PNG/JPEG/GIF/WebP <= 1 MiB or clear portal_logo_src",
                "cause": str(logo_src_error),
                "observed": "invalid logo"}

    if logo_path:
        cands = []
        if os.path.isabs(logo_path):
            cands.append(logo_path)
        else:
            cands.append(logo_path)
            rel_pb = logo_path[10:] if logo_path.startswith("playbooks/") else logo_path
            rel_nf = logo_path[6:] if logo_path.startswith("files/") else logo_path
            for d in (search_dirs or []):
                ds = str(d or "").strip()
                if not ds:
                    continue
                for r in (logo_path, rel_pb, rel_nf, os.path.join("files", rel_nf)):
                    cands.append(os.path.normpath(os.path.join(ds, r)))
        for cand in cands:
            if os.path.isfile(cand):
                return _validate_logo_file(cand, used_host_logo=False)

    if logo_dest_path and os.path.isfile(logo_dest_path):
        return _validate_logo_file(logo_dest_path, used_host_logo=True, observed_prefix="%s on host" % logo_dest_path)

    if not logo_path and not logo_dest_path:
        return {"code": "SA-PORTAL-11", "phase": "before", "status": "skip", "blocking": True,
                "observed": "no portal_logo_src or portal_logo set (using badge)"}

    if not logo_path and logo_dest_path:
        return {"code": "SA-PORTAL-11", "phase": "before", "status": "skip", "blocking": True,
                "observed": "portal_logo %s not on host yet (using badge)" % logo_dest_path}

    cause = "file not found: %s" % logo_path
    if logo_dest_path:
        cause += " (host %s also absent)" % logo_dest_path
    return {"code": "SA-PORTAL-11", "phase": "before", "status": "fail", "blocking": True,
            "what": "Portal logo file not found",
            "fix": "provide valid PNG/JPEG/GIF/WebP <= 1 MiB or clear portal_logo_src",
            "cause": cause,
            "observed": "missing " + logo_path}


def _check_network(net_name):
    if not net_name or net_name in ("podman", "host"):
        c12 = {"code": "SA-PORTAL-12", "phase": "before", "status": "fail", "blocking": False,
               "what": "Proxy Podman network missing or default",
               "fix": "set portal_network to nginx Podman network",
               "cause": "portal_network=%r (cannot be empty, podman, or host)" % (net_name,),
               "observed": str(net_name)}
        c13 = {"code": "SA-PORTAL-13", "phase": "before", "status": "skip", "blocking": False,
               "observed": "skipped (no network)"}
        return c12, c13, []

    cmd = ["podman", "network", "inspect", net_name]
    rc, out, err = _run(cmd)
    if rc != 0:
        c12 = {"code": "SA-PORTAL-12", "phase": "before", "status": "fail", "blocking": False,
               "what": "Podman network %s not found" % net_name,
               "fix": "set portal_network to running nginx Podman network",
               "cause": _cmd_cause(cmd, rc, err, out),
               "observed": "missing"}
        c13 = {"code": "SA-PORTAL-13", "phase": "before", "status": "skip", "blocking": False,
               "observed": "skipped (network missing)"}
        return c12, c13, []

    try:
        data = json.loads(out)
        info = data[0] if isinstance(data, list) and data else data
    except Exception as e:  # noqa: BLE001
        c12 = {"code": "SA-PORTAL-12", "phase": "before", "status": "fail", "blocking": False,
               "what": "Could not parse network %s" % net_name,
               "fix": "inspect podman network %s" % net_name,
               "cause": _exc_cause(e),
               "observed": "parse error"}
        return c12, {"code": "SA-PORTAL-13", "phase": "before", "status": "skip", "blocking": False, "observed": "skipped"}, []

    dns_enabled = bool(info.get("dns_enabled") if "dns_enabled" in info else info.get("DNSEnabled"))
    subnets = info.get("subnets") or info.get("Subnets") or []
    gateways = []
    for sub in subnets:
        gw = str((sub or {}).get("gateway") or (sub or {}).get("Gateway") or "").strip()
        if re.match(r"^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$", gw):
            gateways.append(gw)
    c12 = {"code": "SA-PORTAL-12", "phase": "before", "status": "pass", "blocking": False,
           "observed": "network %s exists" % net_name}
    if not dns_enabled or not gateways:
        c13 = {"code": "SA-PORTAL-13", "phase": "before", "status": "fail", "blocking": False,
               "what": "Network %s lacks DNS or IPv4 gateway" % net_name,
               "fix": "use a Podman network with DNS enabled",
               "cause": "DNSEnabled=%s gateways=%s" % (dns_enabled, gateways),
               "observed": "dns=%s gateways=%s" % (dns_enabled, gateways)}
        return c12, c13, gateways
    c13 = {"code": "SA-PORTAL-13", "phase": "before", "status": "pass", "blocking": False,
           "observed": "dns=%s resolver=%s" % (net_name, ",".join(gateways))}
    return c12, c13, gateways


def _own_nginx_holds_port(port):
    """Return True if our own running site-portal-nginx container is publishing host port."""
    rc, out, _ = _run(["podman", "ps", "--format", "json"])
    if rc != 0:
        return False
    try:
        rows = json.loads(out or "[]")
    except Exception:  # noqa: BLE001
        return False
    target_port = int(port)
    for r in rows:
        if not isinstance(r, dict):
            continue
        names = r.get("Names") or ([r.get("Name")] if r.get("Name") else [])
        if "site-portal-nginx" not in [str(n) for n in names]:
            continue
        ports = r.get("Ports") or []
        for pt in ports:
            if not isinstance(pt, dict):
                continue
            hp = pt.get("host_port")
            if hp is None:
                hp = pt.get("HostPort")
            try:
                if int(hp or 0) == target_port:
                    return True
            except (TypeError, ValueError):
                continue
    return False


def _check_port_firewall(port, scope):
    # Check whether TCP port on 0.0.0.0/:: is free via socket bind probe or ss
    in_use = False
    holder = ""
    rc, out, _ = _run(["ss", "-ltnp"])
    if rc == 0:
        for line in out.splitlines():
            if re.search(r":%d\b" % int(port), line):
                in_use = True
                holder = line.strip()
                break
    else:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            s.bind(("0.0.0.0", int(port)))
        except OSError as e:
            in_use = True
            holder = str(e)
        finally:
            s.close()
    own_redeploy = False
    if in_use:
        if _own_nginx_holds_port(port):
            own_redeploy = True
        else:
            return {"code": "SA-PORTAL-24", "phase": "before", "status": "fail", "blocking": False,
                    "what": "Port %d already in use" % int(port),
                    "fix": "pick unused portal_port (e.g. 8443) or use Way A/C",
                    "cause": "port %d bound: %s" % (int(port), _redact(holder)[:140]),
                    "observed": "port %d busy" % int(port)}
    fw_note = "user scope (no firewalld)"
    if scope == "system":
        rc_fw, out_fw, err_fw = _run(["firewall-cmd", "--state"])
        if rc_fw == 0:
            fw_note = "firewalld " + out_fw.strip()
        else:
            fw_note = "firewalld inactive"
    obs = ("port %d held by site-portal-nginx (re-deploy ok); %s" if own_redeploy else "port %d free; %s") % (int(port), fw_note)
    return {"code": "SA-PORTAL-24", "phase": "before", "status": "pass", "blocking": False,
            "observed": obs}


def _check_aap(url, token, validate_certs, timeout):
    if not url or not token:
        return {"code": "SA-PORTAL-25", "phase": "before", "status": "fail", "blocking": True,
                "what": "AAP URL or OAuth token missing",
                "fix": "attach Red Hat Ansible Automation Platform credential with token",
                "cause": "portal_aap_url=%s token_present=%s" % (bool(url), bool(token)),
                "observed": "missing AAP credential"}
    base = url.rstrip("/") + "/api/controller/v2/me/"
    ctx = ssl.create_default_context()
    if not validate_certs:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    req = Request(base, headers={"Authorization": "Bearer " + token, "Accept": "application/json"})
    try:
        resp = urlopen(req, timeout=int(timeout), context=ctx)
        code = getattr(resp, "status", None) or resp.getcode()
        body = resp.read().decode("utf-8", "replace")
        user = ""
        try:
            parsed = json.loads(body)
            results = parsed.get("results") or []
            if results:
                user = results[0].get("username") or ""
        except Exception:  # noqa: BLE001
            pass
        if code == 200:
            return {"code": "SA-PORTAL-25", "phase": "before", "status": "pass", "blocking": True,
                    "observed": "AAP /me/ HTTP 200 (account=%s)" % (user or "ok")}
        return {"code": "SA-PORTAL-25", "phase": "before", "status": "fail", "blocking": True,
                "what": "AAP API returned HTTP %s" % code,
                "fix": "check AAP URL, OAuth token, and CA trust",
                "cause": "HTTP %s from %s" % (code, base),
                "observed": "HTTP %s" % code}
    except HTTPError as e:
        return {"code": "SA-PORTAL-25", "phase": "before", "status": "fail", "blocking": True,
                "what": "AAP API auth failed (HTTP %s)" % getattr(e, "code", "?"),
                "fix": "replace OAuth token or verify svc_site_portal",
                "cause": "HTTPError: HTTP %s (Bearer <REDACTED>) %s" % (getattr(e, "code", "?"), base),
                "observed": "HTTP %s" % getattr(e, "code", "?")}
    except Exception as e:  # noqa: BLE001
        return {"code": "SA-PORTAL-25", "phase": "before", "status": "fail", "blocking": True,
                "what": "AAP API unreachable or TLS untrusted",
                "fix": "trust AAP CA in host store and check TCP 443",
                "cause": _exc_cause(e),
                "observed": "AAP connection error"}


def main():
    spec = dict(
        scope=dict(type="str", default="system"),
        portal_image=dict(type="str", default=""),
        portal_nginx_image=dict(type="str", default=""),
        pull_images=dict(type="bool", default=False),
        config_dir=dict(type="str", default="/etc/site-portal"),
        backup_dir=dict(type="str", default="/var/backups/site-portal"),
        quadlet_dir=dict(type="str", default="/etc/containers/systemd"),
        min_free_mb=dict(type="int", default=512),
        trust_host_cas=dict(type="bool", default=True),
        reports_dir=dict(type="str", default="/srv/reports"),
        reports_mount=dict(type="str", default="ro,z"),
        logo_path=dict(type="str", default=""),
        logo_dest_path=dict(type="str", default=""),
        logo_src_valid=dict(type="bool", default=False),
        logo_src_observed=dict(type="str", default=""),
        logo_src_error=dict(type="str", default=""),
        logo_search_dirs=dict(type="list", elements="str", default=[]),
        portal_network=dict(type="str", default=""),
        portal_port=dict(type="int", default=443),
        aap_url=dict(type="str", default=""),
        aap_token=dict(type="str", default="", no_log=True),
        aap_validate_certs=dict(type="bool", default=True),
        aap_timeout=dict(type="int", default=10),
        check_aap=dict(type="bool", default=True),
        check_nginx_image=dict(type="bool", default=True),
    )
    module = AnsibleModule(argument_spec=spec, supports_check_mode=True)
    p = module.params

    checks = []
    checks.append(_check_os_podman(p["scope"]))
    checks.append(_check_systemd_quadlet(p["scope"], p["quadlet_dir"]))
    checks.append(_check_image("SA-PORTAL-03", "portal_image", p["portal_image"], p["pull_images"], True))
    if p["check_nginx_image"]:
        checks.append(_check_image("SA-PORTAL-04", "portal_nginx_image", p["portal_nginx_image"], p["pull_images"], False))
    else:
        checks.append({"code": "SA-PORTAL-04", "phase": "before", "status": "skip", "blocking": False,
                       "observed": "skipped (Way B not targeted)"})
    checks.append(_check_disk([p["config_dir"], "/var/lib/containers", p["backup_dir"]], p["min_free_mb"]))
    c06, se_mode = _check_ca_selinux(p["trust_host_cas"])
    checks.append(c06)
    c07, c08 = _check_reports(p["reports_dir"], p["reports_mount"], se_mode)
    checks.append(c07)
    checks.append(c08)
    c11 = _check_logo(
        p["logo_path"],
        logo_dest_path=p["logo_dest_path"],
        logo_src_valid=p["logo_src_valid"],
        logo_src_observed=p["logo_src_observed"],
        logo_src_error=p["logo_src_error"],
        search_dirs=p["logo_search_dirs"],
    )
    checks.append(c11)
    c12, c13, resolvers = _check_network(p["portal_network"])
    checks.append(c12)
    checks.append(c13)
    checks.append(_check_port_firewall(p["portal_port"], p["scope"]))
    if p["check_aap"]:
        checks.append(_check_aap(p["aap_url"], p["aap_token"], p["aap_validate_certs"], p["aap_timeout"]))

    module.exit_json(changed=False, checks=checks, selinux_mode=se_mode, resolvers=resolvers,
                     used_host_logo=bool(c11.get("used_host_logo")))


if __name__ == "__main__":
    main()
