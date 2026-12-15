"""Minimal projects omit missing shared config; explicit mounts remain required."""
import contextlib
import io
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'docker')]
from create_project import scaffold
from project import Project
from project_policy import resolve_policy


class OptionalMountsTest(unittest.TestCase):
    def setUp(self):
        scratch = ROOT / '.test-work'
        scratch.mkdir(exist_ok=True)
        temp = tempfile.TemporaryDirectory(dir=scratch)
        self.addCleanup(temp.cleanup)
        with contextlib.redirect_stdout(io.StringIO()):
            self.app = scaffold('optional-config', temp.name)

    def test_pma_settings_drop_in_is_mounted_only_when_present(self):
        with (self.app / 'env/common.env').open('a') as env:
            env.write('SERVICES=pma\n')
        targets = lambda: [v['target'] for v in Project(self.app).model()['services']['pma'].get('volumes', [])]
        self.assertEqual(targets(), [])
        (self.app / 'config/pma').mkdir(parents=True)
        (self.app / 'config/pma/rows.php').write_text("<?php $cfg['MaxRows'] = 100;\n")
        self.assertEqual(targets(), ['/etc/phpmyadmin/conf.d'])

    def test_missing_defaults_are_omitted_and_added_directories_are_detected(self):
        first = Project(self.app)
        for service in first.model()['services'].values():
            for volume in service.get('volumes', []):
                self.assertFalse(volume.get('source', '').startswith(str(self.app / 'config')))
        self.assertFalse((self.app / 'config').exists())
        folder = self.app / 'config/php/local'
        folder.mkdir(parents=True)
        (folder / 'custom.ini').write_text('max_input_vars=25000\n')
        second = Project(self.app)
        mounts = {v['target']:v['source'] for v in second.model()['services']['php-fpm']['volumes']}
        self.assertEqual(Path(mounts['/usr/local/etc/php/project.d.env']), folder)
        self.assertEqual(Path(mounts['/usr/local/etc/php/project.d']), folder.parent)
        self.assertEqual(Path(mounts['/opt/setup/project']), folder.parent.parent)
        # An already constructed command keeps its independent generated overlay.
        self.assertNotIn('/opt/setup/project', [v['target'] for v in first.model()['services']['php-fpm']['volumes']])

    def test_explicit_missing_sources_are_not_silently_removed(self):
        (self.app / 'compose').mkdir(exist_ok=True)
        (self.app / 'compose/local.yaml').write_text('''services:
  php-fpm:
    volumes:
      - ./config/custom-php:/usr/local/etc/php/project.d:ro
      - ./config/required.ini:/usr/local/etc/php/conf.d/required.ini:ro
''')
        mounts = {v['target']:v['source'] for v in Project(self.app).model()['services']['php-fpm']['volumes']}
        self.assertEqual(mounts['/usr/local/etc/php/project.d'], str(self.app / 'config/custom-php'))
        self.assertIn('/usr/local/etc/php/conf.d/required.ini', mounts)
        self.assertNotIn('/usr/local/etc/php/project.d.env', mounts)

    def test_fpm_ranges_and_pool_relationships(self):
        defaults = resolve_policy({}, 'local')
        # Derived from the 1g local PHP limit: (1024 - 128) / 128 MB per process.
        self.assertEqual((defaults['PHP_FPM_MAX_CHILDREN'], defaults['PHP_FPM_START_SERVERS'],
                          defaults['PHP_FPM_MAX_SPARE_SERVERS']), ('7', '1', '3'))
        for settings in ({'PHP_FPM_MAX_CHILDREN':'0'}, {'PHP_FPM_MAX_REQUESTS':'-1'},
                         {'PHP_FPM_START_SERVERS':'abc'}, {'PHP_FPM_START_SERVERS':'9'},
                         {'PHP_FPM_MAX_CHILDREN':'2', 'PHP_FPM_MAX_SPARE_SERVERS':'3'}):
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                resolve_policy(settings, 'local')
        self.assertEqual(resolve_policy({'PHP_FPM_MAX_REQUESTS':'0', **{'PHP_MEMORY':'1g','PHP_CPUS':'1','DATABASE_MEMORY':'2g','DATABASE_CPUS':'1','WEBSERVER_MEMORY':'256m','WEBSERVER_CPUS':'1','PROXY_MEMORY':'128m','PROXY_CPUS':'0.5'}}, 'prod')['PHP_FPM_MAX_REQUESTS'], '0')

    def test_test_environment_mounts_only_populated_qa_config_and_only_for_reading(self):
        (self.app / 'env/test.env').write_text((self.app / 'env/local.env').read_text())
        with (self.app / 'env/common.env').open('a') as env:
            env.write('SERVICES=php-phpstan php-psalm php-lint semgrep php-cs\n')
        tools = (
            ('php-phpstan', 'phpstan', '/tmp/phpstan/config'),
            ('php-phpstan-ps', 'phpstan', '/tmp/phpstan/config'),
            ('php-psalm', 'psalm', '/tmp/psalm/config'),
            ('php-lint-compat', 'php-lint', '/tmp/php-lint/config'),
            ('semgrep', 'semgrep', '/tmp/semgrep/config'),
            ('php-cs', 'php-cs', '/tmp/php-cs-fixer/config'),
        )
        for state in ('absent', 'empty', 'populated'):
            model = Project(self.app, 'test').model()['services']
            for service, folder, target in tools:
                with self.subTest(state=state, service=service):
                    config = self.app / 'config' / folder
                    mounts = [v for v in model[service].get('volumes', []) if v['target'] == target]
                    if state == 'populated':
                        self.assertEqual(len(mounts), 1)
                        self.assertEqual(Path(mounts[0]['source']), config)
                        self.assertTrue(mounts[0]['read_only'])
                    else:
                        self.assertEqual(mounts, [])
                        self.assertEqual(config.exists(), state == 'empty')
            for folder in {folder for _, folder, _ in tools}:
                config = self.app / 'config' / folder
                if state == 'absent':
                    config.mkdir(parents=True)
                elif state == 'empty':
                    (config / 'project-settings').touch()
