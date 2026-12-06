#!/usr/bin/python
# -*- coding: utf-8 -*-
"""The share side of the ESXi certificate over SSH (1.157.0): one folder per run on the directory or Windows file
share (<run>/<host>.csr, <run>/request.json, <run>/<run>.zip - the PKI takes the zip), the inbox the PKI drops the
issued certificates in (any name, .cer/.crt/.pem/.p7b/.der/.zip, DER or PEM, a leaf or a chain), each certificate
matched to its host BY PUBLIC KEY against the runs' request.json - never by file name - and the run's record
updated when the certificate is installed. Local folders and SMB shares alike (plugins/module_utils/site_cert_share.py)."""
from __future__ import absolute_import, division, print_function
__metaclass__ = type

DOCUMENTATION = r'''
module: site_vmware_esxi_ssh_share
short_description: The ESXi-over-SSH runs on the certificate share - CSRs out, issued certificates in
description:
  - C(check_access) - the folder (and the inbox for read_inbox) can be written and read; SA-VMCERT-09 says what is wrong.
  - C(pending) - items ({name}) - which hosts have a pending CSR in an earlier run (its key waits on the host); the request
    job refuses them unless replace (SA-VMCERT-19).
  - C(write_run) - run ({run, time, aap_job_id, vcenters, key_dir}) and items (one per host: the CSR the host made, its names,
    the staged key's path, the host's own public-key SHA-256) - <run>/<host>.csr, request.json and <run>/<run>.zip written;
    with replace, the hosts' earlier pending entries marked replaced. Check mode writes nothing.
  - C(read_inbox) - every certificate in the inbox, matched by public key to a pending host; verified (key, names, validity,
    chain from the inbox files, ca_bundle); the ones matching no pending key listed (SA-VMCERT-32), never installed.
  - C(mark) - items ({run, host, status, note, installed_sha256}) - a run's host entry updated (installed, replaced, failed).
  - C(lock_record) - 1.159.3: items ({name, vcenter, vc_uuid, host_uuid, host_moid, run, job}) - one file per host in
    <dest>/lockdown-restore/ written BEFORE the job turns its lockdown off: a run that dies (a killed worker, a lost
    execution node) leaves the record, and the next run of any ESXi job over SSH puts lockdown back. Check mode writes nothing.
  - C(lock_list) - every record there, with its age in minutes.
  - C(lock_clear) - items ({file}) - the records removed (only after the host's lockdown read back normal).
options:
  action: {description: check_access, pending, write_run, read_inbox or mark., type: str, choices: [check_access, pending, write_run, read_inbox, mark, lock_record, lock_list, lock_clear], required: true}
  dest: {description: The share - a directory on the AAP side or \\\\server\\share\\folder., type: str, required: true}
  inbox: {description: "The inbox: a folder name under dest (default inbox), or its own path / UNC.", type: str, default: inbox}
  items: {description: Per-host items (see the action)., type: list, elements: dict, default: []}
  run: {description: (write_run) The run's record., type: dict, default: {}}
  replace: {description: (write_run, pending) Replace a host's pending CSR of an earlier run., type: bool, default: false}
  auth: {description: SMB authentication protocol., type: str, choices: [negotiate, kerberos, ntlm], default: negotiate}
  encrypt: {description: Require SMB 3 encryption., type: bool, default: false}
  port: {description: SMB TCP port., type: int, default: 445}
  timeout: {description: SMB connection timeout in seconds., type: int, default: 30}
  exts: {description: Certificate file extensions read in the inbox., type: list, elements: str, default: [cer, crt, pem, der, p7b, p7c, p7, cert, zip, txt]}
  max_bytes: {description: Largest inbox file read., type: int, default: 1048576}
  ca_bundle: {description: A CA bundle (.p7b or .pem) the chain may come from (cert_install_ca_bundle)., type: str, default: ''}
  trust_check: {description: Require a complete chain to a root (from the inbox files or ca_bundle)., type: bool, default: true}
  min_days: {description: Minimum remaining validity days., type: int, default: 30}
  fewer_names: {description: Allow fewer SANs than the CSR asked for., type: bool, default: false}
  verify_name: {description: The certificate's CN and SANs must name the host (its FQDN)., type: bool, default: true}
author: site automation
'''

RETURN = r'''
written:
  description: (write_run) One record per host written, the run folder, the zip.
  type: list
  returned: success
pending:
  description: (pending) host -> the earlier runs with a pending CSR for it.
  type: dict
  returned: success
matched:
  description: (read_inbox) One record per certificate matched to a pending host - verified, with its chain.
  type: list
  returned: success
unmatched:
  description: (read_inbox) The inbox certificates matching no pending key (listed, never installed).
  type: list
  returned: success
waiting:
  description: (read_inbox) The pending hosts with no certificate in the inbox yet.
  type: list
  returned: success
'''

import datetime
import hashlib
import io
import json
import os
import re
import sys
import zipfile

from ansible.module_utils.basic import AnsibleModule

try:
    from ansible.module_utils.site_cert_share import DirFail, LocalFolder, open_folder, probe_folder, require_persistent, smb_path, validate_host_segment
    from ansible.module_utils.site_vmware_cert_verify import (
        HAS_CRYPTO, certs_in, coded_error, csr_meta, describe_cert, is_ca, load_ca_bundle, spki_sha256, utcnow, verify_cert_for_host)
except ImportError:
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "plugins", "module_utils"))
    from site_cert_share import DirFail, LocalFolder, open_folder, probe_folder, require_persistent, smb_path, validate_host_segment  # type: ignore
    from site_vmware_cert_verify import (  # type: ignore
        HAS_CRYPTO, certs_in, coded_error, csr_meta, describe_cert, is_ca, load_ca_bundle, spki_sha256, utcnow, verify_cert_for_host)

RUN_RE = re.compile(r"^esxi-ssh-[0-9]{8}-[0-9]{4}(?:-job[0-9]+)?$")
REQUEST = "request.json"
KIND = "esxi-ssh"
DEFAULT_EXTS = ["cer", "crt", "pem", "der", "p7b", "p7c", "p7", "cert", "zip", "txt"]


def _now_iso(now=None):
    return (now or utcnow()).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_runs(folder):
    """[(run, request doc)] of every run folder on the share (newest first) - other folders (the request job's <host>/)
    are left alone."""
    out = []
    for entry in folder.listdir(""):
        if not RUN_RE.match(entry) or not folder.isdir(entry):
            continue
        raw = folder.read("%s/%s" % (entry, REQUEST))
        if raw is None:
            continue
        try:
            doc = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as e:
            raise DirFail("SA-VMCERT-09", "%s in %s is not valid JSON (%s)" % (REQUEST, folder.path(entry), e))
        if isinstance(doc, dict) and doc.get("kind") == KIND and isinstance(doc.get("hosts"), list):
            out.append((entry, doc))
    out.sort(key=lambda x: x[0], reverse=True)
    return out


def pending_entries(folder, names=None):
    """host (lower) -> [(run, entry)] with a pending CSR, newest run first; names narrows it."""
    want = set(str(n).strip().lower() for n in (names or []) if str(n).strip())
    out = {}
    for run, doc in load_runs(folder):
        for entry in doc["hosts"]:
            host = str(entry.get("host", "")).strip()
            if not host or (want and host.lower() not in want) or entry.get("status", "pending") != "pending":
                continue
            out.setdefault(host.lower(), []).append((run, entry))
    return out


def run_pending(folder, items):
    names = [str(it.get("name") or it.get("host") or "") for it in items]
    found = pending_entries(folder, names)
    rows = []
    for name in names:
        runs = found.get(name.lower(), [])
        rows.append({"name": name, "pending": bool(runs),
                     "runs": [{"run": run, "time": e.get("time") or "", "key_path": e.get("key_path", ""),
                               "public_key_sha256": e.get("public_key_sha256", ""), "dir": folder.path(run)} for run, e in runs]})
    return rows


def _save_doc(folder, run, doc):
    folder.write("%s/%s" % (run, REQUEST), json.dumps(doc, indent=2, sort_keys=True) + "\n")


def mark_entries(folder, items, now=None):
    """items: {run, host, status, note, installed_sha256} -> the run's entry for the host updated."""
    now_iso = _now_iso(now)
    docs = dict(load_runs(folder))
    changed, out = set(), []
    for it in items:
        run, host, status = str(it.get("run", "")), str(it.get("host", "")).strip().lower(), str(it.get("status", ""))
        rec = {"run": run, "host": it.get("host", ""), "status": status, "updated": False}
        out.append(rec)
        doc = docs.get(run)
        if not doc or status not in ("installed", "replaced", "failed", "pending"):
            rec["error"] = "no run %s on the share" % run if not doc else "status %s is not installed, replaced, failed or pending" % status
            continue
        for entry in doc["hosts"]:
            if str(entry.get("host", "")).strip().lower() == host:
                entry["status"] = status
                entry["updated"] = now_iso
                if it.get("note"):
                    entry["note"] = str(it["note"])
                if status == "installed":
                    entry["installed_time"] = now_iso
                    entry["installed_sha256"] = str(it.get("installed_sha256", ""))
                rec["updated"] = True
                changed.add(run)
        if not rec["updated"]:
            rec["error"] = "run %s has no host %s" % (run, it.get("host", ""))
    for run in sorted(changed):
        _save_doc(folder, run, docs[run])
    return out


LOCK_DIR = "lockdown-restore"
LOCK_FILE_RE = re.compile(r"^lock-[A-Za-z0-9-]{1,80}-[0-9a-f]{16}\.json$")


def _lock_file(it):
    key = "|".join(str(it.get(k, "") or "").strip().lower() for k in ("name", "vc_uuid", "host_uuid", "vcenter"))
    run = re.sub(r"[^A-Za-z0-9-]", "-", str(it.get("run", "") or "run"))[:80] or "run"
    return "lock-%s-%s.json" % (run, hashlib.sha256(key.encode("utf-8")).hexdigest()[:16])


def lock_record(folder, items, check_mode=False, now=None):
    """1.159.3: a durable record per host, written before its lockdown is turned off. -> [item + {file}]."""
    out = []
    for it in items:
        name = str(it.get("name", "")).strip()
        if not name:
            raise DirFail("SA-VMCERT-34", "a lockdown record without a host name")
        rec = dict((k, str(it.get(k, "") or "")) for k in ("name", "vcenter", "vc_uuid", "host_uuid", "host_moid", "run", "job"))
        rec.update(kind="esxi-ssh-lockdown", time=_now_iso(now), file=_lock_file(it))
        if not check_mode:
            folder.write("%s/%s" % (LOCK_DIR, rec["file"]), json.dumps(rec, indent=2, sort_keys=True) + "\n")
            if folder.read("%s/%s" % (LOCK_DIR, rec["file"])) is None:      # read back: never turn lockdown off unrecorded
                raise DirFail("SA-VMCERT-34", "the lockdown record %s could not be read back" % folder.path("%s/%s" % (LOCK_DIR, rec["file"])))
        out.append(rec)
    return out


def lock_list(folder, now=None):
    """Every lockdown record on the share, oldest first, with age_minutes. A file that is not a record is listed as bad."""
    now = now or utcnow()
    out = []
    for entry in folder.listdir(LOCK_DIR):
        if not LOCK_FILE_RE.match(entry):
            continue
        why = ""
        try:                                    # 1.159.3: one unreadable record never stops the scan - it is listed as bad
            raw = folder.read("%s/%s" % (LOCK_DIR, entry))
            rec = json.loads((raw or b"").decode("utf-8"))
        except DirFail as e:
            rec, why = None, str(e)
        except (ValueError, UnicodeDecodeError) as e:
            rec, why = None, "not valid JSON (%s)" % e
        if not isinstance(rec, dict) or not rec.get("name"):
            out.append({"file": entry, "bad": True, "name": "", "age_minutes": 0, "error": why or "no host name in it"})
            continue
        try:
            t = datetime.datetime.strptime(str(rec.get("time", "")), "%Y-%m-%dT%H:%M:%SZ")
            age = int((now.replace(tzinfo=None) - t).total_seconds() // 60)
        except ValueError:
            age = 10 ** 6                       # no readable time: old
        rec.update(file=entry, bad=False, age_minutes=age)
        out.append(rec)
    out.sort(key=lambda r: (str(r.get("time", "")), r["file"]))
    return out


def lock_clear(folder, items, check_mode=False):
    out = []
    for it in items:
        f = str(it.get("file", ""))
        r = {"file": f, "cleared": False, "error": ""}
        out.append(r)
        if not LOCK_FILE_RE.match(f):
            r["error"] = "not a lockdown record name: %r" % f
            continue
        if check_mode:
            continue
        try:
            if folder.read("%s/%s" % (LOCK_DIR, f)) is not None:
                folder.remove("%s/%s" % (LOCK_DIR, f))
            r["cleared"] = True
        except DirFail as e:
            r["error"] = str(e)
    return out


def write_run(folder, run, items, check_mode=False, replace=False, now=None):
    """<run>/<host>.csr per host, request.json, <run>/<run>.zip - from the CSRs the hosts made."""
    now = now or utcnow()
    run_id = str((run or {}).get("run", ""))
    if not RUN_RE.match(run_id):
        raise DirFail("SA-VMCERT-09", "not a run id: %s" % run_id)
    if folder.isdir(run_id) and folder.read("%s/%s" % (run_id, REQUEST)) is not None:
        raise DirFail("SA-VMCERT-09", "the run folder %s exists already (a second run in the same minute: run again)" % folder.path(run_id))
    entries, written, errors = [], [], []
    for it in items or []:
        host = validate_host_segment(it.get("host") or it.get("name"))
        csr_text = str(it.get("csr") or "")
        rec = {"host": host, "status": "would write" if check_mode else "written", "csr_file": "%s.csr" % host, "error": ""}
        if not csr_text.strip():
            if check_mode:
                written.append(rec)
                entries.append({"host": host, "vcenter": it.get("vcenter", ""), "cn": it.get("cn", ""), "sans": list(it.get("sans") or []),
                                "status": "pending"})
                continue
            rec.update(status="failed", error="no CSR for %s" % host)
            written.append(rec)
            errors.append(rec["error"])
            continue
        csr_text = csr_text if csr_text.endswith("\n") else csr_text + "\n"
        try:
            meta = csr_meta(csr_text)
        except Exception as e:                      # noqa: BLE001
            rec.update(status="failed", error=coded_error("SA-VMCERT-12", "the CSR %s made cannot be parsed (%s)" % (host, e)))
            written.append(rec)
            errors.append(rec["error"])
            continue
        planned_cn = str(it.get("cn") or "").strip().lower()
        missing = [san for san in (it.get("sans") or []) if str(san).lower() not in meta["norm_sans"]]
        if (planned_cn and meta["cn"].strip().lower() != planned_cn) or missing:
            rec.update(status="failed", error=coded_error("SA-VMCERT-23", "%s: the CSR the host made lacks %s (CN %s, SANs %s)" % (
                host, " and ".join(([", ".join(s.split(":", 1)[-1] for s in missing) + " in its SAN"] if missing else [])
                                   + (["%s as its CN" % planned_cn] if planned_cn and meta["cn"].strip().lower() != planned_cn else [])),
                meta["cn"] or "(none)", ", ".join(meta["typed_sans"]) or "(none)")))
            written.append(rec)
            errors.append(rec["error"])
            continue
        host_pk = str(it.get("host_pubkey_sha256") or "").strip().lower()
        if host_pk and host_pk != meta["public_key_sha256"]:
            rec.update(status="failed", error=coded_error("SA-VMCERT-12", "%s: the staged key's public key (%s) is not the CSR's (%s)" % (
                host, host_pk[:16] + "...", meta["public_key_sha256"][:16] + "...")))
            written.append(rec)
            errors.append(rec["error"])
            continue
        entry = {"host": host, "vcenter": str(it.get("vcenter", "")), "cn": str(it.get("cn") or meta["cn"]), "sans": meta["sans"],
                 "subject": meta["subject"], "csr_file": rec["csr_file"], "csr_sha256": meta["csr_sha256"],
                 "public_key_sha256": meta["public_key_sha256"], "key": meta["key"], "key_path": str(it.get("key_path", "")),
                 "key_bits": int(it.get("key_bits") or 0), "ssh_was_on": it.get("ssh_was_on"), "old_cert_sha256": str(it.get("old_cert_sha256", "")),
                 "old_cert_expires": str(it.get("old_cert_expires", "")), "esxi": str(it.get("esxi", "")), "time": _now_iso(now),
                 "host_uuid": str(it.get("host_uuid", "")).strip().lower(), "status": "pending"}
        entries.append(entry)
        rec.update(dir=folder.path(run_id), public_key_sha256=meta["public_key_sha256"], csr_sha256=meta["csr_sha256"], cn=entry["cn"],
                   sans=meta["sans"], csr=csr_text)
        written.append(rec)
    doc = {"kind": KIND, "run": run_id, "time": _now_iso(now), "aap_job_id": str((run or {}).get("aap_job_id", "")),
           "vcenters": list((run or {}).get("vcenters") or []), "key_dir": str((run or {}).get("key_dir", "")),
           "made_by": "VMware - ESXi CSR over SSH", "hosts": entries}
    result = {"written": written, "dir": folder.path(run_id), "request": doc, "zip": "", "replaced": [], "errors": errors}
    good = [w for w in written if w["status"] == "written"]
    if check_mode or not good:
        return result
    if replace:
        for run_old, doc_old in load_runs(folder):
            touched = False
            for entry in doc_old["hosts"]:
                if entry.get("status", "pending") == "pending" and entry.get("host", "").lower() in set(w["host"].lower() for w in good):
                    entry.update(status="replaced", updated=_now_iso(now), note="replaced by %s" % run_id)
                    touched = True
                    result["replaced"].append({"run": run_old, "host": entry.get("host", "")})
            if touched:
                _save_doc(folder, run_old, doc_old)
    folder.mkdir(run_id, parents=True)
    for w in good:
        folder.write("%s/%s" % (run_id, w["csr_file"]), w["csr"])
    _save_doc(folder, run_id, doc)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for w in good:
            z.writestr(w["csr_file"], w["csr"])
        z.writestr(REQUEST, json.dumps(doc, indent=2, sort_keys=True) + "\n")
    zip_name = "%s.zip" % run_id
    folder.write("%s/%s" % (run_id, zip_name), buf.getvalue())
    result["zip"] = folder.path("%s/%s" % (run_id, zip_name))
    for w in written:
        w.pop("csr", None)
    return result


def _inbox_folder(folder, inbox, p):
    """The inbox: a name under the share, or its own path / UNC."""
    name = str(inbox or "inbox").strip()
    if smb_path(name) is not None or name.startswith("/") or name.startswith("~"):
        return open_folder(name, auth=p["auth"], encrypt=p["encrypt"], port=p["port"], timeout=p["timeout"], require_root=True), ""
    validate_host_segment(name)
    if not folder.isdir(name):
        raise DirFail("SA-VMCERT-11", "no inbox folder %s on the share (make it once: the PKI drops the issued certificates there)" % folder.path(name))
    return folder, name


def read_inbox(folder, files, inbox, exts, max_bytes, bundle_cas, trust_check=True, min_days=30, fewer_names=False, verify_name=True, now=None):
    """Every certificate in the inbox (folder files, its subfolder inbox - "" when files IS the inbox) matched to a pending host
    of the share (folder) by public key; verified; the rest listed."""
    now = now or utcnow()
    allowed = set(e.lower().lstrip(".") for e in (exts or DEFAULT_EXTS))
    pending = pending_entries(folder)
    by_pk, done_pk = {}, {}
    for host, runs in pending.items():
        for run, entry in runs:
            pk = str(entry.get("public_key_sha256", "")).lower()
            if pk:
                by_pk.setdefault(pk, (host, run, entry))      # the newest run of a host wins
    for run, doc in load_runs(folder):                        # the installed (and replaced) ones: said, never installed again
        for entry in doc["hosts"]:
            pk = str(entry.get("public_key_sha256", "")).lower()
            if pk and entry.get("status", "pending") != "pending" and pk not in by_pk:
                done_pk.setdefault(pk, (run, entry))
    read, leaves, cas = [], [], []
    for fname in sorted(files.listdir(inbox)):
        rel = ("%s/%s" % (inbox, fname)) if inbox else fname
        if fname.startswith(".") or files.isdir(rel):
            continue
        ext = fname.rpartition(".")[2].lower() if "." in fname else ""
        if ext not in allowed:
            read.append("%s (not read: .%s)" % (fname, ext or "no extension"))
            continue
        data = files.read(rel)
        if data is None:
            continue
        if len(data) > max_bytes:
            read.append("%s (not read: %d bytes > max_bytes)" % (fname, len(data)))
            continue
        got = certs_in(data)
        read.append("%s (%d certificate(s))" % (fname, len(got)) if got else "%s (no certificate)" % fname)
        for c in got:
            (cas if is_ca(c) else leaves).append((fname, c))
    matched, unmatched, installed, seen_pk = [], [], [], set()
    for fname, c in leaves:
        pk = spki_sha256(c).lower()
        d = describe_cert(c, now)
        hit = by_pk.get(pk)
        if hit is None and pk in done_pk:
            run, entry = done_pk[pk]
            installed.append({"file": fname, "host": entry.get("host", ""), "run": run, "status": entry.get("status", ""),
                              "subject": d["subject"], "not_after": d["not_after"], "installed_time": entry.get("installed_time", ""),
                              "reason": "%s: this key's CSR of %s is %s already (%s) - the file can leave the inbox" % (
                                  entry.get("host", ""), run, entry.get("status", ""), entry.get("installed_time") or entry.get("updated", ""))})
            continue
        if hit is None:
            unmatched.append({"file": fname, "subject": d["subject"], "names": d["names"], "issuer": d["issuer"], "not_after": d["not_after"],
                              "public_key_sha256": pk, "sha256": d["sha256"],
                              "reason": coded_error("SA-VMCERT-32", "%s (%s) matches no pending CSR key" % (d["subject"], fname))})
            continue
        if pk in seen_pk:
            read.append("%s: the same certificate (or key) again - the first one counts" % fname)
            continue
        seen_pk.add(pk)
        host, run, entry = hit
        ver = verify_cert_for_host(c, entry.get("cn") or entry.get("host"), expected_pubkey_sha256=pk, expected_sans=entry.get("sans") or [],
                                   extra_cas=[x for _, x in cas], bundle_cas=bundle_cas, trust_check=trust_check, min_days=min_days,
                                   fewer_names=fewer_names, verify_name=verify_name, now=now)
        matched.append({"name": entry.get("host"), "host": entry.get("host"), "vcenter": entry.get("vcenter", ""), "run": run,
                        "key_path": entry.get("key_path", ""), "fqdn": entry.get("cn", ""), "expected_pubkey_sha256": pk,
                        "host_uuid": entry.get("host_uuid", ""),
                        "expected_sans": entry.get("sans") or [], "old_cert_sha256": entry.get("old_cert_sha256", ""),
                        "cert": ver["cert"], "chain": ver["chain"] if trust_check else [dict(describe_cert(x, now), from_bundle=False) for _, x in cas],
                        "source": fname, "problems": ver["problems"], "code": ver["code"], "ok": ver["ok"],
                        "status": "issued" if ver["ok"] else "held", "reason": "; ".join(ver["problems"])})
    waiting = [{"host": runs[0][1].get("host"), "run": runs[0][0], "time": runs[0][1].get("time", ""), "key_path": runs[0][1].get("key_path", "")}
               for host, runs in sorted(pending.items()) if str(runs[0][1].get("public_key_sha256", "")).lower() not in seen_pk]
    return {"matched": matched, "unmatched": unmatched, "installed": installed, "waiting": waiting, "read": read, "inbox": files.path(inbox)}


def main():
    m = AnsibleModule(
        argument_spec=dict(
            action=dict(type="str", choices=["check_access", "pending", "write_run", "read_inbox", "mark", "lock_record", "lock_list", "lock_clear"],
                        required=True),
            dest=dict(type="str", required=True),
            inbox=dict(type="str", default="inbox"),
            items=dict(type="list", elements="dict", default=[]),
            run=dict(type="dict", default={}),
            replace=dict(type="bool", default=False),
            auth=dict(type="str", choices=["negotiate", "kerberos", "ntlm"], default="negotiate"),
            encrypt=dict(type="bool", default=False),
            port=dict(type="int", default=445),
            timeout=dict(type="int", default=30),
            exts=dict(type="list", elements="str", default=list(DEFAULT_EXTS)),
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
    if bpath and p["action"] == "read_inbox":
        try:
            bundle_cas = load_ca_bundle(bpath)
        except (IOError, OSError) as e:
            m.fail_json(msg=coded_error("SA-VMCERT-15", "cert_install_ca_bundle %s cannot be read (%s)" % (bpath, e)))
        if not bundle_cas:
            m.fail_json(msg=coded_error("SA-VMCERT-15", "cert_install_ca_bundle %s holds no CA certificates" % bpath))
    if not str(p["dest"]).strip():
        m.fail_json(msg=coded_error("SA-VMCERT-02", "no share: set vmware_cert_request_dir (the survey asks it) - the CSRs and the zip go there"))
    folder = inbox_folder = None
    try:
        reading = p["action"] in ("read_inbox", "pending", "mark", "lock_list", "lock_clear")
        folder = open_folder(p["dest"], auth=p["auth"], encrypt=p["encrypt"], port=p["port"], timeout=p["timeout"], require_root=reading)
        if not reading:
            require_persistent(folder)
        if p["action"] == "check_access":
            if isinstance(folder, LocalFolder):
                folder.check_access(check_mode=True)
                if not m.check_mode:
                    folder.mkdir("", parents=True)
            probe_folder(folder, "", m.check_mode)
            inbox_path = ""
            if p["items"] and p["items"][0].get("inbox_required"):
                inbox_folder, rel = _inbox_folder(folder, p["inbox"], p)
                inbox_path = inbox_folder.path(rel) if rel else inbox_folder.path("")
            m.exit_json(changed=False, dest=folder.root, inbox=inbox_path, msg="share access verified (%s)" % folder.root)
        elif p["action"] == "pending":
            rows = run_pending(folder, p["items"])
            m.exit_json(changed=False, rows=rows, pending=dict((r["name"], r["runs"]) for r in rows if r["pending"]), dest=folder.root)
        elif p["action"] == "write_run":
            res = write_run(folder, p["run"], p["items"], check_mode=m.check_mode, replace=p["replace"])
            m.exit_json(changed=(not m.check_mode) and any(w["status"] == "written" for w in res["written"]), dest=folder.root, **res)
        elif p["action"] == "lock_record":
            res = lock_record(folder, p["items"], check_mode=m.check_mode)
            m.exit_json(changed=bool(res) and not m.check_mode, records=res, dest=folder.root)
        elif p["action"] == "lock_list":
            m.exit_json(changed=False, records=lock_list(folder), dest=folder.root)
        elif p["action"] == "lock_clear":
            res = lock_clear(folder, p["items"], check_mode=m.check_mode)
            m.exit_json(changed=any(r["cleared"] for r in res), cleared=res, dest=folder.root)
        elif p["action"] == "mark":
            res = mark_entries(folder, p["items"]) if not m.check_mode else []
            m.exit_json(changed=any(r["updated"] for r in res), marked=res, dest=folder.root)
        else:
            inbox_folder, rel = _inbox_folder(folder, p["inbox"], p)
            res = read_inbox(folder, inbox_folder, rel, p["exts"], p["max_bytes"], bundle_cas, trust_check=p["trust_check"],
                             min_days=p["min_days"], fewer_names=p["fewer_names"], verify_name=p["verify_name"])
            m.exit_json(changed=False, dest=folder.root, **res)
    except DirFail as e:
        m.fail_json(msg=str(e), code=e.code)
    except ValueError as e:
        m.fail_json(msg=str(e))
    finally:
        if folder is not None:
            folder.close()
        if inbox_folder is not None and inbox_folder is not folder:
            inbox_folder.close()


if __name__ == "__main__":
    main()
