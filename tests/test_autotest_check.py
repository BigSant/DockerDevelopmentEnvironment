"""make autotest-check (project_autotest_check): a fixture project's e2e settings, egress allowlist, module review and
after-import SQL by its result; each mutation of a correct project must be caught (the old per-project test-scripts.sh
mutants, now setup's)."""
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'docker')]
import project_autotest_check as check

SHOP_TS = """import type { ShopConfig } from '@tf/kit/shop/types';
const cleared = (why: string, ...names: string[]) => names.map((config) => ({ config, expect: [''], missingIsSafe: true, why }));
const isolatedSentinels = [
  ...cleared('courier login cleared', 'COURIER_WEB_SERVICE_USERNAME', 'COURIER_WEB_SERVICE_PASSWORD'),
  { config: 'COURIER_SHIPMENT_TEST_MODE', expect: ['1'], missingIsSafe: true, why: 'test mode' },
  { emptyTable: 'newsletter_key', why: 'no key' },
  { emptyValues: 'sync_provider_field', keyColumn: 'name', valueColumn: 'value', keys: ['api_password', 'token'], why: 'no login' },
];
const isolatedModules: Record<string, string> = {
  ps_banner: 'no outside call',
};
export const fixture: ShopConfig = { data: { boPath: 'admintestas/', isolatedSentinels, isolatedModules } } as never;
"""

INTEGRATION = """UPDATE `${DB_PREFIX}configuration` SET `value` = '1' WHERE `name` = 'COURIER_SHIPMENT_TEST_MODE';
UPDATE `${DB_PREFIX}configuration` SET `value` = '' WHERE `name` = 'COURIER_WEB_SERVICE_USERNAME';
UPDATE `${DB_PREFIX}configuration` SET `value` = '' WHERE `name` = 'COURIER_WEB_SERVICE_PASSWORD';

DELETE FROM `${DB_PREFIX}newsletter_key`;

UPDATE `${DB_PREFIX}sync_provider_field` SET `value` = '' WHERE `name` = 'api_password';
UPDATE `${DB_PREFIX}sync_provider_field` SET `value` = '' WHERE `name` = 'token';
"""

SWITCH_OFF = """UPDATE `${DB_PREFIX}module` SET `active` = 0 WHERE `name` = 'paysera';

DELETE FROM `${DB_PREFIX}module_shop` WHERE `id_module` IN (SELECT `id_module` FROM `${DB_PREFIX}module` WHERE `name` = 'paysera');
"""

DATA_SET = """INSERT INTO `ps_module` (`id_module`, `name`, `active`, `version`) VALUES
('1','ps_banner','1','2.1.2'),
('2','paysera','1','1.0.0');
INSERT INTO `ps_module_shop` (`id_module`, `id_shop`, `enable_device`) VALUES
('1','1','7'),
('2','1','7');
INSERT INTO `ps_shop_url` (`id_shop_url`, `id_shop`, `domain`, `domain_ssl`, `physical_uri`, `virtual_uri`, `main`, `active`) VALUES
('1','1','shop.example','shop.example','/','','1','1');
INSERT INTO `ps_employee` (`id_employee`, `id_profile`, `active`) VALUES
('1','1','1');
INSERT INTO `ps_customer` (`id_customer`, `active`) VALUES
('1','1');
"""


class AutotestCheckTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        files = {
            'env/common.env': 'PROJECT_NAME=fixture\nPROFILE=prestashop\nPS_ADMIN_DIR=admintestas\nSERVICES="pma playwright"\n',
            'env/local.env.example': 'SERVICES="pma mailpit playwright"\n',
            'tests/playwright/shop.ts': SHOP_TS,
            'tests/playwright/specs/checkout.spec.ts': "import { test, expect } from '@tf/kit/fixtures';\n",
            'tests/test-framework/runner/contract.json': '{"contract": "tf-runner/1"}\n',
            'database/after-import/integrations/suppliers.sql': INTEGRATION,
            'database/after-import/test/020-outbound-modules-off.sql': SWITCH_OFF,
            'config/autotest/egress-allow.txt': '# fonts\nfonts.googleapis.com:443\n',
        }
        for name, text in files.items():
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_text(text)

    def project(self, **settings):
        values = {'PROJECT_NAME': 'fixture', 'PROFILE': 'prestashop', 'PS_ADMIN_DIR': 'admintestas', 'DOMAIN': 'fixture.test.local',
                  'SERVICES': 'pma playwright', 'PS_DATABASE_PREFIX': 'ps_', **settings}
        return SimpleNamespace(environment='local', settings=values, directory=self.root, root=self.root)

    def problems(self, **settings):
        return check.run_checks(self.project(**settings)).problems

    def mutate(self, name, old, new):
        path = self.root / name
        text = path.read_text()
        self.assertIn(old, text, f'mutation anchor missing in {name}')
        path.write_text(text.replace(old, new, 1))

    def test_correct_project_holds(self):
        self.assertEqual(self.problems(), [])

    def test_every_sql_mutation_is_caught(self):
        mutations = [
            ('a cleared key keeps its value', 'integrations/suppliers.sql',
             "SET `value` = '' WHERE `name` = 'COURIER_WEB_SERVICE_USERNAME';", "SET `value` = `value` WHERE `name` = 'COURIER_WEB_SERVICE_USERNAME';"),
            ('a cleared key dropped', 'integrations/suppliers.sql',
             "UPDATE `${DB_PREFIX}configuration` SET `value` = '' WHERE `name` = 'COURIER_WEB_SERVICE_PASSWORD';\n", ''),
            ('test mode left off', 'integrations/suppliers.sql', "SET `value` = '1' WHERE `name` = 'COURIER_SHIPMENT_TEST_MODE';",
             "SET `value` = '0' WHERE `name` = 'COURIER_SHIPMENT_TEST_MODE';"),
            ('key table kept', 'integrations/suppliers.sql', 'DELETE FROM `${DB_PREFIX}newsletter_key`;', 'SELECT 1;'),
            ('provider clean-up not selective', 'integrations/suppliers.sql', " WHERE `name` = 'token';", " WHERE 1 = 1 OR `name` = 'token';"),
            ('module_shop rows of a switched-off module kept', 'test/020-outbound-modules-off.sql',
             ' WHERE `id_module` IN (SELECT', ' WHERE 0 AND `id_module` IN (SELECT'),
        ]
        original = {path: path.read_text() for path in (self.root / 'database/after-import').rglob('*.sql')}
        for label, name, old, new in mutations:
            with self.subTest(label):
                for path, text in original.items():
                    path.write_text(text)
                self.mutate(f'database/after-import/{name}', old, new)
                self.assertTrue(self.problems(), f'not caught: {label}')

    def test_settings_mutations_are_caught(self):
        cases = [
            ('boPath differs from PS_ADMIN_DIR', 'tests/playwright/shop.ts', "boPath: 'admintestas/'", "boPath: 'admin/'"),
            ('overlay exports another key', 'tests/playwright/shop.ts', 'export const fixture', 'export const other'),
            ('spec imports a value from @playwright/test', 'tests/playwright/specs/checkout.spec.ts',
             "from '@tf/kit/fixtures'", "from '@playwright/test'"),
            ('committed env file hides a run value', 'env/local.env.example', 'SERVICES=', 'AUTOTEST_WORKERS=4\nSERVICES='),
            ('PLAYWRIGHT_COMMAND set', 'env/common.env', 'SERVICES=', 'PLAYWRIGHT_COMMAND=npx playwright test\nSERVICES='),
            ('egress entry malformed', 'config/autotest/egress-allow.txt', 'fonts.googleapis.com:443', 'fonts.googleapis.com'),
        ]
        for label, name, old, new in cases:
            with self.subTest(label):
                path = self.root / name
                text = path.read_text()
                self.mutate(name, old, new)
                self.assertTrue(self.problems(), f'not caught: {label}')
                path.write_text(text)

    def test_the_shared_test_framework_is_required_with_playwright(self):
        contract = self.root / 'tests/test-framework/runner/contract.json'
        contract.unlink()
        self.assertEqual(self.problems(), [
            'settings: no tests/test-framework/runner/contract.json: this project has no tests/test-framework (git submodule '
            'update --init tests/test-framework); setup runs e2e only through the shared test framework'])
        self.assertEqual(self.problems(SERVICES='pma'), [], 'no playwright in SERVICES: no e2e, no framework needed')
        (self.root / 'tests/playwright/framework/data/shops').mkdir(parents=True)
        contract.write_text('{"contract": "tf-runner/1"}\n')
        self.assertEqual(self.problems(), [], 'no rule of the old tests/playwright/framework is left')

    def test_only_shop_ts_is_the_overlay(self):
        (self.root / 'tests/playwright/shop.ts').rename(self.root / 'fixture.ts')
        (self.root / 'tests/playwright/fixture').mkdir()
        (self.root / 'fixture.ts').rename(self.root / 'tests/playwright/fixture/fixture.ts')
        report = check.run_checks(self.project())
        self.assertEqual(report.problems, [])
        self.assertEqual(report.notes, ['settings: no tests/playwright/shop.ts: no setup e2e runner data to check'],
                         'the older <shop>/<shop>.ts layout is not read')

    def test_statement_on_an_unmodelled_table_is_left_to_the_data_set(self):
        (self.root / 'database/after-import/test/026-home-products.sql').write_text(
            "INSERT INTO `${DB_PREFIX}popular_product` (`id_product`) SELECT 1 WHERE NOT EXISTS (SELECT 1 FROM `${DB_PREFIX}popular_product`);\n")
        report = check.run_checks(self.project())
        self.assertEqual(report.problems, [])
        self.assertTrue(any('ps_popular_product' in note for note in report.notes))
        (self.root / 'database/after-import/test/027-broken.sql').write_text('UPDATE `${DB_PREFIX}configuration` SET;\n')
        self.assertTrue(self.problems())

    def test_mysql_ignore_statements_are_evaluated(self):
        # A module that stores a zero date needs INSERT IGNORE in a strict MySQL session (test-framework
        # docs/06-mocks-and-seeds.md); the check runs it as SQLite's OR IGNORE instead of refusing the file.
        (self.root / 'database/after-import/test/026-zero-date.sql').write_text(
            "INSERT IGNORE INTO `${DB_PREFIX}popular_product` (`id_product`) SELECT 1 FROM DUAL;\n"
            "UPDATE IGNORE `${DB_PREFIX}configuration` SET `value` = '1' WHERE `name` = 'COURIER_SHIPMENT_TEST_MODE';\n")
        self.assertEqual(self.problems(), [])
        (self.root / 'database/after-import/test/027-weakens.sql').write_text(
            "UPDATE IGNORE `${DB_PREFIX}configuration` SET `value` = 'live' WHERE `name` = 'COURIER_WEB_SERVICE_PASSWORD';\n")
        self.assertTrue(any('COURIER_WEB_SERVICE_PASSWORD' in problem for problem in self.problems()),
                        'an IGNORE statement is still checked against the sentinels')

    def test_shop_named_folder_beside_shop_ts_is_refused(self):
        (self.root / 'tests/playwright/fixture').mkdir()
        self.assertTrue(any('shop-named folder' in problem for problem in self.problems()))

    def test_egress_rules(self):
        for bad in ('Fonts.googleapis.com:443', 'fonts.googleapis.com:8443', '142.250.74.3:443', 'mailpit.local:80',
                    'svc.internal:443', 'https://fonts.googleapis.com:443'):
            with self.subTest(bad):
                path = self.root / 'egress.txt'
                path.write_text(f'# ok\n\n{bad}\n')
                self.assertTrue(check.egress_entries(path)[1])
        path = self.root / 'egress.txt'
        path.write_text('# c\n\n  *.gstatic.com:443  \nfonts.googleapis.com:80\n')
        self.assertEqual(check.egress_entries(path), (['*.gstatic.com:443', 'fonts.googleapis.com:80'], []))

    def test_module_review_with_a_data_set(self):
        data = self.root / 'database/data/dev'
        data.mkdir(parents=True)
        (data / 'config.sql').write_text(DATA_SET)
        self.assertEqual(self.problems(), [])
        self.mutate('tests/playwright/shop.ts', "  ps_banner: 'no outside call',\n", '')
        self.assertTrue(any('ps_banner' in problem for problem in self.problems()))

    def test_shop_left_on_an_outside_domain_is_caught(self):
        data = self.root / 'database/data/dev'
        data.mkdir(parents=True)
        (data / 'config.sql').write_text(DATA_SET.replace("('1','1','shop.example','shop.example','/','','1','1');",
                                                          "('1','1','shop.example','shop.example','/','','1','1'),\n('2','2','lv.example','lv.example','/','lv/','1','1');"))
        self.assertTrue(any('shop 2 answers on' in problem for problem in self.problems()))

    def test_profile_session_sql_runs_in_env_test_only(self):
        from database_import import DOCKER_ROOT, after_import_hooks
        profile_test = DOCKER_ROOT / 'database-profile/prestashop/after-import/test'
        for environment, expected in (('test', True), ('local', False), ('stage', False)):
            with self.subTest(environment):
                project = self.project()
                project.environment = environment
                hooks = after_import_hooks(project)
                self.assertEqual(any(path.parent == profile_test for path in hooks), expected)
        self.assertEqual(sorted(path.name for path in profile_test.glob('*.sql')),
                         ['010-e2e-session-accounts.sql', '020-e2e-gate.sql'])
        accounts = (profile_test / '010-e2e-session-accounts.sql').read_text()
        self.assertIn("COLUMN_NAME = 'gatoken'", accounts)
        self.assertIn("'${DB_PREFIX}gdpr_approval_customer'", accounts)

    def shared_seed(self, module='prcourier', sql=None, sentinels=None):
        seed = self.root / 'tests/test-framework/modules' / module / 'seed'
        seed.mkdir(parents=True, exist_ok=True)
        (seed / '010-courier-mock.sql').write_text(sql or "UPDATE `${DB_PREFIX}configuration` SET `value` = 'autotest-courier' "
                                                          "WHERE `name` = 'COURIER_TEST_USERNAME';\n")
        if sentinels is not None:
            import json
            (seed / 'sentinels.json').write_text(json.dumps(sentinels))
        (self.root / 'tests/project.json').write_text('{"schema": 1, "mocks": [], "seeds": ["%s"]}' % module)

    def test_the_declared_seeds_sentinels_join_the_projects(self):
        sentinel = {'config': 'COURIER_TEST_USERNAME', 'expect': ['autotest-courier'], 'why': 'the stub set login'}
        self.shared_seed(sentinels=[sentinel])
        report = check.run_checks(self.project())
        self.assertEqual(report.problems, [])
        self.assertIn('after-import: 1 sentinel(s) from the shared seeds of tests/project.json', report.notes)
        self.shared_seed(sql="UPDATE `${DB_PREFIX}configuration` SET `value` = 'live-login' WHERE `name` = 'COURIER_TEST_USERNAME';\n",
                         sentinels=[sentinel])
        self.assertTrue(any('NOT SAFE AFTER IMPORT: COURIER_TEST_USERNAME' in problem for problem in self.problems()),
                        'a shared seed is simulated like the project\'s isolation SQL')
        self.shared_seed(sentinels=[{'config': 'COURIER_TEST_USERNAME', 'expect': 'x'}])
        self.assertTrue(any(problem.startswith('manifest: ') and 'is not a sentinel' in problem for problem in self.problems()))
        (self.root / 'tests/project.json').write_text('{"schema": 1, "seeds": ["prnone"]}')
        self.assertTrue(any('test-framework has no shared seed for module "prnone"' in problem for problem in self.problems()))

    def test_the_core_seed_is_simulated_and_its_sentinels_join_like_a_module_seeds(self):
        import json
        core = self.root / 'tests/test-framework/core/seed'
        core.mkdir(parents=True)
        (core / '010-smarty-no-compile-check.sql').write_text(
            "UPDATE `${DB_PREFIX}configuration` SET `value` = '0', `date_upd` = NOW() WHERE `name` = 'PS_SMARTY_FORCE_COMPILE';\n")
        self.shared_seed(sentinels=[{'config': 'COURIER_TEST_USERNAME', 'expect': ['autotest-courier'], 'why': 'login'}])
        (self.root / 'tests/project.json').write_text(json.dumps({'schema': 1, 'seeds': ['prcourier', 'core']}))
        report = check.run_checks(self.project())
        self.assertEqual(report.problems, [], 'isolation-range core SQL (NOW() included) runs on SQLite')
        self.assertIn('after-import: 1 sentinel(s) from the shared seeds of tests/project.json', report.notes)
        (core / 'sentinels.json').write_text(json.dumps([{'config': 'PS_SMARTY_FORCE_COMPILE', 'expect': ['0'], 'why': 'x'}]))
        report = check.run_checks(self.project())
        self.assertEqual(report.problems, [])
        self.assertIn('after-import: 2 sentinel(s) from the shared seeds of tests/project.json', report.notes)
        (core / 'sentinels.json').write_text(json.dumps([{'config': 'PS_SMARTY_FORCE_COMPILE', 'expect': ['2'], 'why': 'x'}]))
        self.assertTrue(any('NOT SAFE AFTER IMPORT: PS_SMARTY_FORCE_COMPILE' in problem for problem in self.problems()),
                        'the core seed is simulated like a module seed')
        (core / 'sentinels.json').write_text(json.dumps([{'config': 'PS_SMARTY_FORCE_COMPILE', 'expect': '0'}]))
        self.assertTrue(any('test-framework core/seed/sentinels.json' in problem for problem in self.problems()))

    def test_fixture_seeds_are_not_simulated_and_may_not_write_isolation_data(self):
        fixture = self.root / 'database/after-import/test/060-customers.sql'
        fixture.write_text("INSERT INTO `${DB_PREFIX}customer` (`email`) SELECT 'a@example.test' FROM DUAL "
                           "ON DUPLICATE KEY UPDATE `email` = VALUES(`email`);\n"
                           "UPDATE `${DB_PREFIX}customer` c JOIN `${DB_PREFIX}shop_url` su ON su.`id_shop` = c.`id_shop` SET c.`note` = 'x';\n")
        report = check.run_checks(self.project())
        self.assertEqual(report.problems, [], 'MySQL-only syntax and reading shop_url are fine in a fixture seed')
        self.assertTrue(any('1 fixture seed(s) checked' in note for note in report.notes))
        for label, sql in (('a sentinel', "UPDATE `${DB_PREFIX}configuration` SET `value` = 'x' WHERE `name` = 'COURIER_WEB_SERVICE_USERNAME';"),
                           ('a sentinel table', 'INSERT INTO `${DB_PREFIX}newsletter_key` (`a`) VALUES (1);'),
                           ('shop_url', "UPDATE `${DB_PREFIX}shop_url` SET `domain` = 'x';"),
                           ('a module\'s active state', "UPDATE `${DB_PREFIX}module` SET `active` = 1 WHERE `name` = 'paysera';"),
                           ('module_shop', 'DELETE FROM `${DB_PREFIX}module_shop`;')):
            with self.subTest(label):
                fixture.write_text(sql + '\n')
                self.assertTrue(any('060-customers.sql: a fixture seed (from 060) writes' in problem for problem in self.problems()),
                                f'not caught: {label}')
        fixture.unlink()
        (self.root / 'database/after-import/test/059-isolation.sql').write_text('UPDATE `${DB_PREFIX}configuration` SET;\n')
        self.assertTrue(any('059-isolation.sql' in problem for problem in self.problems()), 'below 060: simulated (fail closed)')

    def test_own_runner_and_no_overlay_are_left_alone(self):
        (self.root / 'tests/playwright/shop.ts').unlink()
        self.assertEqual(self.problems(), [])
        (self.root / 'tests/playwright/shop.ts').write_text(SHOP_TS.replace("boPath: 'admintestas/'", "boPath: 'x/'"))
        (self.root / 'config/playwright').mkdir(parents=True)
        (self.root / 'config/playwright/run-e2e.sh').write_text('#!/bin/sh\n')
        self.assertEqual(self.problems(), [])


if __name__ == '__main__':
    unittest.main()
