#!/usr/bin/env python3
"""Exercise the playbook on localhost with a stand-in at the HTTPS transport."""
import json
import os
from pathlib import Path
import shutil
import io
import http.client
import ssl
import subprocess
import sys
import tempfile
import urllib.parse
from http.server import BaseHTTPRequestHandler

ROOT = Path(__file__).resolve().parents[2]
SERVER = 'idm1.corp.example.mil'
HOST = 'app01.corp.example.mil'
PEER = 'app02.corp.example.mil'
OTP = 'client-$HOME-A1b2'
PW = 'account-&-secret'
SESSION = 'opaque-session'


class Idm(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, data, **headers):
        self.send_response(200)
        for key, value in headers.items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        assert self.path == '/ipa/config/ca.crt'
        if os.environ['MODE'] == 'badca':
            self.send_error(403)
            return
        self.send((self.server / "ca.pem").read_bytes())

    def do_POST(self):
        data = self.rfile.read(int(self.headers['Content-Length']))
        assert self.headers['Referer'] == 'https://' + SERVER + '/ipa'
        if self.path == '/ipa/session/login_password':
            assert self.headers['Accept'] == 'text/plain'
            assert urllib.parse.parse_qs(data.decode()) == dict(user=['svc_join'], password=[PW])
            if os.environ['MODE'] == 'expired':
                self.send_response(401)
                self.send_header('X-IPA-Rejection-Reason', 'password-expired')
                self.end_headers()
                return
            return self.send(b'', **{'Set-Cookie': 'ipa_session=' + SESSION + '; Path=/ipa; Secure; HttpOnly'})
        assert self.path == '/ipa/session/json'
        assert self.headers['Accept'] == 'application/json'
        assert self.headers['Cookie'] == 'ipa_session=' + SESSION
        request = json.loads(data)
        method = request['method']
        (name,), opts = request['params']
        target = name if method.startswith('host_') else opts['host'][0]
        assert target == HOST or (os.environ['MODE'] == 'lost_before' and target == PEER)
        with (self.server / ('calls' if target == HOST else 'peer_calls')).open('a') as f:
            print(method, file=f)
        result, error = dict(result={}), None
        if method == 'host_show':
            if os.environ['MODE'] == 'staged':
                result['result'] = dict(has_password=True, has_keytab=False)
            elif os.environ['MODE'] == 'precreated':
                result['result'] = dict(has_keytab=False, memberof_hostgroup=['LiNUX'])
            else:
                error = dict(code=4001, name='NotFound')
        elif method == 'host_add':
            if not opts.get('force'):
                error = dict(code=4019, name='DNSNotARecordError')
        elif method == 'host_mod':
            if opts.get('random'):
                result['result']['randompassword'] = OTP
            else:
                assert opts == dict(setattr=['userpassword='])
                (self.server / 'invalidate').touch()
                if os.environ['MODE'] == 'lost_revoke':
                    error = dict(code=2100, name='ACIError')
                elif os.environ['MODE'] != 'lost_during':
                    error = dict(code=4202, name='EmptyModlist')
        elif method in ('hostgroup_add_member', 'hostgroup_remove_member'):
            assert opts == dict(host=[target])
            result['completed'] = int(name not in ('missing', 'auto'))
            if method == 'hostgroup_remove_member':
                assert name == 'linux'
                if os.environ['MODE'] == 'lost_group_denied':
                    error = dict(code=2100, name='ACIError')
            if name == 'auto':
                assert method == 'hostgroup_add_member'
                result['failed'] = dict(member=dict(host=[[HOST, 'This entry is already a member']]))
        else:
            raise AssertionError(method)
        self.send(json.dumps(dict(error=error, result=result, id=0)).encode(), **{'Content-Type': 'application/json'})


def connect(conn):
    """Serve one HTTP exchange in the module process. No listener or open port."""
    assert conn.host == SERVER
    lab = Path(os.environ['LAB'])
    assert conn._context.verify_mode == ssl.CERT_REQUIRED and conn._context.check_hostname
    assert ssl.PEM_cert_to_DER_cert((lab / 'ca.pem').read_text()) in conn._context.get_ca_certs(binary_form=True)

    class Exchange:
        def __init__(self):
            self.data = io.BytesIO()

        def sendall(self, data):
            self.data.write(data)

        def makefile(self, mode, *args):
            request = io.BytesIO(self.data.getvalue())
            self.data = io.BytesIO()
            self.makefile = lambda *args: request
            Idm(self, None, lab)
            return io.BytesIO(self.data.getvalue())

        def close(self):
            pass

    conn.sock = Exchange()


def run(work, core):
    work = Path(work)
    role = work / 'roles/idm_join'
    shutil.copytree(ROOT / 'roles/idm_join', role)
    # Isolate all effects on the machine. Keep the actual URI module, argv, proof and rescue paths.
    enroll = role / 'tasks/enroll.yml'
    text = enroll.read_text()
    dnf = 'ansible.builtin.dnf:\n    name: ipa-client\n    state: present'
    assert dnf in text
    enroll.write_text(text.replace(dnf, 'ansible.builtin.command: /bin/true'))
    for path in [*role.glob('tasks/*.yml'), role / 'files/diagnostics.py']:
        source = path.read_text().replace('  delay: 3', '  delay: 0').replace('/var/log/ipaclient-install.log', str(work / 'test.log'))
        source = source.replace('/var/lib/site-automation-idm-join.pending', str(work / 'pending'))
        source = source.replace('/var/log/krb5kdc.log', str(work / 'kdc.log'))
        source = source.replace('/var/log/httpd/', str(work / 'httpd/')).replace('/var/log/dirsrv/', str(work / 'dirsrv/'))
        path.write_text(source)
    # No AAP requests. A rejected update must leave the verified join successful.
    modules = work / 'plugins/module_utils'
    modules.mkdir(parents=True)
    (modules / 'site_aap.py').write_text('''
import os
from pathlib import Path
def connection(): return {}
class Api:
    def __init__(self, conn, ca_path, timeout):
        Path(os.environ['LAB'], 'sync_ca').write_text(ca_path)
    def probe(self): return 'failed'
''')
    diagnostic = role / 'files/diagnostics.py'
    diagnostic.write_text(diagnostic.read_text().replace('def server(start, now):',
                          'def server(start, now):\n    open(os.environ["LAB"] + "/server_read", "w").close()'))
    (work / 'test.log').write_text('ERROR stale failure\n')
    reach = role / 'tasks/reach.yml'
    reach.write_text(reach.read_text().replace('test "$(id -u)" = 0', 'test "$MODE" != python || exit 18; test "$MODE" != sudo')
                     .replace('raw: id -u', 'raw: test "$MODE" != login'))
    main = role / 'tasks/main.yml'
    stop = '    - name: IdM | stop only the disconnected host'
    main.write_text(main.read_text().replace(stop, """
    - name: Dump every host and its facts after cleanup
      ansible.builtin.debug:
        var: hostvars
""" + stop))
    act = work / 'roles/site_act/tasks'
    act.mkdir(parents=True)
    (act / 'old_copies.yml').write_text('- ansible.builtin.debug: {msg: old copies looked at}\n')
    (act / 'main.yml').write_text('''
- name: Save ACT input for checks
  ansible.builtin.copy:
    content: "{{ site_act_evidence_text }}"
    dest: "{{ lookup('ansible.builtin.env', 'LAB') }}/evidence"
''')
    joined = work / 'joined'
    installer = work / 'ipa-client-install'
    installer.write_text("""#!/bin/sh
set -eu
case " $* " in
  *" --uninstall "*) echo undo >> "$LAB/events"; echo no > "$LAB/joined"; exit 0 ;;
esac
test "$1" = --unattended
test "$3" = --server=idm1.corp.example.mil
test "$4" = --domain=corp.example.mil
test "$7" = --mkhomedir
test "$8" = --no-ntp
test "$9" = --no-dns-sshfp
test "${10}" = '--password=client-$HOME-A1b2'
echo install >> "$LAB/events"
echo yes > "$LAB/joined"
echo 'ERROR enrollment failure detail. Failed to restart sshd.service' >> "$LAB/test.log"
LC_ALL=C date "+%b %d %H:%M:%S KDC failure for app01.corp.example.mil" >> "$LAB/kdc.log"
echo "password=${10}" >> "$LAB/test.log"
echo "${10#--password=}" >> "$LAB/test.log"
echo 'CRITICAL second error' >> "$LAB/test.log"
case "$MODE" in late|late_identity|lost_log) echo 'run ipa-client-install --uninstall' >&2; exit 1 ;; esac
if test "$MODE" = partial; then echo 'run ipa-client-install --uninstall' >&2; echo "${10}" >&2; exit 1; fi
if test "$MODE" = existing; then echo 'ipa-client-install --uninstall' >&2; exit 3; fi
""")
    installer.chmod(0o700)
    (role / 'files/probe.py').write_text("""
import sys, json, os
from pathlib import Path
mode = os.environ['MODE']
installed = Path(os.environ['LAB'], 'joined').read_text().strip() == 'yes'
healthy = installed and mode not in ('proof', 'partial', 'existing', 'identity_after', 'late_identity')
joined = installed or mode in ('broken', 'repair')
error = 'SA-IDMJ-03: another realm' if mode == 'foreign' else ''
if mode == 'identity' or (mode in ('identity_after', 'late_identity') and installed):
    error = 'SA-IDMJ-15: Check the name'
    joined = True
pending = Path(os.environ['LAB'], 'pending')
print(json.dumps(dict(pending=pending.read_text().strip() if pending.exists() else '', error=error,
                      name=os.environ['CLIENT'] if mode == 'lost_before' else 'app01.corp.example.mil',
                      joined=joined, healthy=healthy, configured=joined, keytab=installed, sssd=installed)))
""")
    probe = role / 'tasks/probe.yml'
    probe.write_text(probe.read_text().replace('  register: _ij_probe',
                     '  environment:\n    CLIENT: "{{ inventory_hostname }}"\n  register: _ij_probe'))
    ca = work / 'ca.pem'
    key = work / 'key.pem'
    subprocess.run(['openssl', 'req', '-new', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                    '-keyout', str(key), '-out', str(ca), '-subj', '/CN=' + SERVER,
                    '-addext', 'subjectAltName=DNS:' + SERVER], stderr=subprocess.DEVNULL, check=True)
    (work / 'sitecustomize.py').write_text(
        '''from run_idm_join_role import connect, http
import io, os, socket, sys
http.client.HTTPSConnection.connect = connect
def resolve(*args, **kw):
    if os.environ['MODE'] == 'dns':
        raise OSError
    return []
class Banner:
    def __enter__(self): return self
    def __exit__(self, *args): pass
    def makefile(self, *args): return io.BytesIO(b'SSH-2.0-test' if os.environ['MODE'] != 'ssh' else b'')
if sys.argv[1:2] in (["app01.corp.example.mil"], ["app02.corp.example.mil"], ["app01"]) or os.environ['MODE'] == 'invalid':
    socket.getaddrinfo = resolve
    socket.create_connection = lambda *a, **kw: Banner()
if os.environ['MODE'].startswith('lost_') and sys.argv[0].endswith('ansible-playbook'):
    from ansible.errors import AnsibleConnectionFailure
    from ansible.plugins.action import ActionBase
    execute = ActionBase._execute_module
    def disconnect(self, *args, **kwargs):
        point = dict(lost_before='_ij_packages', lost_during='_ij_install', lost_after='_ij_probe',
                     lost_log='_ij_log', lost_group='_ij_log', lost_group_denied='_ij_log',
                     lost_clear='_ij_clear', lost_revoke='_ij_install', lost_cleanup='_ij_remove_ca')[os.environ['MODE']]
        # Core 2.22 converts a register name into a mapping.
        register = self._task.register
        if (point in (register if isinstance(register, dict) else [register])
                and self._play_context.remote_addr == 'app01.corp.example.mil'
                and (point != '_ij_probe' or 'proof' in self._task.args['argv'])):
            if point == '_ij_log':
                from pathlib import Path
                lab = Path(os.environ['LAB'])
                before = 'pending' if os.environ['MODE'] == 'lost_log' else 'calls'
                (lab / 'before_log').write_text((lab / before).read_text())
            raise AnsibleConnectionFailure('test connection lost')
        return execute(self, *args, **kwargs)
    ActionBase._execute_module = disconnect
''')
    calls_file = work / 'calls'
    # Use a private playbook copy without sudo. Unpicked hosts must never reach the probe.
    play = work / 'join.yml'
    src = (ROOT / 'playbooks/linux_idm_join.yml').read_text()
    play.write_text(src.replace('import_playbook: site_exclude.yml', 'import_playbook: ' + str(ROOT / 'playbooks/site_exclude.yml'))
                    .replace('  become: true', '  become: false'))
    env = dict(os.environ, ANSIBLE_ROLES_PATH=str(work / 'roles') + ':' + str(ROOT / 'roles'),
               ANSIBLE_LOCAL_TEMP=str(work / 'tmp'), ANSIBLE_REMOTE_TEMP=str(work / 'remote'), TMPDIR=str(work),
               PYTHONPATH=os.environ.get('PYTHONPATH', '') + ':' + str(work) + ':' + str(Path(__file__).parent),
               PATH=str(work) + ':' + os.environ['PATH'], LAB=str(work), IDM_USER='svc_join',
               IDM_SERVER=SERVER, IDM_PASSWORD=PW, IDM_CA_PATH=str(ca), ANSIBLE_NOCOLOR='1')
    variables = dict(idm_join_new_hosts=HOST, idm_join_allow_missing_dns=True, idm_join_hostgroups='linux',
                     ansible_python_interpreter=sys.executable, ansible_connection='local')
    events = work / 'events'

    def case(mode, expected, calls, changes, **overrides):
        calls_file.write_text('')
        events.write_text('')
        (work / 'server_read').unlink(missing_ok=True)
        (work / 'invalidate').unlink(missing_ok=True)
        (work / 'before_log').unlink(missing_ok=True)
        (work / 'kdc.log').write_text('')
        if mode not in ('again', 'pending', 'provisional', 'clean'):
            joined.write_text('no')
        inventory = 'app01,other,' + SERVER + ','
        if mode == 'picked':
            inventory += HOST + ','
        if mode == 'invalid':
            inventory += '192.0.2.10,'
        command = [core, '-i', inventory, str(play), '-e', json.dumps(dict(variables, **overrides))]
        if mode == 'limited':
            command.extend(['--limit', 'other'])
        if mode in ('check', 'multi'):
            command.append('--check')
        proc = subprocess.run(command, cwd=ROOT, env=dict(env, MODE=mode), stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True, timeout=100)
        out = proc.stdout
        assert all(secret not in out for secret in (PW, OTP, SESSION)), 'secret printed'
        if mode not in ('limited', 'invalid', 'empty', 'excluded', 'multi') and 'Dump every host' not in out:
            raise AssertionError(out[-2200:])
        if 'Dump every host' in out:
            assert '"_ij_login": {}' in out and '"_ij_rpc": {}' in out and '"_ij_install": {}' in out
        if mode.startswith('lost_') and mode != 'lost_clear':
            assert 'connection to the server lost during the join: check it, then run again with Join again = yes' in out, out[-1200:]
            assert 'unreachable=1' not in out and 'failed=1' in out
            assert (work / 'invalidate').exists() == (mode in ('lost_during', 'lost_log', 'lost_revoke'))
            assert ('Check cleanup in IdM.' in out) == (mode in ('lost_revoke', 'lost_group_denied'))
        if mode.startswith('lost_group'):
            assert (work / 'before_log').read_text().splitlines() == calls
        if mode == 'lost_log':
            marker = (work / 'pending').read_text()
            assert marker == (work / 'before_log').read_text()
            assert 'ipa-client-install exited with rc 1' in marker and str(work / 'test.log') in marker
            assert all(secret not in marker for secret in (PW, OTP, SESSION))
        if mode == 'provisional':
            assert 'ipa-client-install exited with rc 1' in out and 'healthy. No change' not in out
        if mode == 'lost_before':
            assert PEER + ' joined CORP.EXAMPLE.MIL' in out
        if not calls and mode not in ('expired', 'badca'):
            assert not (work / 'server_read').exists(), mode
        if mode == 'invalid':
            assert 'resolve the target' not in out
        if mode == 'expired':
            assert 'Password expired' in out
        if mode == 'partial':
            assert 'IdM entry left in place for ' + HOST in out
            assert 'Check cleanup in IdM.' not in out
        if mode in ('partial', 'late', 'pending'):
            assert 'Failed to restart sshd.service' in out and 'stale failure' not in out
        if mode == 'join':
            assert (work / 'sync_ca').read_text() == str(work / 'aap.pem')
            assert 'Could not start the inventory update' in out
            assert 'It appears in AAP at the next sync of the IdM inventory' in out
        if mode == 'badca':
            assert 'ca.crt HTTP 403' in out
        methods = calls_file.read_text().splitlines()
        if (expected not in out or (proc.returncode == 0) != (not expected.startswith('SA-IDMJ-'))
                or methods != calls or events.read_text().splitlines() != changes
                or (mode in ('again', 'check') and 'changed=0' not in out)):
            print(out.split('Dump every host')[0][-2600:], out[-850:])
            raise AssertionError((mode, proc.returncode, methods, events.read_text()))
        print('PASS', mode, flush=True)

    rpc = ['host_show', 'host_add', 'host_add', 'host_mod']
    case('check', 'Would ensure ipa-client', [], [])
    case('join', 'joined CORP.EXAMPLE.MIL', rpc + ['hostgroup_add_member'], ['install'], idm_join_sync_inventory=True,
         awx_inventory_id=9, report_history_aap_ca_path=str(work / 'aap.pem'))
    case('again', 'and healthy. No change', [], [])
    case('picked', 'joined CORP.EXAMPLE.MIL', rpc + ['hostgroup_add_member'], ['install'],
         idm_join_hosts=[HOST], idm_join_server=SERVER.upper())
    case('invalid', 'SA-IDMJ-01', [], [], idm_join_new_hosts=HOST + ',*.corp.example.mil')
    case('invalid', 'SA-IDMJ-01', [], [], idm_join_new_hosts=HOST + ',App01.corp.example.mil')
    case('invalid', 'SA-IDMJ-01', [], [], idm_join_new_hosts='app01')
    case('invalid', 'SA-IDMJ-01', [], [], idm_join_new_hosts='192.0.2.10')
    case('invalid', 'SA-IDMJ-01', [], [], idm_join_new_hosts='', idm_join_hosts=['192.0.2.10'])
    case('invalid', 'SA-IDMJ-01', [], [], idm_join_new_hosts='app01.example.123')
    case('multi', 'Would ensure ipa-client', [], [], idm_join_new_hosts=HOST + ',\napp02.corp.example.mil',
         site_exclude_hosts=['app02'])
    for sep in ('\n', '\r\n', ' '):       # one name per line, without a comma
        case('multi', 'Would ensure ipa-client', [], [], idm_join_new_hosts=HOST + sep + 'app02.corp.example.mil' + sep,
             site_exclude_hosts=['app02'])
    case('empty', 'SA-IDMJ-01', [], [], idm_join_new_hosts='')
    case('limited', 'SA-IDMJ-19', [], [])
    case('excluded', 'no hosts matched', [], [], site_exclude_hosts=['app01'])
    for mode, code in [('dns', 20), ('ssh', 21), ('login', 22), ('sudo', 23)]:
        case(mode, 'SA-IDMJ-' + str(code), [], [])
    case('python', 'SA-IDMJ-18', [], [], idm_join_server_inventory_name='')
    case('identity', 'SA-IDMJ-15', [], [], idm_join_again='yes')
    case('staged', 'SA-IDMJ-16', ['host_show'], [])
    case('staged', 'joined CORP.EXAMPLE.MIL', ['host_show', 'host_mod', 'hostgroup_add_member'], ['install'], idm_join_again='yes')
    case('pickonly', 'joined CORP.EXAMPLE.MIL', rpc + ['hostgroup_add_member'], ['install'],
         idm_join_new_hosts='', idm_join_hosts=['app01'])
    case('badca', 'SA-IDMJ-10', [], [])
    case('auto', 'joined CORP.EXAMPLE.MIL', rpc + ['hostgroup_add_member'], ['install'], idm_join_hostgroups='AUTO,auto')
    for mode in ('late', 'late_identity'):
        case(mode, 'SA-IDMJ-17', rpc, ['install'])
        assert 'Failed to restart sshd.service' in (work / 'pending').read_text()
        case('pending', 'SA-IDMJ-17', [], [])
        case('clean', 'joined CORP.EXAMPLE.MIL', rpc + ['hostgroup_add_member'], ['undo', 'install'], idm_join_again='yes')
        assert not (work / 'pending').exists()
    case('precreated', 'joined CORP.EXAMPLE.MIL', ['host_show', 'host_mod'], ['install'])
    case('expired', 'SA-IDMJ-10', [], [])
    case('noforce', 'SA-IDMJ-11', rpc[:2], [], idm_join_allow_missing_dns=False)
    case('foreign', 'SA-IDMJ-03', [], [], idm_join_again='yes')
    case('broken', 'SA-IDMJ-09', [], [])
    case('repair', 'joined CORP.EXAMPLE.MIL', rpc + ['hostgroup_add_member'], ['undo', 'install'], idm_join_again='yes')
    case('partial', 'SA-IDMJ-13', rpc + ['host_mod'], ['install', 'undo'], use_act='yes')
    assert not (work / 'pending').exists()
    evidence = (work / 'evidence').read_text()
    assert all(secret not in evidence for secret in (PW, OTP, SESSION))
    assert all(word in evidence for word in ('SA-IDMJ-13', HOST, 'host_mod HTTP 200', 'enrollment failure detail'))
    assert 'On the IdM server' in evidence and 'KDC failure' in evidence
    case('identity_after', 'SA-IDMJ-15', rpc, ['install'])
    case('proof', 'SA-IDMJ-14', rpc, ['install', 'undo'])
    case('existing', 'SA-IDMJ-13', rpc + ['host_mod'], ['install'])
    assert not (work / 'pending').exists()
    rollback = rpc + ['hostgroup_add_member'] * 3 + ['hostgroup_remove_member']
    case('group', 'SA-IDMJ-11', rollback,
         ['install', 'undo'], idm_join_hostgroups='AUTO,linux,missing')
    for mode in ('lost_group', 'lost_group_denied'):
        case(mode, 'SA-IDMJ-24', rollback, ['install'], idm_join_hostgroups='AUTO,linux,missing')
    case('lost_clear', 'joined CORP.EXAMPLE.MIL', rpc + ['hostgroup_add_member'], ['install'])     # nothing to clear on a fresh join
    case('lost_before', 'SA-IDMJ-24', rpc[:3], ['install'], idm_join_new_hosts=HOST + ',' + PEER)
    assert (work / 'peer_calls').read_text().splitlines() == rpc + ['hostgroup_add_member']
    case('lost_during', 'SA-IDMJ-24', rpc + ['host_mod'], [])
    case('lost_revoke', 'SA-IDMJ-24', rpc + ['host_mod'], [])
    case('lost_after', 'SA-IDMJ-24', rpc, ['install'])
    case('lost_log', 'SA-IDMJ-24', rpc + ['host_mod'], ['install'])
    case('provisional', 'SA-IDMJ-17', [], [])
    case('clean', 'joined CORP.EXAMPLE.MIL', rpc + ['hostgroup_add_member'], ['undo', 'install'], idm_join_again='yes')
    assert not (work / 'pending').exists()
    case('lost_cleanup', 'SA-IDMJ-24', rpc + ['hostgroup_add_member'], ['install'])

if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as directory:
        run(directory, shutil.which('ansible-playbook'))
    print('ALL PASSED')
