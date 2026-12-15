"""make semgrep and make security-sqlmap: the runner wiring, sqlmap's ENV=test gate and plan, and (B level) the Semgrep
image's PrestaShop rules on a fixture shop.

  SETUP_SEMGREP_TEST_IMAGE=<image> python3 -m unittest discover -s tests -p test_security_tools.py -v
builds on: docker build -t <image> --target env-local --build-arg SEMGREP_VERSION=… -f docker/docker/semgrep/Dockerfile docker
"""
import contextlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'docker')]
from project_commands import run_qa
import project_security
from project_security import parse_targets, sqlmap

SHOP = ROOT / 'tests/fixtures/semgrep-shop'
IMAGE = os.environ.get('SETUP_SEMGREP_TEST_IMAGE')
HOST = 'demo.test.local'


def work_directory(test):
    scratch = ROOT / '.test-work'
    scratch.mkdir(exist_ok=True)
    temporary = tempfile.TemporaryDirectory(dir=scratch)
    test.addCleanup(temporary.cleanup)
    return Path(temporary.name)


class SemgrepRunnerTest(unittest.TestCase):
    def test_semgrep_scans_or_accepts_into_the_generated_directory(self):
        work = work_directory(self)
        calls = []
        project = SimpleNamespace(environment='local', settings={}, process_env={'PROJECT_DOCKER_DIRECTORY': str(work)},
                                  run=lambda args, profiles=None: calls.append((args, profiles)))
        run_qa(project, 'semgrep')
        run_qa(project, 'semgrep', 'scan modules/prdemo')
        run_qa(project, 'semgrep-baseline')
        self.assertEqual(calls, [
            (['run', '--rm', '--no-deps', '--entrypoint', 'setup-semgrep', 'semgrep', 'scan'], 'semgrep'),
            (['run', '--rm', '--no-deps', '--entrypoint', 'setup-semgrep', 'semgrep', 'scan', 'modules/prdemo'], 'semgrep'),
            (['run', '--rm', '--no-deps', '--entrypoint', 'setup-semgrep', 'semgrep', 'baseline'], 'semgrep')])
        self.assertTrue((work / '.generated/semgrep').is_dir())


class SqlmapGateTest(unittest.TestCase):
    """Only ENV=test's own host, only fixed options; nothing is sent in a dry run."""

    def setUp(self):
        self.work = work_directory(self)
        (self.work / 'config/security').mkdir(parents=True)
        self.targets = self.work / 'config/security/sqlmap-targets.txt'
        self.targets.write_text('# comment\n/index.php?controller=search&s=a @ s\n'
                                'POST /module/prdemo/ajax action=add&id_product=1 @ id_product\n'
                                f'https://{HOST}/module/prexample/list?page=2\n')
        self.calls = []
        self.test = SimpleNamespace(environment='test', settings={'DOMAIN': HOST}, services=['pma', 'sqlmap'],
                                    process_env={'PROJECT_DATA_DIRECTORY': str(self.work / '.generated/test/data')},
                                    run=lambda args, profiles=None: self.calls.append((args, profiles)))
        self.local = SimpleNamespace(environment='local', settings={'DOMAIN': 'demo.local'},
                                     process_env={'PROJECT_CONFIG_DIRECTORY': str(self.work / 'config')})

    def run_gate(self, project=None, **arguments):
        with patch('project_testing.test_project', lambda given: self.test), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            sqlmap(project or self.local, **arguments)
        return output.getvalue()

    def test_stage_live_and_extra_environments_are_refused_before_anything(self):
        for environment in ('stage', 'prod', 'beta'):
            with self.subTest(environment=environment), \
                    self.assertRaisesRegex(ValueError, 'Tests run only in the isolated ENV=test'):
                sqlmap(SimpleNamespace(environment=environment, settings={'DOMAIN': 'shop.example'}, process_env={}))
        self.assertEqual(self.calls, [])

    def test_an_outside_host_in_the_targets_is_refused(self):
        for line in ('https://www.shop.example/index.php?id=1', 'http://demo.local/?id=1', f'https://user@{HOST}/x',
                     'ftp://demo.test.local/x'):
            with self.subTest(line=line), self.assertRaisesRegex(ValueError, 'not the isolated ENV=test host'):
                parse_targets(line + '\n', HOST)
        self.targets.write_text('https://stage.shop.example/index.php?id=1\n')
        with self.assertRaisesRegex(ValueError, 'never STAGE, LIVE or another host'):
            self.run_gate(dry=True)
        self.assertEqual(self.calls, [])

    def test_bad_lines_and_a_shared_domain_are_refused(self):
        for line, message in (('index.php?id=1', 'must start with /'), ('/../x', 'no \\.\\.'), ('/x a=1', 'with POST'),
                              ('/x @ bad name', 'parameter names'), ('POST /x a=1 b=2', r'\[GET\|POST\]')):
            with self.subTest(line=line), self.assertRaisesRegex(ValueError, message):
                parse_targets(line + '\n', HOST)
        self.test.settings['DOMAIN'] = 'demo.local'
        with self.assertRaisesRegex(ValueError, 'own DOMAIN'):
            self.run_gate()
        self.test.settings['DOMAIN'] = HOST
        self.test.services = ['pma']
        with self.assertRaisesRegex(ValueError, 'Add sqlmap to SERVICES'):
            self.run_gate()

    def test_dry_run_prints_the_fixed_plan_and_sends_nothing(self):
        output = self.run_gate(dry=True)
        self.assertEqual(self.calls, [])
        self.assertIn(f'3 requests against ENV=test ({HOST}), nothing sent', output)
        lines = [line.strip() for line in output.splitlines()[1:]]
        self.assertTrue(lines[0].startswith(f"sqlmap -u 'https://{HOST}/index.php?controller=search&s=a' --batch "
                                            '--level=2 --risk=1 --technique=BEUST --time-sec=3 --flush-session'))
        self.assertTrue(lines[0].endswith(' -ps'))
        self.assertIn("--method=POST '--data=action=add&id_product=1' -pid_product", lines[1])
        self.assertTrue(lines[2].startswith(f"sqlmap -u 'https://{HOST}/module/prexample/list?page=2'"))
        for forbidden in ('--os-', '--file-', '--dump', '--crawl', '--forms', '--proxy', '--risk=3'):
            self.assertNotIn(forbidden, output)

    def test_a_run_writes_the_plan_and_starts_only_the_test_container(self):
        self.run_gate()
        self.assertEqual(self.calls, [(['run', '--rm', '--no-deps', 'sqlmap', 'setup-sqlmap', '/sqlmap/out/plan.json'],
                                       'sqlmap')])
        plan = json.loads((self.work / '.generated/test/data/sqlmap/plan.json').read_text())
        self.assertEqual(plan['host'], HOST)
        self.assertEqual(len(plan['requests']), 3)

    def test_the_plan_check_refuses_another_host_or_a_forbidden_option(self):
        good = project_security.command(HOST, parse_targets('/x?id=1\n', HOST)[0])
        project_security.check_plan([good], HOST)
        with self.assertRaisesRegex(ValueError, 'every request must go to'):
            project_security.check_plan([['-u', 'https://live.shop.example/x?id=1']], HOST)
        for option in ('--os-shell', '--file-read=/etc/passwd', '--dump-all', '--crawl=3', '--proxy=http://x'):
            with self.subTest(option=option), self.assertRaisesRegex(ValueError, 'not allowed'):
                project_security.check_plan([good + [option]], HOST)

    def test_the_container_runner_refuses_a_plan_for_another_host(self):
        plan = self.work / 'plan.json'
        plan.write_text(json.dumps({'host': HOST, 'requests': [['-u', 'https://live.shop.example/?id=1', '--batch']]}))
        runner = ROOT / 'docker/docker/sqlmap/setup-sqlmap'
        result = subprocess.run([sys.executable, str(runner), str(plan)], capture_output=True, text=True,
                                env={**os.environ, 'SQLMAP_HOST': HOST})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('not the isolated ENV=test host', result.stderr)
        result = subprocess.run([sys.executable, str(runner), str(plan)], capture_output=True, text=True,
                                env={**os.environ, 'SQLMAP_HOST': 'other.test.local'})
        self.assertIn('may only reach other.test.local', result.stderr)


@unittest.skipUnless(IMAGE, 'Set SETUP_SEMGREP_TEST_IMAGE to a built semgrep image')
class SemgrepImageTest(unittest.TestCase):
    """setup's rules on a fixture shop with the default scope: every "expect:" found, nothing else."""

    def setUp(self):
        self.work = work_directory(self)
        self.shop = self.work / 'shop'
        shutil.copytree(SHOP, self.shop)
        (self.work / 'config').mkdir()
        (self.work / 'out').mkdir()

    def run_tool(self, *arguments, access='rw'):
        config = ['-v', f'{self.work / "config"}:/tmp/semgrep/config:{access}'] if access else []
        return subprocess.run(['docker', 'run', '--rm', '--network', 'none', '--user', f'{os.getuid()}:{os.getgid()}',
                               '-v', f'{self.shop}:/src:ro', *config,
                               '-v', f'{self.work / "out"}:/tmp/semgrep/out', '--entrypoint', 'setup-semgrep', IMAGE,
                               *arguments], capture_output=True, text=True, timeout=600)

    def test_without_writable_config_scan_still_reports_findings(self):
        for access in (None, 'ro'):
            with self.subTest(access=access):
                result = self.run_tool('scan', access=access)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertTrue(json.loads((self.work / 'out/semgrep-findings.json').read_text()))
                self.assertEqual(list((self.work / 'config').iterdir()), [])
                denied = self.run_tool('baseline', access=access)
                self.assertEqual(denied.returncode, 2, denied.stdout + denied.stderr)
                self.assertIn('writable config/semgrep/', denied.stderr)

    def test_rules_find_the_expected_lines_then_the_baseline_accepts_them_with_reasons(self):
        expected = set()
        for path in self.shop.rglob('*'):
            if path.is_file():
                for number, line in enumerate(path.read_text().splitlines(), 1):
                    for rule in re.findall(r'expect: ([a-z-]+)', line):
                        expected.add((str(path.relative_to(self.shop)), number, rule))
        result = self.run_tool('scan')
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertTrue((self.work / 'config/scope.txt').is_file())  # seeded
        found = {(f['path'], f['line'], f['rule'])
                 for f in json.loads((self.work / 'out/semgrep-findings.json').read_text())}
        self.assertEqual(found, expected)  # Includes third-party modules and excludes vendor/.

        accepted = self.run_tool('baseline')
        self.assertEqual(accepted.returncode, 0, accepted.stdout + accepted.stderr)
        gating = len([e for e in expected if not e[2].startswith(('smarty-nofilter', 'smarty-unescaped'))])
        self.assertIn(f'0 entries kept their reason, {gating} need one', accepted.stdout)
        unexplained = self.run_tool('scan')
        self.assertEqual(unexplained.returncode, 1)
        self.assertIn('0 new', unexplained.stdout)
        self.assertIn(f'{gating} without a reason', unexplained.stdout)
        baseline = self.work / 'config/baseline.yml'
        baseline.write_text(baseline.read_text().replace('reason: "TODO"', 'reason: "the fixture is vulnerable: on purpose"'))
        clean = self.run_tool('scan')
        self.assertEqual(clean.returncode, 0, clean.stdout + clean.stderr)
        again = self.run_tool('baseline')
        self.assertIn(f'{gating} entries kept their reason, 0 need one', again.stdout)
