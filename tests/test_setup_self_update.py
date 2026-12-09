"""A deploy on a setup-server worker brings the shared setup up to the release its project needs, and never moves it
back (an older release, a tag beside the branch checked out, a lost capability) unless a person allows it."""

import contextlib
import io
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "docker")]
from setup_self_update import check_target, main, newest_release, update_setup

# What each release of the fixture advertises (docker/project.mk SETUP_CAPABILITIES).
OFFERED = {"2.4.0": "a-v1", "2.6.0": "a-v1 b-v1", "2.7.0": "a-v1 b-v1", "3.0.0": "a-v1 b-v1"}


def git(directory, *args):
    return subprocess.run(["git", "-C", str(directory), *args], check=True, capture_output=True, text=True).stdout.strip()


class NewestReleaseTest(unittest.TestCase):
    def test_the_newest_fitting_release_of_the_same_major(self):
        tags = ["v2.4.0", "v2.6.0", "v2.7.1", "v2.10.0", "v3.0.0", "v2.9.0-rc1", "stage-fix"]
        self.assertEqual(newest_release(tags, "2.4.0", "2.6.0"), "v2.10.0", "numeric order, not text")
        self.assertIsNone(newest_release(tags, "2.4.0", "2.11.0"))
        self.assertEqual(newest_release(tags, "3.0.0", "3.0.0"), "v3.0.0")


class UpdateSetupTest(unittest.TestCase):
    def setUp(self):
        scratch = ROOT / ".test-work"
        scratch.mkdir(exist_ok=True)
        temporary = tempfile.TemporaryDirectory(prefix="self-update-", dir=scratch)
        self.addCleanup(temporary.cleanup)
        work = Path(temporary.name)
        origin, seed = work / "setup.git", work / "seed"
        git(work, "init", "-q", "--bare", str(origin))
        git(work, "init", "-q", str(seed))
        for key, value in (("user.email", "t@example.invalid"), ("user.name", "T"), ("commit.gpgsign", "false"),
                           ("tag.gpgsign", "false")):
            git(seed, "config", key, value)
        (seed / "docker").mkdir()
        self.seed, self.origin = seed, origin
        for version in ("2.4.0", "2.6.0", "2.7.0", "3.0.0"):
            self.commit(version, OFFERED[version], tag=f"v{version}")
        git(seed, "push", "-q", "--tags", str(origin), "HEAD:refs/heads/master")
        self.setup = work / "setup"
        git(work, "clone", "-q", str(origin), str(self.setup))
        git(self.setup, "checkout", "-q", "--detach", "v2.4.0")

    def commit(self, version, offered, tag=None):
        (self.seed / "VERSION").write_text(version + "\n")
        (self.seed / "docker/project.mk").write_text(f"# capabilities\nSETUP_CAPABILITIES := {offered}\nsetup-capabilities:\n")
        git(self.seed, "add", "-A")
        git(self.seed, "commit", "-q", "-m", f"Release {version}" if tag else f"Work on {version}")
        if tag:
            git(self.seed, "tag", tag)
        return git(self.seed, "rev-parse", "HEAD")

    def publish(self):
        git(self.seed, "push", "-q", "--all", str(self.origin))
        git(self.seed, "push", "-q", "--tags", str(self.origin))
        git(self.setup, "fetch", "-q", "--tags", "origin", "+refs/heads/*:refs/remotes/origin/*")

    def test_the_checkout_moves_to_the_newest_release_of_its_major(self):
        self.assertEqual(update_setup("2.6.0", self.setup), ("2.4.0", "v2.7.0"))
        self.assertEqual((self.setup / "VERSION").read_text().strip(), "2.7.0")
        self.assertEqual(git(self.setup, "describe", "--tags"), "v2.7.0")

    def test_a_new_major_a_missing_release_and_local_changes_are_left_to_a_person(self):
        with self.assertRaisesRegex(ValueError, "a new MAJOR version"):
            update_setup("3.0.0", self.setup)
        with self.assertRaisesRegex(ValueError, "No setup release tag v2.x is 2.8.0 or newer"):
            update_setup("2.8.0", self.setup)
        (self.setup / "VERSION").write_text("edited\n")
        with self.assertRaisesRegex(ValueError, "local changes"):
            update_setup("2.6.0", self.setup)
        self.assertEqual(git(self.setup, "describe", "--tags", "--dirty"), "v2.4.0-dirty", "nothing was checked out")


    def test_a_tag_without_the_commit_checked_out_is_refused_unless_a_person_allows_it(self):
        # A branch from v2.4.0 with a capability of its own: v2.7.0 is newer by number but lacks both its commit and c-v1.
        git(self.seed, "checkout", "-q", "-b", "feature", "v2.4.0")
        branch = self.commit("2.4.0", "a-v1 c-v1")
        self.publish()
        git(self.setup, "checkout", "-q", "--detach", branch)
        with self.assertRaisesRegex(ValueError, r"back to v2\.7\.0: v2\.7\.0 does not contain the current commit "
                                                rf"{branch[:12]} .*; v2\.7\.0 lacks c-v1, which this setup offers"):
            update_setup("2.6.0", self.setup)
        self.assertEqual(git(self.setup, "rev-parse", "HEAD"), branch, "nothing was checked out")
        self.assertEqual(update_setup("2.6.0", self.setup, force=True), ("2.4.0", "v2.7.0"))
        self.assertEqual(git(self.setup, "describe", "--tags"), "v2.7.0")

    def test_a_newer_release_that_dropped_a_capability_is_refused(self):
        self.commit("2.8.0", "a-v1", tag="v2.8.0")
        self.publish()
        git(self.setup, "checkout", "-q", "--detach", "v2.7.0")
        with self.assertRaises(ValueError) as refused:
            update_setup("2.8.0", self.setup)
        self.assertIn("v2.8.0 lacks b-v1, which this setup offers (make setup-capabilities)", str(refused.exception))
        self.assertNotIn("does not contain", str(refused.exception), "v2.8.0 does contain v2.7.0")
        self.assertIn("SETUP_ALLOW_DOWNGRADE=1", str(refused.exception))
        self.assertEqual(git(self.setup, "describe", "--tags"), "v2.7.0")

    def test_the_same_commit_and_a_descendant_with_every_capability_pass(self):
        git(self.setup, "checkout", "-q", "--detach", "v2.6.0")
        check_target(self.setup, "v2.6.0")
        check_target(self.setup, "v2.7.0")
        with self.assertRaisesRegex(ValueError, "v2.4.0 does not contain the current commit .*v2.4.0 lacks b-v1"):
            check_target(self.setup, "v2.4.0")

    def test_a_descendant_with_a_lower_version_is_refused_unless_forced(self):
        git(self.seed, "checkout", "-q", "-b", "lowered", "v2.7.0")
        lowered = self.commit("2.6.5", OFFERED["2.7.0"])
        self.publish()
        git(self.setup, "checkout", "-q", "--detach", "v2.7.0")
        with self.assertRaisesRegex(ValueError, r"has VERSION 2\.6\.5, older than the current 2\.7\.0"):
            check_target(self.setup, lowered)
        check_target(self.setup, lowered, force=True)

    def test_the_check_command_answers_with_its_exit_status(self):
        git(self.setup, "checkout", "-q", "--detach", "v2.7.0")
        root = ["--root", str(self.setup)]
        with contextlib.redirect_stderr(io.StringIO()) as stderr:
            self.assertEqual(main(["check", "v2.4.0", *root]), 1)
            self.assertIn("Refusing to move setup", stderr.getvalue())
            self.assertEqual(main(["check", "v2.4.0", "--allow-downgrade", *root]), 0)
            self.assertEqual(main(["check", "v3.0.0", *root]), 0)
            self.assertEqual(main(["check", "no-such-ref", *root]), 2)
        self.assertEqual(git(self.setup, "describe", "--tags"), "v2.7.0", "check moves nothing")


class PipelineSelfUpdateTest(unittest.TestCase):
    """make pipeline-deploy's self-update hands SETUP_ALLOW_DOWNGRADE=1 (a person's decision) on, and reports a refusal."""

    def update(self, environ):
        from project_pipeline import update_setup_and_restart
        said = []
        step = mock.Mock(say=said.append)
        with mock.patch("setup_self_update.update_setup", side_effect=ValueError("Refusing to move setup back")) as update:
            status = update_setup_and_restart(step, "2.6.0", {"SETUP_SERVER_ROOT": "/srv/ops", **environ}, 64)
        return status, update, said

    def test_a_refusal_keeps_the_status_and_says_why(self):
        status, update, said = self.update({})
        self.assertEqual(status, 64)
        update.assert_called_once_with("2.6.0", force=False)
        self.assertEqual(said, ["setup could not be updated to v2.6.0 or newer: Refusing to move setup back"])

    def test_only_the_explicit_value_allows_moving_back(self):
        self.assertEqual(self.update({"SETUP_ALLOW_DOWNGRADE": "1"})[1].call_args.kwargs, {"force": True})
        self.assertEqual(self.update({"SETUP_ALLOW_DOWNGRADE": "yes"})[1].call_args.kwargs, {"force": False})


if __name__ == "__main__":
    unittest.main()
