"""One-time scripts (scripts/migrations/<time>-<name>.sh, script_migrations): each runs once per environment, is
recorded in setup_script_migrations, and its .rollback.sh undoes it; a deploy runs them after the migrations and
before the after-deploy scripts, a rollback deploy undoes the later deploys' ones first."""

import contextlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "docker"), str(Path(__file__).resolve().parent)]
from fake_database import FakeDatabase
import script_migrations
from script_migrations import after_load, migrate, migration_files, rollback, rollback_plan, scaffold
import test_deploy as base


def table(rows):
    """A FakeDatabase keeping setup_script_migrations in rows ({name: checksum}, in insertion order)."""
    def answer(sql):
        if sql.startswith("SELECT name, checksum FROM setup_script_migrations"):
            return list(rows.items())
        if sql.startswith("SELECT name FROM setup_script_migrations ORDER BY applied_at DESC"):
            return [(name,) for name in reversed(list(rows))]
        return []

    def write(sql):
        for name, checksum in re.findall(r"INSERT INTO setup_script_migrations \(name, checksum, applied_at\) VALUES "
                                         r"\('([^']+)', '(\w+)'", sql):
            rows[name] = checksum
        for name in re.findall(r"DELETE FROM setup_script_migrations WHERE name = '([^']+)'", sql):
            rows.pop(name, None)
    return FakeDatabase(answer=answer, on_write=write)


class ScriptMigrationsTest(unittest.TestCase):
    def setUp(self):
        (ROOT / ".test-work").mkdir(exist_ok=True)
        temporary = tempfile.TemporaryDirectory(prefix="script-migrations-", dir=ROOT / ".test-work")
        self.addCleanup(temporary.cleanup)
        self.app = Path(temporary.name) / "app"
        self.code = Path(temporary.name) / "code"
        self.code.mkdir(parents=True)
        self.rows = {}
        self.calls = []
        self.running = ["php-fpm"]
        self.project = SimpleNamespace(directory=self.app, environment="local", database=table(self.rows),
                                       run=self.php_fpm, capture=lambda args: "\n".join(self.running))

    def php_fpm(self, args, profiles=None, input=None):
        """php-fpm: the wrapper runs in the code tree."""
        self.calls.append(args)
        result = subprocess.run(["sh", "-s"], input=input, cwd=self.code, env={"PATH": os.environ["PATH"]})
        if result.returncode:
            raise subprocess.CalledProcessError(result.returncode, args)

    def write(self, name, text):
        path = self.app / "scripts/migrations" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def log(self):
        path = self.code / "order.log"
        return path.read_text().splitlines() if path.is_file() else []

    def quiet(self, function, *args, **options):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            result = function(*args, **options)
        return result, output.getvalue()

    def test_each_runs_once_in_name_order_with_the_values_and_is_recorded(self):
        record = 'echo "{0} $DEPLOY_ENV $DEPLOY_SCRIPT_MIGRATION ${{DEPLOY_ROLLBACK}}" >> order.log\n'
        self.write("20261202120000-b.sh", record.format("b"))
        self.write("20261202110000-a.sh", record.format("a"))
        self.write("20261202110000-a.rollback.sh", "true\n")
        self.write(".gitkeep", "")
        ran, output = self.quiet(migrate, self.project)
        self.assertEqual(ran, ["20261202110000-a.sh", "20261202120000-b.sh"])
        self.assertEqual(self.log(), ["a local 20261202110000-a.sh 0", "b local 20261202120000-b.sh 0"])
        self.assertEqual(list(self.rows), ran, "recorded in setup_script_migrations")
        self.assertIn("CREATE TABLE IF NOT EXISTS setup_script_migrations", self.project.database.executed[0])
        self.assertEqual(self.calls, [["exec", "-T", "php-fpm", "sh", "-s"]] * 2)
        self.assertEqual(self.quiet(migrate, self.project), ([], "No pending script migrations.\n"), "never again")
        self.assertEqual(len(self.log()), 2)

    def test_a_failing_script_is_not_recorded_and_stops_the_run(self):
        self.write("20261202110000-ok.sh", "echo ok >> order.log\n")
        self.write("20261202120000-fail.sh", "false\necho after >> order.log\n")
        self.write("20261202130000-later.sh", "echo later >> order.log\n")
        stage = ["script-migrations"]
        with self.assertRaisesRegex(ValueError, r"Script migration 20261202120000-fail.sh failed \(exit 1\); it is not "
                                                "recorded"):
            self.quiet(migrate, self.project, stage=stage)
        self.assertEqual(self.log(), ["ok"], "sh -e stopped it, the later one did not run")
        self.assertEqual(list(self.rows), ["20261202110000-ok.sh"])
        self.assertEqual(stage, ["script-migrations/20261202120000-fail.sh"], "a deploy records it so")

    def test_a_script_changed_after_it_ran_is_reported_not_run_again(self):
        path = self.write("20261202110000-a.sh", "echo a >> order.log\n")
        self.quiet(migrate, self.project)
        path.write_text("echo changed >> order.log\n")
        ran, output = self.quiet(migrate, self.project)
        self.assertEqual(ran, [])
        self.assertIn("Warning: scripts/migrations/20261202110000-a.sh changed after it ran here; it is not run again.",
                      output)
        self.assertEqual(self.log(), ["a"])

    def test_dry_lists_without_running(self):
        self.write("20261202110000-a.sh", "echo a >> order.log\n")
        ran, output = self.quiet(migrate, self.project, dry=True)
        self.assertEqual((ran, self.log(), self.rows), ([], [], {}))
        self.assertIn("Would run scripts/migrations/20261202110000-a.sh", output)

    def test_invalid_names_are_refused(self):
        for name in ("setup.sh", "2026120211-a.sh", "20261202110000-Upper.sh", "20261202110000-a.php",
                     "20261202110000-x.rollback.sh"):
            with self.subTest(name=name):
                path = self.write(name, "true\n")
                with self.assertRaises(ValueError) as caught:
                    migration_files(self.app)
                self.assertRegex(str(caught.exception), "rollback script without its script|a script migration is a "
                                                        "file named")
                path.unlink()
        (self.app / "scripts/migrations/20261202110000-dir.sh").mkdir()
        with self.assertRaisesRegex(ValueError, "a script migration is a file named"):
            migration_files(self.app)

    def test_rollback_runs_the_rollback_scripts_newest_first_and_forgets_them(self):
        for name in ("20261202110000-a", "20261202120000-b", "20261202130000-c"):
            self.write(f"{name}.sh", "true\n")
            self.write(f"{name}.rollback.sh", f'echo "undo {name} $DEPLOY_ROLLBACK" >> order.log\n')
        self.quiet(migrate, self.project)
        undone, _ = self.quiet(rollback, self.project, steps=2)
        self.assertEqual(undone, ["20261202130000-c.sh", "20261202120000-b.sh"])
        self.assertEqual(self.log(), ["undo 20261202130000-c 1", "undo 20261202120000-b 1"])
        self.assertEqual(list(self.rows), ["20261202110000-a.sh"])
        self.quiet(migrate, self.project)
        undone, _ = self.quiet(rollback, self.project, to="20261202110000-a.sh")
        self.assertEqual(undone, ["20261202130000-c.sh", "20261202120000-b.sh"], "to= keeps that one")

    def test_a_missing_rollback_script_refuses_before_anything_changes(self):
        self.write("20261202110000-a.sh", "true\n")
        self.write("20261202110000-a.rollback.sh", "echo undo-a >> order.log\n")
        self.write("20261202120000-b.sh", "true\n")
        self.quiet(migrate, self.project)
        with self.assertRaisesRegex(ValueError, r"20261202120000-b.sh has no 20261202120000-b.rollback.sh: it cannot be "
                                                "undone.*nothing was changed"):
            self.quiet(rollback, self.project, steps=2)
        self.assertEqual((self.log(), len(self.rows)), ([], 2))
        with self.assertRaisesRegex(ValueError, "20261202120000-b.sh has no"):
            rollback_plan(self.project, names=["20261202110000-a.sh", "20261202120000-b.sh"])

    def test_scaffold_writes_the_script_and_its_rollback_without_comments(self):
        path, output = self.quiet(scaffold, self.project, "install-prnewmodule")
        self.assertRegex(path.name, r"^\d{14}-install-prnewmodule\.sh$")
        back = path.with_name(path.name[:-3] + ".rollback.sh")
        self.assertEqual((path.read_text(), back.read_text()), ("#!/bin/sh\nset -eu\n",) * 2)
        self.assertEqual([migration.name for migration in migration_files(self.app)], [path.name])
        with self.assertRaisesRegex(ValueError, "Name the script"):
            scaffold(self.project, "Bad Name")

    def test_after_a_load_they_run_only_with_php_fpm_running(self):
        self.write("20261202110000-a.sh", "echo a >> order.log\n")
        self.running = ["database"]
        ran, output = self.quiet(after_load, self.project)
        self.assertEqual((ran, self.log()), ([], []))
        self.assertIn("Script migrations wait: php-fpm is not running (make script-migrate ENV=local runs them).", output)
        self.running = ["database", "php-fpm"]
        self.assertEqual(self.quiet(after_load, self.project)[0], ["20261202110000-a.sh"])
        self.assertEqual(self.log(), ["a"])

    def test_the_load_runs_them_before_the_schema_report_outside_env_test(self):
        import database_load
        order = []
        project = SimpleNamespace(environment="local", settings={"SCHEMA_DIRECTORY": "x"}, directory=self.app)
        with patch("database_migrations_guarded.migrations_enabled", return_value=False), \
                patch("database_load.is_prestashop", return_value=False), \
                patch("script_migrations.after_load", lambda project: order.append("scripts")), \
                patch("database_schema.schema_report", lambda project: order.append("report")), \
                patch("database_load.run_after_load", lambda project: order.append("after-load")):
            database_load.after_load(project)
            self.assertEqual(order, ["scripts", "report", "after-load"])
            order.clear()
            project.environment = "test"
            database_load.after_load(project)
            self.assertEqual(order, ["report"], "make test-prepare runs them once ENV=test has started")


class DeployScriptMigrationsTest(unittest.TestCase):
    """make deploy: after the migrations, before the after-deploy scripts; the history and the scripts know them."""

    setUp = base.DeployTest.setUp
    commit = base.DeployTest.commit
    deploy = base.DeployTest.deploy

    def write(self, relative, text):
        path = self.root / "app" / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def container(self):
        def run(args, profiles=None, input=None):
            self.calls.append(args)
            if input is None:
                return
            result = subprocess.run(["sh", "-s"], input=input, cwd=self.target / "app/public",
                                    env={"PATH": os.environ["PATH"]})
            if result.returncode:
                raise subprocess.CalledProcessError(result.returncode, args)
        self.project.run = run
        self.rows = {}
        self.project.database = table(self.rows)

    def log(self):
        path = self.target / "app/order.log"
        return path.read_text().splitlines() if path.is_file() else []

    def history(self):
        return json.loads((self.root / "app/.generated/release/stage/deployments.json").read_text())

    def test_they_run_after_the_after_rsync_scripts_and_before_the_after_deploy_ones(self):
        self.write("config/deploy/after-rsync/common/010-a.sh", "echo after-rsync >> ../order.log\n")
        self.write("scripts/migrations/20261202110000-install.sh",
                   'echo "install $DEPLOY_ENV ${MEDIA_VERSION:-unset}" >> ../order.log\n')
        self.write("config/deploy/after-deploy/common/010-c.sh",
                   'echo "after-deploy [$DEPLOY_SCRIPT_MIGRATIONS]" >> ../order.log\n')
        self.container()
        self.deploy(ref="v1", variables="MEDIA_VERSION=yes")
        self.assertEqual(self.log(), ["after-rsync", "install stage yes", "after-deploy [20261202110000-install.sh]"])
        self.assertEqual(self.history()[-1]["script_migrations"], ["20261202110000-install.sh"])
        self.assertEqual(list(self.rows), ["20261202110000-install.sh"])
        (self.target / "app/order.log").unlink()
        self.commit("v2", {"index.php": "<?php // v2\n"})
        self.deploy(ref="v2")
        self.assertEqual(self.log(), ["after-rsync", "after-deploy []"], "once per environment")

    def test_a_failing_one_stops_the_deploy_and_names_itself(self):
        self.write("scripts/migrations/20261202110000-fail.sh", "exit 4\n")
        self.write("config/deploy/after-deploy/common/010-c.sh", "echo after-deploy >> ../order.log\n")
        self.container()
        with self.assertRaisesRegex(ValueError, r"Script migration 20261202110000-fail.sh failed \(exit 4\)"):
            self.deploy(ref="v1")
        self.assertEqual(self.history()[-1]["failed"], "script-migrations/20261202110000-fail.sh")
        self.assertEqual((self.log(), self.rows), ([], {}))

    def test_bad_names_are_refused_before_anything_changes(self):
        self.write("scripts/migrations/install.sh", "true\n")
        self.container()
        with self.assertRaisesRegex(ValueError, "a script migration is a file named"):
            self.deploy(ref="v1")
        self.assertFalse((self.target / "app/public/index.php").exists(), "nothing was copied")
        self.assertEqual(self.calls, [])

    def test_a_rollback_to_a_named_deploy_reports_the_undone_scripts(self):
        self.write("config/deploy/after-deploy/common/010-r.sh",
                   'echo "$DEPLOY_ROLLBACK [$DEPLOY_SCRIPT_MIGRATIONS]" >> ../order.log\n')
        self.container()
        self.deploy(ref="v1")
        v1 = base.git_commit(self.shop, "v1")
        self.write("scripts/migrations/20261202110000-install.sh", "true\n")
        self.write("scripts/migrations/20261202110000-install.rollback.sh", "echo uninstall >> ../order.log\n")
        self.commit("v2", {"index.php": "<?php // v2\n"})
        self.deploy(ref="v2")
        names = project_deploy_migrations_after(self.history(), v1)
        self.assertEqual(names, ["20261202110000-install.sh"])
        plans = rollback_plan(self.project, names=names)
        with contextlib.redirect_stdout(io.StringIO()):
            rollback(self.project, plans=plans)
        self.deploy(rollback=True, to=v1)
        self.assertEqual(self.log()[-2:], ["uninstall", "1 [20261202110000-install.sh]"])
        self.assertEqual(self.rows, {})


def project_deploy_migrations_after(entries, commit):
    from project_deploy import migrations_after
    return migrations_after(entries, commit, "script_migrations")


class PipelineRollbackTest(unittest.TestCase):
    """make pipeline-rollback: the script migrations first (they check the setup migrations too), then db-rollback."""

    def test_script_rollback_comes_before_db_rollback(self):
        import project_pipeline
        made, events = [], []
        step = SimpleNamespace(directory=Path("/nonexistent"), environment="stage", make=lambda *args: made.append(args),
                               say=lambda text: None, out=io.StringIO())
        record = SimpleNamespace(event=lambda *args, **options: events.append(args[0]))
        entries = [{"commit": "a" * 40}, {"commit": "b" * 40, "migrations": ["1.sql"], "script_migrations": ["1.sh"]}]
        with patch("project_pipeline.file_settings", return_value=({}, None)), \
                patch("project_pipeline.read_history", return_value=entries):
            project_pipeline.rollback_database(step, record, "a" * 40)
        self.assertEqual(made, [("db-backup",), ("script-rollback", f"deployed={'a' * 40}"),
                                ("db-rollback", f"deployed={'a' * 40}")])
        self.assertEqual(events, ["backup", "script-migrations", "migrations"])


class SetupTablesTest(unittest.TestCase):
    def test_the_table_is_setup_s_not_the_project_schema(self):
        import database_registry
        import database_schema
        self.assertIn("setup_script_migrations", database_registry.SETUP_TABLES)
        self.assertIn("'setup_script_migrations'", database_schema.TABLES_SQL)
        self.assertIn("'setup_script_migrations'", (ROOT / "docker/runtime/backup/registry.php").read_text())


if __name__ == "__main__":
    unittest.main()
