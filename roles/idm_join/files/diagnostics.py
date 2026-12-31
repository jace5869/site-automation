"""Read-only, bounded IdM failure evidence. Never echo command lines or credentials."""
import datetime as dt
import glob
import json
import os
import re
import sys
import time
from collections import deque

LOG = '/var/log/ipaclient-install.log'
SENSITIVE = re.compile(
    r'(?i)passw(?:or)?d|passwd|pwd[=:]|credential|secret|token|cookie|authorization|bearer |private key|'
    r'argv|args=|ipa_session|\botp\b|(?:^|\s)-[wp]\s|://[^/\s]+@|-----|[A-Za-z0-9+/=]{64,}')
LEVEL = re.compile(r'(?:^|\s|\[)(?:ERROR|CRITICAL)\b[\]: ]*')
EXCEPTION = 'The ipa-client-install command failed, exception:'
FIXES = [
    (r'clock skew|skew too great|time difference', 'Clocks differ. Sync chrony with the IdM time source.'),
    (r'cannot resolve|could not resolve|failed to resolve|name or service not known|no such host|dns lookup|resolution failed',
     'Cannot resolve the IdM server. Check DNS and the server name.'),
    (r'cannot (?:contact|connect|reach)|connection (?:refused|timed out)|can.t contact|cannot find kdc|no ldap server|unreachable|no route|timed out',
     'Cannot reach the IdM server. Check its services, routing and firewall.'),
    (r'already (?:enrolled|joined|configured)|host is already',
     'Host already joined. Check the existing client and IdM host entry.'),
    (r'certificate verify|certificate verification|certificate.*not trusted|unknown ca|untrusted|not trusted|unable to get local issuer|self.signed|ca cert',
     'CA not trusted. Check the IdM CA chain and server name.'),
    (r'selinux|avc:|fapolicyd|permission denied|operation not permitted',
     'Access denied. Check SELinux and fapolicyd audit records and correct the policy or labels.'),
    (r'preauthentication failed|invalid credentials|password|\botp\b|invalid password|incorrect .*key',
     'One-time password wrong or already used. Check the host entry and request a fresh password.'),
    (r'\bdnf\b|\byum\b|package|\brpm\b', 'Package install failed. Check enabled repositories and dependencies.'),
    (r'restart|systemctl|\.service\b|failed to start|service .*failed',
     'Service failed to start. Check its configuration and system journal, then restart it.'),
]


def clean(line, secrets=()):
    for secret in secrets:
        if secret:
            line = line.replace(secret, '[redacted]')
    if SENSITIVE.search(line):
        return ''
    return ' '.join(line.split())[:400]


def diagnose(lines, stderr='', secrets=()):
    first = fallback = ''
    tail = deque(maxlen=20)
    for line in lines:
        level = LEVEL.search(line)
        if level and not first:
            first = line[level.end():].strip()
        if EXCEPTION in line:
            fallback = line.partition(EXCEPTION)[2].strip()
        safe = clean(line, secrets)
        if safe:
            tail.append(safe)
    cause = first or fallback or next((s for s in stderr.splitlines() if s.strip()), '')
    fix = next((hint for pattern, hint in FIXES if re.search(pattern, cause, re.I)), '')
    detail = clean(cause, secrets)
    return dict(cause=' '.join(filter(None, [detail, fix])) or 'Check the client installer log.',
                tail='\n'.join(tail)[-4000:])


def timestamp(line, now):
    # Directory Server includes its UTC offset. Apache and the KDC use server local time.
    try:
        if re.match(r'^\[\d\d/', line):
            value = re.sub(r'\.\d+ ', ' ', line[1:].split(']', 1)[0])
            return dt.datetime.strptime(value, '%d/%b/%Y:%H:%M:%S %z').timestamp()
        if line.startswith('['):
            value = re.sub(r'\.\d+ ', ' ', line[1:].split(']', 1)[0])
            return dt.datetime.strptime(value, '%a %b %d %H:%M:%S %Y').timestamp()
        if re.match(r'^\d{4}-', line):
            return dt.datetime.strptime(line[:19].replace('T', ' '), '%Y-%m-%d %H:%M:%S').timestamp()
        year = dt.datetime.fromtimestamp(now).year
        value = dt.datetime.strptime(str(year) + ' ' + line[:15], '%Y %b %d %H:%M:%S')
        if value.timestamp() > now + 86400:
            value = value.replace(year=year - 1)
        return value.timestamp()
    except (ValueError, OverflowError):
        return None


def server(start, now):
    result = []
    for path in ['/var/log/krb5kdc.log', '/var/log/httpd/error_log'] + glob.glob('/var/log/dirsrv/slapd-*/errors'):
        lines = deque(maxlen=5)
        try:
            with open(path, 'rb') as stream:
                stream.seek(max(0, os.fstat(stream.fileno()).st_size - 1024 * 1024))
                for raw in stream:
                    line = raw.decode(errors='replace')
                    stamp = timestamp(line, now)
                    if stamp is not None and start // 60 <= stamp // 60 <= now // 60:
                        safe = clean(line)
                        if safe:
                            lines.append(safe)
        except OSError:
            continue
        if lines:
            result.append(path + '\n' + '\n'.join(lines))
    return '\n'.join(result) or 'No readable matching log entries for these minutes.'


if __name__ == '__main__':
    if sys.argv[1] == 'server':
        print(server(int(sys.argv[2]), time.time()))
    elif sys.argv[1] in ('tail', 'summary'):
        secrets = [os.getenv('IDM_PASSWORD'), os.getenv('LAB_PASSWORD')]
        for line in sys.stdin:
            if sys.argv[1] == 'summary' and 'SA-IDMJ-' in line:
                # The job already filtered the message. Keep password-related advice.
                line = line[line.index('SA-IDMJ-'):].split('\\n')[0]
                for secret in secrets:
                    if secret:
                        line = line.replace(secret, '[redacted]')
                print(line.strip()[:600])
            else:
                print(clean(line, secrets) or '[redacted]')
    else:
        data = json.load(sys.stdin)
        try:
            with open(LOG, 'rb') as stream:
                info = os.fstat(stream.fileno())
                if info.st_ino == data['inode'] and info.st_size >= data['offset']:
                    stream.seek(data['offset'])
                lines = stream.read(8 * 1024 * 1024).decode(errors='replace').splitlines()
        except OSError:
            lines = []
        print(json.dumps(diagnose(lines, data['stderr'], [data['otp']])))
