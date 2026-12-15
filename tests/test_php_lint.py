"""make php-lint and make phpstan ps=: the runner wiring, the Compose model, and (B level) both php-lint images and
the PHPStan release image on fixture shops.

  SETUP_PHP_LINT_TEST_IMAGE=<image> SETUP_PHP_LINT_COMPAT_TEST_IMAGE=<image> \\
  SETUP_PHPSTAN_TEST_IMAGE=<image> SETUP_PHPSTAN_PS_TEST_IMAGE=<image> \\
      python3 -m unittest discover -s tests -p test_php_lint.py -v
builds on (.github/workflows/ci.yml has the exact commands):
  docker build -t <image> --target env-local --build-arg PHP_LINT_VERSION=8.4 -f docker/docker/php-lint/Dockerfile docker
  docker build -t <image> --target env-local --build-arg PHP_LINT_TOOL_PHP_VERSION=… --build-arg PHPCS_…=… \\
      -f docker/docker/php-lint/compat.Dockerfile docker
  docker build -t <image> --target env-local --build-arg PHP_PHPSTAN_VERSION=… -f docker/docker/php-phpstan/Dockerfile docker
  docker build -t <release> -f tests/fixtures/phpstan-prestashop/release.Dockerfile tests/fixtures/phpstan-prestashop
  docker build -t <image> --target prestashop --build-arg PHP_PHPSTAN_VERSION=… --build-arg PS_RELEASE_IMAGE=<release> \\
      --build-arg PS_TARGET_VERSION=9.9.9 -f docker/docker/php-phpstan/Dockerfile docker
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'docker')]
from project import Project, main as run_project
from project_upgrade import php_lint, phpstan_prestashop

SHOP = ROOT / 'tests/fixtures/php-lint-shop'
RELEASE_FIXTURE = ROOT / 'tests/fixtures/phpstan-prestashop'
SYNTAX_IMAGE = os.environ.get('SETUP_PHP_LINT_TEST_IMAGE')
COMPAT_IMAGE = os.environ.get('SETUP_PHP_LINT_COMPAT_TEST_IMAGE')
PHPSTAN_IMAGE = os.environ.get('SETUP_PHPSTAN_TEST_IMAGE')
PHPSTAN_PS_IMAGE = os.environ.get('SETUP_PHPSTAN_PS_TEST_IMAGE')
PHP_CS_IMAGE = os.environ.get('SETUP_PHP_CS_TEST_IMAGE')


def work_directory(test):
    scratch = ROOT / '.test-work'
    scratch.mkdir(exist_ok=True)
    temporary = tempfile.TemporaryDirectory(dir=scratch)
    test.addCleanup(temporary.cleanup)
    return Path(temporary.name)


def fake_project(work, **settings):
    calls = []
    project = SimpleNamespace(environment='local', services=['php-lint', 'php-phpstan'],
                              settings={'PHP_VERSION': '7.4', 'PROFILE': 'prestashop', **settings},
                              process_env={'PROJECT_DOCKER_DIRECTORY': str(work), 'PROJECT_WEB_DIRECTORY': str(work / 'public')},
                              run=lambda args, profiles=None: calls.append((args, profiles)))
    return project, calls


class PhpLintRunnerTest(unittest.TestCase):
    def setUp(self):
        self.work = work_directory(self)

    def test_scope_then_php_l_then_the_report_for_the_project_php(self):
        project, calls = fake_project(self.work)
        php_lint(project)
        self.assertEqual(calls, [
            (['run', '--rm', '--no-deps', '--entrypoint', 'setup-php-lint', 'php-lint-compat', 'scope'], 'php-lint'),
            (['run', '--rm', '--no-deps', '--entrypoint', 'setup-php-syntax', 'php-lint'], 'php-lint'),
            (['run', '--rm', '--no-deps', '--entrypoint', 'setup-php-lint', 'php-lint-compat', 'report'], 'php-lint')])
        # The project's PHP_VERSION stays Compose's default; only php= sets PHP_LINT_VERSION.
        self.assertNotIn('PHP_LINT_VERSION', project.process_env)
        self.assertTrue((self.work / '.generated/php-lint').is_dir())

    def test_php_selects_another_version_paths_narrow_and_baseline_accepts(self):
        project, calls = fake_project(self.work)
        php_lint(project, php='8.4', paths='modules/prdemo "override/classes"')
        self.assertEqual(project.process_env['PHP_LINT_VERSION'], '8.4')
        self.assertEqual(calls[0][0][-3:], ['scope', 'modules/prdemo', 'override/classes'])
        calls.clear()
        php_lint(project, php='8.4', baseline=True)
        self.assertEqual(calls[2][0][-2:], ['report', '--baseline'])

    def test_bad_values_are_refused_before_anything_runs(self):
        project, calls = fake_project(self.work)
        for arguments, message in (({'php': '8'}, 'php= takes a PHP version'), ({'php': '8.4; rm'}, 'php= takes'),
                                   ({'paths': '/etc'}, 'relative to the shop root'),
                                   ({'paths': 'modules/../..'}, 'relative to the shop root'),
                                   ({'paths': 'modules/prdemo', 'baseline': True}, 'leave out paths=')):
            with self.subTest(arguments=arguments), self.assertRaisesRegex(ValueError, message):
                php_lint(project, **arguments)
        project.services = ['pma']
        with self.assertRaisesRegex(ValueError, 'Add php-lint to SERVICES'):
            php_lint(project)
        self.assertEqual(calls, [])


class PhpstanPrestashopRunnerTest(unittest.TestCase):
    def setUp(self):
        self.work = work_directory(self)
        for name in ('modules', 'override'):
            (self.work / 'public' / name).mkdir(parents=True)

    def test_the_release_image_and_the_shop_code_mounted_over_it(self):
        project, calls = fake_project(self.work)
        phpstan_prestashop(project, '9.0.2')
        shop = self.work / 'public'
        # themes/ does not exist in this shop: nothing is mounted (Compose would create it).
        self.assertEqual(calls, [(['run', '--rm', '--no-deps', '-v', f'{shop}/modules:/var/www/html/modules:ro',
                                   '-v', f'{shop}/override:/var/www/html/override:ro', '--entrypoint', 'make',
                                   'php-phpstan-ps', 'prestashop'], 'phpstan-prestashop')])
        self.assertEqual(project.process_env['PHPSTAN_PS_VERSION'], '9.0.2')
        self.assertEqual(project.process_env['PHPSTAN_PS_IMAGE'], 'prestashop/prestashop:9.0.2')
        calls.clear()
        phpstan_prestashop(project, '1.6.1.24', 'dir-analysis DIR=modules/prdemo')
        # 1.6: the Compose default image (no release files), so the build takes the GitHub release zip.
        self.assertEqual(project.process_env['PHPSTAN_PS_IMAGE'], '')
        self.assertEqual(calls[0][0][-3:], ['php-phpstan-ps', 'dir-analysis', 'DIR=modules/prdemo'])

    def test_bad_versions_generic_projects_and_a_missing_service_are_refused(self):
        project, calls = fake_project(self.work)
        for version in ('', '9', '9.0', 'latest', '9.0.2;id', '../9.0.2', '9.0.2 '):
            with self.subTest(version=version), self.assertRaisesRegex(ValueError, 'ps= takes a PrestaShop release'):
                phpstan_prestashop(project, version)
        project.settings['PROFILE'] = ''
        with self.assertRaisesRegex(ValueError, 'not PROFILE=prestashop'):
            phpstan_prestashop(project, '9.0.2')
        project.settings['PROFILE'] = 'prestashop'
        project.services = ['php-lint']
        with self.assertRaisesRegex(ValueError, 'Add php-phpstan to SERVICES'):
            phpstan_prestashop(project, '9.0.2')
        self.assertEqual(calls, [])


class ComposeModelTest(unittest.TestCase):
    """The real Compose model of a scaffolded project (no Docker Engine mutations)."""

    def prepare(self, extra):
        root = work_directory(self) / 'example'
        directory = root / 'app'
        (directory / 'env').mkdir(parents=True)
        (directory / 'compose').mkdir()
        for name in ('modules', 'override', 'themes'):
            (root / 'app/public' / name).mkdir(parents=True)
        (root / 'app/config/php-lint').mkdir(parents=True)
        (root / 'app/config/phpstan').mkdir(parents=True)
        (directory / 'env/common.env').write_text('PROJECT_NAME=example\nPROFILE=prestashop\n' + extra)
        (directory / 'env/local.env').write_text(
            'DOMAIN=example.local\nLOCALHOST_PORT=3301\nLOCALHOST_PORT_SSL=3302\n'
            'DATABASE_USER=test\nDATABASE_NAME=test\nDATABASE_ROOT_PASSWORD=root-test-only\nDATABASE_PASSWORD=test\n')
        (directory / 'Makefile').write_bytes((ROOT / 'templates/shared/Makefile').read_bytes())
        return root, directory

    def test_php_lint_reads_the_shop_offline_for_the_project_php_or_php(self):
        root, directory = self.prepare('SERVICES=php-lint\nPHP_VERSION=7.4\n')
        project = Project(directory)
        self.assertNotIn('php-lint', json.loads(project.capture(['config', '--format', 'json']))['services'])
        services = project.model()['services']
        syntax, compat = services['php-lint'], services['php-lint-compat']
        mounts = lambda service: {m['target']: (Path(m['source']), m.get('read_only', False)) for m in service['volumes']}
        self.assertEqual(mounts(syntax), {'/var/www/html': (root / 'app/public', True),
                                          '/tmp/php-lint/out': (directory / '.generated/php-lint', False)})
        self.assertEqual(mounts(compat), {'/var/www/html': (root / 'app/public', True),
                                          '/tmp/php-lint/config': (root / 'app/config/php-lint', False),
                                          '/tmp/php-lint/out': (directory / '.generated/php-lint', False)})
        for service in (syntax, compat):
            self.assertEqual(service['network_mode'], 'none')
        self.assertTrue(syntax['image'].startswith('php-lint-7.4'))
        self.assertEqual(syntax['build']['args']['PHP_LINT_VERSION'], '7.4')
        self.assertEqual(compat['environment']['PHP_LINT_TARGET'], '7.4')
        project.process_env['PHP_LINT_VERSION'] = '8.4'
        services = project.model()['services']
        self.assertTrue(services['php-lint']['image'].startswith('php-lint-8.4'))
        self.assertEqual(services['php-lint-compat']['environment']['PHP_LINT_TARGET'], '8.4')

    def test_phpstan_prestashop_service_is_built_per_release_without_the_shop_core(self):
        root, directory = self.prepare('SERVICES=php-phpstan\n')
        project = Project(directory)
        default = project.model()['services']['php-phpstan']
        project.process_env.update(PHPSTAN_PS_VERSION='9.0.2', PHPSTAN_PS_IMAGE='prestashop/prestashop:9.0.2')
        services = project.model()['services']
        self.assertEqual(services['php-phpstan'], default)  # make phpstan is unchanged
        service = services['php-phpstan-ps']
        self.assertIn('-prestashop-9.0.2', service['image'])
        self.assertEqual(service['build']['target'], 'prestashop')
        self.assertEqual(service['build']['args']['PS_RELEASE_IMAGE'], 'prestashop/prestashop:9.0.2')
        self.assertEqual(service['build']['args']['PS_TARGET_VERSION'], '9.0.2')
        # No shop mount at all: /var/www/html is the release; the runner mounts the shop's own code over it.
        self.assertEqual({(Path(m['source']), m['target']) for m in service['volumes']},
                         {(root / 'app/config/phpstan', '/tmp/phpstan/config'), (root / 'data/phpstan', '/tmp/phpstan/cache')})
        self.assertEqual(service['network_mode'], 'none')
        self.assertEqual(service['environment']['_PS_ROOT_DIR_'], '/var/www/html')
        self.assertEqual(service['environment']['PHPSTAN_REPORT_DIR'], '/tmp/phpstan/cache/prestashop-9.0.2')
        project.process_env['PHPSTAN_PS_IMAGE'] = ''
        args = project.model()['services']['php-phpstan-ps']['build']['args']
        self.assertEqual(args['PS_RELEASE_IMAGE'], f"ghcr.io/phpstan/phpstan:{args['PHP_PHPSTAN_VERSION']}")

    def test_make_targets_reach_the_runner(self):
        root, directory = self.prepare('SERVICES=php-lint php-phpstan\n')
        cases = [
            (['php-lint', '--php=8.4', '--paths=modules/prdemo'], 3, 'php-lint'),
            (['php-lint-baseline'], 3, 'php-lint'),
            (['phpstan', '--prestashop=8.2.3'], 1, 'phpstan-prestashop'),
            (['phpstan'], 1, 'phpstan'),
        ]
        for arguments, count, profile in cases:
            with self.subTest(arguments=arguments), patch.object(Project, 'run') as execute, \
                    patch.object(sys, 'argv', ['project.py', '--docker-directory', str(directory), *arguments]):
                self.assertEqual(run_project(), 0)
                self.assertEqual(execute.call_count, count)
                self.assertEqual({call.kwargs['profiles'] for call in execute.call_args_list}, {profile})
        with patch.object(Project, 'run') as execute, \
                patch.object(sys, 'argv', ['project.py', '--docker-directory', str(directory), 'phpstan']):
            run_project()
        self.assertEqual(execute.call_args.args[0], ['run', '--rm', '--no-deps', '--entrypoint', 'make', 'php-phpstan',
                                                     'report'])


@unittest.skipUnless(SYNTAX_IMAGE and COMPAT_IMAGE,
                     'Set SETUP_PHP_LINT_TEST_IMAGE and SETUP_PHP_LINT_COMPAT_TEST_IMAGE to built php-lint images')
class PhpLintImageTest(unittest.TestCase):
    """Both halves on a fixture shop with the default scope, for the syntax image's PHP version."""

    config_mount = 'rw'

    def setUp(self):
        self.work = work_directory(self)
        self.shop = self.work / 'shop'
        shutil.copytree(SHOP, self.shop)
        (self.work / 'config').mkdir()
        (self.work / 'out').mkdir()
        self.version = subprocess.run(['docker', 'run', '--rm', '--entrypoint', 'php', SYNTAX_IMAGE, '-r',
                                       'echo PHP_MAJOR_VERSION . "." . PHP_MINOR_VERSION;'],
                                      capture_output=True, text=True, check=True).stdout.strip()

    def run_tool(self, image, entrypoint, *arguments):
        config = ['-v', f'{self.work / "config"}:/tmp/php-lint/config:{self.config_mount}'] if self.config_mount else []
        return subprocess.run(['docker', 'run', '--rm', '--network', 'none', '--user', f'{os.getuid()}:{os.getgid()}',
                               '-e', f'PHP_LINT_TARGET={self.version}', '-v', f'{self.shop}:/var/www/html:ro',
                               *config,
                               '-v', f'{self.work / "out"}:/tmp/php-lint/out', '--entrypoint', entrypoint, image,
                               *arguments], capture_output=True, text=True, timeout=600)

    def check(self, *arguments):
        for image, entrypoint, extra in ((COMPAT_IMAGE, 'setup-php-lint', ['scope']),
                                         (SYNTAX_IMAGE, 'setup-php-syntax', [])):
            result = self.run_tool(image, entrypoint, *extra)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return self.run_tool(COMPAT_IMAGE, 'setup-php-lint', 'report', *arguments)

    def test_no_project_config_uses_image_defaults_and_reports_real_findings(self):
        self.config_mount = None
        result = self.check()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('modules/thirdparty/thirdparty.php', (self.work / 'out/targets.txt').read_text().splitlines())
        report = json.loads((self.work / f'out/php-lint-{self.version}.json').read_text())
        self.assertEqual({row['check'] for row in report}, {'php -l', 'PHPCompatibility'})
        self.assertEqual(list((self.work / 'config').iterdir()), [])
        denied = self.run_tool(COMPAT_IMAGE, 'setup-php-lint', 'report', '--baseline')
        self.assertEqual(denied.returncode, 2, denied.stdout + denied.stderr)
        self.assertIn('writable config/php-lint/', denied.stderr)

    def test_read_only_project_override_wins_and_the_missing_file_uses_defaults(self):
        self.config_mount = 'ro'
        config = self.work / 'config'
        (config / 'scope.txt').write_text('override\n')
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.work / 'out/targets.txt').read_text().splitlines(), ['override/classes/Tools.php'])
        self.assertFalse((config / 'baseline.json').exists())
        (config / 'scope.txt').unlink()
        (config / 'baseline.json').write_text('{"accepted": "invalid"}')
        result = self.check()
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn('config/php-lint/baseline.json', result.stderr)
        self.assertFalse((config / 'scope.txt').exists())

    def test_scope_findings_then_the_baseline_accepts_them_with_reasons(self):
        self.assertGreaterEqual(tuple(map(int, self.version.split('.'))), (8, 0), 'the fixture expects PHP 8')
        result = self.check()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertTrue((self.work / 'config/scope.txt').is_file())  # seeded
        # vendor/ and _dev/ are out of scope; every module (the third-party one too) is in.
        self.assertEqual((self.work / 'out/targets.txt').read_text().split(),
                         ['modules/prdemo/classes/Legacy.php', 'modules/prdemo/controllers/front/broken.php',
                          'modules/prdemo/prdemo.php', 'modules/thirdparty/thirdparty.php', 'override/classes/Tools.php'])
        found = {(f['path'], f['check'], f['severity'], f['rule'].rsplit('.', 1)[-1])
                 for f in json.loads((self.work / f'out/php-lint-{self.version}.json').read_text())}
        self.assertEqual(found, {
            ('modules/prdemo/controllers/front/broken.php', 'php -l', 'error', 'Parse error'),
            ('modules/prdemo/classes/Legacy.php', 'PHPCompatibility', 'error', 'eachDeprecatedRemoved'),
            ('modules/prdemo/prdemo.php', 'php -l', 'warning', 'Deprecated'),
            ('modules/prdemo/prdemo.php', 'PHPCompatibility', 'warning', 'Deprecated80')})
        self.assertIn('2 new errors, 2 warnings, 0 accepted', result.stdout)

        accepted = self.check('--baseline')
        self.assertEqual(accepted.returncode, 0, accepted.stdout + accepted.stderr)
        self.assertIn(f'PHP {self.version}: 0 entries kept their reason, 4 need one', accepted.stdout)
        unexplained = self.check()
        self.assertEqual(unexplained.returncode, 1)
        self.assertIn('0 new errors, 0 warnings, 4 accepted, 4 without a reason', unexplained.stdout)
        baseline = self.work / 'config/baseline.json'
        data = json.loads(baseline.read_text())
        other = {'php': '5.6', 'check': 'php -l', 'rule': 'Parse error', 'path': 'override/classes/Tools.php',
                 'message': 'syntax error, unexpected T_STRING', 'reason': 'kept: another PHP version'}
        data['accepted'] = [{**entry, 'reason': 'the fixture is broken on purpose'} for entry in data['accepted']] + [other]
        baseline.write_text(json.dumps(data))
        clean = self.check()
        self.assertEqual(clean.returncode, 0, clean.stdout + clean.stderr)
        self.assertIn('4 accepted, 0 without a reason', clean.stdout)

        # The fix of one finding: it is listed as gone, and a new baseline drops it but keeps the other reasons and
        # every entry of another PHP version.
        (self.shop / 'modules/prdemo/controllers/front/broken.php').write_text('<?php\nreturn [1, 2];\n')
        fixed = self.check()
        self.assertEqual(fixed.returncode, 0, fixed.stdout + fixed.stderr)
        self.assertIn('Baseline entries no longer found (make php-lint-baseline drops them) (1)', fixed.stdout)
        again = self.check('--baseline')
        self.assertIn(f'PHP {self.version}: 3 entries kept their reason, 0 need one', again.stdout)
        self.assertIn(other, json.loads(baseline.read_text())['accepted'])

    def test_given_paths_narrow_the_check_and_cannot_be_accepted(self):
        result = self.run_tool(COMPAT_IMAGE, 'setup-php-lint', 'scope', 'override')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.work / 'out/targets.txt').read_text().split(), ['override/classes/Tools.php'])
        self.assertEqual(self.run_tool(SYNTAX_IMAGE, 'setup-php-syntax').returncode, 0)
        clean = self.run_tool(COMPAT_IMAGE, 'setup-php-lint', 'report')
        self.assertEqual(clean.returncode, 0, clean.stdout + clean.stderr)
        self.assertIn('(only the given paths)', clean.stdout)
        refused = self.run_tool(COMPAT_IMAGE, 'setup-php-lint', 'report', '--baseline')
        self.assertEqual(refused.returncode, 2)
        self.assertIn('needs the whole scope', refused.stderr)
        for path in ('/etc', '../x'):
            outside = self.run_tool(COMPAT_IMAGE, 'setup-php-lint', 'scope', path)
            self.assertEqual(outside.returncode, 2)
            self.assertIn('relative to the shop root', outside.stderr)


class ReadOnlyToolConfigTest(unittest.TestCase):
    """A project may mount extra files without providing the tool's main config."""

    def setUp(self):
        self.work = work_directory(self)
        shop = self.work / 'shop'
        for folder in ('config', 'classes', 'controllers', 'modules', 'override'):
            (shop / folder).mkdir(parents=True)
        for name in ('defines.inc.php', 'autoload.php'):
            (shop / 'config' / name).write_text('<?php\n')
        (shop / 'modules/example.php').write_text('<?php\n\nreturn 1;\n')
        (self.work / 'config').mkdir()
        (self.work / 'config/notes.txt').write_text('project settings\n')
        (self.work / 'cache').mkdir()

    def check(self, image, tool, target):
        result = subprocess.run(['docker', 'run', '--rm', '--network', 'none', '--user', f'{os.getuid()}:{os.getgid()}',
                                 '-v', f'{self.work / "shop"}:/var/www/html:ro',
                                 '-v', f'{self.work / "config"}:/tmp/{tool}/config:ro',
                                 '-v', f'{self.work / "cache"}:/tmp/{tool}/cache',
                                 '--entrypoint', 'make', image, target], capture_output=True, text=True, timeout=600)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual([p.name for p in (self.work / 'config').iterdir()], ['notes.txt'])

    @unittest.skipUnless(PHPSTAN_IMAGE, 'Set SETUP_PHPSTAN_TEST_IMAGE to a built php-phpstan image')
    def test_phpstan_uses_image_config(self):
        self.check(PHPSTAN_IMAGE, 'phpstan', 'report-raw')
        self.assertEqual(json.loads((self.work / 'cache/report.json').read_text())['totals']['file_errors'], 0)

    @unittest.skipUnless(PHP_CS_IMAGE, 'Set SETUP_PHP_CS_TEST_IMAGE to a built php-cs image')
    def test_php_cs_uses_image_config(self):
        self.check(PHP_CS_IMAGE, 'php-cs-fixer', 'check')


@unittest.skipUnless(PHPSTAN_IMAGE and PHPSTAN_PS_IMAGE,
                     'Set SETUP_PHPSTAN_TEST_IMAGE and SETUP_PHPSTAN_PS_TEST_IMAGE to built php-phpstan images')
class PhpstanPrestashopImageTest(unittest.TestCase):
    """The same configuration against the shop's core (make phpstan) and a target release (make phpstan ps=9.9.9):
    only the second finds the call into the method the target release removed."""

    def setUp(self):
        self.work = work_directory(self)
        self.shop = RELEASE_FIXTURE / 'shop'
        self.config = self.work / 'config'
        shutil.copytree(RELEASE_FIXTURE / 'config', self.config)
        (self.work / 'cache').mkdir()

    def docker(self, image, *arguments, mounts=(), environment=()):
        command = ['docker', 'run', '--rm', '--network', 'none', '--user', f'{os.getuid()}:{os.getgid()}',
                   '-v', f'{self.config}:/tmp/phpstan/config', '-v', f'{self.work / "cache"}:/tmp/phpstan/cache']
        for source, target in mounts:
            command += ['-v', f'{source}:{target}:ro']
        for variable in environment:
            command += ['-e', variable]
        return subprocess.run(command + ['--entrypoint', 'make', image, *arguments], capture_output=True, text=True,
                              timeout=600)

    def test_only_the_target_release_reports_the_removed_core_method(self):
        default = self.docker(PHPSTAN_IMAGE, 'report-raw', mounts=[(self.shop, '/var/www/html')])
        self.assertEqual(default.returncode, 0, default.stdout + default.stderr)
        self.assertEqual(json.loads((self.work / 'cache/report.json').read_text())['totals']['file_errors'], 0)

        # As project_upgrade.phpstan_prestashop runs it: the release image, the shop's own code over it.
        own = [(self.shop / name, f'/var/www/html/{name}') for name in ('modules', 'override')]
        target = self.docker(PHPSTAN_PS_IMAGE, 'prestashop', mounts=own,
                             environment=['PHPSTAN_PS_VERSION=9.9.9', 'PHPSTAN_REPORT_DIR=/tmp/phpstan/cache/prestashop-9.9.9',
                                          '_PS_ROOT_DIR_=/var/www/html', f'HOST_PROJECT_PATH={self.shop}'])
        self.assertEqual(target.returncode, 2, target.stdout + target.stderr)  # make: PHPStan found errors
        report = json.loads((self.work / 'cache/prestashop-9.9.9/report.json').read_text())
        messages = [m['message'] for f in report['files'].values() for m in f['messages']]
        # The removed method is found; the baseline entry for newHelper() matches nothing and does not fail the run.
        self.assertEqual(messages, ['Call to an undefined static method Tools::oldHelper().'])
        self.assertEqual(report['errors'], [])
        self.assertIn('modules/prdemo/prdemo.php:7 Call to an undefined static method Tools::oldHelper().', target.stdout)
        self.assertIn('PHPStan against PrestaShop 9.9.9: 1 errors in 1 files', target.stdout)
        self.assertTrue((self.work / 'cache/prestashop-9.9.9/report.html').is_file())
        # The default run's report and the project's configuration are left alone.
        self.assertEqual(json.loads((self.work / 'cache/report.json').read_text())['totals']['file_errors'], 0)
        self.assertEqual(sorted(p.name for p in self.config.iterdir()), ['baseline.neon', 'phpstan.neon'])


if __name__ == '__main__':
    unittest.main()
