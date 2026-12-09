"""Run the README installation block against an offline release fixture."""

import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

from test_integration import BINARY, ROOT, TIMEOUT


CONFIG_LINE = "run-shell '~/.tmux/plugins/tmux-procinfo/procinfo.tmux'"
RELEASE_URL = "https://github.com/alopintsev/tmux-procinfo/releases/download"
CURL_STUB = """\
import os
from pathlib import Path
import shutil
import sys

args = sys.argv[1:]
release = os.environ["INSTALL_TEST_RELEASE_URL"]
archive = os.environ["INSTALL_TEST_ARCHIVE"]
for index, arg in enumerate(args):
    short_output_flag = arg.startswith("-") and not arg.startswith("--") and arg.endswith("o")
    if arg == "--output" or short_output_flag:
        destination = Path(args[index + 1])
        break
else:
    sys.exit("curl fixture requires an output path")
url = next((arg for arg in args if arg.startswith("https://")), "")
name = url.removeprefix(release + "/")
if name not in (archive, "SHA256SUMS"):
    sys.exit(f"unexpected download URL: {url}")
if name == os.environ.get("INSTALL_TEST_FAIL_FILE"):
    sys.exit("fixture download failed")
if name == "SHA256SUMS" and os.environ.get("INSTALL_TEST_BAD_HASH"):
    destination.write_text(f"{'0' * 64}  {archive}\\n")
else:
    shutil.copyfile(Path(os.environ["INSTALL_TEST_ASSETS"]) / name, destination)
"""


@unittest.skipUnless(sys.platform == "linux", "requires Linux release tools and tmux")
class ReadmeInstaller(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        readme = (ROOT / "README.md").read_text()
        section = re.search(
            r"^## Install with one copy-paste block[ \t]*\n(.*?)(?=^## |\Z)",
            readme, re.MULTILINE | re.DOTALL,
        )
        if section is None:
            raise AssertionError("README is missing the one-block install section")
        block = re.search(r"^```sh\n(.*?)^```$", section[1], re.MULTILINE | re.DOTALL)
        if block is None:
            raise AssertionError("README install section is missing its shell block")
        cls.script = block[1]

        assets = tempfile.TemporaryDirectory(prefix="procinfo-release-")
        cls.addClassCleanup(assets.cleanup)
        cls.assets = Path(assets.name)
        package = subprocess.run(
            (ROOT / "scripts/package.sh", BINARY, cls.assets),
            capture_output=True, text=True, timeout=TIMEOUT,
        )
        if package.returncode != 0:
            raise RuntimeError(f"Could not package installer fixture: {package.stderr}")
        cls.archive = Path(package.stdout.strip())
        cls.version = cls.archive.name.removeprefix("tmux-procinfo-").split("-linux-")[0]
        digest = hashlib.sha256(cls.archive.read_bytes()).hexdigest()
        (cls.assets / "SHA256SUMS").write_text(
            f"{'0' * 64}  another-release-asset.tar.gz\n{digest}  {cls.archive.name}\n"
        )
        stub = cls.assets / "curl"
        stub.write_text(f"#!{sys.executable}\n{CURL_STUB}")
        stub.chmod(0o755)

    def setUp(self):
        workspace = tempfile.TemporaryDirectory(prefix="procinfo-install-")
        self.addCleanup(workspace.cleanup)
        self.workspace = Path(workspace.name)
        self.home = self.workspace / "user home"
        self.home.mkdir()
        self.scratch = self.workspace / "tmp"
        self.scratch.mkdir()
        self.config = self.home / ".tmux.conf"
        self.original_config = "set -g mouse on\n"
        self.config.write_text(self.original_config)
        self.installed = self.home / ".tmux/plugins/tmux-procinfo"
        self.socket = self.workspace / "tmux.sock"
        self.env = os.environ.copy()
        for name in ("TMUX", "TMUX_PANE", "TMUX_PROCINFO_BIN", "ENV", "BASH_ENV"):
            self.env.pop(name, None)
        self.env.update(
            HOME=str(self.home), TMPDIR=str(self.scratch), TERM="xterm-256color",
            PATH=f"{self.assets}{os.pathsep}{os.environ['PATH']}",
            INSTALL_TEST_ASSETS=str(self.assets),
            INSTALL_TEST_ARCHIVE=self.archive.name,
            INSTALL_TEST_RELEASE_URL=f"{RELEASE_URL}/v{self.version}",
        )
        self.tmux("new-session", "-d", "-s", "test", "sleep", "60")
        self.addCleanup(self.tmux, "kill-server", check=False)
        server_pid = self.tmux("display-message", "-t", "test", "-p", "#{pid}").stdout.strip()
        self.env["TMUX"] = f"{self.socket},{server_pid},0"

    def tmux(self, *args, check=True):
        return subprocess.run(
            ("tmux", "-f", "/dev/null", "-S", str(self.socket), *args),
            env=self.env, check=check, capture_output=True, text=True, timeout=TIMEOUT,
        )

    def run_installer(self, **fixture):
        result = subprocess.run(
            ("sh",), input=self.script, env={**self.env, **fixture},
            cwd=self.workspace, capture_output=True, text=True, timeout=TIMEOUT,
        )
        self.assertEqual(list(self.scratch.iterdir()), [], result.stderr)
        return result

    def assert_no_changes(self):
        self.assertEqual(self.config.read_text(), self.original_config)
        self.assertFalse(self.installed.exists())
        self.assertNotEqual(self.tmux("list-keys", "-T", "root", "C-t", check=False).returncode, 0)

    def test_installs_release_loads_binding_and_preserves_config_on_repeat(self):
        for attempt in (1, 2):
            with self.subTest(attempt=attempt):
                result = self.run_installer()
                self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
                self.assertTrue(os.access(self.installed / "bin/tmux-procinfo", os.X_OK))
                self.assertTrue(os.access(self.installed / "procinfo.tmux", os.X_OK))
                config = self.config.read_text()
                self.assertTrue(config.startswith(self.original_config))
                self.assertEqual(config.splitlines().count(CONFIG_LINE), 1)
                binding = self.tmux("list-keys", "-T", "root", "C-t").stdout
                self.assertIn(str(self.installed / "bin/tmux-procinfo"), binding)

        self.tmux("unbind-key", "-T", "root", "C-t")
        self.tmux("source-file", str(self.config))
        binding = self.tmux("list-keys", "-T", "root", "C-t").stdout
        self.assertIn(str(self.installed / "bin/tmux-procinfo"), binding)

    def test_bad_checksum_leaves_installation_and_config_unchanged(self):
        result = self.run_installer(INSTALL_TEST_BAD_HASH="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("FAILED", result.stdout + result.stderr)
        self.assert_no_changes()

    def test_download_failure_leaves_installation_and_config_unchanged(self):
        result = self.run_installer(INSTALL_TEST_FAIL_FILE="SHA256SUMS")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("fixture download failed", result.stderr)
        self.assert_no_changes()
