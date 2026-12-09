"""Per-service container limits, derived internal sizes and the stage/prod requirement."""
import contextlib
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'docker')]
from create_project import scaffold
from project import Project
from project_policy import (MissingLimits, megabytes, PLAYWRIGHT_BASE_MB, PLAYWRIGHT_WORKER_MB, playwright_resources, resolve_policy,
                            suggested_limits)

LIMITS = {'PHP_MEMORY': '4g', 'PHP_CPUS': '3', 'DATABASE_MEMORY': '8g', 'DATABASE_CPUS': '4',
          'WEBSERVER_MEMORY': '512m', 'WEBSERVER_CPUS': '1', 'PROXY_MEMORY': '256m', 'PROXY_CPUS': '0.5'}


class ResourcePolicyTest(unittest.TestCase):
    def test_local_defaults_per_service(self):
        values = resolve_policy({}, 'local')
        self.assertEqual((values['PHP_MEMORY'], values['DATABASE_MEMORY'], values['WEBSERVER_MEMORY'],
                          values['PROXY_MEMORY'], values['CRON_MEMORY']), ('1g', '2g', '256m', '128m', '512m'))
        self.assertEqual((values['PHP_CPUS'], values['PROXY_CPUS']), ('2', '0.5'))

    def test_internal_sizes_follow_the_limits_and_explicit_values_win(self):
        values = resolve_policy(dict(LIMITS), 'prod')
        self.assertEqual(values['DATABASE_BUFFER_POOL'], '5120M')
        # prod runs OPcache: its 512m is reserved from PHP_MEMORY, (4096 - 512) // 128.
        self.assertEqual(values['PHP_FPM_MAX_CHILDREN'], '28')
        self.assertEqual((values['PHP_FPM_START_SERVERS'], values['PHP_FPM_MAX_SPARE_SERVERS']), ('7', '14'))
        self.assertEqual(values['MEMCACHED_CACHE_MB'], '230')
        explicit = resolve_policy({**LIMITS, 'DATABASE_BUFFER_POOL': '6G', 'PHP_FPM_MAX_CHILDREN': '12',
                                   'MEMCACHED_MEMORY': '1g', 'MEMCACHED_CACHE_MB': '700'}, 'prod')
        self.assertEqual((explicit['DATABASE_BUFFER_POOL'], explicit['PHP_FPM_MAX_CHILDREN'],
                          explicit['MEMCACHED_CACHE_MB']), ('6G', '12', '700'))

    def test_previous_shared_names_are_not_read(self):
        values, defaults = resolve_policy({'PHP_CONTAINER_MEMORY': '2g', 'CONTAINER_CPUS': '1.5'}, 'local'), resolve_policy({}, 'local')
        self.assertEqual((values['PHP_MEMORY'], values['PHP_CPUS']), (defaults['PHP_MEMORY'], defaults['PHP_CPUS']))
        # MEMCACHED_MEMORY is a container limit like the others; the cache size is MEMCACHED_CACHE_MB.
        with self.assertRaisesRegex(ValueError, "Invalid size '64'"):
            resolve_policy({'MEMCACHED_MEMORY': '64'}, 'local')

    def test_stage_and_prod_require_the_core_limits(self):
        for environment in ('stage', 'prod'):
            with self.subTest(environment=environment), self.assertRaises(MissingLimits) as raised:
                resolve_policy({'PHP_MEMORY': '1g'}, environment)
            self.assertNotIn('PHP_MEMORY', raised.exception.missing)
            self.assertIn('DATABASE_MEMORY', raised.exception.missing)
        self.assertEqual(resolve_policy({}, 'local')['PHP_MEMORY'], '1g')

    def test_playwright_is_sized_for_the_runs_workers(self):
        # ENV=test runs 3 workers by default (measured 2026-12-06): the runner, plus a Chromium and a CPU per worker.
        values = resolve_policy({}, 'test')
        self.assertEqual(values['AUTOTEST_WORKERS_DEFAULT'], '3')
        self.assertEqual((values['PLAYWRIGHT_MEMORY'], values['PLAYWRIGHT_CPUS']),
                         (f'{PLAYWRIGHT_BASE_MB + 3 * PLAYWRIGHT_WORKER_MB}m', '4'))
        self.assertEqual(playwright_resources(3), (values['PLAYWRIGHT_MEMORY'], '4'))
        # The run's workers (make autotest-e2e workers=N), then the project's default, then the environment's.
        self.assertEqual(resolve_policy({'AUTOTEST_WORKERS': '1'}, 'test')['PLAYWRIGHT_MEMORY'], playwright_resources(1)[0])
        self.assertEqual(resolve_policy({'AUTOTEST_WORKERS_DEFAULT': '2'}, 'test')['PLAYWRIGHT_CPUS'], '3')
        self.assertEqual(resolve_policy({'AUTOTEST_WORKERS': '4', 'AUTOTEST_WORKERS_DEFAULT': '2'}, 'test')['PLAYWRIGHT_CPUS'], '5')
        # Outside ENV=test (url= runs) one worker.
        local = resolve_policy({}, 'local')
        self.assertEqual((local['AUTOTEST_WORKERS_DEFAULT'], local['PLAYWRIGHT_MEMORY']), ('1', playwright_resources(1)[0]))
        # An explicit limit wins over the derived one.
        explicit = resolve_policy({'PLAYWRIGHT_MEMORY': '3g', 'PLAYWRIGHT_CPUS': '1.5'}, 'test')
        self.assertEqual((explicit['PLAYWRIGHT_MEMORY'], explicit['PLAYWRIGHT_CPUS']), ('3g', '1.5'))
        for bad in ('0', '9', 'x', '-1'):
            with self.subTest(workers=bad), self.assertRaisesRegex(ValueError, 'must be 1..8'):
                resolve_policy({'AUTOTEST_WORKERS': bad}, 'test')

    def test_test_keeps_children_for_parallel_e2e_workers(self):
        # ENV=test defaults to CACHE_MODE=on, PHP_MEMORY=1536m and 96m per FPM child: 10 pre-forked children beside
        # a 512 MB OPcache, 14 with CACHE_MODE=off; 5 pre-forked children even at 1g.
        values = resolve_policy({}, 'test')
        self.assertEqual((values['PHP_MEMORY'], values['PHP_OPCACHE_MEMORY'], values['PHP_FPM_PROCESS_MEMORY'],
                          values['PHP_FPM_MAX_CHILDREN'], values['PHP_FPM_START_SERVERS'],
                          values['PHP_FPM_MIN_SPARE_SERVERS'], values['PHP_FPM_MAX_SPARE_SERVERS']),
                         ('1536m', '512m', '96m', '10', '10', '10', '10'))
        self.assertEqual(resolve_policy({'CACHE_MODE': 'off'}, 'test')['PHP_FPM_MAX_CHILDREN'], '14')
        # An explicit limit or process memory wins; explicit spare settings fall back to dynamic defaults.
        one_gig = resolve_policy({'PHP_MEMORY': '1g'}, 'test')
        self.assertEqual((one_gig['PHP_FPM_MAX_CHILDREN'], one_gig['PHP_FPM_START_SERVERS']), ('5', '5'))
        self.assertEqual(resolve_policy({'PHP_MEMORY': '1g', 'PHP_FPM_PROCESS_MEMORY': '128m'}, 'test')['PHP_FPM_MAX_CHILDREN'], '4')
        explicit_start = resolve_policy({'PHP_FPM_START_SERVERS': '3'}, 'test')
        self.assertEqual((explicit_start['PHP_FPM_START_SERVERS'], explicit_start['PHP_FPM_MIN_SPARE_SERVERS'],
                          explicit_start['PHP_FPM_MAX_SPARE_SERVERS']), ('3', '2', '5'))
        self.assertEqual(resolve_policy({}, 'test')['DATABASE_MEMORY'], resolve_policy({}, 'local')['DATABASE_MEMORY'])

    def test_test_simulator_holds_a_full_journal(self):
        # ENV=test's WireMock: 512m by default (384m ran its heap out with a full request journal); a server's own wins.
        self.assertEqual(resolve_policy({}, 'test')['MOCK_MEMORY'], '512m')
        self.assertEqual(resolve_policy({}, 'local')['MOCK_MEMORY'], '384m')
        self.assertEqual(resolve_policy({'MOCK_MEMORY': '1g', 'MAILPIT_MEMORY': '512m'}, 'test')['MOCK_MEMORY'], '1g')
        self.assertEqual(resolve_policy({'MAILPIT_MEMORY': '512m'}, 'test')['MAILPIT_MEMORY'], '512m')
        # ... and ENV=test with three workers still fits a 7.7 GiB Docker Desktop VM (7909 MB, its engine reserve included)
        test = resolve_policy({}, 'test')
        services = ('PHP', 'DATABASE', 'WEBSERVER', 'PROXY', 'PMA', 'MAILPIT', 'MOCK', 'PLAYWRIGHT')
        self.assertLessEqual(sum(megabytes(test[f'{s}_MEMORY']) for s in services) + 512, 7909)
        compose = (ROOT / 'docker/docker/mock/docker-compose.yml').read_text()
        self.assertIn('JAVA_OPTS: -XX:MaxRAMPercentage=60', compose)

    def test_invalid_sizes_and_cpus_fail(self):
        for settings in ({'PHP_MEMORY': '1gb'}, {'DATABASE_CPUS': '0'}, {'PROXY_CPUS': 'two'},
                         {'DATABASE_BUFFER_POOL': '50%'}):
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                resolve_policy(settings, 'local')

    def test_suggestions_scale_with_the_host(self):
        suggestion = suggested_limits(32 * 1024 ** 3, 8)
        self.assertEqual((suggestion['PHP_MEMORY'], suggestion['DATABASE_MEMORY'], suggestion['PHP_CPUS']),
                         ('9792m', '14720m', '4'))
        small = suggested_limits(2 * 1024 ** 3, 1)
        self.assertEqual((small['DATABASE_MEMORY'], small['PROXY_MEMORY'], small['PROXY_CPUS']), ('1024m', '128m', '0.5'))


class ResourceModelTest(unittest.TestCase):
    def setUp(self):
        scratch = ROOT / '.test-work'
        scratch.mkdir(exist_ok=True)
        temporary = tempfile.TemporaryDirectory(dir=scratch)
        self.addCleanup(temporary.cleanup)
        with contextlib.redirect_stdout(io.StringIO()):
            self.app = scaffold('limits-demo', temporary.name)

    def test_limits_reach_each_service_and_derived_values_reach_their_service(self):
        with (self.app / 'env/local.env').open('a') as env:
            env.write('DATABASE_MEMORY=3g\nPROXY_CPUS=0.25\n')
        services = Project(self.app).model()['services']
        self.assertEqual(int(services['database']['mem_limit']), 3 * 1024 ** 3)
        self.assertEqual(float(services['nginx-proxy']['cpus']), 0.25)
        self.assertEqual(int(services['webserver']['mem_limit']), 256 * 1024 ** 2)
        self.assertEqual(services['database']['environment']['DATABASE_BUFFER_POOL'], '2048M')
        self.assertEqual(services['php-fpm']['environment']['PHP_FPM_MAX_CHILDREN'], '7')

    def test_missing_remote_limits_name_the_keys_and_suggest_values(self):
        (self.app / 'env/prod.env').write_text('DOMAIN=limits.example\nDATABASE_USER=x\nDATABASE_NAME=x\nDATABASE_ROOT_PASSWORD=root-test-only\nDATABASE_PASSWORD=x\n')
        import subprocess
        real = subprocess.run
        info = subprocess.CompletedProcess([], 0, stdout=f'{16 * 1024 ** 3} 4\n')
        fake = lambda command, *a, **k: info if command[:2] == ['docker', 'info'] else real(command, *a, **k)
        with patch('project.subprocess.run', side_effect=fake), self.assertRaises(ValueError) as raised:
            Project(self.app, 'prod')
        message = str(raised.exception)
        self.assertIn('prod requires explicit container limits', message)
        self.assertIn('16.0 GiB RAM, 4 CPUs', message)
        self.assertIn('DATABASE_MEMORY=7360m', message)


if __name__ == '__main__':
    unittest.main()


class XdebugModeTest(unittest.TestCase):
    def test_local_default_explicit_modes_and_remote_rejection(self):
        self.assertEqual(resolve_policy({}, 'local')['XDEBUG_MODE'], 'debug')
        # ENV=test runs e2e and PHPUnit without a debugger; an explicit debug still applies there (no rebuild).
        self.assertEqual(resolve_policy({}, 'test')['XDEBUG_MODE'], 'off')
        self.assertEqual(resolve_policy({'XDEBUG_MODE': 'debug'}, 'test')['XDEBUG_MODE'], 'debug')
        self.assertEqual(resolve_policy({'XDEBUG_MODE': 'debug,profile'}, 'test')['XDEBUG_MODE'], 'debug,profile')
        self.assertEqual(resolve_policy({'XDEBUG_MODE': 'off'}, 'local')['XDEBUG_MODE'], 'off')
        for value in ('fast', 'off,debug', 'debug;profile'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                resolve_policy({'XDEBUG_MODE': value}, 'local')
        with self.assertRaisesRegex(ValueError, 'local/test only'):
            resolve_policy({**LIMITS, 'XDEBUG_MODE': 'debug'}, 'prod')
        self.assertEqual(resolve_policy(dict(LIMITS), 'prod')['XDEBUG_MODE'], '')
