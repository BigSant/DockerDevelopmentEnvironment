"""The project's deploy scripts (config/deploy/<phase>/common|<ENV>/NNN-name.sh, scripts/<name>.sh), MEDIA_VERSION and
the rollback to a named deploy (make deploy rollback=1 to=COMMIT)."""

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
from project_deploy import (MEDIA_CACHE_CLEAR, deploy_code, deployed_entry, media_needed, media_sql, migrations_after)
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

    def test_unknown_groups_file_names_and_scripts_are_refused(self):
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
        self.write("scripts/reindex.sh")
        self.assertEqual([script.label for script in project_scripts.check_all(self.app, ["reindex.sh"])],
                         ["scripts/reindex.sh"])
        with self.assertRaisesRegex(ValueError, r"No deploy script sitemap, \.\./x in config/deploy/scripts/ \(it has: reindex\)"):
            project_scripts.check_all(self.app, ["reindex", "sitemap", "../x"])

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
        self.write("after-deploy/common/010-c.sh", record.format("after-deploy") + "cat index.php >> ../order.log\n")
        self.write("scripts/reindex.sh", record.format("reindex"))
        self.write("scripts/sitemap.sh", record.format("sitemap"))
        self.container()
        v1 = git(self.shop, "rev-parse", "v1")
        self.deploy(ref="v1", scripts="sitemap reindex")
        builds = [call for call in self.calls if call[0] == "image" and ".setup-build.sh" in call[1]]
        self.assertEqual(builds, [["image", f"DEPLOY_ENV=stage DEPLOY_COMMIT={v1} sh -e /var/www/html/.setup-build.sh"]] * 2,
                         "build/common and build/stage, not build/prod; sh -e")
        self.assertEqual(self.log(), ["after-rsync stage none", "after-rsync-stage stage none", "after-deploy stage none",
                                      "<?php // v1", "sitemap stage none", "reindex stage none"])
        reload = self.calls.index(["exec", "-T", "php-fpm", "sh", "-c", "kill -USR2 1"])
        scripts = [index for index, call in enumerate(self.calls) if call == ["exec", "-T", "php-fpm", "sh", "-s"]]
        self.assertEqual(len(scripts), 5)
        self.assertLess(scripts[1], reload, "after-rsync before the reload")
        self.assertGreater(scripts[2], reload, "after-deploy after it")
        output = self.output.getvalue()
        self.assertIn("==> after-deploy/common/010-c.sh in php-fpm", output)
        (self.target / "app/order.log").unlink()
        self.commit("v2", {"index.php": "<?php // v2\n", "themes/shop/_dev/css/a.scss": "a{}\n"})
        self.deploy(ref="v2")
        self.assertEqual(self.log(), [f"after-rsync stage {v1}", "changed index.php", "changed themes/shop/_dev/css/a.scss",
                                      f"after-rsync-stage stage {v1}", f"after-deploy stage {v1}", "<?php // v2"],
                         "scripts= runs only when asked")
        self.assertIn("==> MEDIA_VERSION=auto: yes (changed since", self.output.getvalue())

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
        with self.assertRaisesRegex(ValueError, "No deploy script reindex"):
            self.deploy(ref="v1", scripts=["reindex"])
        self.assertFalse((self.target / "app/public/index.php").exists(), "nothing was copied")
        self.assertEqual(self.calls, [])
        with self.assertRaisesRegex(ValueError, "media must be auto, yes or no"):
            self.deploy(ref="v1", media="maybe")

    def test_media_version_empties_the_theme_cache_and_raises_the_versions(self):
        self.project.settings["PS_DATABASE_PREFIX"] = "gr_"
        self.container()
        self.deploy(ref="v1")
        self.assertIn(["exec", "-T", "php-fpm", "sh", "-e", "-c", MEDIA_CACHE_CLEAR], self.calls)
        [sql] = [sql for sql in self.project.database.executed if "PS_CCCJS_VERSION" in sql]
        self.assertIn("UPDATE `gr_configuration` SET value = CAST(COALESCE(NULLIF(value, ''), '0') AS UNSIGNED) + 1", sql)
        self.assertIn("INSERT INTO `gr_configuration`", sql)
        self.calls.clear()
        self.project.database.executed.clear()
        self.deploy(ref="v1", media="no")
        self.assertNotIn(["exec", "-T", "php-fpm", "sh", "-e", "-c", MEDIA_CACHE_CLEAR], self.calls)
        self.assertEqual([sql for sql in self.project.database.executed if "PS_CCCJS_VERSION" in sql], [])
        self.assertIn("==> MEDIA_VERSION=no", self.output.getvalue())
        entries = json.loads((self.root / "app/.generated/release/stage/deployments.json").read_text())
        self.assertEqual([entry["media"] for entry in entries], [True, False])

    def test_rollback_to_a_named_deploy_builds_its_release_again_when_needed(self):
        self.container()
        self.deploy(ref="v1")
        v1 = git(self.shop, "rev-parse", "v1")
        self.commit("v2", {"index.php": "<?php // v2\n"})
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
        entries = json.loads((self.root / "app/.generated/release/stage/deployments.json").read_text())
        self.assertEqual((entries[-1]["commit"], entries[-1]["rollback"], entries[-1]["media"]), (v1, True, True))


class MediaNeededTest(unittest.TestCase):
    setUp = base.DeployTest.setUp
    commit = base.DeployTest.commit

    def test_auto_follows_the_changed_css_and_js(self):
        v1 = git(self.shop, "rev-parse", "v1")
        self.commit("v2", {"modules/shop/views/js/front.js": "x\n", "index.php": "<?php // v2\n"})
        v2 = git(self.shop, "rev-parse", "v2")
        entries = [{"commit": v1, "ps_version": "9.0.2"}]
        needed = lambda **options: media_needed(self.project, options.get("entries", entries), v2,
                                                options.get("rollback", False))
        self.assertEqual(needed(), (True, f"changed since {v1[:12]}: modules/shop/views/js/front.js"))
        self.assertEqual(needed(entries=[]), (True, "the first deploy"))
        self.assertEqual(needed(rollback=True), (True, "a rollback"))
        self.assertEqual(needed(entries=[{**entries[0], "failed": "after-rsync"}])[0], True)
        self.project.settings["DEPLOY_MEDIA_PATHS"] = "*.scss"
        self.assertEqual(needed(), (False, f"no *.scss changed since {v1[:12]}"))
        self.assertEqual(media_needed(self.project, entries, v2, changed={"a/b.scss": "M"})[0], True,
                         "the deploy's own diff, when it was read already")

    def test_the_sql_keeps_the_prefix_and_both_keys(self):
        sql = media_sql(self.project)
        self.assertEqual(sql.count("`ps_configuration`"), 3)
        self.assertIn("WHERE name IN ('PS_CCCJS_VERSION', 'PS_CCCCSS_VERSION')", sql)


class MediaCacheClearTest(unittest.TestCase):
    def test_every_theme_cache_is_emptied_but_its_index_php(self):
        (ROOT / ".test-work").mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=ROOT / ".test-work") as directory:
            root = Path(directory)
            for name in ("themes/a/assets/cache/index.php", "themes/a/assets/cache/x.css", "themes/a/assets/cache/sub/y.js",
                         "themes/b/cache/z.js", "themes/b/assets/css/theme.css"):
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text("x")
            subprocess.run(["sh", "-e", "-c", MEDIA_CACHE_CLEAR], cwd=root, check=True, capture_output=True)
            self.assertEqual(sorted(str(path.relative_to(root)) for path in root.rglob("*") if path.is_file()),
                             ["themes/a/assets/cache/index.php", "themes/b/assets/css/theme.css"])
            outside = root / "outside"
            outside.mkdir()
            (outside / "keep.txt").write_text("x")
            (root / "themes/c/assets").mkdir(parents=True)
            (root / "themes/c/assets/cache").symlink_to(outside)
            result = subprocess.run(["sh", "-e", "-c", MEDIA_CACHE_CLEAR], cwd=root, capture_output=True, text=True)
            self.assertEqual(result.returncode, 1)
            self.assertIn("refusing themes/c/assets/cache", result.stderr)
            self.assertTrue((outside / "keep.txt").is_file())


class FilesDeployScriptsTest(unittest.TestCase):
    """DEPLOY_MODE=files: the same scripts run on the target itself; MEDIA_VERSION empties the cache only."""

    setUp = base.DeployTest.setUp
    commit = base.DeployTest.commit
    generic = base.GenericDeployTest.generic
    files = base.FilesDeployTest.files
    deploy = base.FilesDeployTest.deploy
    history = base.FilesDeployTest.history

    def test_scripts_run_in_the_target_code_tree(self):
        self.files()
        for name, text in (("after-rsync/common/010-a.sh", 'echo "a $DEPLOY_ENV" >> ../files.log\n'),
                           ("after-deploy/stage/010-b.sh", 'cat index.php >> ../files.log\n'),
                           ("scripts/once.sh", 'echo once >> ../files.log\n')):
            path = self.root / "app/config/deploy" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        cache = self.target / "app/public/themes/shop/assets/cache"
        cache.mkdir(parents=True)
        (cache / "old.css").write_text("x")
        self.deploy(ref="v1", scripts="once")
        self.assertEqual((self.target / "app/files.log").read_text(), "a stage\n<?php // v1\nonce\n")
        self.assertFalse((cache / "old.css").exists(), "MEDIA_VERSION empties the theme cache on the target")
        self.assertIn("PS_CCCJS_VERSION and PS_CCCCSS_VERSION stay as they are", self.output.getvalue())
        self.assertEqual(self.history()[-1]["media"], True)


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
