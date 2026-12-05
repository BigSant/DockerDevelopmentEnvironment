"""The Docker engine's memory against the containers' limits on a developer machine (project_health): Docker Desktop
runs every container in one VM, and when their real use passes it, the VM's kernel kills mysqld or Chrome."""
import contextlib
import io
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'docker')]
from project_health import ENGINE_RESERVED_MB, check_engine_memory, engine_memory_warning, memory_limits

MB = 1024 ** 2
# ENV=test's rendered model with the default limits (2026-12-05: 6.3 GiB in all with Playwright).
MODEL = {'services': {
    'database': {'mem_limit': str(2048 * MB)}, 'php-fpm': {'mem_limit': str(1024 * MB)},
    'webserver': {'mem_limit': str(256 * MB)}, 'nginx-proxy': {'mem_limit': str(128 * MB)},
    'pma': {'mem_limit': str(256 * MB)}, 'mailpit': {'mem_limit': str(256 * MB)}, 'mock': {'mem_limit': str(384 * MB)},
    'playwright': {'mem_limit': str(2048 * MB), 'profiles': ['playwright']},
    'php-fpm-base': {'profiles': ['build_only']}, 'cron': {'mem_limit': str(512 * MB), 'profiles': ['cron']}}}


class MemoryLimitsTest(unittest.TestCase):
    def test_services_that_start_together_and_playwright_for_an_e2e_run(self):
        started = memory_limits(MODEL)
        self.assertEqual(sum(started.values()), 4352)
        self.assertNotIn('playwright', started)
        self.assertNotIn('cron', started)
        self.assertNotIn('php-fpm-base', started)
        with_playwright = memory_limits(MODEL, playwright=True)
        self.assertEqual(with_playwright['playwright'], 2048)
        self.assertEqual(sum(with_playwright.values()), 6400)
        self.assertNotIn('cron', with_playwright)


class EngineMemoryWarningTest(unittest.TestCase):
    def test_the_measured_case_warns_with_the_sizes_and_the_way_out(self):
        # Docker Desktop's VM of 2026-12-05: 3750 MB; its kernel killed mysqld and Chrome during the e2e runs.
        warning = engine_memory_warning(memory_limits(MODEL, playwright=True), 3750, 'test')
        self.assertIn('the Docker engine has 3.7 GiB', warning)
        self.assertIn('may take 6.2 GiB together (database 2.0 GiB, playwright 2.0 GiB, php-fpm 1.0 GiB', warning)
        self.assertIn('kills the largest process (mysqld, Chrome)', warning)
        self.assertIn('at least 6.8 GiB', warning)
        self.assertIn('env/test.env', warning)

    def test_limits_that_fit_with_the_reserve_or_an_unknown_engine_say_nothing(self):
        limits = memory_limits(MODEL, playwright=True)
        self.assertIsNone(engine_memory_warning(limits, 6400 + ENGINE_RESERVED_MB, 'test'))
        self.assertIsNotNone(engine_memory_warning(limits, 6400 + ENGINE_RESERVED_MB - 1, 'test'))
        self.assertIsNone(engine_memory_warning(limits, 7909, 'test'))  # the same VM raised to 7.7 GiB
        self.assertIsNone(engine_memory_warning(limits, None, 'test'))


class CheckEngineMemoryTest(unittest.TestCase):
    def project(self, environment, services=''):
        return SimpleNamespace(environment=environment, model=lambda: MODEL, settings={'SERVICES': services})

    def test_a_developer_machine_is_warned_on_the_console(self):
        with patch('project_health.engine_memory', return_value=3750), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            warning = check_engine_memory(self.project('test'), playwright=True)
        self.assertIn('Warning: the Docker engine has 3.7 GiB', output.getvalue())
        self.assertEqual(output.getvalue().strip(), warning)
        # Without Playwright the same stack fits 4.7 GiB less the reserve.
        with patch('project_health.engine_memory', return_value=4352 + ENGINE_RESERVED_MB), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertIsNone(check_engine_memory(self.project('local')))
        self.assertEqual(output.getvalue(), '')

    def test_make_up_counts_playwright_when_the_project_runs_it(self):
        engine = 4352 + ENGINE_RESERVED_MB  # the containers without Playwright fit exactly
        with patch('project_health.engine_memory', return_value=engine), contextlib.redirect_stdout(io.StringIO()):
            self.assertIsNone(check_engine_memory(self.project('test', 'mailpit pma')))
            self.assertIn('playwright 2.0 GiB', check_engine_memory(self.project('test', 'mailpit playwright pma')))

    def test_a_server_has_explicit_limits_and_is_not_asked(self):
        with patch('project_health.engine_memory', side_effect=AssertionError('no docker info on a server')):
            self.assertIsNone(check_engine_memory(self.project('prod'), playwright=True))
            self.assertIsNone(check_engine_memory(self.project('stage')))


if __name__ == '__main__':
    unittest.main()
