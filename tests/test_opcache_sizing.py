"""OPcache's size: one setting (PHP_OPCACHE_MEMORY) for every PHP version, its derived ini values and its share of
the php-fpm container in the FPM children count."""
import contextlib
import io
from pathlib import Path
import re
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'docker')]
from create_project import scaffold
from project import Project
from project_policy import resolve_policy

LIMITS = {'PHP_MEMORY': '4g', 'PHP_CPUS': '3', 'DATABASE_MEMORY': '8g', 'DATABASE_CPUS': '4',
          'WEBSERVER_MEMORY': '512m', 'WEBSERVER_CPUS': '1', 'PROXY_MEMORY': '256m', 'PROXY_CPUS': '0.5'}
SIZING = ('opcache.memory_consumption', 'opcache.interned_strings_buffer', 'opcache.max_accelerated_files',
          'opcache.max_wasted_percentage')


def sizes(values):
    return values['PHP_OPCACHE_MEMORY'], values['PHP_OPCACHE_MEMORY_MB'], values['PHP_OPCACHE_INTERNED_STRINGS_MB']


class OpcacheMemoryTest(unittest.TestCase):
    def test_default_is_512m_and_at_most_half_of_php_memory(self):
        self.assertEqual(sizes(resolve_policy({}, 'local')), ('512m', '512', '64'))
        self.assertEqual(sizes(resolve_policy(dict(LIMITS), 'prod')), ('512m', '512', '64'))
        self.assertEqual(sizes(resolve_policy({'PHP_MEMORY': '768m'}, 'local')), ('384m', '384', '48'))
        self.assertEqual(sizes(resolve_policy({'PHP_MEMORY': '512m'}, 'local')), ('256m', '256', '32'))
        # Never below the smallest size OPcache is given.
        self.assertEqual(sizes(resolve_policy({'PHP_MEMORY': '96m'}, 'local')), ('64m', '64', '8'))

    def test_explicit_size_wins_and_the_interned_buffer_is_an_eighth(self):
        self.assertEqual(sizes(resolve_policy({'PHP_MEMORY': '2g', 'PHP_OPCACHE_MEMORY': '1g'}, 'local')),
                         ('1g', '1024', '128'))
        self.assertEqual(sizes(resolve_policy({'PHP_OPCACHE_MEMORY': '256m'}, 'local')), ('256m', '256', '32'))
        self.assertEqual(sizes(resolve_policy({'PHP_MEMORY': '8g', 'PHP_OPCACHE_MEMORY': '4g'}, 'local')),
                         ('4g', '4096', '512'))

    def test_invalid_sizes_fail(self):
        for value in ('512', '512mb', '0m', '32m', '63m', '1500k', '5g', 'big'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                resolve_policy({'PHP_OPCACHE_MEMORY': value}, 'local')

    def test_with_opcache_on_it_must_leave_room_in_php_memory(self):
        with self.assertRaisesRegex(ValueError, 'PHP_OPCACHE_MEMORY .* must be smaller than PHP_MEMORY'):
            resolve_policy({'CACHE_MODE': 'on', 'PHP_MEMORY': '1g', 'PHP_OPCACHE_MEMORY': '1g'}, 'local')
        # OPcache off allocates nothing: the size is not checked against the limit.
        self.assertEqual(resolve_policy({'PHP_MEMORY': '1g', 'PHP_OPCACHE_MEMORY': '1g'}, 'local')['PHP_OPCACHE_MEMORY_MB'],
                         '1024')


class FpmChildrenTest(unittest.TestCase):
    def children(self, settings, environment='local'):
        return int(resolve_policy(settings, environment)['PHP_FPM_MAX_CHILDREN'])

    def test_opcache_on_reserves_its_size(self):
        # (PHP_MEMORY - OPcache) // PHP_FPM_PROCESS_MEMORY
        self.assertEqual(self.children({'CACHE_MODE': 'on'}), (1024 - 512) // 128)
        self.assertEqual(self.children({'PHP_OPCACHE': 'on', 'PHP_MEMORY': '2g'}), (2048 - 512) // 128)
        self.assertEqual(self.children({'PHP_OPCACHE': 'on', 'PHP_OPCACHE_MEMORY': '256m'}), (1024 - 256) // 128)
        self.assertEqual(self.children({'PHP_OPCACHE': 'on', 'PHP_FPM_PROCESS_MEMORY': '256m', 'PHP_MEMORY': '3g'}),
                         (3072 - 512) // 256)
        self.assertEqual(self.children(dict(LIMITS), 'prod'), (4096 - 512) // 128)

    def test_opcache_off_reserves_the_master_process_only(self):
        self.assertEqual(self.children({}), (1024 - 128) // 128)
        self.assertEqual(self.children({'PHP_OPCACHE': 'off', 'PHP_MEMORY': '2g', 'PHP_OPCACHE_MEMORY': '1g'}),
                         (2048 - 128) // 128)
        # A small OPcache still keeps the master's share.
        self.assertEqual(self.children({'PHP_OPCACHE': 'on', 'PHP_OPCACHE_MEMORY': '64m'}), (1024 - 128) // 128)

    def test_small_limits_keep_two_children_and_explicit_count_wins(self):
        self.assertEqual(self.children({'CACHE_MODE': 'on', 'PHP_MEMORY': '512m'}), 2)
        self.assertEqual(self.children({'CACHE_MODE': 'on', 'PHP_MEMORY': '256m'}), 2)
        self.assertEqual(self.children({'CACHE_MODE': 'on', 'PHP_FPM_MAX_CHILDREN': '9'}), 9)


class OpcacheEnvironmentTest(unittest.TestCase):
    def setUp(self):
        scratch = ROOT / '.test-work'
        scratch.mkdir(exist_ok=True)
        temporary = tempfile.TemporaryDirectory(dir=scratch)
        self.addCleanup(temporary.cleanup)
        with contextlib.redirect_stdout(io.StringIO()):
            self.app = scaffold('opcache-demo', temporary.name)

    def test_the_sizes_reach_php_fpm_and_cron(self):
        with (self.app / 'env/common.env').open('a') as env:
            env.write('SERVICES=cron\n')
        with (self.app / 'env/local.env').open('a') as env:
            env.write('PHP_MEMORY=2g\nPHP_OPCACHE_MEMORY=768m\nCACHE_MODE=on\n')
        services = Project(self.app).model()['services']
        for service in ('php-fpm', 'cron'):
            with self.subTest(service=service):
                environment = services[service]['environment']
                self.assertEqual((environment['PHP_OPCACHE_MEMORY_MB'], environment['PHP_OPCACHE_INTERNED_STRINGS_MB']),
                                 ('768', '96'))
        self.assertEqual(services['php-fpm']['environment']['PHP_FPM_MAX_CHILDREN'], str((2048 - 768) // 128))

    def test_the_default_reaches_php_fpm(self):
        environment = Project(self.app).model()['services']['php-fpm']['environment']
        self.assertEqual((environment['PHP_OPCACHE_MEMORY_MB'], environment['PHP_OPCACHE_INTERNED_STRINGS_MB']),
                         ('512', '64'))


class OpcacheSizingSourceTest(unittest.TestCase):
    def test_the_policy_sizes_opcache_from_the_setting(self):
        policy = (ROOT / 'docker/runtime/php-policy/90-cache.ini').read_text()
        settings = dict(re.findall(r'^([a-z_.]+)\s*=\s*(.*?)\s*$', policy, re.M))
        self.assertEqual({key: settings.get(key) for key in SIZING}, {
            'opcache.memory_consumption': '${PHP_OPCACHE_MEMORY_MB}',
            'opcache.interned_strings_buffer': '${PHP_OPCACHE_INTERNED_STRINGS_MB}',
            'opcache.max_accelerated_files': '100000', 'opcache.max_wasted_percentage': '10'})

    def test_no_php_ini_of_a_php_version_sizes_opcache(self):
        # One size for every PHP version: a php.ini value would be a second copy the policy overrides.
        files = sorted((ROOT / 'docker/docker/php-fpm').glob('*/conf/*.ini'))
        self.assertGreaterEqual(len([path for path in files if path.name == 'php.ini']), 12)
        for path in files:
            for key in SIZING:
                with self.subTest(file=str(path.relative_to(ROOT)), key=key):
                    self.assertNotRegex(path.read_text(), rf'(?m)^\s*{re.escape(key)}\s*=')

    def test_the_setting_is_read_and_passed_to_every_php_service(self):
        self.assertIn('PHP_OPCACHE_MEMORY: ${PHP_OPCACHE_MEMORY-}', (ROOT / 'docker/project-settings.yaml').read_text())
        for compose in ('php-fpm', 'cron'):
            text = (ROOT / f'docker/docker/{compose}/docker-compose.yml').read_text()
            with self.subTest(compose=compose):
                self.assertIn('PHP_OPCACHE_MEMORY_MB: ${PHP_OPCACHE_MEMORY_MB:-512}', text)
                self.assertIn('PHP_OPCACHE_INTERNED_STRINGS_MB: ${PHP_OPCACHE_INTERNED_STRINGS_MB:-64}', text)


if __name__ == '__main__':
    unittest.main()
