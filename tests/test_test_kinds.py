"""make test kind=<kind>: the dispatcher of the shared test framework's check kinds (docker/project_test_kinds.py), its
selection arguments, the run report around a kind, the make target, and setup's pinned PHPUnit."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'docker')]
import project_test_kinds as kinds
import project_testing


FAKE_TF = textwrap.dedent('''\
    #!/usr/bin/env python3
    import json, os, sys
    with open(os.environ['FAKE_TF_LOG'], 'a') as log:
        log.write(json.dumps(sys.argv[1:]) + '\\n')
    if sys.argv[1:3] == ['report', 'close']:
        print('tf report: pass (fake)')
    sys.exit(int(os.environ.get('FAKE_TF_EXIT', '0')))
''')


class Selection(unittest.TestCase):
    def test_gate_client_supports_a_mariadb_only_image(self):
        project = mock.Mock()
        project.settings = {"DATABASE_NAME": "demo_test"}
        with tempfile.TemporaryDirectory() as work, mock.patch.object(kinds, "container_name", return_value="database"):
            client = Path(work) / "mariadb"
            client.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
            client.chmod(0o755)
            command = kinds.gate_client(project)
            args = subprocess.check_output(["/bin/sh", *command[5:]], env={"PATH": work}, text=True)
            self.assertIn("--database=demo_test", args)
            self.assertIn("--user=autotest_gate", args)

    def test_every_kind_has_a_runner_and_a_selection_rule(self):
        self.assertEqual(set(kinds.KINDS), set(kinds.APPLIES))
        self.assertEqual(set(kinds.KINDS) - {'e2e'}, set(kinds.RUNNERS))
        for kind, names in kinds.APPLIES.items():
            self.assertLessEqual(names, set(kinds.SELECTORS), kind)

    def test_a_selection_argument_the_kind_does_not_take_is_refused(self):
        with self.assertRaisesRegex(ValueError, r'kind=phpstan does not take area= \(it takes: changed, module\)'):
            kinds.check_selection('phpstan', {'area': 'checkout'})
        with self.assertRaisesRegex(ValueError, r'kind=migrations does not take module= \(it takes: none\)'):
            kinds.check_selection('migrations', {'module': 'prblog'})
        with self.assertRaisesRegex(ValueError, 'kind= takes one of'):
            kinds.check_selection('lint', {})

    def test_the_same_argument_means_the_same_for_every_kind_that_takes_it(self):
        for kind, names in kinds.APPLIES.items():
            if 'module' in names:
                self.assertEqual(kinds.check_selection(kind, {'module': 'prdemo', 'area': None}), {'module': 'prdemo'})

    def test_values_are_checked_before_anything_runs(self):
        for name, value in (('module', '../etc'), ('changed', 'main;rm -rf /'), ('case', 'a b'), ('area', 'Checkout'),
                            ('asana', 'abc')):
            kind = next(k for k, names in kinds.APPLIES.items() if name in names)
            with self.assertRaisesRegex(ValueError, 'is not a valid value'):
                kinds.check_selection(kind, {name: value})

    def test_secrets_scans_the_whole_history_and_duplicates_needs_a_base_revision(self):
        with self.assertRaisesRegex(ValueError, r'kind=secrets does not take changed= \(it takes: none\)'):
            kinds.check_selection('secrets', {'changed': 'origin/master'})
        with self.assertRaisesRegex(ValueError, r'kind=secrets does not take module= \(it takes: none\)'):
            kinds.check_selection('secrets', {'module': 'prdemo'})
        self.assertEqual(kinds.check_selection('secrets', {}), {})
        with self.assertRaisesRegex(ValueError, r'kind=duplicates needs changed= .*never scores the whole project'):
            kinds.check_selection('duplicates', {})
        with self.assertRaisesRegex(ValueError, r'kind=duplicates does not take module= \(it takes: changed\)'):
            kinds.check_selection('duplicates', {'module': 'prdemo', 'changed': 'origin/master'})
        with self.assertRaisesRegex(ValueError, 'is not a valid value'):
            kinds.check_selection('duplicates', {'changed': 'main;rm -rf /'})
        self.assertEqual(kinds.check_selection('duplicates', {'changed': 'origin/master'}), {'changed': 'origin/master'})

    def test_every_required_argument_is_one_the_kind_takes(self):
        for kind, names in kinds.REQUIRED.items():
            self.assertLessEqual(set(names), kinds.APPLIES[kind], kind)


class Report(unittest.TestCase):
    def setUp(self):
        self.work = Path(tempfile.mkdtemp())
        self.tf = self.work / 'tf'
        self.tf.write_text(FAKE_TF)
        self.tf.chmod(0o755)
        self.log = self.work / 'calls.jsonl'
        os.environ['FAKE_TF_LOG'] = str(self.log)
        self.addCleanup(os.environ.pop, 'FAKE_TF_LOG', None)
        self.addCleanup(os.environ.pop, 'FAKE_TF_EXIT', None)

    def calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def test_a_kind_gets_a_new_report_its_result_its_end_and_the_close(self):
        result = self.work / 'cases.json'
        result.write_text('{}')
        report = kinds.KindReport(self.tf, self.work / 'report', 'leaks', 'demo')
        report.begin()
        report.end(1, [('cases', result, None), ('junit', self.work / 'missing.xml', 'phpunit.x')])
        steps = [c[1:3] + ([c[c.index('--kind') + 1]] if '--kind' in c else []) for c in self.calls()]
        self.assertEqual([c[0] for c in steps], ['init', 'add', 'add', 'close'])
        init = self.calls()[0]
        self.assertIn('--kinds', init)
        self.assertEqual(init[init.index('--kinds') + 1], 'leaks')
        self.assertIn('--begin', self.calls()[1])
        self.assertEqual(self.calls()[2][self.calls()[2].index('--format') + 1:][:2], ['cases', str(result)])
        end = self.calls()[2]
        self.assertEqual(end[end.index('--exit-code') + 1], '1')
        self.assertFalse(any(str(self.work / 'missing.xml') in c for c in self.calls()), 'a missing result is not added')

    def test_report_add_is_the_kinds_next_pass_and_needs_a_report(self):
        report = kinds.KindReport(self.tf, self.work / 'report', 'phpstan', 'demo', add=True)
        with self.assertRaisesRegex(ValueError, 'report=add: no report to add to'):
            report.begin()
        (self.work / 'report').mkdir()
        (self.work / 'report/report.json').write_text('{}')
        report.begin()
        self.assertEqual(self.calls(), [['report', 'add', '--dir', str(self.work / 'report'), '--kind', 'phpstan', '--begin']])

    def test_failed_close_needs_positive_current_evidence_even_when_appending(self):
        done = subprocess.CompletedProcess([], 1, 'tf report: fail (index.html)')
        kind = {'exitCode': 0, 'ended': 'now', 'attempt': {'complete': True, 'passed': True, 'number': 1}}
        for passed in (True, False):
            kind['attempt']['passed'] = passed
            (self.work / 'report.json').write_text(json.dumps({'kinds': {'e2e': kind}, 'gate': {'verdict': 'fail'}}))
            self.assertFalse(kinds.report_verdict(self.work, 'e2e', False, done))
            self.assertEqual(kinds.report_verdict(self.work, 'e2e', True, done), passed)

    def test_a_report_failure_cannot_look_like_a_success(self):
        os.environ['FAKE_TF_EXIT'] = '3'
        report = kinds.KindReport(self.tf, self.work / 'report', 'leaks', 'demo')
        with self.assertRaisesRegex(ValueError, 'tf report init failed'):
            report.begin()
        with self.assertRaisesRegex(ValueError, 'failed to record'):
            report.end(0, [])


class Dispatch(unittest.TestCase):
    def project(self, app):
        project = mock.Mock()
        project.environment = 'local'
        project.settings = {'PROJECT_NAME': 'demo'}
        project.process_env = {'PROJECT_APP_DIRECTORY': str(app)}
        return project

    def framework(self, app):
        (app / 'tests/test-framework/runner').mkdir(parents=True)
        (app / 'tests/test-framework/checks').mkdir()
        tf = app / 'tests/test-framework/runner/tf'
        tf.write_text(FAKE_TF)
        tf.chmod(0o755)

    def setUp(self):
        self.app = Path(tempfile.mkdtemp())
        os.environ['FAKE_TF_LOG'] = str(self.app / 'calls.jsonl')
        self.addCleanup(os.environ.pop, 'FAKE_TF_LOG', None)

    def test_a_failing_kind_fails_make_test_after_its_result_is_in_the_report(self):
        self.framework(self.app)
        out = self.app / 'out.json'
        out.write_text('{}')
        with mock.patch.dict(kinds.RUNNERS, {'leaks': lambda *a: (1, [('cases', out, None)])}):
            with self.assertRaisesRegex(ValueError, r'make test kind=leaks failed \(exit 1\)'):
                kinds.run_test_kind(self.project(self.app), 'leaks', {'module': 'prdemo'})
        calls = [json.loads(line) for line in (self.app / 'calls.jsonl').read_text().splitlines()]
        self.assertIn(['report', 'add', '--dir', str(self.app / '.generated/test/data/playwright/report'), '--kind', 'leaks',
                       '--format', 'cases', str(out), '--end', '--exit-code', '1'], calls)
        self.assertEqual(calls[-1][:2], ['report', 'close'])

    def test_phpunit_only_imports_this_invocations_reports(self):
        def run(*args, junit, **kwargs):
            (junit / 'b.xml').write_text('<testsuite/>')
            return ['b']
        (self.app / 'junit').mkdir()
        (self.app / 'junit/a.xml').write_text('<testsuite/>')
        with mock.patch.object(project_testing, 'run_phpunit', run):
            _, results = kinds.kind_phpunit(self.project(self.app), {}, self.app, None)
        self.assertEqual([path.name for _, path, _ in results], ['b.xml'])
        with mock.patch.object(project_testing, 'run_phpunit', return_value=['b']), self.assertRaisesRegex(ValueError, 'fresh JUnit'):
            kinds.kind_phpunit(self.project(self.app), {}, self.app, None)

    def test_baseline_is_forwarded_only_for_full_analysis(self):
        self.framework(self.app)
        project = self.project(self.app)
        project.process_env['PROJECT_CONFIG_DIRECTORY'] = str(self.app / 'config')
        baseline = self.app / 'config/psalm/baseline.xml'
        baseline.parent.mkdir(parents=True)
        baseline.write_text('<files/>')
        result = self.app / 'taint.json'
        result.write_text('[]')
        with mock.patch.dict(kinds.RUNNERS, {'psalm-taint': lambda *a: (0, [('psalm', result, None)])}):
            for selection in ({}, {'module': 'alpha'}):
                kinds.run_test_kind(project, 'psalm-taint', selection)
        calls = [json.loads(line) for line in (self.app / 'calls.jsonl').read_text().splitlines() if '--format' in line]
        self.assertEqual(calls[0][calls[0].index('--baseline') + 1], str(baseline))
        self.assertNotIn('--baseline', calls[1])

    def test_a_passing_kind_passes(self):
        self.framework(self.app)
        result = self.app / 'result.json'
        result.write_text('{"cases":[]}')
        with mock.patch.dict(kinds.RUNNERS, {'integrity': lambda *a: (0, [('cases', result, None)])}):
            self.assertEqual(kinds.run_test_kind(self.project(self.app), 'integrity', {'case': 'C35'}), 0)

    def test_without_the_framework_nothing_runs(self):
        with self.assertRaisesRegex(ValueError, 'needs the shared test framework'):
            kinds.run_test_kind(self.project(self.app), 'leaks', {})

    def test_legacy_case_selection_uses_resolved_locations_and_rejects_ambiguity(self):
        self.framework(self.app)
        project = self.project(self.app)
        project.process_env['PROJECT_DOCKER_DIRECTORY'] = str(self.app)
        cases = [{'id': 'core.cart#CF-1', 'file': 'tf:core/FO/cart.spec.ts', 'line': 44},
                 {'id': 'project#CF-1', 'projectFile': 'FO/demo.spec.ts', 'line': 12}]
        calls = []

        def run(command, **kw):
            calls.append(command)
            if 'resolve' in command:
                Path(command[-1]).write_text(json.dumps({'cases': cases}))
            return subprocess.CompletedProcess(command, 0, '{"locations":["specs/FO/demo.spec.ts:12"]}')

        with mock.patch.object(kinds.subprocess, 'run', side_effect=run):
            with self.assertRaisesRegex(ValueError, 'ambiguous'):
                kinds.kind_e2e(project, {'case': 'CF-1'})
            kinds.kind_e2e(project, {'case': 'core.cart#CF-1'})
            self.assertEqual(calls[-1][2:], [r'/test\-framework/core/FO/cart\.spec\.ts:44'])
            kinds.kind_e2e(project, {'case': 'project#CF-1', 'module': 'demo'})
            self.assertEqual(calls[-1][2:], [r'/specs/FO/demo\.spec\.ts:12'])
            with self.assertRaisesRegex(ValueError, 'no common test'):
                kinds.kind_e2e(project, {'case': 'core.cart#CF-1', 'module': 'demo'})

    def test_e2e_is_make_autotest_e2e_with_the_selection_as_playwright_arguments(self):
        self.framework(self.app)
        (self.app / 'tests/test-framework/runner/contract.json').write_text('{"tags":{"case":true}}')
        project = self.project(self.app)
        project.process_env.update(PROJECT_DOCKER_DIRECTORY=str(self.app), PROJECT_WEB_DIRECTORY=str(self.app / 'public'))
        seen = []
        with mock.patch.object(kinds.subprocess, 'run', side_effect=lambda command, **kw: seen.append((command, kw)) or
                               subprocess.CompletedProcess(command, 0, '{"locations":["specs/FO/cart.spec.ts:12"]}')):
            self.assertEqual(kinds.run_test_kind(project, 'e2e', {'case': 'CF-1'}, report='add', workers='1'), 0)
        command, options = seen[-1]
        self.assertTrue(command[1].endswith('docker/autotest/autotest-e2e'))
        self.assertIn('--case=CF-1', seen[0][0])
        self.assertEqual(command[2:], [r'/specs/FO/cart\.spec\.ts:12'])
        with mock.patch.object(kinds.subprocess, 'run', side_effect=[
                subprocess.CompletedProcess([], 0, '{"locations":["specs/FO/cart.spec.ts:12"]}'),
                subprocess.CompletedProcess([], 0)]) as run:
            kinds.kind_e2e(project, {'module': 'cart'})
            self.assertIn('--json', run.call_args_list[0].args[0])
            self.assertEqual(run.call_args.args[0][2:], [r'/specs/FO/cart\.spec\.ts:12'])
        with mock.patch.object(kinds.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, '{"locations":[]}')):
            with self.assertRaisesRegex(ValueError, 'no matching'):
                kinds.kind_e2e(project, {'module': 'absent'})
        self.assertEqual((options['env']['AUTOTEST_REPORT'], options['env']['AUTOTEST_RUN_WORKERS']), ('add', '1'))
        with self.assertRaisesRegex(ValueError, 'kind=e2e does not take suite='):
            kinds.run_test_kind(project, 'e2e', {'suite': 'module.prdemo'})

    def test_make_test_runs_from_local_only(self):
        project = self.project(self.app)
        project.environment = 'test'
        with self.assertRaisesRegex(ValueError, 'runs from ENV=local'):
            kinds.run_test_kind(project, 'leaks', {})


class HistoryKinds(unittest.TestCase):
    """kind=secrets and kind=duplicates: the pins, the command each builds for tf and what a test session refuses."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        self.app = self.root / 'app'
        (self.app / 'config/gitleaks').mkdir(parents=True)
        for repository in (self.app,):
            subprocess.run(['git', 'init', '-q', str(repository)], check=True)
        self.work = self.root / 'work'
        self.work.mkdir()
        self.tf = self.root / 'tf'
        self.tf.write_text(FAKE_TF)
        self.tf.chmod(0o755)
        os.environ['FAKE_TF_LOG'] = str(self.root / 'calls.jsonl')
        self.addCleanup(os.environ.pop, 'FAKE_TF_LOG', None)
        self.project = mock.Mock()
        self.project.settings = {}
        self.project.process_env = {'PROJECT_APP_DIRECTORY': str(self.app), 'PROJECT_WEB_DIRECTORY': str(self.app),
                                    'PROJECT_CONFIG_DIRECTORY': str(self.app / 'config'),
                                    'PROJECT_DOCKER_DIRECTORY': str(self.app)}

    def call(self):
        return json.loads((self.root / 'calls.jsonl').read_text().splitlines()[-1])

    def test_the_tools_are_pinned_in_docker_env(self):
        env = (ROOT / 'docker/.env').read_text()
        self.assertRegex(env, r'(?m)^GITLEAKS_VERSION=8\.30\.1 ')
        self.assertRegex(env, r'(?m)^JSCPD_VERSION=5\.4\.3 ')
        self.assertEqual((kinds.pin(self.project, 'GITLEAKS_VERSION'), kinds.pin(self.project, 'JSCPD_VERSION')), ('8.30.1', '5.4.3'))
        self.assertTrue((ROOT / 'docker/config/gitleaks/gitleaks.toml').is_file())

    def test_secrets_runs_the_pinned_host_binary_with_setups_config_and_redacted_reports_outside_the_repository(self):
        with mock.patch.object(kinds, 'in_session', return_value=None), \
                mock.patch.object(kinds, 'host_tool', return_value=('/usr/bin/gitleaks', '8.30.1')):
            self.assertEqual(kinds.kind_secrets(self.project, {}, self.work, self.tf)[0], 0)
        call = self.call()
        self.assertEqual(call[:2], ['check', 'secrets'])
        self.assertEqual(call[call.index('--gitleaks-command') + 1], '/usr/bin/gitleaks')
        self.assertEqual(call[call.index('--config') + 1], str(ROOT / 'docker/config/gitleaks/gitleaks.toml'))
        self.assertEqual(call[call.index('--report-dir') + 1], str(self.app / '.generated/gitleaks'))
        self.assertEqual(call[call.index('--baseline-dir') + 1], str(self.app / 'config/gitleaks'),
                         "the baseline lives in the environment repository, never in the shop (its tree goes to LIVE)")
        self.assertNotIn('--changed', call)
        (self.app / 'config/gitleaks/gitleaks.toml').write_text('[extend]\nuseDefault = true\n')
        with mock.patch.object(kinds, 'in_session', return_value=None), \
                mock.patch.object(kinds, 'host_tool', return_value=('/usr/bin/gitleaks', '8.30.1')):
            kinds.kind_secrets(self.project, {}, self.work, self.tf)
        self.assertEqual(self.call()[self.call().index('--config') + 1], str(self.app / 'config/gitleaks/gitleaks.toml'))

    def test_secrets_runs_the_pinned_image_without_network_when_the_host_binary_is_not_the_pin(self):
        for host in ((None, None), ('/usr/bin/gitleaks', '8.18.0')):
            with mock.patch.object(kinds, 'in_session', return_value=None), mock.patch.object(kinds, 'host_tool', return_value=host):
                kinds.kind_secrets(self.project, {}, self.work, self.tf)
            command = self.call()[self.call().index('--gitleaks-command') + 1]
            self.assertTrue(command.endswith(' ghcr.io/gitleaks/gitleaks:v8.30.1'), command)
            self.assertIn('--network none', command)
            self.assertIn(f'-v {self.app}:{self.app}:ro', command)
            self.assertIn(f'.generated/gitleaks:{self.app}/.generated/gitleaks', command)
            baselines = self.app / 'config/gitleaks'
            self.assertEqual(f'{baselines}:{baselines}:ro' in command, baselines.is_dir(),
                             'the baseline directory is mounted only when it exists (docker would create it as root)')

    def test_duplicates_needs_the_pinned_jscpd_and_passes_the_base_revision_and_the_projects_scope(self):
        with mock.patch.object(kinds, 'in_session', return_value=None):
            with mock.patch.object(kinds, 'host_tool', return_value=(None, None)):
                with self.assertRaisesRegex(ValueError, r'needs jscpd 5\.4\.3 \(not installed\): make git-hooks fetches it'):
                    kinds.kind_duplicates(self.project, {'changed': 'origin/master'}, self.work, self.tf)
            with mock.patch.object(kinds, 'host_tool', return_value=('/usr/bin/jscpd', '5.3.0')):
                with self.assertRaisesRegex(ValueError, r'found 5\.3\.0'):
                    kinds.kind_duplicates(self.project, {'changed': 'origin/master'}, self.work, self.tf)
            with mock.patch.object(kinds, 'host_tool', return_value=('/usr/bin/jscpd', '5.4.3')):
                kinds.kind_duplicates(self.project, {'changed': 'origin/master'}, self.work, self.tf)
                call = self.call()
                self.assertEqual(call[call.index('--changed') + 1], 'origin/master')
                self.assertNotIn('--scope', call)
                (self.app / 'config/jscpd').mkdir()
                (self.app / 'config/jscpd/scope.txt').write_text('override\n')
                kinds.kind_duplicates(self.project, {'changed': 'origin/master'}, self.work, self.tf)
                self.assertEqual(self.call()[self.call().index('--scope') + 1], str(self.app / 'config/jscpd/scope.txt'))

    def test_a_test_session_refuses_both_before_anything_runs(self):
        for kind in ('secrets', 'duplicates'):
            with mock.patch.object(kinds, 'in_session', return_value={'app': self.app}):
                with self.assertRaisesRegex(ValueError, f"kind={kind} needs the shop's Git history"):
                    kinds.RUNNERS[kind](self.project, {'changed': 'origin/master'}, self.work, self.tf)
        self.assertFalse((self.root / 'calls.jsonl').exists())


class Session(unittest.TestCase):
    """make test kind= in a Server OPS test session (session-autotest-v1): the host-side checks read the session's shop
    code, the tools run confined, nothing of the caller's is followed or run on this machine."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        self.app = self.root / 'app'
        content = self.root / 'content'
        self.shop = content / 'public'
        (self.shop / 'modules/prdemo').mkdir(parents=True)
        (self.shop / 'modules/prdemo/prdemo.php').write_text('<?php // the caller\'s code\n')
        framework = content / 'framework'
        (framework / 'runner').mkdir(parents=True)
        (framework / 'checks').mkdir()
        (framework / 'runner/tf').write_text(FAKE_TF)
        (framework / 'runner/tf').chmod(0o755)
        self.session = {'tests': content / 'tests', 'config': content / 'config', 'app': self.shop, 'framework': framework}
        self.log = self.root / 'calls.jsonl'
        os.environ['FAKE_TF_LOG'] = str(self.log)
        self.addCleanup(os.environ.pop, 'FAKE_TF_LOG', None)
        self.work = self.root / 'work'
        self.work.mkdir()

    def project(self):
        project = mock.Mock()
        project.environment = 'local'
        project.directory = self.app
        project.session = self.session
        project.settings = {'PROJECT_NAME': 'demo-1234', 'TEST_SESSION_ID': 'ts-1234', 'TEST_CGROUP_PARENT': 'tests.slice'}
        project.process_env = {'PROJECT_APP_DIRECTORY': str(self.app), 'PROJECT_WEB_DIRECTORY': str(self.app / 'public'),
                               'PROJECT_CONFIG_DIRECTORY': str(self.app / 'config')}
        project.model.return_value = {'services': {'php-fpm': {'image': 'demo-php-fpm-local-s1'}}}
        project.child_env.return_value = dict(os.environ)
        return project

    def calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def test_e2e_and_report_dir_are_refused(self):
        with self.assertRaisesRegex(ValueError, 'is the session\'s make e2e'):
            kinds.run_test_kind(self.project(), 'e2e', {})
        with self.assertRaisesRegex(ValueError, 'report_dir= is not taken in a test session'):
            kinds.run_test_kind(self.project(), 'leaks', {}, report_dir='/tmp/x')

    def test_the_framework_is_the_sessions_trusted_copy(self):
        self.assertEqual(kinds.framework(self.project()), self.session['framework'])

    def test_leaks_checks_a_git_index_of_the_sessions_code_without_the_private_deny_list(self):
        with mock.patch.dict(os.environ, {kinds.LEAKS_DENY: '/secret/deny.txt'}):
            self.assertEqual(kinds.kind_leaks(self.project(), {}, self.work, self.session['framework'] / 'runner/tf')[0], 0)
        [call] = self.calls()
        self.assertNotIn('--deny-file', call)
        tree = Path(call[call.index('--shop') + 1])
        self.assertEqual(tree, self.work / 'shop')
        listed = subprocess.run(['git', '-C', str(tree), 'ls-files'], capture_output=True, text=True, check=True).stdout
        self.assertEqual(listed.split(), ['modules/prdemo/prdemo.php'])
        self.assertEqual(os.stat(tree / 'modules/prdemo/prdemo.php').st_ino,
                         os.stat(self.shop / 'modules/prdemo/prdemo.php').st_ino, 'hard-linked, not copied')

    def test_exposed_files_reads_the_sessions_code_and_sends_no_request(self):
        (self.app / 'env').mkdir(parents=True)
        (self.app / 'env/test.env').write_text('DOMAIN=demo.test.local\n')
        kinds.kind_exposed_files(self.project(), {}, self.work, self.session['framework'] / 'runner/tf')
        [call] = self.calls()
        self.assertEqual(call[call.index('--shop') + 1], str(self.shop))
        self.assertNotIn('--base-url', call)

    def test_deps_audit_runs_confined_and_composer_loads_no_plugin(self):
        with mock.patch.object(kinds.subprocess, 'run', side_effect=[subprocess.CompletedProcess([], 0)] +
                               [subprocess.CompletedProcess([], 0)]) as run:
            kinds.kind_deps_audit(self.project(), {}, self.work, Path('/tf'))
        command = run.call_args_list[-1][0][0]
        self.assertEqual(command[command.index('--shop') + 1], str(self.shop))
        container = command[command.index('--run-command') + 1]
        for part in ('--cap-drop ALL', '--read-only', 'no-new-privileges:true', '--label setup.session=ts-1234',
                     '--cgroup-parent tests.slice', f'{self.shop}:/var/www/html:ro', '--no-plugins'):
            self.assertIn(part, container)

    def test_changed_is_refused_the_sessions_code_has_no_history(self):
        project = self.project()
        with self.assertRaisesRegex(ValueError, 'changed= needs the shop\'s Git history'):
            kinds.changed_paths(project, {'changed': 'HEAD~1'}, '.php')

    def test_the_report_directory_loses_the_links_a_run_left(self):
        report = self.app / '.generated/test/data/playwright/report'
        report.mkdir(parents=True)
        (report / 'index.html').symlink_to(self.root / 'written-through.html')
        test = mock.Mock()
        test.directory = self.app
        test.session = self.session
        result = self.app / 'result.json'
        result.write_text('{"cases":[]}')
        with mock.patch.dict(kinds.RUNNERS, {'leaks': lambda *a: (0, [('cases', result, None)])}), \
                mock.patch.object(kinds, 'test_environment', return_value=test), \
                mock.patch('project_autotest.running_playwright', return_value=[]):
            kinds.run_test_kind(self.project(), 'leaks', {})
        self.assertFalse((report / 'index.html').is_symlink())
        with mock.patch.dict(kinds.RUNNERS, {'leaks': lambda *a: (0, [])}), \
                mock.patch.object(kinds, 'test_environment', return_value=test), \
                mock.patch('project_autotest.running_playwright', return_value=['abc']), \
                self.assertRaisesRegex(ValueError, 'a Playwright container of this session still runs'):
            kinds.run_test_kind(self.project(), 'leaks', {})

    def test_phpunit_never_writes_or_reads_through_a_link_in_the_test_copy(self):
        web = self.root / 'copy'
        web.mkdir()
        elsewhere = self.root / 'elsewhere'
        elsewhere.mkdir()
        (web / '.setup-tools').symlink_to(elsewhere)
        tools = project_testing.tools_directory(web, 'junit')
        self.assertEqual(tools, web / '.setup-tools/junit')
        self.assertFalse((web / '.setup-tools').is_symlink())
        self.assertEqual(os.listdir(elsewhere), [])


class MakeTarget(unittest.TestCase):
    def dry(self, *arguments, environment=None):
        done = subprocess.run(['make', '-n', '-f', str(ROOT / 'docker/project.mk'), 'test', 'PROJECT_DOCKER_DIRECTORY=/x/app',
                               *arguments], capture_output=True, text=True, env={**os.environ, **(environment or {})})
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    def test_selection_arguments_reach_the_dispatcher(self):
        out = self.dry('kind=phpunit', 'module=prdemo', 'case=testOne', 'report=add', 'sync=0')
        for part in ("--kind='phpunit'", "--module='prdemo'", "--case='testOne'", "--report='add'", '--no-sync', ' test '):
            self.assertIn(part, out)

    def test_an_inherited_variable_never_selects(self):
        out = self.dry('kind=leaks', environment={'module': 'prother', 'changed': 'HEAD~9'})
        self.assertNotIn('prother', out)
        self.assertNotIn('HEAD~9', out)


class PinnedPhpunit(unittest.TestCase):
    def test_every_phpunit_line_is_pinned_to_a_release_and_its_sha256(self):
        for _, line in project_testing.PHPUNIT_FOR_PHP:
            version, sha256 = project_testing.PHPUNIT_PINS[line]
            self.assertTrue(version.startswith(line + '.'), version)
            self.assertRegex(sha256, r'^[0-9a-f]{64}$')

    def test_no_phar_is_downloaded_at_run_time(self):
        source = (ROOT / 'docker/project_testing.py').read_text()
        self.assertNotIn('urlopen', source)
        self.assertNotIn('urllib', source)
        dockerfile = (ROOT / 'docker/docker/phpunit/Dockerfile').read_text()
        self.assertRegex(dockerfile, r'ADD --checksum=sha256:\$\{PHPUNIT_SHA256\} https://phar\.phpunit\.de/phpunit-\$\{PHPUNIT_VERSION\}\.phar')

    def test_the_php_version_chooses_the_pin(self):
        project = mock.Mock()
        project.settings = {'PHP_VERSION': '8.3'}
        self.assertEqual(project_testing.phpunit_pin(project)[0], '10.5.67')
        project.settings = {'PHP_VERSION': '7.4'}
        self.assertEqual(project_testing.phpunit_pin(project)[0], '9.6.39')
        project.settings = {'PHP_VERSION': '5.5'}
        with self.assertRaisesRegex(ValueError, 'No PHPUnit version'):
            project_testing.phpunit_pin(project)

    def test_a_copied_phar_that_does_not_match_its_pin_is_refused(self):
        web = Path(tempfile.mkdtemp())
        project = mock.Mock()
        project.settings = {'PHP_VERSION': '8.3'}
        project.child_env.return_value = dict(os.environ)

        def docker(command, **_):
            if command[1] == 'cp':
                Path(command[3]).write_bytes(b'#!/usr/bin/env php\nnot the pinned release\n')
            return subprocess.CompletedProcess(command, 0, stdout='container-id\n', stderr='')
        with mock.patch.object(project_testing, 'phpunit_image', return_value='setup-phpunit:10.5.67'), \
                mock.patch.object(project_testing.subprocess, 'run', side_effect=docker):
            with self.assertRaisesRegex(ValueError, 'does not match its pinned sha256'):
                project_testing.setup_phpunit(project, web)
        self.assertFalse((web / '.setup-tools/phpunit-10.5.67.phar').exists())


class PsalmTaintAndPhpstanGuards(unittest.TestCase):
    """kind=psalm-taint never turns a missing/empty report, 0-files run or crash into a green pass."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        self.qa = self.root / '.generated'
        self.psalm_dir = self.qa / 'psalm'
        self.psalm_dir.mkdir(parents=True)
        self.web = self.root / 'public'
        (self.web / 'modules/prdemo').mkdir(parents=True)
        self.work = self.root / 'work'
        self.work.mkdir()
        self.project = mock.Mock()
        self.project.environment = 'local'
        self.project.settings = {'PROJECT_NAME': 'demo'}
        self.project.process_env = {'PROJECT_QA_DIRECTORY': str(self.qa), 'PROJECT_WEB_DIRECTORY': str(self.web)}

    def run_psalm(self, given, fake_run):
        import contextlib
        import io
        stderr = io.StringIO()
        with mock.patch.object(kinds, 'tool_project', return_value=self.project), \
                mock.patch.object(kinds, 'in_session', return_value=None), \
                mock.patch('project_commands.run_qa', side_effect=fake_run), \
                contextlib.redirect_stderr(stderr):
            code, results = kinds.kind_psalm(self.project, given, self.work, Path('/tf'))
        return code, results, stderr.getvalue()

    def test_missing_or_empty_or_invalid_report_never_passes(self):
        code, _, err = self.run_psalm({}, lambda *a: None)
        self.assertEqual(code, 1)
        self.assertIn('no taint-report.json', err)

        for body in ('', '   \n', '{not-json', '{}'):
            with self.subTest(body=body):
                def write_bad(*_):
                    (self.psalm_dir / 'taint-report.json').write_text(body)
                code, _, err = self.run_psalm({}, write_bad)
                self.assertEqual(code, 1)
                self.assertIn('empty or not a JSON list', err)

    def test_zero_files_analyzed_fails_even_with_empty_json_list(self):
        def write_zero(*_):
            (self.psalm_dir / 'taint-report.json').write_text('[]')
            (self.psalm_dir / 'taint-run.log').write_text('No files analyzed\n')
        code, _, err = self.run_psalm({}, write_zero)
        self.assertEqual(code, 1)
        self.assertIn('analyzed 0 files', err)

    def test_module_selection_fails_on_nonzero_crash_with_empty_issues_but_passes_when_issues_are_elsewhere(self):
        def crash_with_empty(*_):
            (self.psalm_dir / 'taint-report.json').write_text('[]')
            raise subprocess.CalledProcessError(2, ['psalm'])
        code, _, err = self.run_psalm({'module': 'prdemo'}, crash_with_empty)
        self.assertEqual(code, 2)
        self.assertIn('no reported issues', err)

        def other_module_issue(*_):
            (self.psalm_dir / 'taint-exit').write_text('2')
            (self.psalm_dir / 'taint-report.json').write_text(json.dumps([
                {'file_path': '/var/www/html/modules/other/x.php', 'severity': 'error', 'type': 'TaintedSql'}
            ]))
            raise subprocess.CalledProcessError(2, ['psalm'])
        code, results, _ = self.run_psalm({'module': 'prdemo'}, other_module_issue)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(results[0][1].read_text()), [])

    def test_sibling_module_prefix_and_crash_with_partial_results(self):
        for status in (2, 137, 1, None):
            def run(*_):
                if status:
                    (self.psalm_dir / 'taint-exit').write_text(str(status))
                (self.psalm_dir / 'taint-report.json').write_text(json.dumps([
                    {'file_path': 'modules/prdemoextra/x.php', 'severity': 'error', 'type': 'Example'}]))
                raise subprocess.CalledProcessError(2, ['make', 'taint'])
            code, _, _ = self.run_psalm({'module': 'prdemo'}, run)
            self.assertEqual(code, 0 if status == 2 else 2)

    def test_clean_run_passes(self):
        def clean(*_):
            (self.psalm_dir / 'taint-report.json').write_text('[]')
            (self.psalm_dir / 'taint-run.log').write_text('No errors found!\n')
        code, _, err = self.run_psalm({}, clean)
        self.assertEqual(code, 0)
        self.assertEqual(err, '')

    def test_phpstan_bootstrap_stderr_and_psalm_makefile_guards(self):
        neon = (ROOT / 'docker/config/phpstan/phpstan.neon').read_text()
        self.assertIn('/var/www/html/config/defines.inc.php', neon)
        self.assertIn('/var/www/html/config/autoload.php', neon)
        entry = (ROOT / 'docker/docker/php-phpstan/entrypoint.sh').read_text()
        self.assertIn('Generated phpstan.neon in /tmp/phpstan/config/" >&2', entry)
        self.assertIn('[ -w /tmp/phpstan/config ]', entry)
        psalm_entry = (ROOT / 'docker/docker/php-psalm/entrypoint.sh').read_text()
        self.assertIn('[ ! -w "$CONFIG" ]', psalm_entry)
        lint_bin = (ROOT / 'docker/docker/php-lint/setup-php-lint').read_text()
        self.assertIn('is_writable(CONFIG)', lint_bin)
        makefile = (ROOT / 'docker/docker/php-psalm/Makefile').read_text()
        self.assertIn('Psalm was killed (SIGKILL)', makefile)
        self.assertIn('No files analyzed', makefile)
        self.assertIn('taint-report.json', makefile)


if __name__ == '__main__':
    unittest.main()
