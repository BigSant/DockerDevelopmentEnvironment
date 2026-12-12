"""ENV=test's outside-service simulator (project_mock): always on (MOCKS=off leaves it out) with the shared test
framework's stub sets the project names in tests/project.json and every set of the project's tests/mocks, the rendered
mock service, the throwaway CA PHP trusts in ENV=test only, and the unmatched-request report."""
import contextlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock as patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'docker'), str(ROOT / 'tests')]
from create_project import scaffold
from project import Project
import project_mock

PING = {'request': {'method': 'GET', 'url': '/ping'}, 'response': {'status': 200, 'body': 'pong'}}


class MockTestCase(unittest.TestCase):
    def setUp(self):
        scratch = ROOT / '.test-work'
        scratch.mkdir(exist_ok=True)
        temp = tempfile.TemporaryDirectory(dir=scratch)
        self.addCleanup(temp.cleanup)
        with contextlib.redirect_stdout(io.StringIO()):
            self.app = scaffold('alpha', temp.name)
        (self.app / 'env/test.env').write_text('DOMAIN=alpha.test.local\nDATABASE_NAME=alpha_test\nDATABASE_PASSWORD=p\n'
                                               'DATABASE_ROOT_PASSWORD=r\nLOCALHOST_PORT=32011\nLOCALHOST_PORT_SSL=32012\n'
                                               'APP_SOURCE_DIRECTORY=\nDATA_DIRECTORY=\n')
        self.mocks = self.app / 'tests/mocks'
        # The shared test framework's stub sets (tests/test-framework/mocks): a set written there is loaded only when
        # tests/project.json names it (service() declares it).
        self.shared = self.app / 'tests/test-framework/mocks'
        self.declared = []

    def declare(self, *names, seeds=()):
        self.declared += [name for name in names if name not in self.declared]
        (self.app / 'tests').mkdir(exist_ok=True)
        (self.app / 'tests/project.json').write_text(json.dumps({'schema': 1, 'mocks': self.declared, 'seeds': list(seeds)}))

    def settings(self, text):
        with (self.app / 'env/common.env').open('a') as env:
            env.write(text)

    def service(self, name, hosts=('igw-demo.every-pay.com',), mappings=None, files=None, base=None):
        directory = (base or self.mocks) / name
        (directory / 'mappings').mkdir(parents=True)
        if hosts is not None:
            (directory / 'hosts.txt').write_text(''.join(f'{host}\n' for host in hosts))
        for file_name, content in (mappings or {'ping.json': PING}).items():
            (directory / 'mappings' / file_name).write_text(content if isinstance(content, str) else json.dumps(content))
        for relative, data in (files or {}).items():
            path = directory / '__files' / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        if directory.parent == self.shared:
            self.declare(name)
        return directory


class ListingAndDefinitionsTest(MockTestCase):
    def test_no_stub_set_no_simulator(self):
        project = Project(self.app, 'test')
        self.assertNotIn(str(ROOT / 'docker/docker/mock/docker-compose.yml'), project.command)
        self.assertNotIn('mock', project.model()['services'])
        self.assertFalse((self.app / '.generated/test-mock.yml').exists())

    def test_mocks_off_leaves_the_simulator_out(self):
        self.service('everypay')
        self.settings('MOCKS=off\n')
        project = Project(self.app, 'test')
        self.assertNotIn('mock', project.model()['services'])
        self.assertNotIn(str(ROOT / 'docker/docker/mock/docker-compose.yml'), project.command)
        self.assertFalse((self.app / '.generated/test/mock-ca').exists(), 'no CA either')
        self.assertFalse(project_mock.active(project))
        self.settings('MOCKS=maybe\n')
        with self.assertRaisesRegex(ValueError, 'MOCKS must be on or off'):
            Project(self.app, 'test')

    def test_a_stub_set_name_or_link_is_checked(self):
        self.service('Every_Pay')
        with self.assertRaisesRegex(ValueError, 'not a stub set name'):
            Project(self.app, 'test')
        shutil.rmtree(self.mocks / 'Every_Pay')
        self.service('everypay')
        (self.mocks / 'courier').symlink_to(self.mocks / 'everypay')
        with self.assertRaisesRegex(ValueError, 'links are not allowed'):
            Project(self.app, 'test')

    def test_hosts_txt_is_required_and_checked(self):
        directory = self.service('everypay')
        (directory / 'hosts.txt').unlink()
        with self.assertRaisesRegex(ValueError, 'hosts.txt is missing'):
            Project(self.app, 'test')
        for bad, why in (('Igw.Every-Pay.com', 'not a hostname'), ('localhost', 'not a hostname'),
                         ('10.0.0.5', 'IP address'), ('alpha.test.local', 'local name'), ('db.internal', 'local name'),
                         ('a..b.com', 'not a hostname')):
            (directory / 'hosts.txt').write_text(bad + '\n')
            with self.subTest(bad), self.assertRaisesRegex(ValueError, why):
                Project(self.app, 'test')
        (directory / 'hosts.txt').write_text('\n')
        with self.assertRaisesRegex(ValueError, 'no hosts.txt of it lists a host'):
            Project(self.app, 'test')

    def test_one_host_belongs_to_one_service(self):
        self.service('everypay')
        self.service('seb', hosts=('igw-demo.every-pay.com',))
        with self.assertRaisesRegex(ValueError, 'already a host of mock service everypay'):
            Project(self.app, 'test')

    def test_a_mapping_that_calls_out_is_refused(self):
        for key in ('proxyBaseUrl', 'serveEventListeners', 'postServeActions'):
            shutil.rmtree(self.mocks, ignore_errors=True)
            response = {'status': 200, 'proxyBaseUrl': 'https://real.example.com'} if key == 'proxyBaseUrl' else {'status': 200}
            mapping = {'request': {'url': '/x'}, 'response': response}
            if key != 'proxyBaseUrl':
                mapping[key] = [{'name': 'webhook', 'parameters': {'url': 'http://php-fpm/'}}]
            self.service('everypay', mappings={'x.json': {'mappings': [mapping]}})
            with self.subTest(key), self.assertRaisesRegex(ValueError, f'uses {key}'):
                Project(self.app, 'test')

    def test_mappings_must_be_json(self):
        self.service('everypay', mappings={'x.json': '{not json'})
        with self.assertRaisesRegex(ValueError, 'not valid JSON stub mapping'):
            Project(self.app, 'test')
        (self.mocks / 'everypay/mappings/x.json').unlink()
        (self.mocks / 'everypay/mappings/x.yaml').write_text('a: 1\n')
        with self.assertRaisesRegex(ValueError, 'not a .json stub mapping'):
            Project(self.app, 'test')

    def test_links_are_refused(self):
        directory = self.service('everypay')
        (directory / 'mappings/link.json').symlink_to(directory / 'mappings/ping.json')
        with self.assertRaisesRegex(ValueError, 'links are not allowed'):
            Project(self.app, 'test')

    def test_colliding_response_bodies_are_refused(self):
        self.service('everypay', files={'label.pdf': b'%PDF-1'})
        self.service('courier', hosts=('esiunta.courier.example',), files={'label.pdf': b'%PDF-2'})
        with self.assertRaisesRegex(ValueError, 'also a file of mock service (courier|everypay)'):
            Project(self.app, 'test')

    def test_mocks_directory_moves_the_projects_sets(self):
        self.settings('MOCKS_DIRECTORY=tests/stubs\n')
        self.mocks = self.app / 'tests/stubs'
        self.service('everypay')
        self.assertIn('mock', Project(self.app, 'test').model()['services'])
        for bad in ('/abs/mocks', '../mocks'):
            with open(self.app / 'env/common.env', 'a') as env:
                env.write(f'MOCKS_DIRECTORY={bad}\n')
            with self.subTest(bad), self.assertRaisesRegex(ValueError, 'MOCKS_DIRECTORY must be a path'):
                Project(self.app, 'test')


class LayeredDefinitionsTest(MockTestCase):
    """The shared sets tests/project.json names (test-framework mocks) first, the project's (tests/mocks) last: the
    project's win."""

    def setUp(self):
        super().setUp()
        self.project_mocks, self.mocks = self.mocks, self.shared  # service() writes (and declares) shared sets unless base=

    def load(self):
        with patch.patch('project_mock.compose_files', return_value=[]):
            project = Project(self.app, 'test')
        return project_mock.load(project)

    def stubs(self, definition, service):
        found = {}
        for relative, data in definition['mappings']:
            if relative.parts[0] == service:
                for mapping in project_mock.stub_mappings(json.loads(data)):
                    found[(relative.parts[1], mapping['request']['url'])] = mapping['priority']
        return found

    def test_shared_then_project(self):
        self.service('everypay', mappings={'pay.json': {**PING, 'request': {'url': '/pay'}},
                                           'fail.json': {**PING, 'request': {'url': '/fail'}, 'priority': 1}},
                     files={'everypay/form.html': b'shared', 'everypay/logo.svg': b'svg'})
        self.service('everypay', hosts=('pay.every-pay.eu',), base=self.project_mocks,
                     mappings={'pay.json': {**PING, 'request': {'url': '/pay'}, 'response': {'status': 402}}},
                     files={'everypay/form.html': b'project'})
        definition = self.load()
        self.assertEqual(definition['directories'], ['test-framework mocks', 'tests/mocks'])
        self.assertEqual(definition['origins'], {'everypay': ['shared', 'project']})
        self.assertEqual(definition['hosts'], ['igw-demo.every-pay.com', 'pay.every-pay.eu'], 'the project adds its hosts')
        self.assertEqual(self.stubs(definition, 'everypay'), {('shared', '/pay'): 1005, ('shared', '/fail'): 1001, ('project', '/pay'): 5},
                         'every shared stub loses to every project stub; the order inside a set stays')
        self.assertEqual(dict(definition['files']), {Path('everypay/form.html'): b'project', Path('everypay/logo.svg'): b'svg'})

    def test_a_service_of_one_directory_keeps_its_priorities(self):
        self.service('everypay', mappings={'fail.json': {**PING, 'priority': 1}})
        self.service('courier', hosts=('esiunta.courier.example',), base=self.project_mocks)
        definition = self.load()
        self.assertEqual(self.stubs(definition, 'everypay'), {('shared', '/ping'): 1})
        self.assertEqual(self.stubs(definition, 'courier'), {('project', '/ping'): 5}, 'a project-only service')

    def test_a_missing_directory_is_skipped(self):
        self.service('everypay')
        self.assertFalse(self.project_mocks.exists())
        self.assertEqual(self.load()['directories'], ['test-framework mocks'])

    def test_the_project_may_add_stubs_with_an_empty_hosts_txt(self):
        self.service('everypay')
        self.service('everypay', hosts=(), base=self.project_mocks, mappings={'extra.json': {**PING, 'request': {'url': '/x'}}})
        self.assertEqual(self.load()['hosts'], ['igw-demo.every-pay.com'])

    def test_a_priority_outside_the_band_or_a_reused_id_is_refused(self):
        self.service('everypay', mappings={'x.json': {**PING, 'priority': 1000}})
        with self.assertRaisesRegex(ValueError, 'priority must be a whole number 1..999'):
            self.load()
        shutil.rmtree(self.mocks)
        self.service('everypay', mappings={'x.json': {**PING, 'id': '3c0c6f3e-0000-4000-8000-000000000001'}})
        self.service('everypay', base=self.project_mocks, mappings={'x.json': {**PING, 'id': '3c0c6f3e-0000-4000-8000-000000000001'}})
        with self.assertRaisesRegex(ValueError, 'is used by another stub'):
            self.load()

    def test_a_host_of_another_service_is_still_refused(self):
        self.service('everypay')
        self.service('seb', hosts=('igw-demo.every-pay.com',), base=self.project_mocks)
        with self.assertRaisesRegex(ValueError, 'already a host of mock service everypay'):
            self.load()


@unittest.skipUnless(shutil.which('openssl'), 'needs openssl')
class RenderedServiceTest(MockTestCase):
    def setUp(self):
        super().setUp()
        self.settings('SERVICES="pma playwright cron"\n')
        self.service('everypay', hosts=('igw-demo.every-pay.com', 'pay.every-pay.eu'),
                     files={'everypay/receipt.html': b'<p>ok</p>'})
        self.service('courier', hosts=('esiunta.courier.example',))

    def test_the_mock_service_joins_the_test_network_with_every_host(self):
        project = Project(self.app, 'test')
        model = project.model()
        service = model['services']['mock']
        self.assertEqual(service['networks']['network_app']['aliases'],
                         ['esiunta.courier.example', 'igw-demo.every-pay.com', 'pay.every-pay.eu'], 'stub sets in name order')
        self.assertEqual(list(service['networks']), ['network_app'])
        self.assertFalse(service.get('ports'), 'nothing published')
        self.assertIs(model['networks']['network_app'].get('internal'), True)
        self.assertEqual(service['user'].split(':')[0], str(__import__('os').getuid()))
        self.assertEqual(service['cap_drop'], ['ALL'])
        self.assertIs(service.get('read_only'), True)
        self.assertEqual(service['sysctls'], {'net.ipv4.ip_unprivileged_port_start': '0'})
        command = service['command']
        self.assertEqual(command[command.index('--port') + 1], '8080')
        self.assertEqual(command[command.index('--https-port') + 1], '443')
        volumes = {volume['target']: volume for volume in service['volumes']}
        self.assertEqual(Path(volumes['/opt/setup/mock']['source']), self.app / '.generated/test/mock')
        self.assertEqual(Path(volumes['/opt/setup/mock-tls']['source']), self.app / '.generated/test/mock-tls')
        self.assertTrue(all(volume.get('read_only') for volume in service['volumes']))
        self.assertTrue(service['image'].startswith('mock-local-3.'))
        self.assertTrue(service['mem_limit'] and service['cpus'])

    def test_the_merged_definitions_keep_each_services_mappings_apart(self):
        Project(self.app, 'test')
        merged = self.app / '.generated/test/mock'
        self.assertTrue((merged / 'mappings/everypay/project/ping.json').is_file())
        self.assertTrue((merged / 'mappings/courier/project/ping.json').is_file())
        self.assertEqual((merged / '__files/everypay/receipt.html').read_bytes(), b'<p>ok</p>')
        (self.mocks / 'courier/mappings/ping.json').unlink()
        (self.mocks / 'courier/mappings/label.json').write_text(json.dumps(PING))
        Project(self.app, 'test')
        self.assertFalse((merged / 'mappings/courier/project/ping.json').exists(), 'rewritten in place, nothing stale')
        self.assertTrue((merged / 'mappings/courier/project/label.json').is_file())

    def test_a_changed_mapping_changes_the_mock_fingerprint(self):
        first = Project(self.app, 'test').model()['services']['mock']['environment']['SETUP_MOCK_FINGERPRINT']
        (self.mocks / 'courier/mappings/ping.json').write_text(json.dumps({**PING, 'priority': 1}))
        second = Project(self.app, 'test').model()['services']['mock']['environment']['SETUP_MOCK_FINGERPRINT']
        self.assertNotEqual(first, second)

    def test_the_throwaway_ca_signs_every_host_and_keeps_no_key(self):
        Project(self.app, 'test')
        ca, tls = self.app / '.generated/test/mock-ca', self.app / '.generated/test/mock-tls'
        self.assertTrue((ca / 'ca.pem').is_file() and (tls / 'mock.p12').is_file())
        self.assertEqual(list(ca.rglob('*.key')) + list(tls.rglob('*.key')), [], 'no private key left but the keystore')
        self.assertFalse((tls / 'work').exists())
        self.assertEqual((tls / 'mock.p12').stat().st_mode & 0o777, 0o600)
        leaf = subprocess.run(['openssl', 'pkcs12', '-in', str(tls / 'mock.p12'), '-passin', 'pass:setup-mock', '-nokeys',
                               '-clcerts'], capture_output=True, text=True, check=True).stdout
        names = subprocess.run(['openssl', 'x509', '-noout', '-ext', 'subjectAltName'], input=leaf, capture_output=True,
                               text=True, check=True).stdout
        for host in ('mock', 'igw-demo.every-pay.com', 'pay.every-pay.eu', 'esiunta.courier.example'):
            self.assertIn(f'DNS:{host}', names)
        leaf_file = tls / 'leaf-check.pem'
        leaf_file.write_text(leaf)
        verified = subprocess.run(['openssl', 'verify', '-CAfile', str(ca / 'ca.pem'), str(leaf_file)], capture_output=True)
        leaf_file.unlink()
        self.assertEqual(verified.returncode, 0, verified.stderr)
        bundle = (ca / 'php-bundle.pem').read_text()
        self.assertTrue(bundle.startswith((ca / 'ca.pem').read_text()))
        self.assertEqual((ca / 'php/zz-mock-ca.ini').read_text(),
                         'curl.cainfo = /opt/setup/mock-ca/php-bundle.pem\nopenssl.cafile = /opt/setup/mock-ca/php-bundle.pem\n')

    def test_the_ca_is_kept_until_the_hosts_change_and_rotated_by_test_prepare(self):
        project = Project(self.app, 'test')
        first = (self.app / '.generated/test/mock-ca/ca.pem').read_bytes()
        Project(self.app, 'test')
        self.assertEqual((self.app / '.generated/test/mock-ca/ca.pem').read_bytes(), first, 'same hosts: same CA')
        (self.mocks / 'courier/hosts.txt').write_text('esiunta.courier.example\nws.courier.example\n')
        Project(self.app, 'test')
        second = (self.app / '.generated/test/mock-ca/ca.pem').read_bytes()
        self.assertNotEqual(second, first, 'another host: a new leaf, a new CA')
        project_mock.rotate(project)
        self.assertFalse((self.app / '.generated/test/mock-ca').exists())
        php = Project(self.app, 'test').model()['services']['php-fpm']['environment']
        self.assertNotEqual((self.app / '.generated/test/mock-ca/ca.pem').read_bytes(), second)
        self.assertEqual(php['SETUP_MOCK_CA_FINGERPRINT'], project_mock.ca_fingerprint(self.app / '.generated/test/mock-ca'))

    def test_php_trusts_the_ca_in_env_test_only(self):
        model = Project(self.app, 'test').model()
        for name in ('php-fpm', 'cron'):
            service = model['services'][name]
            environment = service['environment']
            self.assertTrue(environment['PHP_INI_SCAN_DIR'].endswith(':/opt/setup/mock-ca/php'), name)
            self.assertEqual(environment['SSL_CERT_FILE'], '/opt/setup/mock-ca/php-bundle.pem')
            self.assertEqual(environment['CURL_CA_BUNDLE'], '/opt/setup/mock-ca/php-bundle.pem')
            ca = [volume for volume in service['volumes'] if volume['target'] == '/opt/setup/mock-ca']
            self.assertTrue(ca and ca[0].get('read_only'), name)
            self.assertFalse([volume for volume in service['volumes'] if volume['target'] == '/opt/setup/mock-tls'],
                             f'{name} never sees the leaf key')
        local = Project(self.app).model()['services']
        self.assertNotIn('/opt/setup/mock-ca/php', local['php-fpm']['environment']['PHP_INI_SCAN_DIR'])

    def test_env_local_builds_the_image_env_test_starts_and_never_runs_it(self):
        local = Project(self.app)
        test = Project(self.app, 'test')
        service = local.model()['services']['mock']
        self.assertEqual(service['profiles'], ['build_only'], 'built by make build, started by nothing in ENV=local')
        self.assertNotIn('mock', local.active_model()['services'])
        self.assertEqual(service['image'], test.model()['services']['mock']['image'],
                         'ENV=test starts with --no-build the very image ENV=local built (same name and fingerprint)')
        self.assertEqual(local.image_suffixes['mock'], test.image_suffixes['mock'])

    def test_mocks_off_builds_no_simulator_image(self):
        with open(self.app / 'env/common.env', 'a') as env:
            env.write('MOCKS=off\n')
        self.assertNotIn('mock', Project(self.app).model()['services'])

    def test_the_scan_dir_extends_php_fpms_own(self):
        own = yaml.safe_load((ROOT / 'docker/docker/php-fpm/docker-compose.yml').read_text())
        scan = own['services']['php-fpm']['environment']['PHP_INI_SCAN_DIR']
        self.assertEqual(project_mock.PHP_INI_SCAN_DIR, scan)
        cron = yaml.safe_load((ROOT / 'docker/docker/cron/docker-compose.yml').read_text())
        self.assertEqual(project_mock.PHP_INI_SCAN_DIR, cron['services']['cron']['environment']['PHP_INI_SCAN_DIR'])

    def test_playwright_gets_the_admin_api_the_ca_and_the_hosts(self):
        playwright = Project(self.app, 'test').model()['services']['playwright']
        environment = playwright['environment']
        self.assertEqual(environment['AUTOTEST_MOCK_ADMIN'], 'mock:8080')
        self.assertEqual(environment['AUTOTEST_MOCK_CA'], '/e2e/mock-ca/ca.pem')
        self.assertEqual(environment['AUTOTEST_MOCK_HOSTS'], 'esiunta.courier.example,igw-demo.every-pay.com,pay.every-pay.eu')
        self.assertEqual(environment['AUTOTEST_MOCK_SERVICES'], 'courier,everypay')
        self.assertEqual(json.loads(environment['AUTOTEST_MOCK_SERVICE_HOSTS'])['courier'], ['esiunta.courier.example'])
        ca = [volume for volume in playwright['volumes'] if volume['target'] == '/e2e/mock-ca']
        self.assertTrue(ca and ca[0].get('read_only'))

    def test_the_stack_has_no_way_out_with_or_without_setups_e2e_runner(self):
        for services in ('pma playwright cron', 'pma'):
            with open(self.app / 'env/common.env', 'a') as env:
                env.write(f'SERVICES="{services}"\n')
            model = Project(self.app, 'test').model()
            with self.subTest(services):
                self.assertIs(model['networks']['network_app'].get('internal'), True)
                self.assertEqual(sorted(model['services']['nginx-proxy']['networks']), ['autotest_edge', 'network_app'])
                self.assertEqual(list(model['services']['mock']['networks']), ['network_app'])

    def test_without_playwright_or_cron_their_sections_are_left_out(self):
        with open(self.app / 'env/common.env', 'a') as env:
            env.write('SERVICES="pma"\n')
        services = Project(self.app, 'test').model()['services']
        self.assertIn('mock', services)
        self.assertNotIn('playwright', services)
        self.assertNotIn('cron', services)

    def test_the_overlay_is_a_compose_file_a_session_accepts(self):
        project = Project(self.app, 'test')
        overlay = (self.app / '.generated/test-mock.yml').resolve()
        self.assertIn(str(overlay), project.command)
        self.assertEqual(overlay.parent, (self.app / '.generated').resolve(), 'beside the other generated overlays')


@unittest.skipUnless(shutil.which('openssl'), 'needs openssl')
class SessionTest(unittest.TestCase):
    def test_a_session_reads_its_callers_definitions_and_confines_the_mock(self):
        from project_bootstrap import initialize_test
        scratch = ROOT / '.test-work'
        scratch.mkdir(exist_ok=True)
        temp = tempfile.TemporaryDirectory(dir=scratch)
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        from project_scaffold import scaffold as scaffold_shop
        scaffold_shop(root / 'shop')
        app, content = root / 'shop/app', root / 'content'
        for name in ('tests', 'config', 'public', 'framework'):
            (content / name).mkdir(parents=True)
        (content / 'public/index.php').write_text('<?php echo "client";')
        definitions = app / 'tests/mocks/everypay'
        (definitions / 'mappings').mkdir(parents=True)
        (definitions / 'hosts.txt').write_text('igw-demo.every-pay.com\n')
        (definitions / 'mappings/ping.json').write_text(json.dumps(PING))
        session = (f'TEST_SESSION=on\nE2E_TESTS_DIRECTORY={content}/tests\nE2E_CONFIG_DIRECTORY={content}/config\n'
                   f'E2E_FRAMEWORK_DIRECTORY={content}/framework\n'
                   f'TEST_APP_SOURCE={content}/public\nTEST_SESSION_ID=ts-0123456789ab\nTEST_CGROUP_PARENT=setup-server-test.slice\n')
        (app / 'env/local.env').write_text('DOMAIN=shop.localhost\nDATABASE_NAME=shop\nDATABASE_USER=local\nDATABASE_ROOT_PASSWORD=r\n'
                                           'DATABASE_PASSWORD=p\nLOCALHOST_PORT=32001\nLOCALHOST_PORT_SSL=32002\n' + session)
        (app / 'public').mkdir()
        (app / 'public/index.php').write_text('<?php echo "trusted";')
        (app / 'env/common.env').write_text((app / 'env/common.env').read_text() + 'SERVICES=playwright\n')
        (app / 'env/test.env').write_text('TEST_TLS=self-signed\nTEST_HOST_ROUTE=off\n' + session)
        with patch.patch('project_bootstrap.prepare_host'), contextlib.redirect_stdout(io.StringIO()):
            initialize_test(Project(app))
        test = Project(app, 'test')
        service = test.model()['services']['mock']
        self.assertEqual(service['networks']['network_app']['aliases'], ['igw-demo.every-pay.com'])
        self.assertTrue((app / '.generated/test/mock/mappings/everypay/project/ping.json').is_file(), 'the project\'s set, from the trusted commit')
        self.assertEqual(service['labels']['setup.session'], 'ts-0123456789ab')
        self.assertEqual(service['cgroup_parent'], 'setup-server-test.slice')
        self.assertEqual(service['cap_drop'], ['ALL'])
        self.assertFalse(service.get('cap_add'), 'it starts as its user: no capability back')
        self.assertFalse(service.get('ports'))
        self.assertEqual(str(service['memswap_limit']), str(service['mem_limit']))
        self.assertIn('no-new-privileges:true', service['security_opt'])
        test.validate_test_isolation('playwright')
        budget = json.loads((app / '.generated/test/session-budget.json').read_text())
        self.assertIn('mock', budget['services'], 'Server OPS admits the session with the simulator counted')


class ManifestLayerTest(MockTestCase):
    """setup ships no stub set: the shared ones come from the test framework, and only those tests/project.json names."""

    def load(self):
        with patch.patch('project_mock.compose_files', return_value=[]):
            project = Project(self.app, 'test')
        return project_mock.load(project)

    def test_setup_ships_no_stub_set(self):
        self.assertFalse((ROOT / 'docker/mocks').exists(), 'the shared stub sets live in the test framework (mocks/)')

    def test_only_the_named_shared_sets_load(self):
        self.service('everypay', base=self.shared)
        self.service('courier', hosts=('esiunta.courier.example',), base=self.shared)
        self.declare()
        self.declared.remove('courier')
        self.declare()
        definition = self.load()
        self.assertEqual(definition['services'], ['everypay'], 'courier is in the framework but not in tests/project.json')
        self.assertEqual(definition['origins'], {'everypay': ['shared']})
        (self.app / 'tests/project.json').unlink()
        self.assertIsNone(self.load(), 'no manifest: no shared set, and the project has none of its own')

    def test_an_unknown_or_badly_named_set_is_an_error(self):
        self.service('everypay', base=self.shared)
        self.declare('nope')
        with self.assertRaisesRegex(ValueError, 'test-framework has no shared stub set "nope" \\(mocks/ has: everypay\\)'):
            self.load()
        for manifest, why in (({'schema': 2, 'mocks': []}, '"schema" must be 1'),
                              ({'schema': 1, 'mocks': 'everypay'}, '"mocks" must be a list'),
                              ({'schema': 1, 'mocks': ['Every Pay']}, 'is not a shared stub set name'),
                              ({'schema': 1, 'mocks': ['everypay', 'everypay']}, 'names everypay more than once')):
            (self.app / 'tests/project.json').write_text(json.dumps(manifest))
            with self.subTest(why), self.assertRaisesRegex(ValueError, why):
                self.load()
        (self.app / 'tests/project.json').write_text('{oops')
        with self.assertRaisesRegex(ValueError, 'tests/project.json is not valid JSON'):
            self.load()

    def test_a_named_set_needs_the_framework(self):
        self.declare('everypay')
        with self.assertRaisesRegex(ValueError, 'names shared stub sets or seeds, but there is no .*test-framework'):
            self.load()

    def test_a_link_into_the_shared_sets_is_refused(self):
        self.service('everypay', base=self.shared)
        outside = self.app / 'elsewhere'
        outside.mkdir()
        (self.shared / 'courier').symlink_to(outside)
        self.declare('courier')
        with self.assertRaisesRegex(ValueError, 'links are not allowed'):
            self.load()

    def test_status_names_the_origin_of_each_set(self):
        self.service('everypay', base=self.shared)
        self.service('gtm', hosts=('www.googletagmanager.com',), base=self.shared)
        self.service('everypay', hosts=(), mappings={'extra.json': {**PING, 'request': {'url': '/x'}}})
        self.service('rivile', hosts=('api.rivile.example',))
        with patch.patch('project_mock.compose_files', return_value=[]):
            project = Project(self.app, 'test')
        out = io.StringIO()
        with patch.patch('project_mock.admin', side_effect=ValueError('not started')), contextlib.redirect_stdout(out):
            project_mock.status(project)
        text = out.getvalue()
        self.assertIn('Stub sets: test-framework mocks then tests/mocks', text)
        self.assertIn('Services: everypay gtm rivile', text)
        self.assertIn('  shared: gtm\n', text)
        self.assertIn('  project: rivile\n', text)
        self.assertIn('  shared+project: everypay\n', text)

    @unittest.skipUnless(shutil.which('openssl'), 'needs openssl')
    def test_an_env_test_with_a_named_set_has_the_simulator(self):
        self.service('everypay', base=self.shared)
        model = Project(self.app, 'test').model()
        self.assertIn('igw-demo.every-pay.com', model['services']['mock']['networks']['network_app']['aliases'])
        self.assertIs(model['networks']['network_app'].get('internal'), True)
        self.assertTrue((self.app / '.generated/test/mock/mappings/everypay/shared/ping.json').is_file())
        local = Project(self.app)
        self.assertNotIn('mock', local.active_model()['services'], 'ENV=test runs it')
        self.assertEqual(local.model()['services']['mock']['profiles'], ['build_only'], 'ENV=local only builds it')


class UnmatchedReportTest(MockTestCase):
    def test_the_report_names_each_unmatched_request_and_never_raises(self):
        self.service('everypay')
        answer = {'requests': [
            {'method': 'POST', 'url': '/api/v4/payments/oneoff', 'absoluteUrl': 'https://igw-demo.every-pay.com/api/v4/payments/oneoff',
             'headers': {'Host': 'igw-demo.every-pay.com'}, 'loggedDateString': '2026-12-02T12:00:00Z'},
            {'method': 'GET', 'url': '/track?code=1', 'absoluteUrl': 'https://esiunta.courier.example/track?code=1', 'headers': {}}]}
        with patch.patch('project_mock.compose_files', return_value=[]):
            project = Project(self.app, 'test')
        project.mock = {'services': ['everypay']}
        data = self.app / '.generated/test/data/playwright'
        output = io.StringIO()
        with patch.patch.object(project, 'capture', return_value=json.dumps(answer)) as capture, \
                contextlib.redirect_stdout(output):
            found = project_mock.report(project, data)
        self.assertEqual(capture.call_args[0][0][:4], ['exec', '-T', 'mock', 'curl'])
        self.assertIn('http://localhost:8080/__admin/requests/unmatched', capture.call_args[0][0])
        self.assertEqual([item['host'] for item in found], ['igw-demo.every-pay.com', 'esiunta.courier.example'])
        self.assertIn('mock: 2 unmatched outside requests: POST igw-demo.every-pay.com/api/v4/payments/oneoff', output.getvalue())
        written = json.loads((self.app / '.generated/test/results/mock-unmatched.json').read_text())
        self.assertEqual(written['count'], 2)
        self.assertEqual(json.loads((data / 'mock-unmatched.json').read_text()), written)
        with patch.patch.object(project, 'capture', side_effect=ValueError('Compose exec failed')), \
                contextlib.redirect_stdout(io.StringIO()) as quiet:
            self.assertIsNone(project_mock.report(project, data))
        self.assertIn('could not be read', quiet.getvalue())

    def test_no_simulator_no_report(self):
        project = Project(self.app, 'test')
        with patch.patch.object(project, 'capture') as capture:
            self.assertIsNone(project_mock.report(project))
        capture.assert_not_called()


if __name__ == '__main__':
    unittest.main()
