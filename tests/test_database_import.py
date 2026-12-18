"""Import ordering and failure handling without connecting to a database."""

import contextlib
import gzip
import fcntl
import io
from pathlib import Path
import subprocess
import sys
import json
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "docker"), str(Path(__file__).resolve().parent)]
import database_import
from database_client import IMPORT as MYSQL_IMPORT, DatabaseError
from database_import import (DumpScanner, check_dump_tables, filter_dump, load_dump, remember_scan, render_hook,
                             scan_dump, skip_rule)
import database_load
from database_load import plan_load, run_load
from fake_database import FakeDatabase


def dump_tables(path, main=None, qualified=False):
    """The tables (with columns) DumpScanner reads from a dump; with main, only the main database's, and with
    qualified the other schemas' as schema.table. make db-import reads through scan_dump (qualified, cached)."""
    scanner = DumpScanner(main, qualified)
    with gzip.open(path, "rb") if path.name.endswith(".gz") else path.open("rb") as source:
        scanner.feed(source.read())
    return scanner.result()["tables"]


class ImportFixture(unittest.TestCase):
    def setUp(self):
        scratch = ROOT / ".test-work"
        scratch.mkdir(exist_ok=True)
        temporary = tempfile.TemporaryDirectory(dir=scratch)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.sql = self.root / "database/after-import"
        for group in ("common", "local", "prod"):
            (self.sql / group).mkdir(parents=True)
        self.dump = self.root / "dump with spaces.sql"
        self.dump.write_text("SELECT 'dump';\n")
        for name in ("common/020-second.sql", "common/010-first.sql", "local/010-local.sql", "prod/010-prod.sql"):
            (self.sql / name).write_text(f"SELECT '{name}';\n")
        self.project = SimpleNamespace(
            root=self.root, directory=self.root / "docker", environment="local",
            settings={"DATABASE_NAME": "example", "POST_IMPORT_SQL_DIRECTORY": "database/after-import"},
            command=["docker", "compose", "--project-name", "example-local"],
            child_env=lambda: {}, database=FakeDatabase(),
        )
        self.project.directory.mkdir()
        # Keep streaming deterministic whether or not the suite runs in a terminal.
        for module in ("database_import", "database_load"):
            meter = patch(f"{module}.progress_meter", return_value=None)
            meter.start()
            self.addCleanup(meter.stop)

    def recording_meter(self):
        """A progress meter that records each bar: (label, total, last value, how it finished)."""
        bars = []

        class Recorder:
            def __init__(self, label, total):
                self.label, self.total, self.done, self.note = label, total, 0, None
                bars.append(self)

            def update(self, done, total=None):
                self.done = done

            def advance(self, count):
                self.done += count

            def finish(self, note=""):
                self.note = note

        return Recorder, bars


class DatabaseImportTest(ImportFixture):
    def test_the_dump_streams_with_a_progress_bar_over_its_size_and_hooks_do_not(self):
        plan = plan_load(self.project, dump=str(self.dump))
        meter, bars = self.recording_meter()
        with patch("database_load.progress_meter", return_value=meter), contextlib.redirect_stdout(io.StringIO()):
            run_load(self.project, plan)
        # The dump goes through the bar; each hook is a load of its own.
        self.assertEqual(self.project.database.loaded, [p.read_bytes() for p in plan.paths()])
        imported = [bar for bar in bars if bar.label == "Import"]
        self.assertEqual([(bar.total, bar.done, bar.note) for bar in imported],
                         [(self.dump.stat().st_size, self.dump.stat().st_size, "")])

    def test_a_failing_client_stops_before_hooks_and_marks_the_bar(self):
        plan = plan_load(self.project, dump=str(self.dump))
        meter, bars = self.recording_meter()
        self.project.database.fail_on = lambda operation, text: operation == "load"
        with patch("database_load.progress_meter", return_value=meter), \
                contextlib.redirect_stdout(io.StringIO()), self.assertRaises(DatabaseError):
            run_load(self.project, plan)
        self.assertEqual(len(self.project.database.loaded), 1, "no hook runs after a failed dump")
        self.assertEqual([bar.note for bar in bars if bar.label == "Import"], ["failed"])

    def test_a_dump_is_read_once_and_a_remembered_reading_is_not_repeated(self):
        dump = self.root / "multi.sql.gz"
        text = (b"CREATE TABLE `orders` (\n  `id` int\n);\nUSE `extra`;\nCREATE TABLE `nodes` (\n  `id` int,\n  `label` text\n);\n"
                b"INSERT INTO `nodes` VALUES (1,'a');\n")
        dump.write_bytes(gzip.compress(text))
        reads = []
        real = gzip.GzipFile

        def counting(*args, **kwargs):
            reads.append(1)
            return real(*args, **kwargs)

        with patch("database_import.gzip.GzipFile", side_effect=counting):
            first = scan_dump(dump, "example")
            self.assertIs(scan_dump(dump, "example"), first)
        self.assertEqual(len(reads), 1)
        self.assertEqual(first["size"], len(text))
        self.assertEqual(first["schemas"], {"extra"})
        self.assertEqual(first["tables"], {"orders": {"id"}, "extra.nodes": {"id", "label"}})
        self.assertEqual(first["tables"], dump_tables(dump, "example", qualified=True), "the same reading as dump_tables")
        # Fed in odd pieces (as db-pull does while downloading), the scanner finds the same.
        scanner = DumpScanner("example")
        for index in range(0, len(text), 7):
            scanner.feed(text[index:index + 7])
        self.assertEqual(scanner.result(), first)
        # A reading db-pull remembered is used as it is: the file is not opened again.
        other = self.root / "pulled.sql.gz"
        other.write_bytes(gzip.compress(b"SELECT 1;\n"))
        remember_scan(other, None, {"size": 10, "schemas": set(), "tables": {}})
        with patch("database_import.gzip.GzipFile", side_effect=AssertionError("read again")):
            self.assertEqual(scan_dump(other)["size"], 10)
        broken = self.root / "broken.sql.gz"
        broken.write_bytes(gzip.compress(text)[:20])
        with self.assertRaisesRegex(ValueError, "invalid or truncated"):
            scan_dump(broken)

    def test_plan_orders_common_then_only_selected_environment_without_outputs(self):
        plan = plan_load(self.project, dump=str(self.dump))
        self.assertEqual([p.name for p in plan.paths()], [self.dump.name, "010-first.sql", "020-second.sql", "010-local.sql"])
        self.project.environment = "prod"
        self.assertEqual(plan_load(self.project, dump=str(self.dump)).paths()[-1].name, "010-prod.sql")
        self.assertFalse((self.project.directory / ".generated").exists())

    def test_unset_directory_defaults_to_project_after_import_or_dump_only(self):
        del self.project.settings["POST_IMPORT_SQL_DIRECTORY"]
        self.assertEqual(plan_load(self.project, dump=str(self.dump)).paths(), [self.dump.resolve()])
        default = self.project.directory / "database/after-import/local"
        default.mkdir(parents=True)
        (default / "010-default.sql").write_text("SELECT 'default';\n")
        self.assertEqual([p.name for p in plan_load(self.project, dump=str(self.dump)).paths()], [self.dump.name, "010-default.sql"])
        self.project.settings["POST_IMPORT_SQL_DIRECTORY"] = ""
        self.assertEqual(plan_load(self.project, dump=str(self.dump)).paths()[-1].name, "010-default.sql")

    def test_explicit_missing_directory_is_still_rejected(self):
        self.project.settings["POST_IMPORT_SQL_DIRECTORY"] = "database/missing"
        with self.assertRaisesRegex(ValueError, "inside the project"):
            plan_load(self.project, dump=str(self.dump)).paths()

    def test_preflight_rejects_missing_empty_non_sql_dump_and_escaping_hooks(self):
        empty = self.root / "empty.sql"
        empty.touch()
        compressed = self.root / "dump.sql.gz"
        compressed.write_bytes(b"example")
        for source in ("", str(empty), str(compressed), str(self.root / "missing.sql")):
            with self.subTest(source=source), self.assertRaises(ValueError):
                plan_load(self.project, dump=source).paths()
        (self.sql / "common/030-escape.sql").symlink_to(self.dump)
        with self.assertRaisesRegex(ValueError, "inside"):
            plan_load(self.project, dump=str(self.dump)).paths()

    def test_streams_each_file_and_stops_after_first_failure(self):
        plan = plan_load(self.project, dump=str(self.dump))
        for fail_at in (None, 0, 2):
            database = self.project.database = FakeDatabase(
                fail_on=lambda operation, text: len(database.loaded) - 1 == fail_at)
            with self.subTest(fail_at=fail_at), contextlib.redirect_stdout(io.StringIO()):
                if fail_at is None:
                    run_load(self.project, plan)
                else:
                    with self.assertRaises(DatabaseError):
                        run_load(self.project, plan)
                count = len(plan.paths()) if fail_at is None else fail_at + 1
                self.assertEqual(database.loaded, [p.read_bytes() for p in plan.paths()[:count]])

    def test_deleted_hook_prevents_any_database_execution(self):
        plan = plan_load(self.project, dump=str(self.dump))
        plan.paths()[-1].unlink()
        with self.assertRaises(FileNotFoundError):
            run_load(self.project, plan)
        self.assertEqual(self.project.database.loaded, [])

    def test_concurrent_import_is_rejected_before_execution(self):
        plan = plan_load(self.project, dump=str(self.dump))
        output = self.project.directory / ".generated"
        output.mkdir()
        with (output / "db-import.local.lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaisesRegex(ValueError, "already running"):
                run_load(self.project, plan)
            self.assertEqual(self.project.database.loaded, [])

    def test_running_database_name_mismatch_aborts_before_mysql(self):
        result = subprocess.run(["sh", "-c", MYSQL_IMPORT, "database-import", "expected"],
                                env={"MYSQL_DATABASE": "other"}, capture_output=True, text=True)
        self.assertEqual(result.returncode, 64)
        self.assertIn("differs", result.stderr)

    def test_domain_substitution_is_only_for_hooks_and_does_not_rewrite_sources(self):
        self.project.settings["DOMAIN"] = "beta.local"
        self.dump.write_text("SELECT '${DOMAIN}';\n")
        hook = self.sql / "local/010-local.sql"
        hook.write_text("UPDATE shop SET domain = '${DOMAIN}';\n")
        plan = plan_load(self.project, dump=str(self.dump))
        with contextlib.redirect_stdout(io.StringIO()):
            run_load(self.project, plan)
        inputs = self.project.database.loaded
        self.assertIn(b"${DOMAIN}", inputs[0])
        self.assertEqual(inputs[-1], b"UPDATE shop SET domain = 'beta.local';\n")
        self.assertIn("${DOMAIN}", hook.read_text())

    def test_invalid_hook_domain_fails_preflight_before_database_writes(self):
        hook = self.sql / "local/010-local.sql"
        hook.write_text("UPDATE shop SET domain = '${DOMAIN}';\n")
        for domain in ("", "bad'; DROP TABLE shop; --", "$(whoami)"):
            self.project.settings["DOMAIN"] = domain
            with self.subTest(domain=domain), self.assertRaisesRegex(ValueError, "valid DOMAIN"):
                plan_load(self.project, dump=str(self.dump)).paths()


class ImportSequenceTest(ImportFixture):
    """Skipped table data, safe defaults, integration switches and the post-load steps."""

    def test_filter_drops_only_data_of_skipped_tables(self):
        dump = io.BytesIO(b"CREATE TABLE `ps_log` (id int);\n"
                          b"INSERT INTO `ps_log` VALUES (1),(2);\n"
                          b"INSERT IGNORE INTO `ps_orders` VALUES (1);\n"
                          b"INSERT INTO `ps_log` (`id`) VALUES\n(3),\n('a;b'),\n(4);\n"
                          b"REPLACE INTO `odd``name` VALUES (1);\n"
                          b"/*!40000 ALTER TABLE `ps_log` ENABLE KEYS */;\n")
        out = io.BytesIO()
        skipped = filter_dump(dump, out, lambda table: table in ("ps_log", "odd`name"))
        self.assertEqual(skipped, {"ps_log", "odd`name"})
        self.assertEqual(out.getvalue(), b"CREATE TABLE `ps_log` (id int);\n"
                                         b"INSERT IGNORE INTO `ps_orders` VALUES (1);\n"
                                         b"/*!40000 ALTER TABLE `ps_log` ENABLE KEYS */;\n")

    def test_skip_rule_follows_the_registry_live_rule(self):
        self.assertIsNone(skip_rule(self.project))
        self.project.settings.update(SCHEMA_DIRECTORY="database/schema", PROFILE="prestashop")
        (self.root / "database/table-registry.txt").write_text("ps_feed_cache cache empty skip\nps_old drop drop -\n")
        rule = skip_rule(self.project)
        self.assertEqual([rule(t) for t in ("ps_feed_cache", "ps_old", "ps_orders", "ps_connections", "unknown")],
                         [True, True, False, True, False])

    def test_an_import_loads_every_table_unless_skip_is_asked_for(self):
        self.project.settings.update(SCHEMA_DIRECTORY="database/schema", PROFILE="")
        (self.root / "database/table-registry.txt").write_text("ps_feed_cache cache empty skip\n")
        for skip, expected in ((False, None), (True, True)):
            with self.subTest(skip=skip):
                rule = plan_load(self.project, dump=str(self.dump), skip=skip).skip
                self.assertEqual(rule if rule is None else rule("ps_feed_cache"), expected)

    def test_a_dump_table_the_registry_does_not_know_stops_the_import(self):
        self.project.settings.update(SCHEMA_DIRECTORY="database/schema", PROFILE="prestashop")
        registry = self.root / "database/table-registry.txt"
        registry.write_text("ps_feed_cache cache empty skip\n")
        self.dump.write_bytes(b"DROP TABLE IF EXISTS `ps_orders`;\nCREATE TABLE `ps_orders` (\n  `id_order` int,\n"
                              b"  PRIMARY KEY (`id_order`)\n);\nCREATE TABLE IF NOT EXISTS `zz_old_feed` (\n  `id` int\n);\n"
                              b"CREATE TABLE `ps_supplier_log` (\n  `id_order` int\n);\nINSERT INTO `ps_orders` VALUES (1);\n"
                              b"CREATE TABLE `setup_migrations` (\n  `name` varchar(255)\n);\n")
        self.assertEqual(dump_tables(self.dump), {"ps_orders": {"id_order"}, "zz_old_feed": {"id"},
                                                  "ps_supplier_log": {"id_order"}, "setup_migrations": {"name"}})
        with contextlib.redirect_stdout(io.StringIO()) as output, \
                self.assertRaisesRegex(ValueError, "2 tables are not classified"):
            check_dump_tables(self.project, self.dump, interactive=False)
        self.assertIn("zz_old_feed", output.getvalue())
        self.assertIn("suggested: review empty skip", output.getvalue())
        self.assertEqual(registry.read_text(), "ps_feed_cache cache empty skip\n", "nothing is written without a person")
        answers = iter(["i", "e", "feeds empty skip"])
        with contextlib.redirect_stdout(io.StringIO()):
            check_dump_tables(self.project, self.dump, ask=lambda prompt: next(answers), interactive=True)
        self.assertIn("ps_supplier_log", registry.read_text())
        check_dump_tables(self.project, self.dump, interactive=False)
        answers = iter(["s"])
        self.dump.write_bytes(b"CREATE TABLE `zz_other` (`id` int);\n")
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaisesRegex(ValueError, "1 tables are not classified"):
            check_dump_tables(self.project, self.dump, ask=lambda prompt: next(answers), interactive=True)

    def test_a_test_import_names_an_unclassified_table_and_goes_on(self):
        self.project.settings.update(SCHEMA_DIRECTORY="database/schema", PROFILE="")
        registry = self.root / "database/table-registry.txt"
        registry.write_text("ps_orders orders full import\n")
        self.dump.write_bytes(b"CREATE TABLE `ps_faq_topic` (`id` int);\nCREATE TABLE `zz_old` (`id_order` int);\n")
        with contextlib.redirect_stdout(io.StringIO()) as output:
            plan = plan_load(self.project, dump=str(self.dump), interactive=False, strict=False)
        self.assertEqual(plan.kind, "dump")
        self.assertIn("ps_faq_topic", output.getvalue())
        self.assertIn("suggested: review empty skip", output.getvalue())
        self.assertEqual(registry.read_text(), "ps_orders orders full import\n", "the registry is not written")

    def test_the_plan_classifies_every_dump_table_before_anything_loads(self):
        self.project.settings.update(SCHEMA_DIRECTORY="database/schema")
        (self.root / "database/table-registry.txt").write_text("ps_orders orders full import\n")
        self.dump.write_bytes(b"CREATE TABLE `zz_new` (`id` int);\n")
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaisesRegex(ValueError, "1 tables are not classified"):
            plan_load(self.project, dump=str(self.dump), interactive=False)
        self.assertEqual(self.project.database.loaded, [])

    def test_the_plan_prints_the_database_and_every_input_in_order(self):
        plan = plan_load(self.project, dump=str(self.dump))
        self.assertEqual(plan.lines(self.project), ["Database: example; environment: local", str(self.dump.resolve()),
                                                    *map(str, plan.hooks)])

    def test_the_lock_is_held_until_the_after_load_steps_finish(self):
        plan = plan_load(self.project, dump=str(self.dump))
        held = []

        def after_load(project):
            with self.assertRaisesRegex(ValueError, "already running"), database_load.import_lock(project):
                pass
            held.append(True)

        with patch("database_load.after_load", after_load), contextlib.redirect_stdout(io.StringIO()):
            run_load(self.project, plan)
        self.assertEqual(held, [True])

    def test_without_a_registry_every_dump_table_is_accepted(self):
        self.dump.write_bytes(b"CREATE TABLE `anything` (`id` int);\n")
        check_dump_tables(self.project, self.dump, interactive=False)

    def test_filtered_stream_reaches_the_client_and_reports_its_failure(self):
        source = self.root / "dump.sql"
        source.write_bytes(b"INSERT INTO `skip` VALUES (1);\nINSERT INTO `keep` VALUES (2);\n")
        with source.open("rb") as handle:
            skipped = load_dump(self.project, handle, lambda t: t == "skip")
        self.assertEqual((skipped, self.project.database.loaded), ({"skip"}, [b"INSERT INTO `keep` VALUES (2);\n"]))
        self.project.database.fail_on = lambda operation, text: True
        with source.open("rb") as handle, self.assertRaises(DatabaseError):
            load_dump(self.project, handle, lambda t: False)

    def test_profile_defaults_then_project_hooks_then_integration_switches(self):
        self.project.settings.update(PROFILE="prestashop", DOMAIN="shop.local")
        (self.sql / "integrations").mkdir()
        for name in ("gtm", "tecdoc"):
            (self.sql / f"integrations/{name}.sql").write_text(f"SELECT '{name} off';\n")
        names = [p.name for p in plan_load(self.project, dump=str(self.dump)).paths()]
        self.assertEqual(names, [self.dump.name, "010-shop-url.sql", "020-payments-sandbox.sql", "010-first.sql",
                                 "020-second.sql", "010-local.sql", "gtm.sql", "tecdoc.sql"])
        self.project.settings["INTEGRATIONS_ENABLED"] = "tecdoc"
        self.assertNotIn("tecdoc.sql", [p.name for p in plan_load(self.project, dump=str(self.dump)).paths()])
        self.project.settings["INTEGRATIONS_ENABLED"] = "omnisend"
        with self.assertRaisesRegex(ValueError, "unknown integrations: omnisend; available: gtm, tecdoc"):
            plan_load(self.project, dump=str(self.dump)).paths()
        self.project.settings["INTEGRATIONS_ENABLED"] = ""
        self.project.environment = "prod"
        self.assertEqual([p.name for p in plan_load(self.project, dump=str(self.dump)).paths()],
                         [self.dump.name, "010-first.sql", "020-second.sql", "010-prod.sql"],
                         "a prod restore keeps the shop's own URL, payments and integrations")

    def test_env_test_runs_the_declared_shared_seeds_after_integrations_before_its_own_scripts(self):
        self.project.settings.update(PROFILE="prestashop", DOMAIN="shop.test.local")
        self.project.environment = "test"
        (self.sql / "integrations").mkdir()
        (self.sql / "integrations/gtm.sql").write_text("SELECT 'gtm off';\n")
        (self.sql / "test").mkdir()
        (self.sql / "test/005-urls.sql").write_text("SELECT 'urls';\n")
        framework = self.project.directory / "tests/test-framework/modules"
        for module, files in (("prpay", ("020-b.sql", "010-a.sql")), ("prship", ("010-c.sql",)), ("prother", ("010-d.sql",))):
            (framework / module / "seed").mkdir(parents=True)
            for name in files:
                (framework / module / "seed" / name).write_text(f"SELECT '{module} {name}';\n")
        (framework / "prpay/seed/sentinels.json").write_text("[]")
        manifest = self.project.directory / "tests/project.json"
        manifest.write_text(json.dumps({"schema": 1, "mocks": [], "seeds": ["prship", "prpay"]}))
        hooks = database_import.after_import_hooks(self.project)
        names = [p.name for p in hooks]
        self.assertEqual(names[names.index("gtm.sql"):], ["gtm.sql", "010-c.sql", "010-a.sql", "020-b.sql", "005-urls.sql"],
                         "integrations/, the declared modules' seeds in manifest order (files sorted), then the project's test/")
        self.assertNotIn("010-d.sql", names, "a module the manifest does not name runs no seed")
        self.assertEqual([database_import.hook_origin(self.project, p) for p in hooks[-5:]],
                         ["project", "test-framework prship", "test-framework prpay", "test-framework prpay", "project"])
        self.assertEqual(database_import.hook_origin(self.project, hooks[0]), "setup")
        manifest.write_text(json.dumps({"schema": 1, "seeds": ["prnone"]}))
        with self.assertRaisesRegex(ValueError, 'test-framework has no shared seed for module "prnone"'):
            database_import.after_import_hooks(self.project)
        manifest.write_text(json.dumps({"schema": 1, "seeds": ["prpay"]}))
        self.project.environment = "local"
        self.assertNotIn("010-a.sql", [p.name for p in database_import.after_import_hooks(self.project)],
                         "shared seeds are ENV=test only")

    def test_env_test_runs_the_core_seed_first_with_the_same_mechanism(self):
        self.project.settings.update(PROFILE="prestashop", DOMAIN="shop.test.local")
        self.project.environment = "test"
        (self.sql / "integrations").mkdir()
        (self.sql / "integrations/gtm.sql").write_text("SELECT 'gtm off';\n")
        (self.sql / "test").mkdir()
        (self.sql / "test/005-urls.sql").write_text("SELECT 'urls';\n")
        framework = self.project.directory / "tests/test-framework"
        for directory, name in (("core/seed", "010-core.sql"), ("core/seed", "020-core.sql"), ("modules/prpay/seed", "010-pay.sql")):
            (framework / directory).mkdir(parents=True, exist_ok=True)
            (framework / directory / name).write_text(f"SELECT '{name}';\n")
        manifest = self.project.directory / "tests/project.json"
        manifest.write_text(json.dumps({"schema": 1, "seeds": ["prpay", "core"]}))
        hooks = database_import.after_import_hooks(self.project)
        names = [p.name for p in hooks]
        self.assertEqual(names[names.index("gtm.sql"):], ["gtm.sql", "010-core.sql", "020-core.sql", "010-pay.sql", "005-urls.sql"],
                         "integrations/, the core seed first (files sorted) wherever the manifest lists it, the modules, "
                         "then the project's test/")
        self.assertEqual([database_import.hook_origin(self.project, p) for p in hooks[-4:]],
                         ["test-framework core", "test-framework core", "test-framework prpay", "project"])
        manifest.write_text(json.dumps({"schema": 1, "seeds": ["prpay"]}))
        self.assertNotIn("010-core.sql", [p.name for p in database_import.after_import_hooks(self.project)],
                         "the core seed runs only when the manifest names it")
        for path in (framework / "core/seed").glob("*.sql"):
            path.unlink()
        manifest.write_text(json.dumps({"schema": 1, "seeds": ["core"]}))
        with self.assertRaisesRegex(ValueError, r"test-framework has no core seed \(core/seed/\*\.sql\)"):
            database_import.after_import_hooks(self.project)
        self.assertEqual(database_import.hook_origin(self.project, framework / "core/other.sql"), "project",
                         "only core/seed/ is the core seed")

    def test_profile_hooks_render_prefix_ssl_and_domain(self):
        self.project.settings.update(PROFILE="prestashop", DOMAIN="shop.local", PS_DATABASE_PREFIX="fs_", PS_SSL="off")
        url = database_import.DOCKER_ROOT / "database-profile/prestashop/after-import/010-shop-url.sql"
        rendered = render_hook(self.project, url).decode()
        self.assertIn("UPDATE `fs_shop_url` SET `domain` = 'shop.local'", rendered)
        self.assertIn("SET `value` = '0'\nWHERE `name` IN ('PS_SSL_ENABLED'", rendered)
        self.assertNotIn("${", rendered)
        self.project.settings["PS_DATABASE_PREFIX"] = "fs`; DROP"
        with self.assertRaisesRegex(ValueError, "PS_DATABASE_PREFIX"):
            render_hook(self.project, url)

    def test_after_load_migrates_then_applies_policy_then_reports(self):
        calls = []
        self.project.settings.update(SCHEMA_DIRECTORY="database/schema", PROFILE="prestashop")
        (self.root / "database/migrations").mkdir(parents=True)
        self.project.capture = lambda args: calls.append(args[-1]) or "php-fpm\n"
        self.project.run = lambda args: calls.append(args[0])
        self.project.web_directory = self.root / "web"
        (self.project.web_directory / "config").mkdir(parents=True)
        (self.project.web_directory / ".htaccess").write_text("# old domains\n")
        from project_prestashop import HTACCESS_PHP
        with patch("database_migrations_guarded.migrate", lambda project: calls.append("migrate")), \
                patch("database_schema.schema_report", lambda project: calls.append("report")):
            database_load.after_load(self.project)
        # The loaded shop has its local domains: .htaccess is written again, even though one exists.
        self.assertEqual(calls, ["migrate", "--services", "policy", "cache-clear", "restart", "--services", HTACCESS_PHP, "report"])


if __name__ == "__main__":
    unittest.main()
