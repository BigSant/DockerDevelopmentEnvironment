"""make e2e's selection, JSON report, storage states and url= runs; make e2e-install; test-prepare dump=; ENV=test's
self-signed TLS and host route settings."""

import contextlib
import io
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
sys.path.insert(0, str(ROOT / "docker"))
import project_e2e
from project_policy import playwright_resources, resolve_policy
import project_testing
from project_bootstrap import certificate_is_valid, self_signed_certificate, test_host_options


class E2eTest(unittest.TestCase):
    def test_a_rerun_of_hundreds_of_not_run_titles_fits_the_grep(self):
        """Server OPS rerun_not_run builds a grep of every title a stopped run left (up to 60000 characters)."""
        pattern = "|".join(f"\\[CASE\\] T-{n} some long title of a case that did not run" for n in range(1000))
        self.assertLess(len(pattern), 60000)
        self.assertEqual(project_e2e.selection(grep=pattern), [f"--grep={pattern}"])
        with self.assertRaisesRegex(ValueError, "grep: at most 60000 characters"):
            project_e2e.selection(grep="x" * 60001)
        with self.assertRaisesRegex(ValueError, "no control characters"):
            project_e2e.selection(grep="a\nb")

    def setUp(self):
        scratch = ROOT / ".test-work"
        scratch.mkdir(exist_ok=True)
        temporary = tempfile.TemporaryDirectory(prefix="e2e-", dir=scratch)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / "app/tests/playwright").mkdir(parents=True)
        (self.root / "app/config/playwright").mkdir(parents=True)
        output = contextlib.redirect_stdout(io.StringIO())
        output.__enter__()
        self.addCleanup(output.__exit__, None, None, None)

    def project(self, environment="local", command="npx playwright test --config=/e2e/config/playwright.config.cjs"):
        calls = []
        project = SimpleNamespace(
            directory=self.root / "app", environment=environment,
            # as the policy resolves them: one worker outside ENV=test (project_policy.playwright_resources)
            settings={"PLAYWRIGHT_COMMAND": command, "PROJECT_NAME": "alpha", "PLAYWRIGHT_VERSION": "1.61.1",
                      "PLAYWRIGHT_MEMORY": playwright_resources(1)[0], "PLAYWRIGHT_CPUS": playwright_resources(1)[1]},
            process_env={"PROJECT_APP_DIRECTORY": str(self.root / "app"), "PROJECT_CONFIG_DIRECTORY": str(self.root / "app/config"),
                         "PROJECT_DATA_DIRECTORY": str(self.root / "data"),
                         "PROJECT_E2E_MODULES_DIRECTORY": str(self.root / "app/.generated/e2e/node_modules"),
                         "PROJECT_E2E_MANIFEST_DIRECTORY": str(self.root / "app/.generated/e2e/manifest")},
            run=lambda args, profiles=None: calls.append((args, profiles)), child_env=lambda: {"PATH": os.environ["PATH"]},
            model=lambda: {"services": {"playwright": {"image": "playwright-1.61.1-abc"}}})
        return project, calls

    def test_checkout_guard_compares_the_prepared_copy_even_on_an_interrupted_save(self):
        test, _ = self.project("test")
        test.settings.update(PROFILE="prestashop", DATABASE_NAME="alpha", PS_DATABASE_PREFIX="alpha_")
        with patch("project_test_kinds.container_name", return_value="alpha-test-db"), \
                patch.object(project_e2e.subprocess, "run", side_effect=[
                    subprocess.CompletedProcess([], 0, b"before"), subprocess.CompletedProcess([], 0, b"after")]) as run:
            with self.assertRaisesRegex(ValueError, "TEST STATE NOT RESTORED"):
                with project_e2e.checkout_guard(test, self.root):
                    raise subprocess.CalledProcessError(137, "runner")
        self.assertEqual(run.call_count, 2)
        self.assertIn("--user=autotest_gate", run.call_args.args[0])
        self.assertIn(b"START TRANSACTION READ ONLY", run.call_args.kwargs["input"])
        self.assertIn(b"alpha_carrier_shop", run.call_args.kwargs["input"])
        with patch.object(project_e2e, "checkout_state", return_value=b"same"):
            with project_e2e.checkout_guard(test, self.root):
                pass
        with patch.object(project_e2e, "checkout_state") as state:
            with project_e2e.checkout_guard(test, None):
                pass
            state.assert_not_called()

    def guard_error(self, before, after):
        """The checkout guard's message for these two client outputs, None when it accepts them."""
        test, _ = self.project("test")
        test.settings.update(PROFILE="prestashop", DATABASE_NAME="alpha", PS_DATABASE_PREFIX="alpha_")
        outputs = [subprocess.CompletedProcess([], 0, text.encode()) for text in (before, after)]
        with patch("project_test_kinds.container_name", return_value="alpha-test-db"), \
                patch.object(project_e2e.subprocess, "run", side_effect=outputs):
            try:
                with project_e2e.checkout_guard(test, self.root):
                    pass
            except ValueError as error:
                return str(error)

    def test_checkout_guard_takes_every_spelling_of_off_as_one_value(self):
        head = "id_shop\tid_reference\n1\t7\nid_shop_group\tid_shop\tname\tvalue\n"
        for before in ("0", "", "NULL"):
            for after in ("0", "", "NULL"):
                self.assertIsNone(self.guard_error(f"{head}NULL\tNULL\tPS_CATALOG_MODE\t{before}\n",
                                                   f"{head}NULL\tNULL\tPS_CATALOG_MODE\t{after}\n"))
            self.assertIn("PS_CATALOG_MODE (all shops)", self.guard_error(
                f"{head}NULL\tNULL\tPS_CATALOG_MODE\t{before}\n", f"{head}NULL\tNULL\tPS_CATALOG_MODE\t1\n"))

    def test_checkout_guard_names_what_changed_without_its_value(self):
        head = "id_shop\tid_reference\n1\t7\n"
        setting = "id_shop_group\tid_shop\tname\tvalue\n1\t2\tPS_ORDER_MINIMUM\t{}\n"
        message = self.guard_error(head + setting.format("31337"), head + setting.format("41414"))
        self.assertIn("TEST STATE NOT RESTORED", message)
        self.assertTrue(message.endswith(": PS_ORDER_MINIMUM (shop 2)"), message)
        self.assertNotRegex(message, "31337|41414")
        self.assertIn("carrier reference 7 (shop 1)", self.guard_error(head, "id_shop\tid_reference\n"))
        # A row for one shop that was not there is a change even when it says off: it hides the value of all shops.
        self.assertIn("PS_CATALOG_MODE (shop 1)", self.guard_error(head, head + "1\t1\tPS_CATALOG_MODE\t0\n"))

    def test_concurrent_host_run_cannot_stage_or_start(self):
        local, _ = self.project()
        test, calls = self.project("test")
        with project_e2e.project_run_lock(local), patch("project_testing.test_project", return_value=test), \
                patch.object(project_e2e, "stage_manifest") as stage:
            with self.assertRaisesRegex(ValueError, "another test run"):
                project_e2e.run(local)
            stage.assert_not_called()
        self.assertEqual(calls, [])

    def test_explicit_cpu_limit_is_forwarded_and_bounded(self):
        local, _ = self.project()
        test, _ = self.project("test")
        with patch("project_testing.test_project", return_value=test) as make_test:
            for n in ("1", "3", "8"):
                project_e2e.run(local, cpus=n)
                make_test.assert_called_with(local, {"PLAYWRIGHT_CPUS": n})
            for bad in ("0", "65", "2.5", "-1"):
                with self.assertRaisesRegex(ValueError, "cpus"):
                    project_e2e.run(local, cpus=bad)

    def test_nothing_given_runs_the_old_command_in_env_test(self):
        local, _ = self.project()
        test, calls = self.project("test")
        with patch("project_testing.test_project", lambda given: test if given is local else None):
            project_e2e.run(local)
        self.assertEqual(calls, [(["run", "--rm", "--entrypoint", "npx", "playwright", "playwright", "test",
                                   "--config=/e2e/config/playwright.config.cjs"], "playwright")])

    def test_selection_report_states_and_name_are_added_to_the_command(self):
        local, _ = self.project()
        test, calls = self.project("test")
        with patch("project_testing.test_project", lambda given: test):
            project_e2e.run(local, grep="^(?=.*@stage(?![\\w-]))", grep_invert="@slow", files="cart.spec.ts checkout/pay.spec.ts:12",
                            json_report=True, states="guest=/run/vault-handoff/stage/1.json", name="alpha-run-1")
        args, profile = calls[0]
        self.assertEqual(profile, "playwright")
        self.assertEqual(args[:5], ["run", "--rm", "--entrypoint", "npx", "--name"])
        self.assertIn("PLAYWRIGHT_JSON_OUTPUT_FILE=/e2e/data/report.json", args)
        self.assertIn("/run/vault-handoff/stage/1.json:/e2e/auth/guest.json:ro", args)
        self.assertIn("E2E_STORAGE_STATE_GUEST=/e2e/auth/guest.json", args)
        self.assertIn('E2E_STORAGE_STATES={"guest":"/e2e/auth/guest.json"}', args)
        self.assertEqual(args[args.index("playwright"):], [
            "playwright", "playwright", "test", "--config=/e2e/config/playwright.config.cjs", "--grep=^(?=.*@stage(?![\\w-]))",
            "--grep-invert=@slow", "cart.spec.ts", "checkout/pay.spec.ts:12", "--reporter=list,html,json"])
        self.assertTrue((self.root / "app/tests/playwright/node_modules").is_dir(), "the mount point, made as this account")
        self.assertTrue((self.root / "app/.generated/e2e/node_modules").is_dir())

    def test_a_runs_memory_and_its_autotest_settings_reach_its_container(self):
        local, _ = self.project()
        test, calls = self.project("test")
        given = []
        with patch("project_testing.test_project", lambda project, overrides=None: given.append(overrides) or test):
            project_e2e.run(local, memory="3072m", run_env="AUTOTEST_WORKERS=4 AUTOTEST_EGRESS_PROXY=http://egress:3128 "
                                                          "AUTOTEST_EGRESS_ALLOW=fonts.googleapis.com:443,*.gstatic.com:443")
        self.assertEqual(given, [{"PLAYWRIGHT_MEMORY": "3072m", "AUTOTEST_WORKERS": "4"}],
                         "the memory and the workers render into the model (PLAYWRIGHT_MEMORY, the container's size)")
        arguments = calls[0][0]
        for pair in ("AUTOTEST_WORKERS=4", "AUTOTEST_EGRESS_PROXY=http://egress:3128",
                     "AUTOTEST_EGRESS_ALLOW=fonts.googleapis.com:443,*.gstatic.com:443"):
            self.assertEqual(arguments[arguments.index(pair) - 1], "--env")
        for memory, environment, message in (("3g", None, "memory"), ("0m", None, "memory"), (None, "PATH=/x", "AUTOTEST_NAME"),
                                             (None, "AUTOTEST_X=$(id)", "AUTOTEST_NAME"), (None, "AUTOTEST_X=a;b", "AUTOTEST_NAME"),
                                             (None, "NODE_OPTIONS=--require=/x", "AUTOTEST_NAME")):
            with self.subTest(memory=memory, environment=environment), self.assertRaisesRegex(ValueError, message):
                project_e2e.run(local, memory=memory, run_env=environment)

    def framework(self, project, contract=True):
        """setup's e2e runner with the shared test framework (app/tests/test-framework); its `tf` records every call in
        tf.log and fails with exit 1 when TF_FAIL is set (TF_RESOLVE_FAIL for `tf resolve`, which writes an empty resolution)."""
        framework = self.root / "app/tests/test-framework"
        (framework / "runner").mkdir(parents=True, exist_ok=True)
        if contract:
            (framework / "runner/contract.json").write_text((ROOT / "tests/autotest/fixtures/tf-contract.json").read_text())
        (framework / "runner/tf").write_text(
            "import os, sys\n"
            f"open({str(self.root / 'tf.log')!r}, 'a').write(' '.join(sys.argv[1:]) + '\\n')\n"
            "if os.environ.get('TF_RESOLVE_FAIL' if sys.argv[1] == 'resolve' else 'TF_FAIL'): sys.exit(1)\n"
            "if sys.argv[1:3] == ['report', 'close']: print('tf report: pass (fake)')\n"
            "if sys.argv[1] == 'resolve':\n"
            "    open(sys.argv[sys.argv.index('--out') + 1], 'w').write('{\"schema\": 1, \"cases\": []}\\n')\n"
            "    print('resolved -> ' + sys.argv[sys.argv.index('--out') + 1] + ': 0 case-contexts (none)')\n")
        project.e2e_runner = "setup"
        project.process_env["PROJECT_E2E_FRAMEWORK_DIRECTORY"] = str(framework)
        return framework

    def tf_calls(self, command=None):
        """The fake tf's calls, oldest first; with `command` only those of that tf command (report, resolve)."""
        path = self.root / "tf.log"
        lines = path.read_text().splitlines() if path.exists() else []
        return [line for line in lines if command is None or line.split(" ", 1)[0] == command]

    def test_setups_runner_runs_only_through_the_shared_framework(self):
        local, _ = self.project()
        test, calls = self.project("test", command="sh /e2e/config/run-e2e.sh --server-ops-session")
        self.framework(local, contract=False)
        self.framework(test, contract=False)
        commands = []
        with patch("project_testing.test_project", lambda given: test), \
                patch("subprocess.run", lambda command, **options: commands.append(command) or SimpleNamespace(returncode=0)):
            for keywords in ({}, {"url": "https://stage.example.com/"}):
                with self.subTest(**keywords), self.assertRaisesRegex(
                        ValueError, r"this project has no tests/test-framework \(git submodule update --init "
                                    r"tests/test-framework\); setup runs e2e only through the shared test framework"):
                    project_e2e.run(local, **keywords)
        self.assertEqual((calls, commands), ([], []), "refused before Docker")
        framework = self.framework(local)
        with patch("subprocess.run", lambda command, **options: commands.append(command) or SimpleNamespace(returncode=0)):
            project_e2e.run(local, url="https://stage.example.com/", run_env="AUTOTEST_MAIL_CHECK_URL=https://x.example/{project}")
        docker = commands[-1]
        self.assertIn(f"{framework}:/e2e/framework:ro", docker)
        self.assertIn(f"{self.root / 'app/.generated/e2e/manifest'}:/e2e/manifest:ro", docker, "url= runs get the manifest too")
        self.assertIn("AUTOTEST_MAIL_CHECK_URL=https://x.example/{project}", docker)
        self.assertFalse([item for item in docker if "framework-modules" in item], "the project installs what it requires")
        plain, _ = self.project()
        commands.clear()
        with patch("subprocess.run", lambda command, **options: commands.append(command) or SimpleNamespace(returncode=0)):
            project_e2e.run(plain, url="https://stage.example.com/")
        self.assertFalse([item for item in commands[-1] if "/e2e/framework" in item], "a project's own runner: no framework")
        self.assertFalse([item for item in commands[-1] if "/e2e/manifest" in item], "... and no manifest")

    def test_every_run_of_setups_runner_stages_the_manifest_for_the_kit(self):
        """test-framework-v2: tests/project.json, as project_manifest reads it, staged in .generated/e2e/manifest before
        the container starts (run-e2e.sh copies it to <work>/project.json); replaced on every run, removed when the
        project has none; an invalid manifest or a link stops the run before Docker."""
        local, _ = self.project()
        test, calls = self.project("test", command="sh /e2e/config/run-e2e.sh --server-ops-session")
        self.framework(test)
        manifest = self.root / "app/tests/project.json"
        staged = self.root / "app/.generated/e2e/manifest/project.json"
        seen = []
        test.run = lambda args, profiles=None: (calls.append(args),
                                                seen.append(staged.read_bytes() if staged.exists() else None))
        with patch("project_testing.test_project", lambda given: test):
            text = b'{"schema": 1, "seeds": ["core"], "effectiveVersions": {}}\n'
            manifest.write_bytes(text)
            project_e2e.run(local)
            self.assertEqual(seen[-1], text, "byte for byte, before the container starts (the kit reads keys setup does not)")
            self.assertEqual(oct(staged.stat().st_mode & 0o777), "0o644")
            manifest.write_bytes(b'{"schema": 1}\n')
            project_e2e.run(local)
            self.assertEqual(seen[-1], b'{"schema": 1}\n', "replaced on every run")
            manifest.unlink()
            project_e2e.run(local)
            self.assertEqual(seen[-1], None, "no manifest: nothing staged (the kit then takes nothing shared)")
            self.assertTrue(staged.parent.is_dir(), "the mount source exists even then")
            self.assertEqual([name for name in os.listdir(staged.parent)], [], "no temporary file left behind")
            count = len(calls)
            for content, message in (('{"schema": 2}', '"schema" must be 1'), ('{oops', "is not valid JSON"),
                                     ('{"schema": 1, "seeds": ["../x"]}', "is not a module name")):
                manifest.write_text(content)
                with self.subTest(content=content), self.assertRaisesRegex(ValueError, message):
                    project_e2e.run(local)
            manifest.unlink()
            (self.root / "elsewhere.json").write_text('{"schema": 1}')
            manifest.symlink_to(self.root / "elsewhere.json")
            with self.assertRaisesRegex(ValueError, "must not be a link"):
                project_e2e.run(local)
            self.assertEqual(len(calls), count, "refused before Docker")
        plain, plain_calls = self.project("test")
        manifest.unlink()
        manifest.write_text('{"schema": 1}')
        shutil.rmtree(staged.parent)
        with patch("project_testing.test_project", lambda given: plain):
            project_e2e.run(local)
        self.assertEqual(len(plain_calls), 1)
        self.assertFalse(staged.parent.exists(), "a project's own runner: nothing staged")

    def test_interrupted_developer_inbox_cannot_supply_a_new_attempt(self):
        report = self.root / 'report'
        inbox = report / 'inbox/e2e'
        inbox.mkdir(parents=True)
        (report / 'report.json').write_text('{"run": {"commits": {}}}')
        (inbox / '2.json').write_text('stale')
        run = project_e2e.RunReport(Path('tf'), report, 'demo', 'demo', add=True)
        with patch.object(run, 'require') as begin:
            run.begin()
        begin.assert_called_once_with('add', '--kind', 'e2e', '--begin')
        self.assertFalse(inbox.exists())
        self.assertEqual(next(inbox.parent.glob('interrupted-*/2.json')).read_text(), 'stale')

    def test_a_developer_run_gets_the_unified_report_on_the_host(self):
        local, _ = self.project()
        test, calls = self.project("test", command="sh /e2e/config/run-e2e.sh --server-ops-session")
        self.framework(test)
        run_id = "0123456789abcdef0123456789abcdef"
        developer = f"sh /e2e/config/run-e2e.sh --run-id {run_id} --owner 1000:1000"
        report = self.root / "data/playwright/report"
        with patch("project_testing.test_project", lambda given: test):
            project_e2e.run(local)
            self.assertEqual(self.tf_calls("report"), [], "a session's run (no --run-id): setup-server reads its own reports")

            def failing(args, profiles=None):
                calls.append((args, profiles))
                self.assertEqual(len(self.tf_calls("report")), 1, "the report is made before the container runs")
                raise subprocess.CalledProcessError(3, "docker compose run")
            test.run = failing
            with self.assertRaises(subprocess.CalledProcessError) as raised:
                project_e2e.run(local, command=developer)
            self.assertEqual(raised.exception.returncode, 3, "the run's own exit code")
            self.assertEqual(self.tf_calls("report"), [
                f"report init --dir {report} --run {run_id} --project alpha --target test --kinds e2e --force",
                f"report add --dir {report} --kind e2e --end --exit-code 3",
                f"report close --dir {report}"])
            (self.root / "tf.log").unlink()
            (report / "inbox/e2e").mkdir(parents=True)
            test.run = lambda args, profiles=None: calls.append((args, profiles))
            project_e2e.run(local, command=developer)
            self.assertEqual(self.tf_calls("report")[1],
                             f"report add --dir {report} --kind e2e --format playwright-inbox {report}/inbox/e2e --end --exit-code 0")
            self.assertEqual(calls[-1][0][-4:], ["--run-id", run_id, "--owner", "1000:1000"], "the command itself unchanged")
            with patch.dict(os.environ, {"TF_FAIL": "1"}):
                with self.assertRaisesRegex(ValueError, 'tf report init failed'):
                    project_e2e.run(local, command=developer)

    def test_a_developer_run_resolves_the_shared_suites_on_the_host_first(self):
        """test-framework-v3: before the container of a developer's run, the framework's tf resolve on the host, with the
        facts make autotest-prepare left in data/playwright; its output replaces data/playwright/resolved.json (0600),
        which run-e2e.sh copies into the work copy as TF_RESOLVED. An unprepared session resolves nothing; a failing tf resolve
        stops the run before Docker."""
        local, _ = self.project()
        test, calls = self.project("test", command="sh /e2e/config/run-e2e.sh --server-ops-session")
        self.framework(test)
        developer = "sh /e2e/config/run-e2e.sh --run-id 0123456789abcdef0123456789abcdef --owner 1000:1000"
        data = self.root / "data/playwright"
        resolved = data / "resolved.json"
        seen = []
        test.run = lambda args, profiles=None: (calls.append(args), seen.append(resolved.read_text() if resolved.exists() else None))
        with patch("project_testing.test_project", lambda given: test):
            project_e2e.run(local)
            self.assertEqual(self.tf_calls("resolve"), [], "a session's run: no resolution")
            project_e2e.run(local, command=developer)
            [call] = self.tf_calls("resolve")
            self.assertRegex(call, rf"^resolve --project {self.root / 'app'} --facts {data / 'facts.json'} --out {data}/\.resolved\.json\.\w+$")
            self.assertEqual(seen[-1], '{"schema": 1, "cases": []}\n', "resolved before the container starts")
            self.assertEqual(oct(resolved.stat().st_mode & 0o777), "0o600")
            self.assertEqual([name for name in os.listdir(data) if "resolved" in name], ["resolved.json"], "no temporary file left behind")
            count = len(calls)
            with patch.dict(os.environ, {"TF_RESOLVE_FAIL": "1"}), self.assertRaisesRegex(ValueError, r"tf resolve failed \(exit 1\)"):
                project_e2e.run(local, command=developer)
            self.assertEqual(len(calls), count, "refused before Docker")
            self.assertEqual([name for name in os.listdir(data) if "resolved" in name], ["resolved.json"], "no temporary file left behind")

    def test_a_developer_runs_grant_gets_its_time_again_right_before_the_container(self):
        """make autotest-e2e writes the run's one-time grant before make e2e; run-e2e.sh accepts it only up to 120 s old,
        and tf resolve alone can take longer on a loaded machine. make e2e writes its creation time again right before
        the container starts: the same run and attestation; a grant that is not there, not exactly its three lines, of
        another run or a link is left as it is (nothing created), and a session's run touches none."""
        local, _ = self.project()
        test, calls = self.project("test", command="sh /e2e/config/run-e2e.sh --server-ops-session")
        self.framework(test)
        run_id = "0123456789abcdef0123456789abcdef"
        developer = f"sh /e2e/config/run-e2e.sh --run-id {run_id} --owner 1000:1000"
        grants = project_e2e.tests_directory(test) / ".autotest-run"
        grants.mkdir(parents=True, exist_ok=True)
        grant = grants / run_id
        sha = "ab" * 32
        seen = []
        test.run = lambda args, profiles=None: (calls.append(args), seen.append(grant.read_text() if grant.exists() else None))
        with patch("project_testing.test_project", lambda given: test):
            grant.write_text(f"run {run_id}\ncreated 1000\nattestation {sha}\n")
            before = int(__import__("time").time())
            project_e2e.run(local, command=developer)
            run, created, attestation = seen[-1].splitlines()
            self.assertEqual((run, attestation), (f"run {run_id}", f"attestation {sha}"))
            self.assertGreaterEqual(int(created.split()[1]), before, "its time is the container's start, not autotest-e2e's")
            self.assertEqual(sorted(os.listdir(grants)), [run_id], "no temporary file left behind")
            for content in (f"run {'f' * 32}\ncreated 1000\nattestation {sha}\n",       # another run's
                            f"run {run_id}\ncreated 1000\nattestation {sha}\nextra\n",  # not exactly its lines
                            f"run {run_id}\ncreated soon\nattestation {sha}\n"):
                grant.write_text(content)
                project_e2e.run(local, command=developer)
                self.assertEqual(seen[-1], content, "left as it is")
            grant.unlink()
            project_e2e.run(local, command=developer)
            self.assertIsNone(seen[-1], "a missing grant is not created (run-e2e.sh refuses the run)")
            target = grants / "elsewhere"
            target.write_text(f"run {run_id}\ncreated 1000\nattestation {sha}\n")
            grant.symlink_to(target)
            project_e2e.run(local, command=developer)
            self.assertEqual(target.read_text(), f"run {run_id}\ncreated 1000\nattestation {sha}\n", "a link is not followed")
            grant.unlink(); target.unlink()
            grant.write_text(f"run {run_id}\ncreated 1000\nattestation {sha}\n")
            project_e2e.run(local)
            self.assertEqual(grant.read_text(), f"run {run_id}\ncreated 1000\nattestation {sha}\n", "a session's run touches none")

    def test_report_add_adds_the_run_to_the_existing_report(self):
        local, _ = self.project()
        test, calls = self.project("test", command="sh /e2e/config/run-e2e.sh --server-ops-session")
        framework = self.framework(test)
        run_id = "0123456789abcdef0123456789abcdef"
        developer = f"sh /e2e/config/run-e2e.sh --run-id {run_id} --owner 1000:1000"
        report = self.root / "data/playwright/report"
        with patch("project_testing.test_project", lambda given: test):
            with self.assertRaisesRegex(ValueError, r"report=add: no report to add to .*without report=add first"):
                project_e2e.run(local, command=developer, report="add")
            self.assertEqual((calls, self.tf_calls()), ([], []), "refused before Docker and before tf")
            (report / "inbox/e2e").mkdir(parents=True)
            (report / "report.json").write_text("{}")
            project_e2e.run(local, command=developer, report="add")
            self.assertEqual(self.tf_calls("report"), [
                f"report add --dir {report} --kind e2e --begin",
                f"report add --dir {report} --kind e2e --format playwright-inbox {report}/inbox/e2e --end --exit-code 0",
                f"report close --dir {report}"], "no init: the run is the kind's next pass in the same report")
            self.assertEqual(len(calls), 1)
            for keywords, message in (({"command": developer, "report": "old"}, "is not one of add, new"),
                                      ({"report": "add"}, "make autotest-e2e report=add"),
                                      ({"command": developer, "report": "add", "url": "https://stage.example.com/"}, "not with url=")):
                with self.subTest(**keywords), self.assertRaisesRegex(ValueError, message):
                    project_e2e.run(local, **keywords)
            contract = json.loads((framework / "runner/contract.json").read_text())
            del contract["report"]["rerun"]
            (framework / "runner/contract.json").write_text(json.dumps(contract))
            with self.assertRaisesRegex(ValueError, r"does not keep the earlier results of a re-run .*report\.rerun"):
                project_e2e.run(local, command=developer, report="add")
            self.assertEqual(len(calls), 1, "every refusal comes before Docker")
            project_e2e.run(local, command=developer)  # without report=add: a new report, as before
            self.assertEqual(self.tf_calls("report")[3],
                             f"report init --dir {report} --run {run_id} --project alpha --target test --kinds e2e --force")

    def session(self, test):
        """test as a Server OPS test session's ENV=test: its own specs, shop code and trusted framework copy outside
        the tree (setup-server's data directories), a stack named after the session."""
        content = self.root / "content"
        found = {name: content / name for name in ("tests", "config", "public", "framework")}
        for path in found.values():
            path.mkdir(parents=True, exist_ok=True)
        test.session = {"tests": found["tests"], "config": found["config"], "app": found["public"],
                        "framework": found["framework"]}
        test.name = "alpha-1234-test"
        test.render = lambda: None
        (self.root / "app/env").mkdir(parents=True, exist_ok=True)
        return found

    def prepare_state(self, test, attestation="network n 1\nphp-fpm b 6 172.30.0.4\n"):
        """What make autotest-prepare leaves in a session: .generated/test/autotest (host-only)."""
        state = self.root / "app/.generated/test/autotest"
        state.mkdir(parents=True, exist_ok=True)
        (state / "autotest.env").write_text("FO_PASSWORD=x\n")
        (state / "facts.json").write_text("{}\n")
        (state / "stack.attest").write_text(attestation)
        return state

    def test_projects_become_one_playwright_project_argument_each(self):
        local, _ = self.project()
        test, calls = self.project("test")
        with patch("project_testing.test_project", lambda given: test):
            project_e2e.run(local, projects="candidate project project-alone", grep="@x")
            self.assertEqual(calls[-1][0][-4:], ["--grep=@x", "--project=candidate", "--project=project",
                                                 "--project=project-alone"])
            for projects, message in (("Candidate", "not a Playwright project name"), ("a a", "named twice"),
                                      ("--x", "not a Playwright project name"), (" ".join(f"p{i}" for i in range(13)), "at most 12")):
                with self.subTest(projects=projects), self.assertRaisesRegex(ValueError, message):
                    project_e2e.run(local, projects=projects)
        self.assertEqual(len(calls), 1, "refused before Docker")

    def test_a_prestashop_test_run_clears_the_shops_rate_limit_counters_first(self):
        local, _ = self.project()
        test, calls = self.project("test")
        test.settings["PROFILE"] = "prestashop"
        test.capture = lambda args, profiles=None: calls.append(("capture", args)) or \
            "/var/www/html/var/cache/prod/ratelimit\n"
        output = io.StringIO()
        with patch("project_testing.test_project", lambda given: test), contextlib.redirect_stdout(output):
            project_e2e.run(local)
        self.assertEqual(calls[0], ("capture", ["exec", "-T", "php-fpm", "sh", "-c", project_e2e.CLEAR_RATE_LIMITS]))
        self.assertEqual(calls[1][0][:2], ["run", "--rm"], "then the run")
        self.assertIn("cleared the shop's rate-limit counters: /var/www/html/var/cache/prod/ratelimit", output.getvalue())
        for part in ("-mindepth 2 -maxdepth 2 -type d -name ratelimit", "var/cache", '[ ! -L "$d" ]'):
            self.assertIn(part, project_e2e.CLEAR_RATE_LIMITS)

    def test_a_failed_clearing_is_said_and_the_run_goes_on(self):
        local, _ = self.project()
        test, calls = self.project("test")
        test.settings["PROFILE"] = "prestashop"

        def refuse(args, profiles=None):
            raise ValueError("Compose exec failed (exit 1)")
        test.capture = refuse
        output = io.StringIO()
        with patch("project_testing.test_project", lambda given: test), contextlib.redirect_stdout(output):
            project_e2e.run(local)
        self.assertIn("could not be cleared (Compose exec failed (exit 1)); the run goes on", output.getvalue())
        self.assertEqual(len(calls), 1, "the run still starts")

    def test_a_generic_profile_touches_no_shop_cache(self):
        local, _ = self.project()
        test, calls = self.project("test")
        test.capture = lambda args, profiles=None: self.fail("a generic profile reads no PrestaShop path")
        with patch("project_testing.test_project", lambda given: test):
            project_e2e.run(local)
        self.assertEqual([call for call in calls if call[0] == "capture"], [])

    def test_a_shard_becomes_playwrights_shard_argument(self):
        local, _ = self.project()
        test, calls = self.project("test")
        with patch("project_testing.test_project", lambda given: test):
            project_e2e.run(local, projects="candidate", shard="2/4", grep="@x")
            self.assertEqual(calls[-1][0][-3:], ["--grep=@x", "--project=candidate", "--shard=2/4"])
            for shard in ("0/4", "5/4", "1/65", "2", "1/4x", "-1/4", "1/ 4", "1/4 --workers=8"):
                with self.subTest(shard=shard), self.assertRaisesRegex(ValueError, "is not i/N with 1 <= i <= N <= 64"):
                    project_e2e.run(local, shard=shard)
        self.assertEqual(len(calls), 1, "refused before Docker")
        self.assertEqual(project_e2e.shard_options("64/64"), ["--shard=64/64"])
        self.assertEqual(project_e2e.shard_options(None), [])

    def test_unprepared_session_passes_a_validated_custom_prefix(self):
        local, _ = self.project(command="sh /e2e/config/run-e2e.sh --server-ops-session")
        test, calls = self.project("test", command="sh /e2e/config/run-e2e.sh --server-ops-session")
        self.framework(test)
        self.session(test)
        test.settings["PS_DATABASE_PREFIX"] = "demo_"
        with patch("project_testing.test_project", lambda given: test):
            project_e2e.run(local)
            self.assertIn("AUTOTEST_DB_PREFIX=demo_", calls[-1][0])
            test.settings["PS_DATABASE_PREFIX"] = "invalid prefix"
            with self.assertRaisesRegex(ValueError, "database prefix"):
                project_e2e.run(local)

    def test_a_sessions_run_without_the_new_arguments_is_todays_run(self):
        """No make autotest-prepare in the session and no report=: no resolution, no report, no prepared mount."""
        local, _ = self.project(command="sh /e2e/config/run-e2e.sh --server-ops-session")
        test, calls = self.project("test", command="sh /e2e/config/run-e2e.sh --server-ops-session")
        self.framework(test)
        self.session(test)
        with patch("project_testing.test_project", lambda given: test), \
                patch("project_autotest.running_playwright", lambda project: []):
            project_e2e.run(local, json_report=True)
        self.assertEqual(self.tf_calls(), [])
        self.assertEqual(calls, [(["run", "--rm", "--entrypoint", "sh",
                                   "--env", "PLAYWRIGHT_JSON_OUTPUT_FILE=/e2e/data/report.json",
                                   "--env", "PLAYWRIGHT_HTML_OUTPUT_DIR=/e2e/data/report", "--env", "PLAYWRIGHT_HTML_OPEN=never",
                                   "playwright", "/e2e/config/run-e2e.sh", "--server-ops-session",
                                   "--reporter=list,html,json"], "playwright")])

    def test_a_prepared_sessions_run_resolves_reports_and_mounts_the_prepared_state(self):
        """session-autotest-v1: after make autotest-prepare in a session, make e2e checks the containers it proved,
        resolves the shared suites with the trusted framework on the session's project view, mounts the state read-only
        at /e2e/prepared, and with report=new|add keeps the unified report in data/playwright/report (Playwright's HTML
        report moves to html-report/)."""
        local, _ = self.project(command="sh /e2e/config/run-e2e.sh --server-ops-session")
        test, calls = self.project("test", command="sh /e2e/config/run-e2e.sh --server-ops-session")
        found = self.session(test)
        framework = self.framework(test)
        test.session["framework"] = framework
        state = self.prepare_state(test)
        report = self.root / "data/playwright/report"
        attestation = ["network n 1\nphp-fpm b 6 172.30.0.4\n"]
        with patch("project_testing.test_project", lambda given: test), \
                patch("project_autotest.running_playwright", lambda project: []), \
                patch("project_autotest.current_attestation", lambda project: attestation[0]):
            project_e2e.run(local, json_report=True, report="new", projects="candidate")
            [resolve] = self.tf_calls("resolve")
            view = self.root / "app/.generated/test/autotest/project"
            self.assertRegex(resolve, rf"^resolve --project {view} --facts {state / 'facts.json'} --out {state}/\.resolved\.json\.\w+$")
            self.assertEqual(os.readlink(view / "tests/playwright"), str(found["tests"]), "the session's specs")
            self.assertEqual(os.readlink(view / "public"), str(found["public"]), "the session's shop code, not ENV=test's copy")
            self.assertTrue((state / "resolved.json").is_file())
            self.assertRegex(self.tf_calls("report")[0],
                             rf"^report init --dir {report} --run [0-9a-f]{{32}} --project alpha --target test --kinds e2e --force$")
            args = calls[-1][0]
            self.assertIn(f"{state}:/e2e/prepared:ro", args)
            self.assertIn("AUTOTEST_SESSION_REPORT=1", args)
            self.assertIn("PLAYWRIGHT_HTML_OUTPUT_DIR=/e2e/data/html-report", args, "the HTML reporter empties its directory")
            self.assertEqual(args[-2:], ["--project=candidate", "--reporter=list,html,json"])
            report.mkdir(parents=True, exist_ok=True)
            (report / "report.json").write_text("{}")
            project_e2e.run(local, report="add")
            self.assertEqual(self.tf_calls("report")[3], f"report add --dir {report} --kind e2e --begin")
            count = len(calls)
            attestation[0] = "network n 1\nphp-fpm e 6 172.30.0.9\n"
            with self.assertRaisesRegex(ValueError, "containers changed since make autotest-prepare"):
                project_e2e.run(local, report="add")
            self.assertEqual(len(calls), count, "refused before Docker")
            with patch("project_autotest.running_playwright", lambda project: ["abc"]), \
                    self.assertRaisesRegex(ValueError, "a Playwright container of this session still runs"):
                project_e2e.run(local)
            self.assertEqual(len(calls), count)

    def test_a_sessions_data_directory_loses_the_links_a_run_left_before_the_host_uses_it(self):
        local, _ = self.project(command="sh /e2e/config/run-e2e.sh --server-ops-session")
        test, calls = self.project("test", command="sh /e2e/config/run-e2e.sh --server-ops-session")
        self.session(test)
        framework = self.framework(test)
        test.session["framework"] = framework
        data = self.root / "data/playwright"
        (data / "report/inbox/e2e").mkdir(parents=True)
        secret = self.root / "secret.txt"
        secret.write_text("host secret")
        (data / "report/inbox/e2e/case.json").symlink_to(secret)
        (data / "report/index.html").symlink_to(self.root / "elsewhere.html")
        os.mkfifo(data / "report/fifo")

        def planting(args, profiles=None):
            calls.append(args)
            (data / "mock-unmatched.json").symlink_to(self.root / "written-through-a-link.json")
        test.run = planting
        with patch("project_testing.test_project", lambda given: test), \
                patch("project_autotest.running_playwright", lambda project: []), \
                patch("project_mock.report", lambda project, directory: (directory / "mock-unmatched.json").write_text("[]")):
            project_e2e.run(local, report="new")
        self.assertEqual(sorted(os.listdir(data / "report/inbox/e2e")), [])
        self.assertFalse((data / "report/fifo").exists())
        self.assertFalse((self.root / "elsewhere.html").exists() or (self.root / "written-through-a-link.json").exists(),
                         "nothing written through a link the run planted")
        self.assertEqual(secret.read_text(), "host secret")
        self.assertFalse((data / "mock-unmatched.json").is_symlink())

    def test_framework_content_replaces_the_spec_directories_and_keeps_the_trusted_runner(self):
        local, _ = self.project()
        test, calls = self.project("test", command="sh /e2e/config/run-e2e.sh --server-ops-session")
        framework = self.framework(test)
        (framework / "modules/old").mkdir(parents=True)
        (framework / "modules/old/suite.json").write_text("{}")
        (framework / "core/a").mkdir(parents=True)
        (framework / "core/a/a.spec.ts").write_text("trusted core")
        (framework / "kit").mkdir()
        (framework / "kit/playwright.config.ts").write_text("trusted kit")
        (framework / "node_modules/x").mkdir(parents=True)
        content = self.root / "falsify"
        (content / "modules/m1").mkdir(parents=True)
        (content / "modules/m1/m1.spec.ts").write_text("mutated")
        (content / "archetypes").mkdir()
        (content / "archetypes/gateway.ts").write_text("helper")
        developer = "sh /e2e/config/run-e2e.sh --run-id 0123456789abcdef0123456789abcdef --owner 1000:1000"
        with patch("project_testing.test_project", lambda given: test):
            project_e2e.run(local, command=developer, framework_content=str(content))
            view = self.root / "app/.generated/e2e/framework-view"
            self.assertEqual(test.process_env["PROJECT_E2E_FRAMEWORK_DIRECTORY"], str(view), "the run mounts the view")
            self.assertEqual((view / "modules/m1/m1.spec.ts").read_text(), "mutated")
            self.assertEqual((view / "archetypes/gateway.ts").read_text(), "helper")
            self.assertFalse((view / "modules/old").exists(), "modules/ is the content's as a whole")
            self.assertEqual((view / "core/a/a.spec.ts").read_text(), "trusted core", "core/ not in the content: trusted")
            self.assertEqual((view / "runner/tf").read_bytes(), (framework / "runner/tf").read_bytes())
            self.assertEqual((view / "kit/playwright.config.ts").read_text(), "trusted kit")
            self.assertFalse((view / "node_modules").exists())
            self.assertRegex(self.tf_calls("resolve")[0], rf"^resolve --project {self.root / 'app'} ",
                             "the view's tf (a copy of the trusted one) resolves")
            count = len(calls)
            (content / "modules/m1/link.ts").symlink_to("/etc/passwd")
            with self.assertRaisesRegex(ValueError, "modules/m1/link.ts is not a regular file or directory"):
                project_e2e.run(local, command=developer, framework_content=str(content))
            (content / "modules/m1/link.ts").unlink()
            (content / "runner").mkdir()
            with self.assertRaisesRegex(ValueError, "'runner' is not one of the framework's spec directories"):
                project_e2e.run(local, command=developer, framework_content=str(content))
            for given in ("relative/dir", str(self.root / "missing")):
                with self.subTest(given=given), self.assertRaisesRegex(ValueError, "an existing absolute directory"):
                    project_e2e.run(local, command=developer, framework_content=given)
            with self.assertRaisesRegex(ValueError, "not with url="):
                project_e2e.run(local, url="https://stage.example.com/", framework_content=str(content))
            self.assertEqual(len(calls), count, "every refusal comes before Docker")

    def test_bad_selections_are_refused_before_anything_runs(self):
        local, calls = self.project()
        for keywords in ({"files": "../secret.spec.ts"}, {"files": "-x"}, {"files": "/etc/passwd"}, {"grep": "a\nb"},
                         {"grep": "x" * 1001}, {"states": "guest=relative.json"}, {"states": "Admin=/a.json"},
                         {"states": "guest=/a.json guest=/b.json"}, {"name": "Bad Name"}, {"data": "/tmp/x"}):
            with self.subTest(keywords=keywords), self.assertRaises(ValueError):
                project_e2e.run(local, **keywords)
        self.assertEqual(calls, [])

    def test_url_runs_the_image_on_the_bridge_network_with_the_real_address(self):
        local, _ = self.project()
        commands = []

        def fake(command, **options):
            commands.append(command)
            return SimpleNamespace(returncode=0, stdout=b"")
        with patch("subprocess.run", fake):
            project_e2e.run(local, url="https://stage.example.com/", grep="@stage", data=str(self.root / "run-1"), json_report=True,
                            name="alpha-run-1")
        docker = commands[-1]
        self.assertEqual(docker[:6], ["docker", "run", "--rm", "--network", "bridge", "--user"])
        self.assertIn("BASE_URL=https://stage.example.com", docker)
        self.assertIn(f"{self.root / 'app/tests/playwright'}:/e2e/tests:ro", docker)
        self.assertIn(f"{self.root / 'app/config/playwright'}:/e2e/config:ro", docker)
        self.assertIn(f"{self.root / 'run-1'}:/e2e/data", docker)
        self.assertEqual(docker[docker.index("playwright-1.61.1-abc"):],
                         ["playwright-1.61.1-abc", "playwright", "test", "--config=/e2e/config/playwright.config.cjs",
                          "--grep=@stage", "--reporter=list,html,json"])
        # One worker by default outside ENV=test: the container is sized for it (project_policy.playwright_resources).
        memory, cpus = playwright_resources(1)
        for option in (["--memory", memory], ["--memory-swap", memory], ["--cpus", cpus], ["--pids-limit", "1024"],
                       ["--cap-drop", "ALL"], ["--security-opt", "no-new-privileges:true"]):
            self.assertIn(option, [docker[index:index + 2] for index in range(len(docker))], option)
        self.assertNotIn("0", docker[docker.index("--user") + 1].split(":"), "never root")
        self.assertIn(f"{self.root / 'app/.generated/e2e/node_modules'}:/e2e/tests/node_modules:ro", docker)
        def sized(project, overrides):
            # what Project(..., run_overrides=) resolves: the policy with the run's own values over the settings
            values = resolve_policy(dict(overrides), project.environment)
            return SimpleNamespace(**{**vars(project), "settings": {**project.settings, "PLAYWRIGHT_MEMORY": values["PLAYWRIGHT_MEMORY"],
                                                                    "PLAYWRIGHT_CPUS": values["PLAYWRIGHT_CPUS"]}})
        with patch("subprocess.run", fake), patch("project_e2e.sized", sized):
            project_e2e.run(local, url="https://stage.example.com/", memory="3072m", run_env="AUTOTEST_WORKERS=3")
        docker = commands[-1]
        self.assertIn(["--memory", "3072m"], [docker[index:index + 2] for index in range(len(docker))], "the run's own limit")
        self.assertIn(["--cpus", playwright_resources(3)[1]], [docker[index:index + 2] for index in range(len(docker))],
                      "the CPUs follow the run's workers")
        self.assertIn(["--env", "AUTOTEST_WORKERS=3"], [docker[index:index + 2] for index in range(len(docker))])
        with patch("subprocess.run", fake), patch("project_e2e.sized", sized):
            project_e2e.run(local, url="https://stage.example.com/", run_env="AUTOTEST_WORKERS=2")
        self.assertIn(["--memory", playwright_resources(2)[0]], [commands[-1][index:index + 2] for index in range(len(commands[-1]))],
                      "without memory= the container is sized for the run's workers")
        test, _ = self.project("test")
        for url in ("ftp://x", "https://x/ y", "https://user@x/"):
            with self.subTest(url=url), self.assertRaisesRegex(ValueError, "url"):
                project_e2e.run(local, url=url)
        with self.assertRaisesRegex(ValueError, "ENV=test has its own"):
            project_e2e.run(test, url="https://x")

    def test_install_runs_npm_ci_once_per_install_files_outside_the_specs(self):
        local, calls = self.project()
        tests = self.root / "app/tests/playwright"
        target = self.root / "app/.generated/e2e"
        self.assertFalse(project_e2e.install(local), "no package.json: nothing to do")
        (tests / "package.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "package-lock.json is missing"):
            project_e2e.install(local)
        (tests / "package-lock.json").write_text('{"lockfileVersion": 3}')

        def npm_ci(args, **keywords):
            if args[:2] == ["docker", "run"]:
                calls.append(args)
                for package in ("ms", "@playwright/test", "playwright", "playwright-core"):
                    (target / "node_modules" / package).mkdir(parents=True, exist_ok=True)
            return SimpleNamespace(returncode=0, stdout=b"")
        installer = patch("subprocess.run", npm_ci)
        installer.start()
        self.addCleanup(installer.stop)
        self.assertTrue(project_e2e.install(local))
        args = calls[0]
        self.assertEqual(args[-5:], ["playwright-1.61.1-abc", "ci", "--no-audit", "--no-fund", "--ignore-scripts"])
        for option in (["--cap-drop", "ALL"], ["--read-only"], ["--pids-limit", "1024"], ["--memory", playwright_resources(1)[0]]):
            self.assertIn(option, [args[index:index + len(option)] for index in range(len(args))], option)
        self.assertNotIn("compose", args, "a one-off container: no Compose project, no network left behind")
        (tests / "package-lock.json").write_text('{"lockfileVersion": 3, "named": 1}')
        self.assertTrue(project_e2e.install(local, container="run-0123456789ab"))
        named = calls[-1]
        self.assertIn(["--name", "run-0123456789ab", "--label", "setup.owner=run-0123456789ab"],
                      [named[index:index + 4] for index in range(len(named))], "its owner can find and stop it")
        calls.pop()
        (tests / "package-lock.json").write_text('{"lockfileVersion": 3}')
        self.assertTrue(project_e2e.install(local))
        calls.pop()
        self.assertIn(f"{target}:/e2e/install", args)
        self.assertNotIn(f"{tests}:/e2e/install", args, "the specs are never written")
        self.assertEqual(sorted(path.name for path in (target / "node_modules").iterdir()), ["@playwright", "ms"])
        self.assertEqual((target / "package-lock.json").read_text(), '{"lockfileVersion": 3}')
        self.assertEqual(list((tests / "node_modules").iterdir()), [], "only the empty mount point, made as this account")
        self.assertFalse(project_e2e.install(local), "the same install files: cached")
        for change in (lambda: (tests / "package-lock.json").write_text('{"lockfileVersion": 3, "x": 1}'),
                       lambda: (tests / "package.json").write_text('{"dependencies": {}}'),
                       lambda: (tests / ".npmrc").write_text("registry=https://registry.example/\n")):
            change()
            self.assertTrue(project_e2e.install(local), "each install file is part of the cache key")
        self.assertEqual(len(calls), 4)
        self.assertEqual((target / ".npmrc").read_text(), "registry=https://registry.example/\n")
        (tests / "package.json").unlink()
        self.assertFalse(project_e2e.install(local))
        self.assertEqual(list((target / "node_modules").iterdir()), [], "no manifest: no modules of an earlier commit")
        self.assertFalse((target / ".setup-e2e-install").exists())
        (tests / "package.json").write_text('{"dependencies": {}}')
        self.assertTrue(project_e2e.install(local), "and the next manifest installs again")
        test, _ = self.project("test")
        with self.assertRaisesRegex(ValueError, "ENV=local"):
            project_e2e.install(test)

    def test_install_refuses_symlinked_install_files_and_marker(self):
        local, calls = self.project()
        tests = self.root / "app/tests/playwright"
        outside = self.root / "outside.json"
        outside.write_text("{}")
        (tests / "package.json").write_text("{}")
        (tests / "package-lock.json").symlink_to(outside)
        with self.assertRaisesRegex(ValueError, "package-lock.json must be a regular file"):
            project_e2e.install(local)
        (tests / "package-lock.json").unlink()
        (tests / "package-lock.json").write_text("{}")
        target = self.root / "app/.generated/e2e"
        target.mkdir(parents=True)
        (target / ".setup-e2e-install").symlink_to(outside)
        with self.assertRaisesRegex(ValueError, "must be a regular file"):
            project_e2e.install(local)
        self.assertEqual(outside.read_text(), "{}", "nothing written through the symlink")
        (target / ".setup-e2e-install").unlink()
        (target / "node_modules").symlink_to(self.root)
        with self.assertRaisesRegex(ValueError, "symlink"):
            project_e2e.install(local)
        self.assertEqual(calls, [])


class MakeArgumentsTest(unittest.TestCase):
    """make e2e / test-prepare: each value is one --OPTION=VALUE argument, and only a value given on make's command line
    counts (an exported url= or grep= of the caller's shell never reaches the runner)."""

    def make(self, *arguments, environment=None):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            printer = work / "print-arguments"
            printer.write_text("#!/usr/bin/env python3\nimport json, sys\nprint(json.dumps(sys.argv[1:]))\n")
            printer.chmod(0o755)
            (work / "Makefile").write_text(f"PROJECT_DOCKER_DIRECTORY := $(CURDIR)\nSETUP_DIRECTORY := {ROOT}\n"
                                           "include $(SETUP_DIRECTORY)/docker/project.mk\n")
            result = subprocess.run(["make", "-s", "-C", str(work), *arguments, f"PYTHON={printer}"], capture_output=True,
                                    text=True, env={**os.environ, **(environment or {})})
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)[7:]  # after the runner, --docker-directory, --project-directory, --env

    def test_values_are_single_arguments_and_only_from_the_command_line(self):
        self.assertEqual(self.make("e2e", "grep=-foo", "grep_invert=--help", "files=a.spec.ts b.spec.ts", "json=1"),
                         ["e2e", "--grep=-foo", "--grep-invert=--help", "--files=a.spec.ts b.spec.ts", "--json"])
        self.assertEqual(self.make("e2e", environment={"url": "https://live.example", "data": "/tmp", "grep": "x", "json": "1",
                                                       "storage_states": "a=/b.json", "container": "c", "cmd": "sh"}),
                         ["e2e"], "nothing exported reaches make e2e")
        self.assertEqual(self.make("e2e", "cpus=3"), ["e2e", "--cpus=3"])
        self.assertEqual(self.make("e2e", environment={"cpus": "9"}), ["e2e"])
        self.assertEqual(self.make("e2e", "report=add"), ["e2e", "--report=add"])
        self.assertEqual(self.make("e2e", environment={"report": "add"}), ["e2e"], "an exported report= is not given")
        self.assertEqual(self.make("test-prepare", environment={"dump": "/etc/shadow"}), ["test-prepare"])
        self.assertEqual(self.make("test-prepare", "dump=/backups/x.sql"), ["test-prepare", "--dump=/backups/x.sql"])
        self.assertEqual(self.make("test-prepare", "backup=/backups/x.sql.gz", "backup_kind=db"),
                         ["test-prepare", "--from-backup=/backups/x.sql.gz", "--backup-kind=db"])
        self.assertEqual(self.make("test-prepare", environment={"backup_kind": "db"}), ["test-prepare"])


class TestPrepareDumpTest(unittest.TestCase):
    def test_a_dump_replaces_the_data_set(self):
        scratch = ROOT / ".test-work"
        scratch.mkdir(exist_ok=True)
        temporary = tempfile.TemporaryDirectory(dir=scratch)
        self.addCleanup(temporary.cleanup)
        directory = Path(temporary.name)
        dump = directory / "prod.sql.gz"
        dump.write_bytes(b"")
        local = SimpleNamespace(environment="local", directory=directory, root=directory,
                                settings={"PROJECT_NAME": "alpha", "PROFILE": "generic"})
        test = SimpleNamespace(settings={"DATABASE_NAME": "alpha_test", "DOMAIN": "alpha.test.local", "LOCALHOST_PORT_SSL": "3"},
                               run=lambda args: None, directory=Path("/nonexistent"), environment="test")
        planned, events = [], []
        with patch("project_bootstrap.initialize_test", lambda *a, **k: events.append("copy")), \
                patch("project_testing.test_project", lambda project: test), \
                patch("project_images.require_images", lambda project: events.append(("images", project.environment))), \
                patch("database_load.plan_load", lambda project, **keywords: planned.append(keywords) or "plan"), \
                patch("database_load.run_load", lambda project, plan: events.append("load")), \
                patch("project_health.start_project", lambda project, timeout: None), \
                contextlib.redirect_stdout(io.StringIO()):
            project_testing.prepare_tests(local, "dev", dump=str(dump))
            self.assertEqual(events, ["copy", ("images", "test"), "load"], "the first prepare: right after test-init")
            (directory / ".generated/test").mkdir(parents=True, exist_ok=True)
            (directory / ".generated/test/initialized").write_text("")  # test-init has run
            events.clear()
            project_testing.prepare_tests(local, "dev", dump=str(dump))
            self.assertEqual(events, [("images", "test"), "copy", ("images", "test"), "load"],
                             "a missing image stops before the copy, the build step and the database")
            self.assertEqual(json.loads((directory / project_testing.SOURCE_FILE).read_text())["file"], "prod.sql.gz")
            project_testing.prepare_tests(local, "demo")
            self.assertEqual(json.loads((directory / project_testing.SOURCE_FILE).read_text())["name"], "demo")
            local.settings["TEST_ANONYMIZE"] = "contacts"
            for kind in (None, "db-short", "db"):
                plan = SimpleNamespace(anonymise=False)
                with patch("database_load.plan_load", return_value=plan) as load:
                    project_testing.prepare_tests(local, backup=str(dump), backup_kind=kind)
                load.assert_called_once_with(test, dump=str(dump), interactive=False, skip=kind != "db", strict=False)
                self.assertTrue(plan.anonymise)
                source = json.loads((directory / project_testing.SOURCE_FILE).read_text())
                self.assertEqual((source["backup_kind"], source["anonymised"]), (kind or "db-short", "contacts"))
            with self.assertRaisesRegex(ValueError, "requires backup"):
                project_testing.prepare_tests(local, backup_kind="db")
        self.assertEqual(planned, [{"dump": str(dump), "interactive": False, "strict": False}] * 2 + [{"dataset": "demo", "replace": True}])
        with self.assertRaisesRegex(ValueError, "dump= needs"):
            project_testing.prepare_tests(local, "dev", dump="")


class TestTlsTest(unittest.TestCase):
    def test_options_are_read_in_env_test_only(self):
        self.assertEqual(test_host_options(SimpleNamespace(environment="local", settings={"TEST_TLS": "self-signed"})), ("mkcert", True))
        self.assertEqual(test_host_options(SimpleNamespace(environment="test", settings={})), ("mkcert", True))
        self.assertEqual(test_host_options(SimpleNamespace(environment="test", settings={"TEST_TLS": "self-signed",
                                                                                         "TEST_HOST_ROUTE": "off"})), ("self-signed", False))
        for settings in ({"TEST_TLS": "letsencrypt"}, {"TEST_HOST_ROUTE": "no"}):
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                test_host_options(SimpleNamespace(environment="test", settings=settings))

    def test_a_self_signed_certificate_covers_the_test_names(self):
        with tempfile.TemporaryDirectory() as directory:
            certificate, key = Path(directory) / "domain.crt", Path(directory) / "domain.key"
            self_signed_certificate(["alpha.test.local", "*.alpha.test.local"], certificate, key)
            self.assertTrue(certificate_is_valid(certificate, "alpha.test.local"))
            self.assertTrue(certificate_is_valid(certificate, "pma.alpha.test.local"))
            self.assertFalse(certificate_is_valid(certificate, "other.local"))


if __name__ == "__main__":
    unittest.main()
