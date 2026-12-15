"""php-psalm: the baseline's reasons, PrestaShop's aliases, and (B level) the image's taint findings on a fixture shop.

  SETUP_PSALM_TEST_IMAGE=<image> python3 -m unittest discover -s tests -p test_psalm.py -v
builds on: docker build -t <image> --target env-local --build-arg PSALM_PHP_VERSION=8.4 --build-arg PSALM_VERSION=…
           --build-arg PSALM_SHA256=… -f docker/docker/php-psalm/Dockerfile docker
"""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PSALM = ROOT / 'docker/docker/php-psalm'
SHOP = ROOT / 'tests/fixtures/psalm-shop'
IMAGE = os.environ.get('SETUP_PSALM_TEST_IMAGE')
BASELINE = '''<?xml version="1.0" encoding="UTF-8"?>
<files psalm-version="6">
  <file src="modules/prdemo/a.php">
    <TaintedSql>
      <!-- reason: the id is an (int) further up -->
      <code><![CDATA[$sql]]></code>
      <code><![CDATA[$other]]></code>
    </TaintedSql>
  </file>
</files>
'''


def php_command():
    if os.environ.get('PHP_TEST_IMAGE'):
        return ['docker', 'run', '--rm', '--network', 'none', '--user', f'{os.getuid()}:{os.getgid()}',
                '-v', f'{ROOT}:{ROOT}', os.environ['PHP_TEST_IMAGE'], 'php']
    return ['php'] if shutil.which('php') else None


def work_directory(test):
    scratch = ROOT / '.test-work'
    scratch.mkdir(exist_ok=True)
    temporary = tempfile.TemporaryDirectory(dir=scratch)
    test.addCleanup(temporary.cleanup)
    return Path(temporary.name)


@unittest.skipUnless(php_command(), 'needs php or PHP_TEST_IMAGE')
class PsalmHelpersTest(unittest.TestCase):
    def setUp(self):
        self.work = work_directory(self)

    def php(self, *args):
        return subprocess.run(php_command() + [str(a) for a in args], capture_output=True, text=True)

    def test_merge_keeps_each_reason_and_marks_new_entries(self):
        previous, generated = self.work / 'baseline.xml', self.work / 'generated.xml'
        previous.write_text(BASELINE)
        generated.write_text(BASELINE.replace('      <!-- reason: the id is an (int) further up -->\n', '')
                             .replace('<code><![CDATA[$other]]></code>', '<code><![CDATA[$other]]></code>\n'
                                      '      <code><![CDATA[$new]]></code>'))
        result = self.php(PSALM / 'baseline-reasons.php', 'merge', previous, generated, previous)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('1 entries kept their reason, 2 new entries need one', result.stdout)
        merged = previous.read_text()
        self.assertEqual(re.findall(r'<!-- reason: (.*?) -->\s*<code><!\[CDATA\[(.*?)\]\]>', merged),
                         [('the id is an (int) further up', '$sql'), ('TODO', '$other'), ('TODO', '$new')])

    def test_check_names_the_entries_without_a_reason(self):
        baseline = self.work / 'baseline.xml'
        baseline.write_text(BASELINE)
        result = self.php(PSALM / 'baseline-reasons.php', 'check', baseline)
        self.assertEqual(result.returncode, 1)
        self.assertIn('modules/prdemo/a.php: TaintedSql: $other', result.stdout)
        self.assertNotIn('$sql', result.stdout)
        baseline.write_text(BASELINE.replace('<code><![CDATA[$other]]>', '<!-- reason: constant -->\n<code><![CDATA[$other]]>'))
        self.assertEqual(self.php(PSALM / 'baseline-reasons.php', 'check', baseline).returncode, 0)
        self.assertEqual(self.php(PSALM / 'baseline-reasons.php', 'check', self.work / 'absent.xml').returncode, 0)

    def test_aliases_cover_core_classes_the_shop_does_not_override(self):
        shop = self.work / 'shop'
        shutil.copytree(SHOP, shop)
        (shop / 'classes/Mail.php').write_text('<?php\nfinal class MailCore { public function f() { return Foo::class; } }\n'
                                               '$x = new class {};\n')
        (shop / 'classes/Spaced.php').write_text('<?php\nnamespace PrestaShop\\Core;\nclass SpacedCore {}\n')
        result = self.php(PSALM / 'prestashop-aliases.php', shop)
        self.assertEqual(result.returncode, 0, result.stderr)
        declared = [line for line in result.stdout.splitlines() if 'extends' in line]
        self.assertEqual(declared, [
            'abstract class Controller extends ControllerCore {}',
            'abstract class Db extends DbCore {}',
            'class DbQuery extends DbQueryCore {}',
            'class IndexController extends IndexControllerCore {}',
            'class Mail extends MailCore {}',
            'class ModuleFrontController extends ModuleFrontControllerCore {}',
            'class Tools extends ToolsCore {}',
            'class Validate extends ValidateCore {}',
        ])  # FrontController: the override declares it; namespaced classes are no aliases


@unittest.skipUnless(IMAGE, 'Set SETUP_PSALM_TEST_IMAGE to a built php-psalm image')
class PsalmImageTest(unittest.TestCase):
    """The default psalm.xml and the PrestaShop stubs on a fixture shop: every FLOW line found, no SAFE line."""

    def setUp(self):
        self.work = work_directory(self)
        self.shop = self.work / 'shop'
        shutil.copytree(SHOP, self.shop)
        (self.work / 'config').mkdir()
        (self.work / 'cache').mkdir()

    def make(self, target, access='rw'):
        config = ['-v', f'{self.work / "config"}:/tmp/psalm/config:{access}'] if access else []
        return subprocess.run(['docker', 'run', '--rm', '--network', 'none', '--user', f'{os.getuid()}:{os.getgid()}',
                               '-e', 'PSALM_PHP_VERSION_TARGET=8.1',
                               '-v', f'{self.shop}:/var/www/html:ro', *config,
                               '-v', f'{self.work / "cache"}:/tmp/psalm/cache', '--entrypoint', 'make', IMAGE, target],
                              capture_output=True, text=True, timeout=600)

    def test_without_writable_config_taint_uses_the_shipped_baseline(self):
        config = self.work / 'config'
        shutil.copyfile(ROOT / 'docker/config/psalm/psalm.xml', config / 'psalm.xml')
        for access in (None, 'ro'):
            with self.subTest(access=access):
                result = self.make('taint', access)
                self.assertNotEqual(result.returncode, 0, 'the fixture has known taint findings')
                self.assertNotIn('cannot read the baseline', result.stdout + result.stderr)
                self.assertTrue(json.loads((self.work / 'cache/taint-report.json').read_text()))
                denied = self.make('baseline', access)
                self.assertNotEqual(denied.returncode, 0)
                self.assertIn('writable config/psalm/', denied.stderr)
                self.assertFalse((config / 'baseline.xml').exists())

    def test_taint_finds_the_flows_then_the_baseline_accepts_them_with_reasons(self):
        source = (self.shop / 'modules/prdemo/controllers/front/flows.php').read_text().splitlines()
        expected = {(number, issue) for number, line in enumerate(source, 1)
                    for issue in re.findall(r'// FLOW (\w+)', line)}
        result = self.make('taint')  # make exits 2 for a failed target, whatever the cause
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue((self.work / 'config/psalm.xml').is_file())  # the default, seeded
        report = json.loads((self.work / 'cache/taint-report.json').read_text())
        found = {(issue['line_from'], issue['type']) for issue in report
                 if issue['file_name'].endswith('flows.php') and issue['type'] != 'TaintedTextWithQuotes'}
        self.assertEqual(found, expected)

        baseline = self.make('baseline')
        self.assertEqual(baseline.returncode, 0, baseline.stdout + baseline.stderr)
        self.assertIn(f'{len(report)} new entries need one', baseline.stdout)
        unexplained = self.make('taint')  # accepted, but without reasons
        self.assertNotEqual(unexplained.returncode, 0)
        self.assertIn('No errors found', unexplained.stdout)
        self.assertIn(f'{len(report)} accepted issues have no reason', unexplained.stdout)
        accepted = self.work / 'config/baseline.xml'
        accepted.write_text(accepted.read_text().replace('reason: TODO', 'reason: the fixture is vulnerable on purpose'))
        result = self.make('taint')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
