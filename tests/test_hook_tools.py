"""The pre-commit's pinned tools (hook_tools.py): fetched once, checked against the pinned sha256, per platform."""

import contextlib
import hashlib
import io
import os
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "docker"))

import hook_tools  # noqa: E402


class HookToolsTest(unittest.TestCase):
    def setUp(self):
        scratch = ROOT / ".test-work"
        scratch.mkdir(exist_ok=True)
        temporary = tempfile.TemporaryDirectory(prefix="hook tools ", dir=scratch)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.tools = self.root / "tools"
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        # A stand-in curl that records the URL and serves a local tarball holding a "gitleaks" printing its version.
        tool = self.root / "gitleaks"
        tool.write_text("#!/bin/sh\necho gitleaks version 8.30.1\n")
        tool.chmod(0o755)
        self.archive = self.root / "tool.tar.gz"
        with tarfile.open(self.archive, "w:gz") as tar:
            tar.add(tool, "gitleaks")
        curl = bin_dir / "curl"
        curl.write_text(f'#!/bin/sh\necho "$6" >> "{self.root}/curl.calls"\ncp "{self.archive}" "$5"\n')
        curl.chmod(0o755)
        environment = patch.dict(os.environ, {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"})
        environment.start()
        self.addCleanup(environment.stop)
        digest = hashlib.sha256(self.archive.read_bytes()).hexdigest()
        self.spec = dict(hook_tools.TOOLS["gitleaks"], assets={("Linux", "x64"): ("linux_x64", digest)})

    def calls(self):
        path = self.root / "curl.calls"
        return path.read_text().splitlines() if path.exists() else []

    def test_fetched_once_then_left_alone(self):
        ensure = lambda: hook_tools.ensure_tool("gitleaks", self.spec, "Linux", "x64", self.tools)  # noqa: E731
        self.assertEqual(ensure(), "gitleaks 8.30.1 installed")
        self.assertTrue(os.access(self.tools / "gitleaks", os.X_OK))
        self.assertEqual(ensure(), "gitleaks 8.30.1")
        self.assertEqual(self.calls(), ["https://github.com/gitleaks/gitleaks/releases/download/v8.30.1/"
                                        "gitleaks_8.30.1_linux_x64.tar.gz"])

    def test_a_wrong_checksum_writes_nothing_and_an_unknown_platform_is_skipped(self):
        spec = dict(self.spec, assets={("Linux", "x64"): ("linux_x64", "0" * 64)})
        self.assertEqual(hook_tools.ensure_tool("gitleaks", spec, "Linux", "x64", self.tools),
                         "gitleaks refused: checksum mismatch")
        self.assertFalse((self.tools / "gitleaks").exists())
        self.assertEqual(hook_tools.ensure_tool("gitleaks", spec, "Windows", "x64", self.tools),
                         "gitleaks skipped (Windows x64)")

    def test_one_failing_tool_does_not_stop_the_others(self):
        tools = {"broken": dict(self.spec, member="missing"), "gitleaks": self.spec}
        with patch.dict(hook_tools.TOOLS, tools, clear=True), patch.object(hook_tools, "machine", return_value=("Linux", "x64")), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            statuses = hook_tools.ensure_tools(self.tools)
        self.assertTrue(statuses[0].startswith("broken failed:"), statuses)
        self.assertEqual(statuses[1], "gitleaks 8.30.1 installed")
        self.assertIn(f"Pre-commit tools in {self.tools}", output.getvalue())

    def test_the_versions_match_the_pins_of_docker_env(self):
        from project_env_files import read_dotenv
        pins = read_dotenv(ROOT / "docker/.env")
        for name, key in (("gitleaks", "GITLEAKS_VERSION"), ("jscpd", "JSCPD_VERSION")):
            self.assertEqual(hook_tools.TOOLS[name]["version"], str(pins[key]).split()[0], key)

    def test_every_pinned_asset_has_a_sha256(self):
        for name, spec in hook_tools.TOOLS.items():
            for platform_key, (asset, sha256) in spec["assets"].items():
                self.assertRegex(sha256, r"^[0-9a-f]{64}$", f"{name} {platform_key}")
                self.assertIn(spec["version"], spec["url"], name)


if __name__ == "__main__":
    unittest.main()
