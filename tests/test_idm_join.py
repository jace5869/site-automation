"""Client checks and AAP host selection for Linux - join IdM."""
import datetime as dt
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch

import yaml

from test_aap_templates_vars import T

ROOT = Path(__file__).resolve().parents[1]


def helper(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / ('roles/idm_join/files/%s.py' % name))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


probe = helper('probe')
logs = helper('diagnostics')
sync = helper('sync')
REALM = 'CORP.EXAMPLE.MIL'
HOST = 'app01.corp.example.mil'
SERVER = 'idm1.corp.example.mil'


class Checks(unittest.TestCase):
    def test_names(self):
        for bad in ['localhost', 'localhost.corp.example.mil', 'app01', 'App01.corp.example.mil',
                    '192.0.2.3', 'app01.example.123', 'app..mil', '-x.example.mil', 'a-.example.mil', 'a' * 64 + '.corp.example.mil']:
            self.assertFalse(probe.fqdn(bad), bad)
        self.assertTrue(probe.fqdn(HOST))

    def state(self, conf='', sssd='', realms='', keys='', fail='', local=False):
        def run(*args, **kw):
            if args[0] == 'kinit':
                self.assertIn('-k', args)
                self.assertIn('MEMORY:sa-idmj', args)
                self.assertEqual(args[-1], 'host/' + HOST + '@' + REALM)
            if args[0] == 'getent':
                self.assertEqual(args[1:3], ('-s', 'sss'))
            return int(args[0] == fail), {'klist': keys, 'realm': realms}.get(args[0], '')

        files = {'/etc/ipa/default.conf': conf, '/etc/sssd/sssd.conf': sssd,
                 '/etc/passwd': 'testlogin:x:1001:1001::/:/bin/sh' if local else ''}
        with patch.object(probe.os.path, 'lexists', return_value=bool(keys or fail == 'klist')), \
                patch.object(probe, 'read', side_effect=lambda path: files.get(path, '')), \
                patch.object(probe, 'run', side_effect=run), patch.object(probe.socket, 'gethostname', return_value=HOST), \
                patch.object(probe.os.path, 'exists', return_value=False), patch.object(probe.Path, 'exists', return_value=False):
            return probe.state_of(REALM, 'testlogin')

    def test_other_realms(self):
        for opts in [dict(conf='realm=EXAMPLE.MIL'), dict(realms='example.mil'),
                     dict(keys='  1 host/%s@EXAMPLE.MIL' % HOST), dict(keys='  2 HOST/wrong@' + REALM),
                     dict(keys='  1 APP01$@EXAMPLE.MIL'), dict(keys='1 HTTP/app01@EXAMPLE.MIL'),
                     dict(keys='not a readable keytab'), dict(fail='klist'), dict(sssd='[domain/ad]\nad_domain = example.mil'),
                     dict(sssd='[domain/example.mil]\nid_provider=ad'),
                     dict(conf='realm = CORP.EXAMPLE.MIL\nhost = app02.corp.example.mil')]:
            self.assertIn('SA-IDMJ-03', self.state(**opts)['error'])

    def test_only_dns_ignores_case(self):
        conf = 'realm = ' + REALM + '\ndomain = Example.Mil\nhost = ' + HOST.upper()
        self.assertTrue(self.state(conf, realms='EXAMPLE.MIL', keys='1 host/%s@%s' % (HOST.upper(), REALM),
                                   sssd='[domain/example.mil]\nipa_domain=example.MIL')['healthy'])
        for opts in [dict(conf=conf.lower()), dict(conf=conf, keys='1 host/%s@%s' % (HOST, REALM.lower())),
                     dict(conf=conf, sssd='[domain/example.mil]\nkrb5_realm=' + REALM.lower())]:
            self.assertIn('SA-IDMJ-03', self.state(**opts)['error'])

    def test_membership_requires_all_proofs(self):
        self.assertFalse(self.state()['joined'])
        conf = '[global]\nrealm = ' + REALM
        self.assertTrue(self.state(conf)['healthy'])
        self.assertTrue(self.state(conf + '\ndomain = example.mil', realms='example.mil',
                                   sssd='[sssd]\n[domain/example.mil]\nipa_domain = example.mil')['healthy'])
        for fail in ['systemctl', 'id', 'kinit']:
            state = self.state(conf, fail=fail)
            self.assertTrue(state['joined'])
            self.assertFalse(state['healthy'])
        for state in [self.state(conf, local=True), self.state(local=True), self.state(conf, fail='getent'),
                      self.state(conf, fail='id')]:
            self.assertIn('SA-IDMJ-15', state['error'])
        self.assertFalse(self.state(keys='1 host/%s@%s' % (HOST, REALM))['healthy'])

    def check(self, delta=0, blocked=0, dns=True, rpm='ipa-client.x86_64 4 appstream'):
        ports = []

        def connect(target, **kw):
            ports.append(target[1])
            if target[1] == blocked:
                raise OSError
            return unittest.mock.Mock()

        def records(name, port):
            if not dns or name == HOST:
                raise OSError
            return []

        with patch.object(probe.socket, 'getaddrinfo', side_effect=records), \
                patch.object(probe.socket, 'create_connection', side_effect=connect), \
                patch.object(probe, 'clock_delta', return_value=delta), patch.object(probe, 'read', return_value='1'), \
                patch.object(probe, 'run', return_value=(0, rpm)):
            result = probe.preflight(dict(name=HOST, error=''), SERVER)
        if dns:
            self.assertEqual(ports, [443, 88, 464, 389, 636])
        return result

    def test_network_time_and_package(self):
        self.assertIn('SA-IDMJ-05', self.check(dns=False)['error'])
        self.assertIn('SA-IDMJ-06', self.check(blocked=464)['error'])
        self.assertIn('SA-IDMJ-07', self.check(delta=300)['error'])
        self.assertIn('SA-IDMJ-08', self.check(rpm='ipa-client.x86_64 4 @System')['error'])
        good = self.check(delta=299)
        self.assertEqual((good['error'], good['dns_note'], good['fips']), ('', 'no forward address', '1'))
        self.assertFalse(self.check(rpm='freeipa-client.x86_64 4 appstream')['error'])


class Evidence(unittest.TestCase):
    def test_first_error_and_safe_fallback(self):
        lines = ['DEBUG ignored', '2026-12-31T12:15:00Z ERROR Clock skew too great',
                 'CRITICAL later failure', 'Authorization: secret', 'cookie=abcd', 'abc,123',
                 'DEBUG ' + logs.EXCEPTION + ' late exception']
        result = logs.diagnose(lines, secrets=['abc,123'])
        self.assertIn('chrony', result['cause'])
        self.assertNotIn('later', result['cause'])
        for word in ('secret', 'abcd', 'abc,123'):
            self.assertNotIn(word, str(result))
        result = logs.diagnose([logs.EXCEPTION + ' first', logs.EXCEPTION + ' last'])
        self.assertEqual('last', result['cause'])

    def test_known_fixes(self):
        for message, word in [('cannot resolve host', 'DNS'), ('cannot contact KDC', 'firewall'),
                              ('Invalid password: dontprint', 'fresh password'), ('already enrolled', 'host entry'),
                              ('unknown CA', 'chain'), ('dnf failed', 'repositories'),
                              ('Failed to restart sshd.service', 'journal'), ('AVC: denied', 'SELinux'),
                              ('fapolicyd denial', 'audit')]:
            result = logs.diagnose(['ERROR ' + message])
            self.assertIn(word, result['cause'])
            self.assertNotIn('dontprint', str(result))

    def test_server_minutes(self):
        now = dt.datetime(2027, 1, 1, 0, 0, 20).timestamp()
        earlier = dt.datetime(2026, 12, 31, 23, 59, 59).timestamp()
        self.assertEqual(logs.timestamp('Dec 31 23:59:59 KDC', now), earlier)
        self.assertEqual(logs.timestamp('[Thu Dec 31 23:59:59.010123 2026] failed', now), earlier)
        self.assertEqual(logs.timestamp('[31/Dec/2026:23:59:59.12345 +0100] failed', now),
                         dt.datetime(2026, 12, 31, 22, 59, 59, tzinfo=dt.timezone.utc).timestamp())
        self.assertIsNone(logs.timestamp('continuation', now))

    def test_sync_only_one_source_of_this_inventory(self):
        api = unittest.mock.Mock()
        api.probe.return_value = ''
        source = dict(id=14, source_path='inventories/idm/idm.yml')
        for results in [[], [source, source], [dict(id=13, source_path='other')]]:
            api.call.return_value = 200, dict(results=results)
            self.assertFalse(sync.start(api, '9'))
        api.call.side_effect = [(200, dict(results=[source])), (202, {})]
        self.assertTrue(sync.start(api, '9'))
        api.call.assert_called_with('POST', 'inventory_sources/14/update/', {})


class Selection(unittest.TestCase):
    def test_inventory_choices_and_refresh(self):
        name = 'Linux - join IdM'
        catalog = yaml.safe_load((ROOT / 'aap/job_templates.yml').read_text())['job_templates']
        entry = next(row for row in catalog if row['name'] == name)
        self.assertEqual(entry['credentials'], ['machine', 'idm_join'])
        self.assertEqual(entry['job_type'], 'run')
        self.assertTrue(entry['ask_job_type'])
        self.assertFalse(entry['ask_limit'])
        self.assertIn('aap', entry['optional_credentials'])
        self.assertFalse(entry['ask_variables'])
        survey = []
        writes = []
        hosts = ['localhost', 'app02', 'app01']

        class API:
            def call(self, method, path, body=None):
                if method == 'POST':
                    writes.append(path)
                    survey[:] = body['spec']
                    return 200, {}
                if path == 'inventories/9/hosts/?enabled=true&page_size=200':
                    return 200, dict(results=[dict(name=h) for h in hosts])
                if path == 'job_templates/1/survey_spec/':
                    return 200, dict(spec=list(survey))
                if path == 'job_templates/1/':
                    return 200, dict(inventory=9, survey_enabled=True)
                raise AssertionError(path)

        t = T.Templates(API(), dict(catalog=[entry], only=[], overwrite=False, schedules=False), False)
        t.project, t.tid = 5, {name: 1}
        t.ours_row = {name: dict(project=5, playbook=entry['playbook'])}
        t.surveys([])
        self.assertEqual([q['variable'] for q in survey[:2]], ['idm_join_new_hosts', 'idm_join_hosts'])
        self.assertFalse(any(q['required'] for q in survey[:2]))
        self.assertEqual(survey[1]['choices'], ['app01', 'app02'])
        t.surveys([])
        self.assertEqual(len(writes), 1)
        hosts[:] = ['app02']
        survey.pop(0)
        survey[0].update(required=True, default='app02')
        t.surveys([])
        self.assertEqual(survey[0]['variable'], 'idm_join_new_hosts')
        self.assertFalse(survey[1]['required'])
        self.assertEqual((survey[1]['choices'], survey[1]['default']), (['app02'], ''))
        self.assertEqual(len(writes), 2)


if __name__ == '__main__':
    unittest.main()
