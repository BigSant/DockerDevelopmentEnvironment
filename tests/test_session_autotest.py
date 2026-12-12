"""session-autotest-v1: what make autotest-prepare leaves for a Server OPS test session's runs (project_autotest), the
make targets that reach it, and the capability."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'docker'))
import project_autotest


class Context(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        self.app = self.root / 'app'
        (self.app / 'env').mkdir(parents=True)
        (self.app / 'tests').mkdir()
        (self.app / 'tests/project.json').write_text('{}')

    def stack(self, session=None):
        return SimpleNamespace(
            environment='test', directory=self.app, session=session,
            settings={'PROJECT_NAME': 'demo-1234' if session else 'demo', 'TEST_HOST_ROUTE': 'off' if session else ''},
            process_env={'PROJECT_E2E_FRAMEWORK_DIRECTORY': str(self.root / 'framework'),
                         'PROJECT_E2E_TESTS_DIRECTORY': str(self.root / 'specs'),
                         'PROJECT_DATA_DIRECTORY': str(self.app / '.generated/test/data')})

    def session(self):
        content = self.root / 'content'
        found = {name: content / name for name in ('tests', 'config', 'app', 'framework')}
        for path in found.values():
            path.mkdir(parents=True, exist_ok=True)
        return found

    def lines(self, test):
        with mock.patch('project_images.require_images', lambda project: None):
            return dict(line.split('=', 1) for line in project_autotest.context_lines(test))

    def test_a_developers_context_is_what_make_autotest_prepare_always_used(self):
        self.assertEqual(self.lines(self.stack()), {
            'session': 'off', 'host_route': 'on', 'project': 'demo', 'framework': str(self.root / 'framework'),
            'tests': str(self.root / 'specs'), 'state': str(self.app / '.generated/test/data/playwright'),
            'tf_project': str(self.app)})

    def test_a_sessions_context_names_its_own_stack_state_and_project_view(self):
        found = self.session()
        lines = self.lines(self.stack(found))
        state = self.app / '.generated/test/autotest'
        self.assertEqual((lines['session'], lines['host_route'], lines['project'], lines['state']),
                         ('on', 'off', 'demo-1234', str(state)))
        self.assertEqual(oct(state.stat().st_mode & 0o777), '0o700', 'no container mounts it; private')
        view = Path(lines['tf_project'])
        self.assertEqual(view, state / 'project')
        self.assertEqual({name: os.readlink(view / name) for name in ('env', 'public', 'tests/playwright', 'tests/project.json')},
                         {'env': str(self.app / 'env'), 'public': str(found['app']), 'tests/playwright': str(found['tests']),
                          'tests/project.json': str(self.app / 'tests/project.json')})
        self.lines(self.stack(found))  # again: the view is replaced, not refused

    def test_a_missing_image_stops_the_context(self):
        with mock.patch('project_images.require_images', side_effect=ValueError('run make build ENV=test')):
            with self.assertRaisesRegex(ValueError, 'make build ENV=test'):
                project_autotest.context_lines(self.stack())

    def test_prepared_needs_every_file_as_a_regular_file(self):
        found = self.session()
        test = self.stack(found)
        self.assertIsNone(project_autotest.prepared(self.stack()), 'outside a session: never')
        state = self.app / project_autotest.STATE
        state.mkdir(parents=True)
        for name in project_autotest.PREPARED_FILES[:-1]:
            (state / name).write_text('x')
        self.assertIsNone(project_autotest.prepared(test))
        (state / 'stack.attest').symlink_to(state / 'autotest.env')
        self.assertIsNone(project_autotest.prepared(test), 'a link is not a prepared file')
        (state / 'stack.attest').unlink()
        (state / 'stack.attest').write_text('x')
        self.assertEqual(project_autotest.prepared(test), state)


class Sanitize(unittest.TestCase):
    def test_links_and_special_files_go_nothing_is_followed(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        outside = root / 'outside'
        (outside / 'keep').mkdir(parents=True)
        (outside / 'keep/file').write_text('host')
        data = root / 'data'
        (data / 'report/inbox').mkdir(parents=True)
        (data / 'report/inbox/case.json').write_text('{}')
        (data / 'report/inbox/linked.json').symlink_to(outside / 'keep/file')
        (data / 'report/dir-link').symlink_to(outside / 'keep')
        os.mkfifo(data / 'report/fifo')
        removed = project_autotest.sanitize(data)
        self.assertEqual(sorted(removed), ['report/dir-link', 'report/fifo', 'report/inbox/linked.json'])
        self.assertEqual((data / 'report/inbox/case.json').read_text(), '{}')
        self.assertEqual((outside / 'keep/file').read_text(), 'host', 'a link target is never touched')
        (root / 'linked-data').symlink_to(data)
        with self.assertRaisesRegex(ValueError, 'must be a directory, not a symlink'):
            project_autotest.sanitize(root / 'linked-data')

    def test_a_linked_parent_is_refused(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        app = root / 'app'
        (root / 'elsewhere/playwright').mkdir(parents=True)
        (app / '.generated/test').mkdir(parents=True)
        (app / '.generated/test/data').symlink_to(root / 'elsewhere')
        test = SimpleNamespace(directory=app, session={'app': root}, name='demo-test')
        with mock.patch.object(project_autotest, 'running_playwright', return_value=[]), \
                self.assertRaisesRegex(ValueError, 'is a symlink: refusing'):
            project_autotest.safe_output(test, app / '.generated/test/data/playwright')


class MakeTargets(unittest.TestCase):
    def dry(self, target, *arguments):
        done = subprocess.run(['make', '-n', '-f', str(ROOT / 'docker/project.mk'), target, 'PROJECT_DOCKER_DIRECTORY=/x/app',
                               *arguments], capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    def test_e2e_takes_projects_report_and_framework_content(self):
        out = self.dry('e2e', 'json=1', 'projects=candidate project', 'report=new', 'framework_content=/srv/c d')
        for part in ("--projects='candidate project'", "--report='new'", "--framework-content='/srv/c d'", '--json'):
            self.assertIn(part, out)
        self.assertNotIn('--projects', self.dry('e2e', 'json=1'), 'nothing given: today\'s make e2e')

    def test_e2e_takes_a_shard(self):
        self.assertIn("--shard='2/4'", self.dry('e2e', 'json=1', 'shard=2/4', 'report=add'))
        self.assertNotIn('--shard', self.dry('e2e', 'json=1'))

    def test_autotest_context_is_a_runner_action(self):
        self.assertIn(' autotest-context', self.dry('autotest-context', 'ENV=test'))

    def test_the_capability_is_listed(self):
        done = subprocess.run(['make', '-s', '-f', str(ROOT / 'docker/project.mk'), 'setup-capabilities'],
                              capture_output=True, text=True, check=True)
        self.assertIn('session-autotest-v1', done.stdout.split())
        self.assertIn('session-report-v2', done.stdout.split())


if __name__ == '__main__':
    unittest.main()
