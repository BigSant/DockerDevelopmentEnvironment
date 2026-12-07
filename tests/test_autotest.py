"""setup's e2e runner: the offline tests of its scripts (tests/autotest/test-scripts.sh) and how a project gets it
(no config/playwright/ of its own: setup's runtime/e2e, its PLAYWRIGHT_COMMAND, E2E_SHOP and the ENV=test overlay)."""
import contextlib
import io
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'docker')]
from create_project import scaffold
from project import E2E_RUNNER_COMMAND, Project


class AutotestScriptsTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which('bash') and shutil.which('python3') and shutil.which('node'),
                         'needs bash, python3 and node (run-e2e.sh reads the framework contract with node)')
    def test_the_runner_scripts_pass_their_offline_tests(self):
        result = subprocess.run(['bash', str(ROOT / 'tests/autotest/test-scripts.sh')], capture_output=True, text=True,
                                timeout=600)
        self.assertEqual(result.returncode, 0, result.stdout[-4000:] + result.stderr[-2000:])
        self.assertRegex(result.stdout, r'autotest scripts: \d+ passed, 0 failed')

    def test_a_sessions_prepare_keeps_the_password_session_env_signs_in_with(self):
        # A session's make autotest-prepare keeps the data set's password, after-import/test 010 gives it (as its hash)
        # and session-env.cjs signs in with it: the three must not drift apart (ts-3b732d6aee52).
        import re
        from database_dataset import DEV_PASSWORD, DEV_PASSWORD_BCRYPT
        library = (ROOT / 'docker/autotest/autotest-lib.sh').read_text()
        session_env = (ROOT / 'docker/runtime/e2e/session-env.cjs').read_text()
        accounts = (ROOT / 'docker/database-profile/prestashop/after-import/test/010-e2e-session-accounts.sql').read_text()
        self.assertEqual(re.search(r'^SESSION_PASSWORD=(\S+)$', library, re.M).group(1), DEV_PASSWORD)
        self.assertEqual(re.search(r"^const DEV_PASSWORD = '([^']+)';$", session_env, re.M).group(1), DEV_PASSWORD)
        self.assertEqual(accounts.count(f"`passwd` = '{DEV_PASSWORD_BCRYPT}'"), 2)


class AutotestRunnerTest(unittest.TestCase):
    def setUp(self):
        scratch = ROOT / '.test-work'
        scratch.mkdir(exist_ok=True)
        temp = tempfile.TemporaryDirectory(dir=scratch)
        self.addCleanup(temp.cleanup)
        with contextlib.redirect_stdout(io.StringIO()):
            self.app = scaffold('alpha', temp.name)

    def test_env(self):
        (self.app / 'env/test.env').write_text('DOMAIN=alpha.test.local\nDATABASE_NAME=alpha_test\nDATABASE_PASSWORD=p\n'
                                               'DATABASE_ROOT_PASSWORD=r\nLOCALHOST_PORT=32011\nLOCALHOST_PORT_SSL=32012\n'
                                               'APP_SOURCE_DIRECTORY=\nDATA_DIRECTORY=\n')

    def settings(self, text):
        with (self.app / 'env/common.env').open('a') as env:
            env.write(text)

    def test_without_its_own_config_a_project_gets_setups_runner(self):
        project = Project(self.app)
        self.assertEqual(project.e2e_runner, 'setup')
        self.assertEqual(Path(project.process_env['PROJECT_E2E_CONFIG_DIRECTORY']), ROOT / 'docker/runtime/e2e')
        self.assertEqual(project.settings['PLAYWRIGHT_COMMAND'], E2E_RUNNER_COMMAND)
        self.assertEqual(project.settings['E2E_SHOP'], 'alpha')

    def test_its_own_config_directory_replaces_setups_as_a_whole(self):
        (self.app / 'config/playwright').mkdir(parents=True)
        (self.app / 'config/playwright/playwright.config.ts').write_text('export default {};\n')
        project = Project(self.app)
        self.assertEqual(project.e2e_runner, 'project')
        self.assertEqual(Path(project.process_env['PROJECT_E2E_CONFIG_DIRECTORY']), self.app / 'config/playwright')
        self.assertEqual(project.settings['PLAYWRIGHT_COMMAND'], 'npx playwright test')

    def test_an_empty_config_directory_still_means_setups_runner_and_a_set_command_stays(self):
        (self.app / 'config/playwright').mkdir(parents=True)
        self.settings('PLAYWRIGHT_COMMAND="sh /e2e/config/run-e2e.sh --server-ops-session --workers=2"\nE2E_SHOP=alpha_lt\n')
        project = Project(self.app)
        self.assertEqual(project.e2e_runner, 'setup')
        self.assertEqual(project.settings['PLAYWRIGHT_COMMAND'], 'sh /e2e/config/run-e2e.sh --server-ops-session --workers=2')
        self.assertEqual(project.process_env['E2E_SHOP'], 'alpha_lt')

    def test_a_shop_key_the_framework_cannot_take_is_refused_with_playwright(self):
        self.settings('SERVICES="pma playwright"\nE2E_SHOP=alpha-lt\n')
        with self.assertRaisesRegex(ValueError, 'E2E_SHOP'):
            Project(self.app)

    def test_env_test_with_playwright_has_no_way_out(self):
        self.settings('SERVICES="pma playwright"\n')
        self.test_env()
        project = Project(self.app, 'test')
        self.assertIn(str(ROOT / 'docker/docker/playwright/autotest.yml'), project.command)
        model = project.model()
        self.assertIs(model['networks']['network_app'].get('internal'), True)
        environment = model['services']['playwright']['environment']
        self.assertEqual(environment['E2E_SHOP'], 'alpha')
        self.assertEqual(environment['AUTOTEST_SESSION'], 'off')
        volumes = {v['target']: v['source'] for v in model['services']['playwright']['volumes']}
        self.assertEqual(Path(volumes['/e2e/config']), ROOT / 'docker/runtime/e2e')
        self.assertNotIn(str(ROOT / 'docker/docker/playwright/autotest.yml'), Project(self.app).command, 'ENV=test only')

    def test_a_project_runner_gets_no_overlay(self):
        self.settings('SERVICES="pma playwright"\n')
        (self.app / 'config/playwright').mkdir(parents=True)
        (self.app / 'config/playwright/playwright.config.ts').write_text('export default {};\n')
        self.test_env()
        self.assertNotIn(str(ROOT / 'docker/docker/playwright/autotest.yml'), Project(self.app, 'test').command)


if __name__ == '__main__':
    unittest.main()
