"""Read-only checks on the client. Passed on stdin, including before ipa-client exists."""
import email.utils
import http.client
import json
import os
import re
import socket
import ssl
import subprocess
import sys
import time
from pathlib import Path


def run(*args, timeout=15):
    try:
        p = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           env=dict(os.environ, LC_ALL='C'), timeout=timeout)
        return p.returncode, p.stdout.decode(errors='replace').strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, str(exc)


def read(path):
    try:
        return Path(path).read_text(errors='replace')
    except FileNotFoundError:
        return ''


def fqdn(name):
    return (len(name) <= 253 and '.' in name and name.split('.')[0] != 'localhost'
            and not name.rsplit('.', 1)[-1].isdigit()
            and all(re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', label)
                    for label in name.split('.')))


def error(state, code, message):
    state['error'] = 'SA-IDMJ-%02d: %s See IDM_JOIN.md#sa-idmj-%02d' % (code, message, code)
    return state


def state_of(realm, user):
    name = socket.gethostname().lower()
    conf = read('/etc/ipa/default.conf')
    domains = {d.lower() for d in re.findall(r'(?im)^\s*domain\s*=\s*([^\s#;]+)', conf)}
    realms = re.findall(r'(?im)^\s*realm\s*=\s*([^\s#;]+)', conf)
    configured_realm = realm in realms
    # A configured DNS domain can differ from its Kerberos realm. Only map the
    # DNS name if the client configuration independently confirms the realm.
    def from_domain(value):
        if value.lower() == realm.lower() or (configured_realm and value.lower() in domains):
            return realm
        return value

    names = re.findall(r'(?im)^\s*host\s*=\s*([^\s#;]+)', conf)
    # realmd can be absent, and a damaged IPA client may have only a keytab or SSSD left.
    rc, listing = run('realm', 'list', '--name-only')
    if not rc:
        realms.extend(from_domain(value) for value in listing.split())
    rc, keys = run('klist', '-k', '/etc/krb5.keytab')
    principals = re.findall(r'(?m)^\s*\d+\s+([^\s@]+)@(\S+)', keys) if not rc else []
    unreadable = os.path.lexists('/etc/krb5.keytab') and not principals
    for principal, domain in principals:
        realms.append(domain)
        if principal.lower().startswith('host/'):
            names.append(principal.split('/', 1)[1])
    sssd = read('/etc/sssd/sssd.conf')
    # Split on the opening bracket too. Python 3.6 on RHEL 8 cannot split on an empty match.
    for section in re.split(r'(?m)^[ \t]*\[', sssd)[1:]:
        match = re.match(r'(?i)domain/([^]]+)\]', section)
        if not match:
            continue
        hints = re.findall(r'(?im)^\s*krb5_realm\s*=\s*([^\s#;]+)', section)
        hints.extend(from_domain(value) for value in re.findall(
            r'(?im)^\s*(?:ipa_domain|ad_domain)\s*=\s*([^\s#;]+)', section))
        if not hints and re.search(r'(?im)^\s*id_provider\s*=\s*(ipa|ad)\b', section):
            hints = [from_domain(match.group(1))]
        realms.extend(hints)
    state = dict(name=name, configured=bool(conf), realms=sorted(set(realms)), error='')
    if not fqdn(name):
        return error(state, 2, 'Set a lower-case full host name such as app01.corp.example.mil.')
    if (unreadable or any(r != realm for r in realms) or any(h.lower() != name for h in names)
            or os.path.exists('/etc/ipa/server.conf')):
        return error(state, 3, 'Unreadable keytab, another realm, host identity or IdM server detected. Check the inventory and realm membership.')
    if not re.fullmatch(r'[a-zA-Z0-9_][a-zA-Z0-9_.@-]*', user):
        return error(state, 4, 'Set idm_join_test_user to an IdM login.')
    if any(line.partition(':')[0] == user for line in read('/etc/passwd').splitlines()):
        return error(state, 15, 'The test user idm_join_test_user is local in /etc/passwd. Choose an IdM-only login.')
    state['joined'] = bool(conf or realms or Path('/etc/krb5.keytab').exists()
                           or Path('/var/lib/ipa-client/sysrestore/sysrestore.index').exists())
    if state['joined']:
        rc, detail = run('kinit', '-c', 'MEMORY:sa-idmj', '-k', 'host/%s@%s' % (name, realm))
        state['keytab'] = not rc
        state['kinit'] = detail[-240:]
        state['sssd'] = run('systemctl', 'is-active', 'sssd')[0] == 0
        state['identity'] = run('getent', '-s', 'sss', 'passwd', user)[0] == 0 and run('id', '--', user)[0] == 0
        state['healthy'] = state['keytab'] and state['sssd'] and state['identity'] and configured_realm
        if state['keytab'] and state['sssd'] and not state['identity']:
            return error(state, 15, 'The test user idm_join_test_user was not found through SSSD: check the name (%s).' % user)
    else:
        state['healthy'] = False
    state['pending'] = read('/var/lib/site-automation-idm-join.pending').strip()[:500]
    return state


def clock_delta(server):
    # Anonymous Date only. A skewed clock can itself make certificate validation fail.
    # All credentialed connections are separate and verified in the execution environment.
    conn = http.client.HTTPSConnection(server, timeout=8, context=ssl._create_unverified_context())
    try:
        conn.request('HEAD', '/ipa/ui/')
        date = conn.getresponse().getheader('Date', '')
        return abs(int(time.time()) - int(email.utils.parsedate_to_datetime(date).timestamp()))
    finally:
        conn.close()


def preflight(state, server):
    name = state['name']
    if not fqdn(server):
        return error(state, 5, 'Set the IdM server FQDN or check LDAP SRV and dig in the EE.')
    state['crypto'] = run('update-crypto-policies', '--show')[1]
    state['fips'] = read('/proc/sys/crypto/fips_enabled').strip() or 'unknown'
    state['dns'] = {}
    try:
        for address in sorted({i[4][0] for i in socket.getaddrinfo(name, None)}):
            try:
                state['dns'][address] = socket.gethostbyaddr(address)[0]
            except OSError:
                state['dns'][address] = 'no reverse name'
    except OSError:
        state['dns_note'] = 'no forward address'
    try:
        socket.getaddrinfo(server, None)
    except OSError:
        return error(state, 5, 'Cannot resolve %s. Check DNS and idm_join_server.' % server)
    blocked = []
    for port in (443, 88, 464, 389, 636):
        try:
            socket.create_connection((server, port), timeout=5).close()
        except OSError:
            blocked.append(str(port))
    if blocked:
        return error(state, 6, 'Allow TCP %s from this host to %s.' % (', '.join(blocked), server))
    try:
        state['skew_seconds'] = clock_delta(server)
    except (OSError, ValueError, TypeError, OverflowError, http.client.HTTPException):
        return error(state, 7, 'Cannot read the server HTTPS Date. Check TLS policy and the IdM web service.')
    if state['skew_seconds'] >= 300:
        return error(state, 7, 'Clock difference %s s. Sync chrony with the IdM time source.' % state['skew_seconds'])
    rc, packages = run('dnf', '-q', '--showduplicates', 'list', 'ipa-client', 'freeipa-client', timeout=120)
    if rc or not re.search(r'(?m)^(?:free)?ipa-client\.\S+\s+\S+\s+(?!@)\S+', packages):
        # Repository diagnostics can contain URLs with credentials.
        state['dnf'] = 'dnf list returned %s' % rc
        return error(state, 8, 'Enable a working repository providing ipa-client and refresh its metadata.')
    return state


if __name__ == '__main__':
    mode, server, realm, user = sys.argv[1:]
    result = state_of(realm, user)
    if mode == 'check' and not result['error'] and (not result['healthy'] or result.get('pending')):
        preflight(result, server)
    print(json.dumps(result))
