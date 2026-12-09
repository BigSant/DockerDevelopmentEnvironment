"""The pre-commit checks of the staged changes (staged_checks.py): gitleaks and oxlint, through real Git and stand-in
tools that record their arguments."""

import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "docker"))

import staged_checks  # noqa: E402


def git(directory, *args):
    return subprocess.run(["git", "-C", str(directory), *args], check=True, capture_output=True, text=True)


class StagedChecksTest(unittest.TestCase):
    def setUp(self):
        scratch = ROOT / ".test-work"
        scratch.mkdir(exist_ok=True)
        temporary = tempfile.TemporaryDirectory(prefix="staged checks ", dir=scratch)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.repo = self.root / "shop"
        self.bin = self.root / "bin"
        self.config = self.root / "config"
        self.bin.mkdir()
        git(self.root, "init", "-q", str(self.repo))
        git(self.repo, "config", "user.email", "t@example.com")
        git(self.repo, "config", "user.name", "t")
        self.write("modules/prx/views/js/front.js", "var a = 1;\nvar b = 2;\n")
        self.write("js/core.js", "var core = 1;\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "v1", "--no-verify")
        cwd = os.getcwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, cwd)
        # Only the stand-ins: never the gitleaks or oxlint of this machine or of .tools/.
        for patcher in (patch.dict(os.environ, {"PATH": f"{self.bin}{os.pathsep}/usr/bin{os.pathsep}/bin"}),
                        patch.object(staged_checks, "TOOLS_DIR", self.root / "no-tools")):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.stderr = io.StringIO()
        output = contextlib.redirect_stderr(self.stderr)
        output.__enter__()
        self.addCleanup(output.__exit__, None, None, None)

    def write(self, name, text):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def stand_in(self, name, body):
        """A tool on PATH that records its arguments in <name>.args and then runs body (sh)."""
        path = self.bin / name
        path.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > "{self.root / (name + ".args")}"\n{body}\n')
        path.chmod(0o755)

    def args(self, name):
        path = self.root / f"{name}.args"
        return path.read_text().splitlines() if path.exists() else None

    def oxlint_reports(self, *diagnostics):
        report = json.dumps({"diagnostics": [
            {"filename": f, "severity": s, "code": "eslint(x)", "message": "m",
             "labels": [{"span": {"line": line}}] if line else []} for f, s, line in diagnostics]})
        self.stand_in("oxlint", f"cat <<'EOF'\n{report}\nEOF\nexit 1")

    def test_missing_tools_warn_and_let_the_commit_through(self):
        self.write("modules/prx/views/js/front.js", "var a = 1;\nvar b = 3;\n")
        git(self.repo, "add", "-A")
        self.assertEqual(staged_checks.main(["--config", str(self.config), "--prefix", ""]), 0)
        self.assertIn("gitleaks is not installed", self.stderr.getvalue())
        self.assertIn("oxlint is not installed", self.stderr.getvalue())

    def test_gitleaks_scans_the_staged_diff_with_the_projects_config_and_stops_the_commit(self):
        self.stand_in("gitleaks", "exit 1")
        self.assertEqual(staged_checks.main(["--config", str(self.config)]), 1)
        self.assertEqual(self.args("gitleaks")[:4], ["git", "--pre-commit", "--staged", "--redact"])
        self.assertIn(str(ROOT / "docker/config/gitleaks/gitleaks.toml"), self.args("gitleaks"), "setup's default")
        self.assertIn("Commit stopped: gitleaks", self.stderr.getvalue())
        (self.config / "gitleaks").mkdir(parents=True)
        (self.config / "gitleaks/gitleaks.toml").write_text("[extend]\nuseDefault = true\n")
        self.stand_in("gitleaks", "exit 0")
        self.assertEqual(staged_checks.main(["--config", str(self.config)]), 0)
        self.assertIn(str(self.config / "gitleaks/gitleaks.toml"), self.args("gitleaks"), "the project's own")
        self.assertIsNone(self.args("oxlint"), "no --prefix, no shop: oxlint does not run")

    def test_oxlint_stops_only_for_an_error_on_a_line_the_commit_adds(self):
        self.stand_in("gitleaks", "exit 0")
        self.write("modules/prx/views/js/front.js", "var a = 1;\nvar b = 3;\nvar c = 4;\n")
        self.write("js/core.js", "var core = 2;\n")
        self.write("modules/prx/vendor/lib.js", "x\n")
        self.write("modules/ps_native/views/js/n.js", "x\n")
        self.write("modules/prx/views/js/app.min.js", "x\n")
        git(self.repo, "add", "-A")
        front = "modules/prx/views/js/front.js"
        self.oxlint_reports((front, "error", 1), (front, "warning", 2), ("other.js", "error", 1), (front, "error", None))
        self.assertEqual(staged_checks.main(["--config", str(self.config), "--prefix", ""]), 0,
                         "an error on an unchanged line, a warning, a file-level message: nothing blocks")
        self.assertEqual([a for a in self.args("oxlint") if a.endswith(".js")], [front],
                         "the core, vendor, native modules and minified files stay out")
        self.oxlint_reports((front, "error", 3))
        self.assertEqual(staged_checks.main(["--config", str(self.config), "--prefix", ""]), 1)
        self.assertIn(f"{front}:3: eslint(x) m", self.stderr.getvalue())

    def test_the_shop_folder_of_an_environment_repository_and_the_projects_scope(self):
        self.stand_in("gitleaks", "exit 0")
        self.write("public/modules/prx/a.js", "x\n")
        self.write("public/modules/third/b.js", "x\n")
        self.write("modules/prx/views/js/front.js", "outside the shop folder\n")
        git(self.repo, "add", "-A")
        self.oxlint_reports()
        (self.config / "oxlint").mkdir(parents=True)
        (self.config / "oxlint/scope.txt").write_text("modules\n!third  # its bundles\n")
        self.assertEqual(staged_checks.main(["--config", str(self.config), "--prefix", "public/"]), 0)
        self.assertEqual([a for a in self.args("oxlint") if a.endswith(".js")], ["public/modules/prx/a.js"])

    def test_added_lines_of_a_zero_context_diff(self):
        diff = ("diff --git a/x.js b/x.js\n--- a/x.js\n+++ b/x.js\n@@ -1 +1,2 @@\n-a\n+b\n+c\n@@ -9,2 +10,0 @@\n-d\n-e\n"
                "diff --git a/y.js b/y.js\nnew file mode 100644\n--- /dev/null\n+++ b/y.js\n@@ -0,0 +1 @@\n+z\n"
                "diff --git a/z.js b/z.js\ndeleted file mode 100644\n--- a/z.js\n+++ /dev/null\n@@ -1 +0,0 @@\n-q\n")
        self.assertEqual(staged_checks.added_lines(diff), {"x.js": {1, 2}, "y.js": {1}})


if __name__ == "__main__":
    unittest.main()
