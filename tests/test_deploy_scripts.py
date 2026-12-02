"""The project's deploy scripts (config/deploy/<phase>/common|<ENV>/NNN-name.sh), what they get (DEPLOY_* and the
project's own pipeline variables) and the rollback to a named deploy (make deploy rollback=1 to=COMMIT)."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "docker"), str(Path(__file__).resolve().parent)]
from fake_database import FakeDatabase
import project_deploy
import project_scripts
from project_deploy import deploy_code, deployed_entry, migrations_after
import test_deploy as base


def git(directory, *args):
    return subprocess.run(["git", "-C", str(directory), *args], check=True, capture_output=True, text=True).stdout.strip()


class ScriptsTest(unittest.TestCase):
    """The directories: what runs for an environment, in which order, and what is refused before a deploy starts."""

    def setUp(self):
        (ROOT / ".test-work").mkdir(exist_ok=True)
        temporary = tempfile.TemporaryDirectory(prefix="scripts-", dir=ROOT / ".test-work")
        self.addCleanup(temporary.cleanup)
        self.app = Path(temporary.name) / "app"
        (self.app / "env").mkdir(parents=True)
        (self.app / "env/common.env").write_text("PROJECT_NAME=shop\nSTAGE_ENVIRONMENTS=demo\n")

    def write(self, relative, text="true\n"):
        path = self.app / "config/deploy" / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def labels(self, phase, environment, files=False):
        notes = []
        scripts = project_scripts.phase_scripts(self.app, phase, environment, files=files, say=notes.append)
        return [script.label for script in scripts], notes

    def test_common_then_the_environment_each_in_file_name_order(self):
        for name in ("after-rsync/common/020-b.sh", "after-rsync/common/010-a.sh", "after-rsync/stage/015-s.sh",
                     "after-rsync/prod/010-p.sh", "after-rsync/demo/010-d.sh", "after-rsync/common/.gitkeep"):
            self.write(name)
        self.assertEqual(self.labels("after-rsync", "stage")[0],
                         ["after-rsync/common/010-a.sh", "after-rsync/common/020-b.sh", "after-rsync/stage/015-s.sh"])
        self.assertEqual(self.labels("after-rsync", "demo")[0][-1], "after-rsync/demo/010-d.sh",
                         "an extra environment has its own group")
        self.assertEqual(self.labels("after-deploy", "stage"), ([], []), "a phase without a directory runs nothing")

    def test_the_legacy_hooks_run_first_with_a_note(self):
        self.write("../deploy/build.sh", "npm run build\n")
        self.write("build/common/010-more.sh")
        labels, notes = self.labels("build", "local")
        self.assertEqual(labels, ["build", "build/common/010-more.sh"])
        self.assertIn("config/deploy/build.sh still runs; move it to config/deploy/build/common/010-build.sh", notes[0])
        scripts = project_scripts.phase_scripts(self.app, "build", "local", say=lambda message: None)
        self.assertEqual((scripts[0].legacy, scripts[0].name), (True, "config/deploy/build.sh"))
        self.write("after-rsync.sh")
        self.write("after-rsync-files.sh")
        self.assertEqual(self.labels("after-rsync", "stage")[0], ["after-rsync"])
        labels, notes = self.labels("after-rsync", "stage", files=True)
        self.assertEqual(labels, ["after-rsync"])
        self.assertEqual(project_scripts.phase_scripts(self.app, "after-rsync", "stage", files=True,
                                                       say=lambda message: None)[0].path.name, "after-rsync-files.sh")
        self.assertTrue(any("runs in a php-fpm container, which this target has not" in note for note in notes))

    def test_unknown_groups_file_names_and_a_scripts_directory_are_refused(self):
        self.write("build/local/010-ok.sh")
        self.write("build/test/010-ok.sh")
        project_scripts.check_all(self.app)
        for name, message in (("after-rsync/local/010-x.sh", "a after-rsync script group is common or an environment"),
                              ("after-deploy/staging/010-x.sh", "staging"),
                              ("after-deploy/common/setup.sh", "files named NNN-name.sh"),
                              ("build/common/010-x.txt", "files named NNN-name.sh")):
            path = self.write(name)
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, message):
                project_scripts.check_all(self.app)
            shutil.rmtree(path.parent)
        self.write("scripts/.gitkeep", "")
        project_scripts.check_all(self.app)
        self.write("scripts/reindex.sh")
        with self.assertRaisesRegex(ValueError, "config/deploy/scripts/ is no longer run.*MEDIA_VERSION=yes"):
            project_scripts.check_all(self.app)

    def test_the_wrapper_exports_the_values_and_lists_the_changes(self):
        script = project_scripts.Script("after-rsync/common/010-x.sh", self.write(
            "after-rsync/common/010-x.sh",
            'echo "$DEPLOY_ENV|$DEPLOY_COMMIT|$DEPLOY_PREVIOUS_COMMIT" > out\ncat "$DEPLOY_CHANGED_FILES" >> out\n'
            'echo "$1" >> out\nfalse\necho never >> out\n'))
        work = self.app / "work"
        work.mkdir()
        text = project_scripts.wrapper(script, {"DEPLOY_ENV": "stage", "DEPLOY_COMMIT": "a b'c", "DEPLOY_PREVIOUS_COMMIT": ""},
                                       {"themes/x/a b.css": "M", "z.js": "A"})
        result = subprocess.run(["sh", "-s"], input=text, cwd=work, text=True, capture_output=True)
        self.assertEqual(result.returncode, 1, "sh -e: the first failing command stops the script")
        self.assertEqual((work / "out").read_text(), "stage|a b'c|\nthemes/x/a b.css\nz.js\n\n")
        self.assertEqual(sorted(os.listdir(work)), ["out"])
        self.assertNotIn("export DEPLOY_CHANGED_FILES", project_scripts.wrapper(script, {}, None))
        script.legacy = True
        self.assertTrue(project_scripts.wrapper(script, {}).rstrip().endswith('sh "$setup_script"'))

    def test_project_variables_are_checked_and_read_from_the_pipeline_files(self):
        self.assertEqual(project_scripts.parse_variables('MEDIA_VERSION=yes CACHE "NOTE=a b" GONE', {"CACHE": "no"}),
                         {"MEDIA_VERSION": "yes", "CACHE": "no", "NOTE": "a b"}, "a bare name the environment lacks is left out")
        for name, value, message in (("media", "x", "cannot be a project variable"), ("REF", "x", "setup's"),
                                     ("DEPLOY_ENV", "x", "DEPLOY_"), ("BITBUCKET_X", "x", "BITBUCKET_"),
                                     ("NOTE", "a\nb", "one line"), ("NOTE", "x" * 1025, "at most 1024")):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, message):
                project_scripts.check_variable(name, value)
        (self.app / "bitbucket-pipelines.yml").write_text(
            "pipelines:\n  custom:\n    deploy-stage:\n      - variables: &variables\n        - name: REF\n"
            "        - name: MEDIA_VERSION\n          default: \"auto\"\n          allowed-values: [\"auto\", \"yes\"]\n"
            "        - name: IMAGES\n      - step:\n          name: x\n    other:\n      - variables:\n"
            "          - name: \"REINDEX\"\n          - name: DEPLOY_X\n")
        workflows = self.app / ".github/workflows"
        workflows.mkdir(parents=True)
        (workflows / "deploy.yml").write_text(
            "on:\n  workflow_dispatch:\n    inputs:\n      environment:\n        type: choice\n      ref:\n"
            "        type: string\n      media-version:\n        description: x\n        default: auto\n"
            "jobs:\n  deploy:\n    steps:\n      - name: x\n        with:\n          inputs: nothing\n")
        self.assertEqual(project_scripts.declared_variables(self.app), ["MEDIA_VERSION", "REINDEX"])

    def test_the_script_environment_names_the_previous_deploy(self):
        values = project_scripts.script_environment("stage", "b" * 40, {"commit": "a" * 40, "failed": "migrations",
                                                                        "ps_version": "9.0.2"}, True, "9.1.0",
                                                    {"MEDIA_VERSION": "yes"})
        self.assertEqual(values, {"MEDIA_VERSION": "yes", "DEPLOY_ENV": "stage", "DEPLOY_COMMIT": "b" * 40,
                                  "DEPLOY_PREVIOUS_COMMIT": "a" * 40, "DEPLOY_PREVIOUS_FAILED": "1", "DEPLOY_ROLLBACK": "1",
                                  "DEPLOY_PS_VERSION": "9.1.0", "DEPLOY_PREVIOUS_PS_VERSION": "9.0.2"})
        first = project_scripts.script_environment("prod", "b" * 40, None, False)
        self.assertEqual((first["DEPLOY_PREVIOUS_COMMIT"], first["DEPLOY_PREVIOUS_FAILED"], first["DEPLOY_ROLLBACK"]),
                         ("", "0", "0"))
        self.assertNotIn("DEPLOY_PS_VERSION", first, "a generic project has no PrestaShop version")


class DeployScriptsTest(unittest.TestCase):
    """make deploy runs every phase where its scripts belong; the container is the target's code tree here."""

    setUp = base.DeployTest.setUp
    commit = base.DeployTest.commit
    deploy = base.DeployTest.deploy

    def write(self, relative, text):
        path = self.root / "app/config/deploy" / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def container(self, fail=None):
        """project.run: a script for exec … sh -s runs in the target's code tree (what php-fpm's working directory is)."""
        def run(args, profiles=None, input=None):
            self.calls.append(args)
            if input is None:
                return
            result = subprocess.run(["sh", "-s"], input=input, cwd=self.target / "app/public", env={"PATH": os.environ["PATH"]})
            if result.returncode:
                raise subprocess.CalledProcessError(result.returncode, args)
        self.project.run = run

    def log(self):
        path = self.target / "app/order.log"
        return path.read_text().splitlines() if path.is_file() else []

    def test_every_phase_runs_in_order_with_the_deploy_values(self):
        record = 'echo "{0} $DEPLOY_ENV ${{DEPLOY_PREVIOUS_COMMIT:-none}}" >> ../order.log\n'
        self.write("build/common/010-assets.sh", "true\n")
        self.write("build/stage/020-stage.sh", "true\n")
        self.write("build/prod/010-prod.sh", "true\n")
        self.write("after-rsync/common/010-a.sh", record.format("after-rsync") +
                   '[ -z "${DEPLOY_CHANGED_FILES:-}" ] || sed "s/^/changed /" "$DEPLOY_CHANGED_FILES" >> ../order.log\n')
        self.write("after-rsync/stage/020-b.sh", record.format("after-rsync-stage"))
        self.write("after-deploy/common/010-c.sh", record.format("after-deploy") + "cat index.php >> ../order.log\n"
                   'echo "vars ${MEDIA_VERSION:-unset} $DEPLOY_ROLLBACK $DEPLOY_PREVIOUS_FAILED $DEPLOY_PS_VERSION'
                   ' [$DEPLOY_MIGRATIONS] [$DEPLOY_TRANSLATIONS]" >> ../order.log\n')
        self.container()
        v1 = git(self.shop, "rev-parse", "v1")
        self.deploy(ref="v1", variables="MEDIA_VERSION=yes")
        builds = [call for call in self.calls if call[0] == "image" and ".setup-build.sh" in call[1]]
        self.assertEqual(builds, [["image", f"DEPLOY_ENV=stage DEPLOY_COMMIT={v1} sh -e /var/www/html/.setup-build.sh"]] * 2,
                         "build/common and build/stage, not build/prod; sh -e")
        self.assertEqual(self.log(), ["after-rsync stage none", "after-rsync-stage stage none", "after-deploy stage none",
                                      "<?php // v1", "vars yes 0 0 9.0.2 [] []"])
        self.assertNotIn(["exec", "-T", "php-fpm", "sh", "-c", "kill -USR2 1"], self.calls, "OPcache is the project's")
        scripts = [index for index, call in enumerate(self.calls) if call == ["exec", "-T", "php-fpm", "sh", "-s"]]
        self.assertEqual(len(scripts), 3)
        self.assertEqual(scripts[2], len(self.calls) - 1, "the after-deploy scripts come last")
        output = self.output.getvalue()
        self.assertIn("==> after-deploy/common/010-c.sh in php-fpm", output)
        self.assertIn("==> project variables for the scripts: MEDIA_VERSION=yes", output)
        self.assertEqual(json.loads((self.root / "app/.generated/release/stage/deployments.json").read_text())[-1]["variables"],
                         {"MEDIA_VERSION": "yes"})
        (self.target / "app/order.log").unlink()
        self.commit("v2", {"index.php": "<?php // v2\n", "themes/shop/_dev/css/a.scss": "a{}\n"})
        self.deploy(ref="v2")
        self.assertEqual(self.log(), [f"after-rsync stage {v1}", "changed index.php", "changed themes/shop/_dev/css/a.scss",
                                      f"after-rsync-stage stage {v1}", f"after-deploy stage {v1}", "<?php // v2",
                                      "vars unset 0 0 9.0.2 [] []"])
        self.assertNotIn("MEDIA_VERSION=auto", self.output.getvalue(), "setup decides nothing about CSS/JS")

    def test_a_failing_script_stops_the_deploy_and_names_itself(self):
        self.write("after-deploy/common/010-ok.sh", "true\n")
        self.write("after-deploy/common/020-fail.sh", "exit 5\n")
        self.container()
        with self.assertRaisesRegex(ValueError, r"after-deploy/common/020-fail.sh failed \(exit 5\).*recorded as failed"):
            self.deploy(ref="v1")
        entries = json.loads((self.root / "app/.generated/release/stage/deployments.json").read_text())
        self.assertEqual(entries[-1]["failed"], "after-deploy/common/020-fail.sh")

    def test_bad_names_are_refused_before_anything_changes(self):
        self.write("after-rsync/common/setup.sh", "true\n")
        with self.assertRaisesRegex(ValueError, "files named NNN-name.sh"):
            self.deploy(ref="v1")
        (self.root / "app/config/deploy/after-rsync/common/setup.sh").unlink()
        self.write("scripts/reindex.sh", "true\n")
        with self.assertRaisesRegex(ValueError, "config/deploy/scripts/ is no longer run"):
            self.deploy(ref="v1")
        (self.root / "app/config/deploy/scripts/reindex.sh").unlink()
        with self.assertRaisesRegex(ValueError, "DEPLOY_ENV.*cannot be a project variable"):
            self.deploy(ref="v1", variables="DEPLOY_ENV=prod")
        self.assertFalse((self.target / "app/public/index.php").exists(), "nothing was copied")
        self.assertEqual(self.calls, [])

    def test_rollback_to_a_named_deploy_builds_its_release_again_when_needed(self):
        self.write("after-deploy/common/010-r.sh", 'echo "$DEPLOY_ROLLBACK [$DEPLOY_MIGRATIONS]" >> ../order.log\n')
        self.container()
        self.deploy(ref="v1")
        v1 = git(self.shop, "rev-parse", "v1")
        self.commit("v2", {"index.php": "<?php // v2\n"})
        history = self.root / "app/.generated/release/stage/deployments.json"
        with patch("database_migrations_guarded.migrations_enabled", return_value=True), \
                patch("database_migrations_guarded.migrations_directory", return_value=self.root), \
                patch("database_migrations_guarded.migrate", lambda project: ["20261202-a.sql"]):
            self.deploy(ref="v2")
        with self.assertRaisesRegex(ValueError, "is the code live now"):
            self.deploy(rollback=True, to=git(self.shop, "rev-parse", "v2"))
        with self.assertRaisesRegex(ValueError, "No completed deploy of 0000000 to roll back to; recent ones: "):
            self.deploy(rollback=True, to="0000000")
        with self.assertRaisesRegex(ValueError, "to=COMMIT goes with rollback=1"):
            self.deploy(ref="v2", to=v1)
        shutil.rmtree(self.root / "app/.generated/release/stage/code" / v1[:12])
        self.deploy(rollback=True, to=v1[:9])
        self.assertEqual((self.target / "app/public/index.php").read_text(), "<?php // v1\n")
        entries = json.loads(history.read_text())
        self.assertEqual((entries[-1]["commit"], entries[-1]["rollback"]), (v1, True))
        self.assertEqual(self.log()[-1], "1 [20261202-a.sql]", "the after-deploy scripts get the migrations the rollback undid")


class FilesDeployScriptsTest(unittest.TestCase):
    """DEPLOY_MODE=files: the same scripts run on the target itself."""

    setUp = base.DeployTest.setUp
    commit = base.DeployTest.commit
    generic = base.GenericDeployTest.generic
    files = base.FilesDeployTest.files
    deploy = base.FilesDeployTest.deploy
    history = base.FilesDeployTest.history

    def test_scripts_run_in_the_target_code_tree(self):
        self.files()
        for name, text in (("after-rsync/common/010-a.sh", 'echo "a $DEPLOY_ENV" >> ../files.log\n'),
                           ("after-deploy/stage/010-b.sh", 'cat index.php >> ../files.log\n'
                                                           'echo "$NOTE" >> ../files.log\n')):
            path = self.root / "app/config/deploy" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        self.deploy(ref="v1", variables={"NOTE": "it's here"})
        self.assertEqual((self.target / "app/files.log").read_text(), "a stage\n<?php // v1\nit's here\n")


class HistoryHelpersTest(unittest.TestCase):
    def test_migrations_after_a_deploy_and_the_named_entry(self):
        entries = [{"commit": "a" * 40, "ref": "v1", "at": "2026-12-01T00:00:00+00:00", "migrations": ["m1"]},
                   {"commit": "b" * 40, "ref": "v2", "at": "2026-12-02T00:00:00+00:00", "migrations": ["m2", "m3"]},
                   {"commit": "c" * 40, "ref": "v3", "at": "2026-12-03T00:00:00+00:00", "failed": "migrations"},
                   {"commit": "d" * 40, "ref": "v4", "at": "2026-12-04T00:00:00+00:00", "migrations": ["m4"]}]
        self.assertEqual(migrations_after(entries, "a" * 40), ["m2", "m3", "m4"])
        self.assertEqual(migrations_after(entries, "b" * 40), ["m4"])
        self.assertEqual(deployed_entry(entries, "bbbbbbb")["ref"], "v2")
        with self.assertRaisesRegex(ValueError, r"No completed deploy of cccccccc.*recent ones: dddddddddddd \(v4, 2026-12-04\)"):
            deployed_entry(entries, "cccccccc")
        with self.assertRaisesRegex(ValueError, "is the code live now"):
            deployed_entry(entries, "d" * 40)


if __name__ == "__main__":
    unittest.main()
