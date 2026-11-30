"""The project's after-load PHP scripts: config/after-load/common/*.php then config/after-load/<ENV>/*.php in php-fpm."""
import contextlib
import io
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'docker'))
from database_load import after_load_scripts, run_after_load


class AfterLoadTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        output = contextlib.redirect_stdout(io.StringIO())
        self.printed = output.__enter__()
        self.addCleanup(output.__exit__, None, None, None)

    def project(self, running='php-fpm\ndatabase\n', failing=()):
        calls = []

        def run(arguments, profiles=None):
            calls.append(arguments)
            if arguments[-1].rsplit('/', 1)[-1] in failing:
                raise subprocess.CalledProcessError(3, arguments)
        return SimpleNamespace(directory=self.directory, environment='test', capture=lambda arguments: running, run=run), calls

    def script(self, group, name, text='<?php echo "ok";\n'):
        path = self.directory / 'config/after-load' / group / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def test_common_then_the_environment_in_php_fpm_in_order(self):
        for group, name in (('test', '20-layered.php'), ('common', '10-search.php'), ('test', '10-robots.php'),
                            ('local', '99-local-only.php'), ('common', 'README.md')):
            self.script(group, name)
        project, calls = self.project()
        self.assertEqual(run_after_load(project), [('common', '10-search.php'), ('test', '10-robots.php'), ('test', '20-layered.php')])
        self.assertEqual(calls[0], ['exec', '-T', '-w', '/var/www/html', 'php-fpm', 'php',
                                    '/opt/setup/project/after-load/common/10-search.php'], 'run inside the container, from the shop')
        self.assertEqual(len(calls), 3, 'another environment\'s scripts and other files are not run')

    def test_a_failure_names_its_script_and_nothing_runs_without_php_fpm(self):
        self.script('common', '10-search.php')
        self.script('test', '20-layered.php')
        project, calls = self.project(failing=('10-search.php',))
        with self.assertRaisesRegex(ValueError, r'after-load script config/after-load/common/10-search\.php failed \(exit 3\)'):
            run_after_load(project)
        self.assertEqual(len(calls), 1, 'the first failure stops the rest')
        project, calls = self.project(running='database\n')
        self.assertEqual(run_after_load(project), [])
        self.assertIn('make db-after-load runs them', self.printed.getvalue())
        with self.assertRaisesRegex(ValueError, 'php-fpm is not running'):
            run_after_load(project, required=True)
        self.assertEqual(calls, [])

    def test_no_scripts_nothing_and_no_symlinks(self):
        project, calls = self.project()
        self.assertEqual((run_after_load(project), calls), ([], []))
        (self.directory / 'config/after-load/common').mkdir(parents=True)
        (self.directory / 'config/after-load/common/evil.php').symlink_to('/etc/passwd')
        with self.assertRaisesRegex(ValueError, 'must be a regular file'):
            after_load_scripts(project)


if __name__ == '__main__':
    unittest.main()
