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
                project_e2e.run(local, command=developer)  # a report that fails changes nothing about the run

    def test_a_developer_run_resolves_the_shared_suites_on_the_host_first(self):
        """test-framework-v3: before the container of a developer's run, the framework's tf resolve on the host, with the
        facts make autotest-prepare left in data/playwright; its output replaces data/playwright/resolved.json (0600),
        which run-e2e.sh copies into the work copy as TF_RESOLVED. A session's run resolves nothing; a failing tf resolve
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
            for keywords, message in (({"command": developer, "report": "new"}, "is not one of add"),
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
        self.assertEqual(self.make("e2e", "report=add"), ["e2e", "--report=add"])
        self.assertEqual(self.make("e2e", environment={"report": "add"}), ["e2e"], "an exported report= is not given")
        self.assertEqual(self.make("test-prepare", environment={"dump": "/etc/shadow"}), ["test-prepare"])
        self.assertEqual(self.make("test-prepare", "dump=/backups/x.sql"), ["test-prepare", "--dump=/backups/x.sql"])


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
        planned = []
        with patch("project_bootstrap.initialize_test", lambda *a, **k: None), \
                patch("project_testing.test_project", lambda project: test), \
                patch("database_load.plan_load", lambda project, **keywords: planned.append(keywords) or "plan"), \
                patch("database_load.run_load", lambda project, plan: None), \
                patch("project_health.start_project", lambda project, timeout: None), \
                contextlib.redirect_stdout(io.StringIO()):
            project_testing.prepare_tests(local, "dev", dump=str(dump))
            self.assertEqual(json.loads((directory / project_testing.SOURCE_FILE).read_text())["file"], "prod.sql.gz")
            project_testing.prepare_tests(local, "demo")
        self.assertEqual(planned, [{"dump": str(dump), "interactive": False}, {"dataset": "demo", "replace": True}])
        self.assertEqual(json.loads((directory / project_testing.SOURCE_FILE).read_text())["name"], "demo")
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
