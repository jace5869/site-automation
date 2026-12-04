# -*- coding: utf-8 -*-
"""The ESXi certificate over SSH (1.157.0): the small shell scripts the jobs run on an ESXi host with
ansible.builtin.raw (busybox sh, the host's own openssl), the openssl request configuration they carry,
and the reading of what they print back. Every script prints "SA-ESXSSH key=value" lines (one status= line
last) so the job reads them without parsing openssl's own words. Pure functions: tests/test_vmware_esxi_ssh.py."""
from __future__ import absolute_import, division, print_function
__metaclass__ = type

import re

RUN_RE = re.compile(r"^esxi-ssh-[0-9]{8}-[0-9]{4}(?:-job[0-9]+)?$")
KEY_DIR = "/etc/vmware/ssl"
SUBJECT_KEYS = (("organization", "O"), ("organization_unit", "OU"), ("locality", "L"), ("state_or_province", "ST"),
                ("country", "C"), ("email_address", "emailAddress"))
KEY_BITS = (2048, 3072, 4096)
STATUS_LINE = re.compile(r"^SA-ESXSSH\s+(.*)$")
CSR_BLOCK = re.compile(r"-----BEGIN (?:NEW )?CERTIFICATE REQUEST-----[\s\S]+?-----END (?:NEW )?CERTIFICATE REQUEST-----")


def esxi_ssh_run_id(stamp, job_id=""):
    """The run's folder on the share and the key file's name on the host: esxi-ssh-<YYYYmmdd-HHMM>[-job<id>]."""
    stamp = re.sub(r"[^0-9-]", "", str(stamp or ""))
    job = re.sub(r"[^0-9]", "", str(job_id or ""))
    run = "esxi-ssh-%s%s" % (stamp, ("-job" + job) if job else "")
    if not RUN_RE.match(run):
        raise ValueError("not a run id: %s (stamp YYYYmmdd-HHMM, a numeric job id)" % run)
    return run


def _clean(value):
    """One openssl configuration value: one line, no comment or section characters."""
    return re.sub(r"[\r\n#\[\]]", " ", str(value or "")).strip()


def esxi_ssh_openssl_config(cn, sans, fields=None, key_bits=2048):
    """openssl req configuration: CN = the host's FQDN, the subject fields of vmware_cert_csr_fields, and the typed
    SANs (dns:name, ip:address) as subjectAltName. The PKI sets key usage and the rest by its own rules."""
    bits = int(key_bits or 2048)
    if bits not in KEY_BITS:
        raise ValueError("vmware_esxi_ssh_key_bits must be one of %s, not %s" % (", ".join(str(b) for b in KEY_BITS), key_bits))
    cn = _clean(cn)
    if not cn:
        raise ValueError("the CSR needs a common name (the host's FQDN)")
    lines = ["[ req ]", "default_bits = %d" % bits, "default_md = sha256", "prompt = no", "utf8 = yes", "string_mask = utf8only",
             "distinguished_name = dn", "req_extensions = ext", "", "[ dn ]", "CN = %s" % cn]
    for key, short in SUBJECT_KEYS:
        value = _clean((fields or {}).get(key, ""))
        if value:
            lines.append("%s = %s" % (short, value))
    alt, seen, n_dns, n_ip = [], set(), 0, 0
    for san in sans or []:
        san = _clean(san)
        kind, _, value = san.partition(":")
        kind, value = kind.strip().lower(), value.strip()
        if not value or (kind, value.lower()) in seen:
            continue
        seen.add((kind, value.lower()))
        if kind == "dns":
            n_dns += 1
            alt.append("DNS.%d = %s" % (n_dns, value))
        elif kind == "ip":
            n_ip += 1
            alt.append("IP.%d = %s" % (n_ip, value))
        else:
            raise ValueError("a SAN is dns:<name> or ip:<address>, not %s" % san)
    if not alt:
        raise ValueError("the CSR needs at least one subjectAltName (the host's FQDN)")
    lines += ["", "[ ext ]", "subjectAltName = @alt", "", "[ alt ]"] + alt
    return "\n".join(lines) + "\n"


def _sh(value):
    """A value in single quotes for sh (a run id, a path, a stamp: no quote inside, checked)."""
    v = str(value or "")
    if "'" in v or "\n" in v:
        raise ValueError("not a shell-safe value: %r" % v)
    return "'" + v + "'"


def _heredoc_safe(text, marker):
    if marker in str(text or ""):
        raise ValueError("the text carries the here-document marker %s" % marker)
    return str(text or "").rstrip("\n") + "\n"


AUTO_BACKUP = ('if [ -x /sbin/auto-backup.sh ]; then /sbin/auto-backup.sh >/dev/null 2>&1 && echo "SA-ESXSSH persisted=yes" '
               '|| echo "SA-ESXSSH persisted=failed"; else echo "SA-ESXSSH persisted=no_auto_backup"; fi')
PUBKEY_OF_KEY = 'openssl pkey -in "%s" -pubout -outform DER 2>/dev/null | openssl dgst -sha256 -r 2>/dev/null | cut -d" " -f1'


def esxi_ssh_csr_script(item, key_bits=2048, key_dir=KEY_DIR, replace=False):
    """The CSR made ON the host: a new RSA key as <key_dir>/rui-pending-<run>.key (0400 root + the sticky bit, so
    /sbin/auto-backup.sh keeps it across a reboot), the CSR printed back. item: {run, cn, sans, fields}.
    A pending key of another run on the host is refused unless replace (then removed: its CSR is dead)."""
    run = str(item.get("run", ""))
    if not RUN_RE.match(run):
        raise ValueError("not a run id: %s" % run)
    cnf = esxi_ssh_openssl_config(item.get("cn", ""), item.get("sans") or [], item.get("fields") or {}, key_bits)
    bits = int(key_bits or 2048)
    return "\n".join([
        "set -u",
        "umask 077",
        "D=%s; RUN=%s; K=\"$D/rui-pending-$RUN.key\"; T=\"/tmp/sa-$RUN\"" % (_sh(key_dir), _sh(run)),
        'mkdir -p "$T" 2>/dev/null || { echo "SA-ESXSSH status=error why=cannot_make_tmp"; exit 0; }',
        "trap 'rm -rf \"$T\"' EXIT",
        '[ -d "$D" ] || { echo "SA-ESXSSH status=error why=no_ssl_dir dir=$D"; exit 0; }',
        'OTHER=$(ls "$D"/rui-pending-*.key 2>/dev/null | grep -v "^$K\\$" | head -5 | tr "\\n" "," | sed "s/,$//")',
        'if [ -n "$OTHER" ]; then',
        '  if [ %s = 1 ]; then rm -f "$D"/rui-pending-*.key; echo "SA-ESXSSH replaced_keys=$OTHER";' % _sh("1" if replace else "0"),
        '  else echo "SA-ESXSSH status=pending_key other=$OTHER"; exit 0; fi',
        "fi",
        "cat > \"$T/req.cnf\" <<'SA_CNF_END'",
        _heredoc_safe(cnf, "SA_CNF_END").rstrip("\n"),
        "SA_CNF_END",
        'if ! openssl req -new -newkey rsa:%d -nodes -keyout "$T/key" -out "$T/req.csr" -config "$T/req.cnf" >"$T/openssl.log" 2>&1; then' % bits,
        '  echo "SA-ESXSSH status=error why=openssl_req"; sed "s/^/SA-ESXSSH log=/" "$T/openssl.log" | head -5; exit 0',
        "fi",
        'chmod 400 "$T/key"',
        'cp "$T/key" "$K" 2>/dev/null && chmod 1400 "$K" || { echo "SA-ESXSSH status=error why=cannot_write_key path=$K"; exit 0; }',
        AUTO_BACKUP,
        'PUB=$(%s)' % (PUBKEY_OF_KEY % "$K"),
        'echo "SA-ESXSSH esxi=$(vmware -v 2>/dev/null | tr \' \' _)"',
        'echo "SA-ESXSSH openssl=$(openssl version 2>/dev/null | tr \' \' _)"',
        'echo "SA-ESXSSH status=made key_path=$K pubkey_sha256=$PUB bits=%d"' % bits,
        'cat "$T/req.csr"',
        "",
    ])


def esxi_ssh_install_script(item, ssl_dir=KEY_DIR):
    """The issued certificate written ON the host as rui.crt, the staged key as rui.key, after a timestamped backup
    (rui.crt.<stamp>.bak, rui.key.<stamp>.bak, 0400 + sticky); then hostd and vpxa restarted. Nothing is written
    unless the staged key matches the certificate's public key (both checked on the host).
    item: {run, key_path, cert_pem, cert_pubkey_sha256, stamp}."""
    run = str(item.get("run", ""))
    if not RUN_RE.match(run):
        raise ValueError("not a run id: %s" % run)
    stamp = re.sub(r"[^0-9A-Za-z-]", "", str(item.get("stamp", "")))
    if not stamp:
        raise ValueError("the install needs a backup stamp")
    key_path = str(item.get("key_path", ""))
    if not re.match(r"^/[A-Za-z0-9/._-]+$", key_path) or "/../" in key_path:
        raise ValueError("not a staged key path: %s" % key_path)
    exp = str(item.get("cert_pubkey_sha256", "")).lower()
    if not re.match(r"^[0-9a-f]{64}$", exp):
        raise ValueError("the certificate's public key SHA-256 is needed (64 hex characters)")
    pem = str(item.get("cert_pem", "")).strip()
    if "-----BEGIN CERTIFICATE-----" not in pem or "-----END CERTIFICATE-----" not in pem or "PRIVATE KEY" in pem:
        raise ValueError("cert_pem must be one PEM certificate (never a key)")
    return "\n".join([
        "set -u",
        "umask 077",
        "D=%s; K=%s; S=%s; RUN=%s; EXP=%s; T=\"/tmp/sa-$RUN\"" % (_sh(ssl_dir), _sh(key_path), _sh(stamp), _sh(run), _sh(exp)),
        'mkdir -p "$T" 2>/dev/null || { echo "SA-ESXSSH status=error why=cannot_make_tmp"; exit 0; }',
        "trap 'rm -rf \"$T\"' EXIT",
        '[ -f "$K" ] || { echo "SA-ESXSSH status=no_key key_path=$K"; exit 0; }',
        'KS=$(%s)' % (PUBKEY_OF_KEY % "$K"),
        '[ "$KS" = "$EXP" ] || { echo "SA-ESXSSH status=key_mismatch key_pubkey_sha256=$KS expected=$EXP"; exit 0; }',
        "cat > \"$T/new.crt\" <<'SA_CRT_END'",
        _heredoc_safe(pem, "SA_CRT_END").rstrip("\n"),
        "SA_CRT_END",
        'CS=$(openssl x509 -in "$T/new.crt" -noout -pubkey 2>/dev/null | openssl pkey -pubin -pubout -outform DER 2>/dev/null '
        '| openssl dgst -sha256 -r 2>/dev/null | cut -d" " -f1)',
        '[ "$CS" = "$EXP" ] || { echo "SA-ESXSSH status=cert_mismatch cert_pubkey_sha256=$CS expected=$EXP"; exit 0; }',
        '[ -f "$D/rui.crt" ] && [ -f "$D/rui.key" ] || { echo "SA-ESXSSH status=error why=no_rui_files dir=$D"; exit 0; }',
        'cp -p "$D/rui.crt" "$D/rui.crt.$S.bak" && cp -p "$D/rui.key" "$D/rui.key.$S.bak" && chmod 1400 "$D/rui.crt.$S.bak" "$D/rui.key.$S.bak" '
        '|| { echo "SA-ESXSSH status=error why=backup_failed"; exit 0; }',
        'echo "SA-ESXSSH backup=$S"',
        'cp "$T/new.crt" "$D/rui.crt.new" && cp "$K" "$D/rui.key.new" && mv -f "$D/rui.crt.new" "$D/rui.crt" && mv -f "$D/rui.key.new" "$D/rui.key" '
        '|| { echo "SA-ESXSSH status=write_failed backup=$S"; exit 0; }',
        'chmod 1444 "$D/rui.crt" 2>/dev/null; chmod 1400 "$D/rui.key" 2>/dev/null',
        AUTO_BACKUP,
        '/etc/init.d/hostd restart >"$T/hostd.log" 2>&1; H=$?',
        '/etc/init.d/vpxa restart >"$T/vpxa.log" 2>&1; V=$?',
        '[ "$H" = 0 ] || tail -3 "$T/hostd.log" | sed "s/^/SA-ESXSSH hostd_log=/"',
        'echo "SA-ESXSSH status=installed backup=$S hostd_rc=$H vpxa_rc=$V"',
        "",
    ])


def esxi_ssh_finish_script(item, ssl_dir=KEY_DIR):
    """After the verification: put_back (the backup over rui.crt/rui.key, hostd and vpxa restarted; the staged key
    stays for another try) or clean (the staged key removed; the backups stay). item: {action, stamp, key_path}."""
    action = str(item.get("action", ""))
    stamp = re.sub(r"[^0-9A-Za-z-]", "", str(item.get("stamp", "")))
    key_path = str(item.get("key_path", ""))
    if action not in ("put_back", "clean"):
        raise ValueError("action is put_back or clean, not %s" % action)
    if action == "put_back" and not stamp:
        raise ValueError("the put-back needs the backup stamp")
    if action == "clean" and (not re.match(r"^/[A-Za-z0-9/._-]+$", key_path) or "/rui-pending-" not in key_path):
        raise ValueError("clean removes a staged rui-pending key only, not %s" % key_path)
    head = ["set -u", "umask 077", "D=%s; S=%s; K=%s" % (_sh(ssl_dir), _sh(stamp), _sh(key_path))]
    if action == "put_back":
        body = [
            '[ -f "$D/rui.crt.$S.bak" ] && [ -f "$D/rui.key.$S.bak" ] || { echo "SA-ESXSSH status=no_backup stamp=$S"; exit 0; }',
            'cp "$D/rui.crt.$S.bak" "$D/rui.crt.new" && cp "$D/rui.key.$S.bak" "$D/rui.key.new" && mv -f "$D/rui.crt.new" "$D/rui.crt" '
            '&& mv -f "$D/rui.key.new" "$D/rui.key" || { echo "SA-ESXSSH status=put_back_failed stamp=$S"; exit 0; }',
            'chmod 1444 "$D/rui.crt" 2>/dev/null; chmod 1400 "$D/rui.key" 2>/dev/null',
            AUTO_BACKUP,
            '/etc/init.d/hostd restart >/dev/null 2>&1; H=$?',
            '/etc/init.d/vpxa restart >/dev/null 2>&1; V=$?',
            'echo "SA-ESXSSH status=put_back stamp=$S hostd_rc=$H vpxa_rc=$V"',
        ]
    else:
        body = [
            'rm -f "$K" 2>/dev/null',
            AUTO_BACKUP,
            'echo "SA-ESXSSH status=cleaned key_path=$K"',
        ]
    return "\n".join(head + body + [""])


def esxi_ssh_script_result(raw):
    """What a script printed, from the registered raw result: {status, vars, csr, detail, reachable}.
    status: the script's own (made, installed, put_back, cleaned, no_key, key_mismatch, cert_mismatch, pending_key,
    write_failed, no_backup, put_back_failed, error), or unreachable (SSH failed), skipped (a dry run: raw does not
    run), error (the command failed without a status line)."""
    raw = raw if isinstance(raw, dict) else {}
    out = {"status": "", "vars": {}, "csr": "", "detail": "", "reachable": True, "rc": raw.get("rc")}
    if raw.get("skipped"):
        out["status"] = "skipped"
        return out
    if raw.get("unreachable"):
        out.update(status="unreachable", reachable=False, detail=" ".join(str(raw.get("msg", "")).split())[:300])
        return out
    text = str(raw.get("stdout", "") or "")
    for line in text.splitlines():
        m = STATUS_LINE.match(line.strip())
        if not m:
            continue
        for part in re.findall(r"(\w+)=(\S*)", m.group(1)):
            key, value = part
            if key == "log" or key == "hostd_log":
                out["vars"].setdefault(key, []).append(m.group(1).split("=", 1)[1])
                break
            out["vars"][key] = value
    out["status"] = out["vars"].get("status", "")
    m = CSR_BLOCK.search(text)
    if m:
        out["csr"] = m.group(0).replace("NEW CERTIFICATE REQUEST", "CERTIFICATE REQUEST") + "\n"
    if not out["status"]:
        err = " ".join((str(raw.get("stderr", "") or "") + " " + str(raw.get("msg", "") or "")).split())[:300]
        out.update(status="error", detail=err or ("the command printed no status (exit %s)" % raw.get("rc")))
    elif out["status"] == "error":
        why = out["vars"].get("why", "")
        logs = out["vars"].get("log") or []
        out["detail"] = (why + (": " + " | ".join(logs) if logs else "")).strip()
    return out


def esxi_ssh_hostvars(name, address_map=None, default_port=22):
    """The SSH address of a host: vmware_esxi_ssh_address_map[name] (address or address:port), else its vCenter name."""
    entry = (address_map or {}).get(name)
    host, port = str(name), int(default_port or 22)
    if isinstance(entry, dict):
        host = str(entry.get("host") or entry.get("address") or name)
        port = int(entry.get("port") or port)
    elif entry:
        text = str(entry)
        if text.count(":") == 1 and text.rsplit(":", 1)[1].isdigit():
            host, port = text.rsplit(":", 1)[0], int(text.rsplit(":", 1)[1])
        else:
            host = text
    return {"ansible_host": host, "ansible_port": port}


class FilterModule(object):
    def filters(self):
        return {
            "esxi_ssh_run_id": esxi_ssh_run_id,
            "esxi_ssh_openssl_config": esxi_ssh_openssl_config,
            "esxi_ssh_csr_script": esxi_ssh_csr_script,
            "esxi_ssh_install_script": esxi_ssh_install_script,
            "esxi_ssh_finish_script": esxi_ssh_finish_script,
            "esxi_ssh_script_result": esxi_ssh_script_result,
            "esxi_ssh_hostvars": esxi_ssh_hostvars,
        }
