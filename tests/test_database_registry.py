"""The table registry: parsing, classification, profile defaults and schema-resolve."""

import contextlib
import io
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "docker"), str(Path(__file__).resolve().parent)]
import database_registry
from database_registry import (classify, dropped, guess, load, parse, registry_file, resolve, table_columns,
                               unknown_tables)
from database_schema import registry_exclusions
from fake_database import FakeDatabase


class RegistryTest(unittest.TestCase):
    def setUp(self):
        scratch = ROOT / ".test-work"
        scratch.mkdir(exist_ok=True)
        temporary = tempfile.TemporaryDirectory(prefix="registry-", dir=scratch)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.project = SimpleNamespace(root=self.root, directory=self.root / "docker",
                                       settings={"SCHEMA_DIRECTORY": "database/schema", "PROFILE": "prestashop",
                                                 "PS_DATABASE_PREFIX": "fs_"})

    def write(self, text):
        path = registry_file(self.project)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def test_parse_expands_prefix_and_rejects_bad_rules(self):
        self.assertEqual(parse("{p}orders  orders faker import  # comment\n\n", "r", "fs_"),
                         [("fs_orders", "orders", "faker", "import")])
        for line in ("x config full", "x config everything import", "x config full maybe"):
            with self.subTest(line=line), self.assertRaisesRegex(ValueError, "r:1"):
                parse(line, "r", "ps_")

    def test_project_entries_win_over_profile_defaults(self):
        self.write("fs_configuration config empty skip\nfs_tmp_* review empty skip\n")
        entries = load(self.project)
        self.assertEqual(classify(entries, "fs_configuration")[1:], ("config", "empty", "skip"))
        self.assertEqual(classify(entries, "fs_tmp_feed")[1], "review")
        self.assertIsNotNone(classify(entries, "fs_product"), "the prestashop profile classifies core tables")
        self.assertEqual(unknown_tables(entries, ["fs_product", "fs_custom_widget"]), ["fs_custom_widget"])

    def test_a_line_with_a_dot_is_about_the_extra_schemas_and_one_without_about_the_main_database(self):
        self.write("*_log logs empty skip\nalpha_graph.*  graph full import\nalpha_git.raw_* git empty skip\n")
        entries = load(self.project)
        self.assertEqual(classify(entries, "fs_api_log")[1], "logs")
        self.assertIsNone(classify(entries, "alpha_bitbucket.commit_log"), "a main-database line does not reach an extra schema")
        self.assertEqual(classify(entries, "alpha_graph.edges")[1], "graph")
        self.assertEqual(classify(entries, "alpha_git.raw_blobs")[1:], ("git", "empty", "skip"))
        self.assertEqual(unknown_tables(entries, ["alpha_git.refs", "alpha_graph.x"]), ["alpha_git.refs"])

    def test_profile_defaults_cover_the_core_tables(self):
        self.project.settings["PS_DATABASE_PREFIX"] = "ps_"
        entries = load(self.project)
        for table in ("ps_orders", "ps_customer", "ps_product_lang", "ps_configuration", "ps_connections"):
            self.assertIsNotNone(classify(entries, table), table)

    def test_dropped_tables_are_left_out_of_the_snapshot(self):
        self.write("fs_old_feed drop drop -\n")
        with contextlib.redirect_stdout(io.StringIO()):
            excluded = registry_exclusions(self.project, ["fs_product", "fs_old_feed"])
        self.assertEqual(excluded, {"fs_old_feed"})
        self.assertEqual(dropped(load(self.project), ["fs_old_feed", "fs_product"]), ["fs_old_feed"])

    def test_unknown_tables_fail_only_when_classification_is_required(self):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(registry_exclusions(self.project, ["fs_custom"]), set())
        self.assertIn("not classified", output.getvalue())
        with self.assertRaisesRegex(ValueError, "fs_custom.*\n.*make schema-resolve"):
            registry_exclusions(self.project, ["fs_custom"], require_classified=True)
        self.assertEqual(registry_exclusions(SimpleNamespace(root=self.root, settings={"SCHEMA_DIRECTORY": "db/schema"}), ["x"], True), set(),
                         "a project without a profile or registry is not asked to classify")

    def test_guess_offers_a_starting_point(self):
        self.assertEqual(guess("fs_product_bak_2024", set()), ("review", "empty", "skip"))
        self.assertEqual(guess("tmp_import", set()), ("review", "empty", "skip"))
        self.assertEqual(guess("fs_search_cache", set()), ("cache", "empty", "skip"))
        self.assertEqual(guess("fs_x", {"id_order"}), ("orders", "faker", "import"))
        self.assertEqual(guess("fs_x", {"email"}), ("customers", "faker", "import"))
        self.assertEqual(guess("fs_x", {"id_product"}), ("catalog", "slice", "import"))
        self.assertEqual(guess("fs_x", {"name"}), ("config", "full", "import"))

    def resolve(self, answers, interactive=True):
        replies = iter(answers)
        with patch("database_schema.database_tables", return_value=["fs_product", "fs_a", "fs_b", "fs_c", "fs_d"]), \
                patch.object(database_registry, "table_columns", return_value={"fs_a": {"id_order"}}), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            rows = resolve(self.project, ask=lambda prompt: next(replies), interactive=interactive)
        return rows, output.getvalue()

    def test_resolve_in_a_terminal_appends_decisions(self):
        rows, _ = self.resolve(["", "e", "feeds empty skip", "d", "s"])
        self.assertEqual(rows, [("fs_a", "orders", "faker", "import"), ("fs_b", "feeds", "empty", "skip"),
                                ("fs_c", "drop", "drop", "-")])
        entries = load(self.project)
        self.assertEqual(unknown_tables(entries, ["fs_a", "fs_b", "fs_c", "fs_d"]), ["fs_d"])
        self.assertTrue(registry_file(self.project).read_text().startswith("# Project table registry"))
        rows, output = self.resolve(["i"])
        self.assertEqual(rows, [("fs_d", "config", "full", "import")])

    def resolve_tables(self, tables, answers, columns=None):
        replies = iter(answers)
        with patch.object(database_registry, "table_columns", return_value=columns or {}), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            rows = resolve(self.project, ask=lambda prompt: next(replies), interactive=True, tables=tables)
        return rows, output.getvalue()

    def test_no_data_keeps_the_suggested_group(self):
        rows, _ = self.resolve_tables(["fs_a", "fs_b"], ["n", "i"], {"fs_a": {"id_order"}})
        self.assertEqual(rows, [("fs_a", "orders", "empty", "skip"), ("fs_b", "config", "full", "import")])

    def test_capital_answers_settle_every_remaining_table(self):
        tables = ["fs_a", "fs_b", "fs_c", "fs_d"]
        rows, _ = self.resolve_tables(tables, ["i", "N"], {"fs_c": {"id_product"}})
        self.assertEqual(rows, [("fs_a", "config", "full", "import"), ("fs_b", "config", "empty", "skip"),
                                ("fs_c", "catalog", "empty", "skip"), ("fs_d", "config", "empty", "skip")])
        rows, _ = self.resolve_tables(["fs_x", "fs_y"], ["I"], {"fs_y": {"email"}})
        self.assertEqual(rows, [("fs_x", "config", "full", "import"), ("fs_y", "customers", "faker", "import")])

    def test_capital_skip_leaves_the_rest_for_later(self):
        rows, _ = self.resolve_tables(["fs_a", "fs_b", "fs_c"], ["i", "S"])
        self.assertEqual(rows, [("fs_a", "config", "full", "import")])
        self.assertEqual(unknown_tables(load(self.project), ["fs_a", "fs_b", "fs_c"]), ["fs_b", "fs_c"])

    def test_starred_answers_settle_the_module(self):
        tables = ["fs_dhl_address", "fs_info", "fs_dhl_label", "fs_dhl_log", "fs_nav_log"]
        rows, _ = self.resolve_tables(tables, ["e*", "dhl full import", "n", "n*"])
        self.assertEqual(rows, [("fs_dhl_address", "dhl", "full", "import"), ("fs_info", "config", "empty", "skip"),
                                ("fs_dhl_label", "dhl", "full", "import"), ("fs_dhl_log", "dhl", "full", "import"),
                                ("fs_nav_log", "cache", "empty", "skip")])

    def test_starred_drop_asks_for_confirmation(self):
        tables = ["fs_old_a", "fs_old_b", "fs_new"]
        rows, _ = self.resolve_tables(tables, ["d*", "no", "d*", "yes", "i"])
        self.assertEqual(rows, [("fs_old_a", "drop", "drop", "-"), ("fs_old_b", "drop", "drop", "-"),
                                ("fs_new", "config", "full", "import")])

    def test_unknown_answers_and_help_ask_again(self):
        rows, output = self.resolve_tables(["fs_a", "fs_b"], ["x", "?", "l", "e", "bad", "e", "g empty skip", "s"])
        self.assertEqual(rows, [("fs_a", "g", "empty", "skip")])
        self.assertIn("Unknown answer 'x'", output)
        self.assertIn("every remaining table", output)
        self.assertIn("fs_b", output)
        self.assertIn("Expected: group base live", output)

    def test_resolve_without_a_terminal_lists_suggestions_and_fails(self):
        with self.assertRaisesRegex(ValueError, "4 tables are not classified"):
            self.resolve([], interactive=False)
        self.assertFalse(registry_file(self.project).exists())

    def test_registry_symlink_is_refused(self):
        registry_file(self.project).parent.mkdir(parents=True)
        registry_file(self.project).symlink_to(self.root / "elsewhere.txt")
        with self.assertRaisesRegex(ValueError, "symlink"):
            database_registry.append_entries(self.project, [("x", "config", "full", "import")])


class SchemaNameTest(unittest.TestCase):
    """The registry reads schema.table names with the snapshot's split_name, dotted table names included."""

    def test_a_dotted_extra_schema_table_is_read_from_its_schema(self):
        database = FakeDatabase(answer=lambda sql: [("odd.name", "id")] if "'alpha_graph'" in sql else [("orders", "id")])
        columns = table_columns(SimpleNamespace(database=database), ["alpha_graph.odd.name", "orders"])
        self.assertEqual(columns, {"alpha_graph.odd.name": {"id"}, "orders": {"id"}})
        self.assertIn("TABLE_SCHEMA = 'alpha_graph' AND TABLE_NAME IN ('odd.name')", database.queried[0])

    def test_a_name_without_a_schema_before_its_dot_is_a_main_table(self):
        entries = [("alpha_graph.*", "graph", "full", "import"), ("ps_*", "shop", "full", "import"),
                   ("*", "other", "empty", "skip")]
        self.assertEqual(classify(entries, "alpha_graph.odd.name")[1], "graph")
        self.assertEqual(classify(entries, "ps_orders")[1], "shop")
        self.assertEqual(classify(entries, "not-a-schema.log")[1], "other")


if __name__ == "__main__":
    unittest.main()
