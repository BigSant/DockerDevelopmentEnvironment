"""Optional offline check of setup's actual report calls against a local framework revision."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "docker"))
from project_e2e import RunReport
from project_test_kinds import KindReport, report_commits


class ReportProtocol(unittest.TestCase):
    """These boundaries run in CI even when no separate framework checkout is mounted."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.directory = root / "report"
        self.directory.mkdir()
        self.tf = root / "runner/tf"
        self.tf.parent.mkdir()

    def test_revision_change_is_rejected_before_both_imports(self):
        stamp = {"env": "1" * 40, "framework": "2" * 40}
        (self.directory / "report.json").write_text(json.dumps({"run": {"commits": stamp}}))
        inbox = self.directory / "inbox/e2e"
        inbox.mkdir(parents=True)
        (inbox / "plan.json").write_text("{}")
        project = SimpleNamespace(session={"app": self.directory})
        for previous in ("", "env=" + stamp["env"] + ",framework=" + "3" * 40):
            with patch.dict(os.environ, TF_REPORT_COMMITS=previous):
                commits = report_commits(project, self.tf.parents[1])
            e2e = RunReport(self.tf, self.directory, "sample", "alpha", add=True)
            e2e.commits = commits
            check = KindReport(self.tf, self.directory, "phpunit", "alpha", add=True, commits=commits)
            for report in (e2e, check):
                with patch.object(report, "call") as call, self.assertRaisesRegex(ValueError, "input revisions"):
                    report.begin()
                call.assert_not_called()
                self.assertTrue((inbox / "plan.json").is_file())

    def test_shard_identity_excludes_part_number_and_includes_filters_and_revisions(self):
        report = RunReport(self.tf, self.directory, "sample", "alpha")
        with self.assertRaisesRegex(ValueError, "shard accounting"):
            report.configure_shard("1/2", [])
        (self.tf.parent / "contract.json").write_text('{"report":{"shards":true}}')
        report.configure_shard("1/2", ["--grep=@cart"])
        fingerprint = report.shard_args[-1]
        report.configure_shard("2/2", ["--grep=@cart"])
        self.assertEqual(report.shard_args, ["--shard", "2/2", "--selection", fingerprint])
        report.configure_shard("2/2", ["--grep=@login"])
        self.assertNotEqual(report.shard_args[-1], fingerprint)
        report.commits = ["--commit", "shop=" + "1" * 40]
        report.configure_shard("2/2", ["--grep=@cart"])
        self.assertNotEqual(report.shard_args[-1], fingerprint)


@unittest.skipUnless(os.environ.get("SETUP_TEST_FRAMEWORK_ROOT"), "Set SETUP_TEST_FRAMEWORK_ROOT to a framework checkout")
class FrameworkContract(unittest.TestCase):
    def setUp(self):
        self.tf = Path(os.environ["SETUP_TEST_FRAMEWORK_ROOT"]).resolve() / "runner/tf"
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.directory = Path(work.name) / "report"
        self.inbox = self.directory / "inbox/e2e"

    def report(self):
        return json.loads((self.directory / "report.json").read_text())

    def replay(self, plan, finished, first=False, shard=None, selection=()):
        run = RunReport(self.tf, self.directory, "sample", "alpha", add=not first)
        if shard:
            run.configure_shard(shard, selection)
        run.begin()
        self.inbox.mkdir(parents=True, exist_ok=True)
        tests = [{"title": f"[CODE] T-{n} sample", "file": "specs/x.spec.ts", "line": n, "project": "project",
                  "tags": []} for n in plan]
        (self.inbox / "plan.json").write_text(json.dumps({"tests": tests}))
        for item in tests:
            if item["line"] in finished:
                (self.inbox / f"{item['line']}.json").write_text(json.dumps(dict(item, results=[{"status": "passed"}])))
        run.end(0)

    def test_appends_preserve_the_original_revision_set_or_stop_before_import(self):
        original = ['--commit', 'framework=' + 'a' * 40]
        other = ['--commit', 'framework=' + 'b' * 40]
        initial = KindReport(self.tf, self.directory, "migrations", "alpha", commits=original)
        initial.begin()
        saved = self.report()
        for commits in (other, []):
            e2e = RunReport(self.tf, self.directory, "sample", "alpha", add=True)
            e2e.commits = commits
            for report in (e2e, KindReport(self.tf, self.directory, "phpunit", "alpha", add=True, commits=commits)):
                with self.assertRaisesRegex(ValueError, "input revisions changed"):
                    report.begin()
                self.assertEqual(self.report(), saved)
        KindReport(self.tf, self.directory, "phpunit", "alpha", add=True, commits=original).begin()

    def test_shards_accumulate_only_for_one_selection(self):
        self.replay([2], [2], first=True, shard="2/2")
        self.assertEqual(self.report()["gate"]["verdict"], "fail")
        self.replay([1], [1], shard="1/2")
        self.assertEqual(self.report()["gate"]["verdict"], "pass")
        with self.assertRaisesRegex(ValueError, "failed to record"):
            self.replay([1], [1], shard="1/2", selection=["--grep=@other"])
        self.assertEqual(self.report()["gate"]["verdict"], "fail")

    def test_session_and_local_revision_sources(self):
        commits = {key: digit * 40 for key, digit in zip(("env", "framework", "shop", "setup", "specs"), "abcde")}
        stamp = ",".join(f"{key}={value}" for key, value in commits.items())
        with patch.dict(os.environ, TF_REPORT_COMMITS=stamp):
            args = report_commits(SimpleNamespace(session={"app": self.directory}), self.tf.parents[1], True)
        rep = KindReport(self.tf, self.directory, "migrations", "alpha", commits=args)
        rep.begin()
        self.assertEqual(self.report()["run"]["commits"], commits)
        result = self.directory.parent / "check.json"
        result.write_text(json.dumps({"cases": [{"id": "migrations#suite", "title": "absent", "outcome": "n/a"}]}))
        rep.end(0, [("cases", result, None)])
        self.assertEqual(self.report()["gate"]["verdict"], "pass")
        with patch.dict(os.environ, TF_REPORT_COMMITS="env=bad"):
            with self.assertRaisesRegex(ValueError, "invalid session"):
                report_commits(SimpleNamespace(session={"app": self.directory}), self.tf.parents[1])
        repo = self.directory.parent / "repo"
        subprocess.run(["git", "init", "-q", repo], check=True)
        subprocess.run(["git", "-C", repo, "-c", "user.name=Test", "-c", "user.email=t@example.org",
                        "-c", "commit.gpgsign=false", "commit", "--allow-empty", "-qm", "Fixture"], check=True)
        project = SimpleNamespace(process_env={"PROJECT_WEB_DIRECTORY": repo, "PROJECT_APP_DIRECTORY": repo})
        sha = subprocess.check_output(["git", "-C", repo, "rev-parse", "HEAD"], text=True).strip()
        self.assertIn("framework=" + sha, report_commits(project, repo))
        copy = self.directory.parent / ".generated/test/app"
        copy.mkdir(parents=True)
        project.process_env["PROJECT_WEB_DIRECTORY"] = copy
        self.assertNotIn("shop=" + sha, report_commits(project, repo))
        (copy.parent / "shop-commit").write_text(sha + "\n")
        self.assertIn("shop=" + sha, report_commits(project, repo))
        (repo / "untracked").touch()
        self.assertNotIn("framework=" + sha, report_commits(project, repo))

    def test_interruption_and_first_cross_kind_append(self):
        self.replay([1, 2], [1, 2], first=True)
        stale = {"title": "[CODE] T-2 sample", "file": "specs/x.spec.ts", "line": 2, "project": "project",
                 "tags": [], "results": [{"status": "passed"}]}
        (self.inbox / "2.json").write_text(json.dumps(stale))
        with self.assertRaisesRegex(ValueError, "failed to record"):
            self.replay([1, 2], [1])
        self.assertEqual(self.report()["kinds"]["e2e"]["outstanding"], ["project#T-2"])
        self.replay([1], [1])
        self.assertTrue(self.report()["kinds"]["e2e"]["attempt"]["passed"])
        self.assertEqual(self.report()["gate"]["verdict"], "fail")
        xml = self.directory.parent / "ok.xml"
        xml.write_text('<testsuite tests="1"><testcase name="passes"/></testsuite>')
        junit = KindReport(self.tf, self.directory, "phpunit", "alpha", add=True)
        junit.begin()
        junit.end(0, [("junit", xml, "demo")])
        self.assertTrue(self.report()["kinds"]["phpunit"]["attempt"]["passed"])
        self.assertEqual(self.report()["gate"]["verdict"], "fail")
        self.replay([2], [2])
        self.assertEqual(self.report()["gate"]["verdict"], "pass")
        subprocess.run([sys.executable, "-B", self.tf, "report", "validate", "--dir", self.directory], check=True)

    def test_partial_junit_import_cannot_close_green(self):
        report = KindReport(self.tf, self.directory, "phpunit", "alpha")
        report.begin()
        sources = []
        for name, body in [("alpha", '<testcase name="ok"/>'), ("beta", "")]:
            path = self.directory.parent / (name + ".xml")
            path.write_text(f'<testsuite tests="1">{body}</testsuite>')
            sources.append(("junit", path, name))
        with self.assertRaisesRegex(ValueError, "failed to record"):
            report.end(0, sources)
        self.assertEqual(self.report()["gate"]["verdict"], "fail")
