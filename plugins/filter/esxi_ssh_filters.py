# -*- coding: utf-8 -*-
"""The ESXi certificate over SSH (1.157.0): the small shell scripts the jobs run on an ESXi host with
ansible.builtin.raw (busybox sh, the host's own openssl), the openssl request configuration they carry,
and the reading of what they print back. Every script prints "SA-ESXSSH key=value" lines (one status= line
last) so the job reads them without parsing openssl's own words. Each script first reads the host's own UUID
(esxcli system uuid get) and stops when it is not the one vCenter gave for the host (status=wrong_host): a key
or a certificate never lands on another host. Pure functions: tests/test_vmware_esxi_ssh.py."""
from __future__ import absolute_import, division, print_function
__metaclass__ = type

import ipaddress
import os
import re
import sys

try:
    from cryptography import x509
    HAS_CRYPTO = True
except ImportError:
    HAS_CRYPTO = False
try:
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "module_utils"))
    from site_vmware_cert_verify import signed_by  # noqa: E402
except ImportError:                             # cryptography missing: the bundle keeps every supplied certificate
    signed_by = None

RUN_RE = re.compile(r"^esxi-ssh-[0-9]{8}-[0-9]{4}(?:-job[0-9]+)?$")
KEY_DIR = "/etc/vmware/ssl"                   # the only place a key is ever written: ESXi's own, saved by auto-backup.sh
SUBJECT_KEYS = (("organization", "O"), ("organization_unit", "OU"), ("locality", "L"), ("state_or_province", "ST"),
                ("country", "C"), ("email_address", "emailAddress"))
KEY_BITS = (2048, 3072, 4096)
STATUS_LINE = re.compile(r"^SA-ESXSSH\s+(.*)$")
CSR_BLOCK = re.compile(r"-----BEGIN (?:NEW )?CERTIFICATE REQUEST-----[\s\S]+?-----END (?:NEW )?CERTIFICATE REQUEST-----")
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
SERVICES = ("hostd", "vpxa", "rhttpproxy")      # rhttpproxy serves 443 on ESXi 8 (Broadcom KB 377969): restarted too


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


ZERO_UUID = "00000000-0000-0000-0000-000000000000"


def _uuid(value):
    u = str(value or "").strip().lower()
    if not UUID_RE.match(u) or u == ZERO_UUID:
        raise ValueError("the host's UUID from vCenter is needed (hardware.systemInfo.uuid, not blank or all zero), not %r" % value)
    return u


def _name(value):
    """vCenter's name of the host for the FQDN check on the host: lower case, no trailing dot; '' for an IP address (then
    only the UUID is compared)."""
    n = str(value or "").strip().lower().rstrip(".")
    if not n:
        raise ValueError("vCenter's name of the host is needed for the identity check")
    try:
        ipaddress.ip_address(n.split("%", 1)[0])
        return ""
    except ValueError:
        pass
    if "'" in n or re.search(r"\s", n):
        raise ValueError("not a host name: %r" % value)
    return n


def _key_dir(key_dir):
    if str(key_dir or KEY_DIR) != KEY_DIR:
        raise ValueError("a key is written to %s only (ESXi's own certificate folder, saved by auto-backup.sh), never to %s" % (KEY_DIR, key_dir))
    return KEY_DIR


# the host's own identity, checked before anything is made, written or removed: never another host. The UUID (esxcli system
# uuid get = vCenter's hardware.systemInfo.uuid, never blank or all zero) AND the name (hostname -f against vCenter's name of the
# host; a short name on either side is compared label to label; an IP address as vCenter's name: the UUID alone).
UUID_CHECK = ('U=$(esxcli system uuid get 2>/dev/null | tr -d " \\r" | tr "A-Z" "a-z")\n'
              '[ -n "$U" ] && [ "$U" = "$EXP_UUID" ] && [ "$U" != "%s" ] || { echo "SA-ESXSSH status=wrong_host uuid=${U:-none} expected=$EXP_UUID"; exit 0; }\n'
              'F=$( (hostname -f 2>/dev/null || uname -n 2>/dev/null) | tr -d " \\r" | tr "A-Z" "a-z" | sed "s/\\.$//")\n'
              'if [ -n "$EXP_NAME" ]; then case "$EXP_NAME" in *.*) EN_SHORT="${EXP_NAME%%%%.*}";; *) EN_SHORT="$EXP_NAME";; esac; '
              'case "$F" in *.*) F_SHORT="${F%%%%.*}";; *) F_SHORT="$F";; esac; '
              '[ -n "$F" ] && { [ "$F" = "$EXP_NAME" ] || { [ "$F_SHORT" = "$EN_SHORT" ] && { [ "$F" = "$F_SHORT" ] || [ "$EXP_NAME" = "$EN_SHORT" ]; }; }; } '
              '|| { echo "SA-ESXSSH status=wrong_host uuid=$U fqdn=${F:-none} expected_name=$EXP_NAME"; exit 0; }; fi' % ZERO_UUID)
# SSH turned off on the host itself as the very last thing (vim-cmd, else the SSH service script), detached so the session ends
# cleanly first: the fallback when vCenter's service API cannot stop TSM-SSH (the host disconnected after its certificate changed)
SSH_OFF = ('echo "SA-ESXSSH ssh_off=host"\n'
           'nohup sh -c "sleep 2; vim-cmd hostsvc/disable_ssh >/dev/null 2>&1; vim-cmd hostsvc/stop_ssh >/dev/null 2>&1 || /etc/init.d/SSH stop >/dev/null 2>&1" >/dev/null 2>&1 </dev/null &')
# (1.157.0 final check: disable_ssh only turns autostart off - the service is STOPPED as well, always)
AUTO_BACKUP = ('if [ -x /sbin/auto-backup.sh ]; then /sbin/auto-backup.sh >/dev/null 2>&1 && echo "SA-ESXSSH persisted=yes" '
               '|| echo "SA-ESXSSH persisted=failed"; else echo "SA-ESXSSH persisted=no_auto_backup"; fi')
AUTO_BACKUP_RC = 'if [ -x /sbin/auto-backup.sh ]; then /sbin/auto-backup.sh >/dev/null 2>&1; AB=$?; else AB=1; fi'   # missing = NOT saved'
PUBKEY_OF_KEY = 'openssl pkey -in "%s" -pubout -outform DER 2>/dev/null | openssl dgst -sha256 -r 2>/dev/null | cut -d" " -f1'
PUBKEY_OF_CERT = ('openssl x509 -in "%s" -noout -pubkey 2>/dev/null | openssl pkey -pubin -pubout -outform DER 2>/dev/null '
                  '| openssl dgst -sha256 -r 2>/dev/null | cut -d" " -f1')
SHA_OF_CERT = 'openssl x509 -in "%s" -outform DER 2>/dev/null | openssl dgst -sha256 -r 2>/dev/null | cut -d" " -f1'
RESTARTS = "\n".join(['/etc/init.d/%s restart >"$T/%s.log" 2>&1; RC_%s=$?' % (s, s, s) for s in SERVICES] + [
    '[ "$RC_hostd" = 0 ] || tail -3 "$T/hostd.log" | sed "s/^/SA-ESXSSH hostd_log=/"',
    '[ "$RC_rhttpproxy" = 0 ] || tail -3 "$T/rhttpproxy.log" | sed "s/^/SA-ESXSSH rhttpproxy_log=/"'])
RC_WORDS = " ".join("%s_rc=$RC_%s" % (s, s) for s in SERVICES)
# the put-back from the .<stamp>.bak pair - the same lines in the install's trap, the finish script's put_back and inspect.
# A rename that fails: nothing more is done on the mismatched pair (no auto-backup.sh, no restart) - the exact files are said.
PUT_BACK = "\n".join([
    'if cp "$D/rui.crt.$S.bak" "$D/rui.crt.pb" && cp "$D/rui.key.$S.bak" "$D/rui.key.pb" && mv -f "$D/rui.crt.pb" "$D/rui.crt" && mv -f "$D/rui.key.pb" "$D/rui.key"; then',
    '  chmod 1444 "$D/rui.crt" 2>/dev/null; chmod 1400 "$D/rui.key" 2>/dev/null',
    '  ' + AUTO_BACKUP_RC,
    '  for s in %s; do /etc/init.d/$s restart >/dev/null 2>&1; done' % " ".join(SERVICES),
    '  [ "$AB" = 0 ] && echo "SA-ESXSSH status=put_back stamp=$S" || echo "SA-ESXSSH status=put_back_unsaved stamp=$S"',
    'else',
    '  rm -f "$D/rui.crt.pb" "$D/rui.key.pb" 2>/dev/null',
    '  echo "SA-ESXSSH status=put_back_failed stamp=$S files=$D/rui.crt,$D/rui.key backups=$D/rui.crt.$S.bak,$D/rui.key.$S.bak"',
    'fi'])
# the live pair and port 443 on the host itself (an inspection after a lost session): what 443 serves right now
# a handshake deadline (busybox timeout when the host has it) so a listener that stalls never blocks put-back or SSH off
PROBE_443 = ('T10=""; command -v timeout >/dev/null 2>&1 && T10="timeout 10"; '
             'SV=$(echo | $T10 openssl s_client -connect 127.0.0.1:443 2>/dev/null | openssl x509 -outform DER 2>/dev/null | openssl dgst -sha256 -r 2>/dev/null | cut -d" " -f1)')
# after a restart the proxy may take a while: up to 12 probes 5 s apart before 443 counts as not serving the new pair
PROBE_443_WAIT = ('N=0; while [ "$N" -lt 12 ]; do ' + PROBE_443 + '; [ "$SV" = "$CS" ] && break; N=$((N+1)); sleep 5; done')


def esxi_ssh_csr_script(item, key_bits=2048, key_dir=KEY_DIR, replace=False, ssh_off=False):
    """The CSR made ON the host: the host's UUID checked first; a fresh work folder (mktemp -d, 0700, removed on every
    exit); a new RSA key written once, with noclobber, as /etc/vmware/ssl/rui-pending-<run>.key (0400 root + the sticky
    bit, so /sbin/auto-backup.sh keeps it across a reboot); the CSR printed back. item: {run, cn, sans, fields, host_uuid}.
    A pending key of another run on the host is refused unless replace (then removed: its CSR is dead)."""
    run = str(item.get("run", ""))
    if not RUN_RE.match(run):
        raise ValueError("not a run id: %s" % run)
    d = _key_dir(key_dir)
    uuid = _uuid(item.get("host_uuid"))
    name = _name(item.get("vc_name") or item.get("name"))
    cnf = esxi_ssh_openssl_config(item.get("cn", ""), item.get("sans") or [], item.get("fields") or {}, key_bits)
    bits = int(key_bits or 2048)
    return "\n".join([
        "set -u",
        "umask 077",
        "D=%s; RUN=%s; EXP_UUID=%s; EXP_NAME=%s; K=\"$D/rui-pending-$RUN.key\"" % (_sh(d), _sh(run), _sh(uuid), _sh(name)),
        UUID_CHECK,
        '[ -d "$D" ] || { echo "SA-ESXSSH status=error why=no_ssl_dir dir=$D"; exit 0; }',
        'T=$(mktemp -d /tmp/sa-esxssh.XXXXXX 2>/dev/null) && [ -d "$T" ] && chmod 700 "$T" || { echo "SA-ESXSSH status=error why=cannot_make_tmp"; exit 0; }',
        # a signal at any point: the work folder removed and the script ENDS (never on to openssl with a vacated path)
        "trap 'rm -rf \"$T\"' EXIT",
        "trap 'rm -rf \"$T\"; echo \"SA-ESXSSH status=error why=interrupted\"; exit 1' HUP INT TERM",
        'OTHER=$(ls "$D"/rui-pending-*.key 2>/dev/null | grep -v "^$K\\$" | head -5 | tr "\\n" "," | sed "s/,$//")',
        'if [ -n "$OTHER" ]; then',
        '  if [ %s = 1 ]; then rm -f "$D"/rui-pending-*.key; echo "SA-ESXSSH replaced_keys=$OTHER";' % _sh("1" if replace else "0"),
        '  else echo "SA-ESXSSH status=pending_key other=$OTHER"; exit 0; fi',
        "fi",
        '[ -e "$K" ] && { echo "SA-ESXSSH status=error why=key_exists path=$K"; exit 0; }',
        "cat > \"$T/req.cnf\" <<'SA_CNF_END'",
        _heredoc_safe(cnf, "SA_CNF_END").rstrip("\n"),
        "SA_CNF_END",
        '[ -d "$T" ] && [ ! -e "$T/key" ] && [ ! -e "$T/req.csr" ] || { echo "SA-ESXSSH status=error why=work_dir_changed"; exit 1; }',
        'if ! openssl req -new -newkey rsa:%d -nodes -keyout "$T/key" -out "$T/req.csr" -config "$T/req.cnf" >"$T/openssl.log" 2>&1; then' % bits,
        '  echo "SA-ESXSSH status=error why=openssl_req"; sed "s/^/SA-ESXSSH log=/" "$T/openssl.log" | head -5; exit 0',
        "fi",
        'chmod 400 "$T/key"',
        '( set -C; cat "$T/key" > "$K" ) 2>/dev/null && chmod 1400 "$K" || { rm -f "$K"; echo "SA-ESXSSH status=error why=cannot_write_key path=$K"; exit 0; }',
        AUTO_BACKUP,
        'PUB=$(%s)' % (PUBKEY_OF_KEY % "$K"),
        'echo "SA-ESXSSH esxi=$(vmware -v 2>/dev/null | tr \' \' _)"',
        'echo "SA-ESXSSH openssl=$(openssl version 2>/dev/null | tr \' \' _)"',
        'echo "SA-ESXSSH uuid=$U"',
        'echo "SA-ESXSSH status=made key_path=$K pubkey_sha256=$PUB bits=%d"' % bits,
        'cat "$T/req.csr"',
        SSH_OFF if ssh_off else "",
        "",
    ])


def esxi_ssh_install_script(item, ssl_dir=KEY_DIR):
    """The issued certificate written ON the host as rui.crt (the leaf, then its intermediates), the staged key as
    rui.key, after a timestamped backup (rui.crt.<stamp>.bak, rui.key.<stamp>.bak, 0400 + sticky); then hostd, vpxa and
    rhttpproxy restarted. Nothing is written unless the host's UUID is the expected one and the staged key matches the
    certificate's public key (both checked on the host). One script: the new pair is written beside the old one and
    renamed into place; from the first rename on, any failure or a lost SSH session (trap) puts the backup back.
    item: {run, key_path, cert_pem, cert_pubkey_sha256, stamp, host_uuid}."""
    run = str(item.get("run", ""))
    if not RUN_RE.match(run):
        raise ValueError("not a run id: %s" % run)
    d = _key_dir(ssl_dir)
    uuid = _uuid(item.get("host_uuid"))
    name = _name(item.get("vc_name") or item.get("name"))
    stamp = re.sub(r"[^0-9A-Za-z-]", "", str(item.get("stamp", "")))
    if not stamp:
        raise ValueError("the install needs a backup stamp")
    key_path = str(item.get("key_path", ""))
    if not re.match(r"^/[A-Za-z0-9/._-]+$", key_path) or "/../" in key_path or not key_path.startswith(KEY_DIR + "/rui-pending-"):
        raise ValueError("not a staged key path: %s" % key_path)
    exp = str(item.get("cert_pubkey_sha256", "")).lower()
    if not re.match(r"^[0-9a-f]{64}$", exp):
        raise ValueError("the certificate's public key SHA-256 is needed (64 hex characters)")
    pem = str(item.get("cert_pem", "")).strip()
    if not pem.startswith("-----BEGIN CERTIFICATE-----") or "-----END CERTIFICATE-----" not in pem or "PRIVATE KEY" in pem:
        raise ValueError("cert_pem must be PEM certificates, the leaf first (never a key)")
    return "\n".join([
        "set -u",
        "umask 077",
        "D=%s; K=%s; S=%s; RUN=%s; EXP=%s; EXP_UUID=%s; EXP_NAME=%s; STAGE=0; T=''" % (_sh(d), _sh(key_path), _sh(stamp), _sh(run), _sh(exp), _sh(uuid), _sh(name)),
        # from STAGE 1 (the backup made, the swap begun) until STAGE 2 (both renamed) any exit puts the backup back
        "restore() {",
        '  [ "$STAGE" = 1 ] || return 0',
        '  STAGE=0',
        "\n".join("  " + line for line in PUT_BACK.splitlines()),
        "}",
        "trap 'restore; [ -n \"$T\" ] && rm -rf \"$T\"' EXIT",
        "trap 'restore; [ -n \"$T\" ] && rm -rf \"$T\"; exit 1' HUP INT TERM",
        UUID_CHECK,
        'T=$(mktemp -d /tmp/sa-esxssh.XXXXXX 2>/dev/null) && [ -d "$T" ] && chmod 700 "$T" || { T=""; echo "SA-ESXSSH status=error why=cannot_make_tmp"; exit 0; }',
        '[ -f "$K" ] || { echo "SA-ESXSSH status=no_key key_path=$K"; exit 0; }',
        'KS=$(%s)' % (PUBKEY_OF_KEY % "$K"),
        '[ "$KS" = "$EXP" ] || { echo "SA-ESXSSH status=key_mismatch key_pubkey_sha256=$KS expected=$EXP"; exit 0; }',
        "cat > \"$T/new.crt\" <<'SA_CRT_END'",
        _heredoc_safe(pem, "SA_CRT_END").rstrip("\n"),
        "SA_CRT_END",
        'CS=$(%s)' % (PUBKEY_OF_CERT % "$T/new.crt"),
        '[ "$CS" = "$EXP" ] || { echo "SA-ESXSSH status=cert_mismatch cert_pubkey_sha256=$CS expected=$EXP"; exit 0; }',
        '[ -f "$D/rui.crt" ] && [ -f "$D/rui.key" ] || { echo "SA-ESXSSH status=error why=no_rui_files dir=$D"; exit 0; }',
        'BS=$(%s)' % (SHA_OF_CERT % "$D/rui.crt"),
        'cp -p "$D/rui.crt" "$D/rui.crt.$S.bak" && cp -p "$D/rui.key" "$D/rui.key.$S.bak" && chmod 1400 "$D/rui.crt.$S.bak" "$D/rui.key.$S.bak" '
        '|| { echo "SA-ESXSSH status=error why=backup_failed"; exit 0; }',
        'echo "SA-ESXSSH backup=$S backup_sha256=$BS"',
        '( set -C; cat "$T/new.crt" > "$D/rui.crt.new" && cat "$K" > "$D/rui.key.new" ) 2>/dev/null || { rm -f "$D/rui.crt.new" "$D/rui.key.new"; echo "SA-ESXSSH status=error why=cannot_write_new"; exit 0; }',
        'STAGE=1',
        'mv -f "$D/rui.crt.new" "$D/rui.crt" && mv -f "$D/rui.key.new" "$D/rui.key" || { echo "SA-ESXSSH status=write_failed backup=$S"; exit 0; }',
        'STAGE=2',
        'chmod 1444 "$D/rui.crt" 2>/dev/null; chmod 1400 "$D/rui.key" 2>/dev/null',
        AUTO_BACKUP,
        RESTARTS,
        'echo "SA-ESXSSH status=installed backup=$S backup_sha256=$BS %s"' % RC_WORDS,
        "",
    ])


def esxi_ssh_finish_script(item, ssl_dir=KEY_DIR):
    """After the verification: put_back (the backup over rui.crt/rui.key, the services restarted; the staged key stays for
    another try; put_back_unsaved when auto-backup.sh failed - a reboot would bring the new pair back), clean (the staged
    key removed; the backups stay), or inspect (after a script that gave no status: the live pair checked - a certificate
    and key that do not match are put back from the backup; status=consistent otherwise). item: {action, stamp, key_path}."""
    action = str(item.get("action", ""))
    d = _key_dir(ssl_dir)
    uuid = _uuid(item.get("host_uuid"))
    name = _name(item.get("vc_name") or item.get("name"))
    stamp = re.sub(r"[^0-9A-Za-z-]", "", str(item.get("stamp", "")))
    key_path = str(item.get("key_path", ""))
    new_sha = re.sub(r"[^0-9a-f]", "", str(item.get("new_sha256", "")).lower())
    ssh_off = bool(item.get("ssh_off"))
    if action not in ("put_back", "clean", "inspect", "ssh_off"):
        raise ValueError("action is put_back, clean, inspect or ssh_off, not %s" % action)
    if action in ("put_back", "inspect") and not stamp:
        raise ValueError("the %s needs the backup stamp" % action)
    if action == "clean" and (not re.match(r"^/[A-Za-z0-9/._-]+$", key_path) or not key_path.startswith(KEY_DIR + "/rui-pending-")):
        raise ValueError("clean removes a staged rui-pending key only, not %s" % key_path)
    if action == "ssh_off" and not ssh_off:
        raise ValueError("ssh_off needs ssh_off: true")
    head = ["set -u", "umask 077", "D=%s; S=%s; K=%s; EXP_UUID=%s; EXP_NAME=%s; NEW=%s" % (_sh(d), _sh(stamp), _sh(key_path), _sh(uuid), _sh(name), _sh(new_sha)),
            UUID_CHECK]                          # the same guard as the CSR and the install: never another host's files
    tail = [SSH_OFF] if ssh_off else []
    if action == "put_back":
        body = ['[ -f "$D/rui.crt.$S.bak" ] && [ -f "$D/rui.key.$S.bak" ] || { echo "SA-ESXSSH status=no_backup stamp=$S"; exit 0; }', PUT_BACK]
    elif action == "inspect":
        body = [
            'CP=$(%s)' % (PUBKEY_OF_CERT % "$D/rui.crt"),
            'KP=$(%s)' % (PUBKEY_OF_KEY % "$D/rui.key"),
            'CS=$(%s)' % (SHA_OF_CERT % "$D/rui.crt"),
            'rm -f "$D/rui.crt.new" "$D/rui.key.new" "$D/rui.crt.pb" "$D/rui.key.pb" 2>/dev/null',
            'if [ -n "$CP" ] && [ "$CP" = "$KP" ]; then',
            # the pair matches: port 443 must serve it - rhttpproxy may have been left stopped by the lost session
            '  ' + PROBE_443,
            '  if [ "$SV" != "$CS" ]; then /etc/init.d/rhttpproxy restart >/dev/null 2>&1; ' + PROBE_443_WAIT + '; fi',
            '  if [ "$SV" = "$CS" ]; then echo "SA-ESXSSH status=consistent cert_sha256=$CS served_sha256=$SV"; exit 0; fi',
            '  if [ "$CS" != "$NEW" ] || [ ! -f "$D/rui.crt.$S.bak" ]; then echo "SA-ESXSSH status=not_serving cert_sha256=$CS served_sha256=${SV:-none}"; exit 0; fi',
            '  echo "SA-ESXSSH note=new_pair_not_served_put_back served_sha256=${SV:-none}"',
            'else',
            '  [ -f "$D/rui.crt.$S.bak" ] && [ -f "$D/rui.key.$S.bak" ] || { echo "SA-ESXSSH status=inconsistent_no_backup cert_sha256=$CS"; exit 0; }',
            'fi',
            PUT_BACK,
        ]
    elif action == "clean":
        body = ['rm -f "$K" 2>/dev/null', AUTO_BACKUP, 'echo "SA-ESXSSH status=cleaned key_path=$K"']
    else:
        body = ['echo "SA-ESXSSH status=ssh_off_only"']
    return "\n".join(head + body + tail + [""])


def esxi_ssh_script_result(raw):
    """What a script printed, from the registered raw result: {status, vars, csr, detail, reachable}.
    status: the script's own (made, installed, put_back, put_back_unsaved, cleaned, consistent, not_serving, ssh_off_only, no_key,
    key_mismatch, cert_mismatch, wrong_host, pending_key, write_failed, no_backup, put_back_failed, inconsistent_no_backup, error), or
    unreachable (SSH failed), skipped (a dry run: raw does not run), error (the command ended without a status line)."""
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
            if key in ("log", "hostd_log", "rhttpproxy_log"):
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


def is_root_pem(pem):
    """A root: the certificate's signature verifies with its own public key (a rollover intermediate with the same subject
    and issuer name is NOT a root). Without cryptography nothing is taken as a root."""
    if not HAS_CRYPTO or signed_by is None:
        return False
    try:
        c = x509.load_pem_x509_certificate(str(pem).encode("utf-8"))
        return bool(signed_by(c, c))
    except Exception:                           # noqa: BLE001
        return False


def esxi_ssh_cert_bundle(cert, chain):
    """What goes into rui.crt: the leaf, then EVERY supplied certificate that is not a root, in chain order (ESXi serves
    the file as the TLS chain; Broadcom KB 2001780 / KB 377969). A root = self-signed by signature, never by subject == issuer.
    cert, chain: describe_cert records (pem, sha256)."""
    leaf = str(cert.get("pem", "")).strip()
    parts, seen = [leaf], {str(cert.get("sha256", "")).lower()}
    for c in chain or []:
        pem = str(c.get("pem", "")).strip()
        sha = str(c.get("sha256", "")).lower()
        if not pem or sha in seen or is_root_pem(pem):
            continue
        seen.add(sha)
        parts.append(pem)
    return "\n".join(parts) + "\n"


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
            "esxi_ssh_cert_bundle": esxi_ssh_cert_bundle,
        }
