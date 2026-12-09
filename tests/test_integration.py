"""Linux acceptance tests using an isolated tmux server and a real terminal."""

import errno
import fcntl
import os
from pathlib import Path
import pty
import re
import select
import shlex
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import termios
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]
BINARY = Path(os.environ.get(
    "TMUX_PROCINFO_BIN", ROOT / "bin/tmux-procinfo"
)).resolve()
LAUNCHER = ROOT / "procinfo.tmux"
STATUS_PREFIX = r"load: [0-9.]+  cmd: "
STATUS_FIELDS = (
    r"\[[^\]\r\n]+\] [0-9.]+r [0-9.]+u [0-9.]+s [0-9.]+% [0-9]+k"
)
TIMEOUT = 8


@unittest.skipUnless(sys.platform == "linux", "requires Linux procfs")
class ProcessStatusIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not shutil.which("tmux"):
            raise RuntimeError("tmux is required for the Linux integration tests")
        if not os.access(BINARY, os.X_OK):
            raise RuntimeError(
                f"Build the helper or set TMUX_PROCINFO_BIN (looked for {BINARY})"
            )

    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="tmux-status-")
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.socket = self.directory / "server.sock"
        self.env = os.environ.copy()
        for name in ("TMUX", "TMUX_PANE", "BASH_ENV", "ENV"):
            self.env.pop(name, None)
        self.env.update(TERM="xterm-256color", LC_ALL="C", PS1="$ ")
        self.env["TMUX_PROCINFO_BIN"] = str(BINARY)

        self.tmux(
            "new-session", "-d", "-x", "100", "-y", "24", "-s", "test",
            "/bin/bash", "--noprofile", "--norc", "-i",
        )
        self.addCleanup(self.tmux, "kill-server", check=False)
        self.tmux("set-option", "-g", "status", "off")
        self.pane = "test:0.0"
        self.tty = self.tmux("display-message", "-p", "-t", self.pane,
                             "#{pane_tty}").stdout.strip()

    def tmux_args(self, *args):
        return ("tmux", "-f", "/dev/null", "-S", str(self.socket), *args)

    def tmux(self, *args, check=True):
        return subprocess.run(
            self.tmux_args(*args), env=self.env, check=check,
            capture_output=True, text=True, timeout=TIMEOUT,
        )

    def read_status(self, *args, tty=None, check=True):
        return subprocess.run(
            (str(BINARY), "--tty", tty or self.tty, *args), env=self.env, check=check,
            capture_output=True, text=True, timeout=TIMEOUT,
        )

    def wait_for(self, observe, description):
        deadline = time.monotonic() + TIMEOUT
        while time.monotonic() < deadline:
            value = observe()
            if value:
                return value
            time.sleep(0.025)
        self.fail(f"Timed out waiting for {description}")

    def command(self, command, pane=None):
        pane = self.pane if pane is None else pane
        self.tmux("send-keys", "-t", pane, "-l", command)
        self.tmux("send-keys", "-t", pane, "Enter")

    def capture(self):
        return self.tmux("capture-pane", "-p", "-t", self.pane).stdout

    def sleep_command(self, name, executable="sleep"):
        pid_file = self.directory / name
        command = (
            f'printf "%s\\n" "$$" > {shlex.quote(str(pid_file))}; '
            f"exec {shlex.quote(str(executable))} 60"
        )
        return f"/bin/sh -c {shlex.quote(command)}", pid_file

    def wait_for_sleep(self, pid_file, name="sleep"):
        def read_pid():
            try:
                pid = int(pid_file.read_text())
                if Path(f"/proc/{pid}/comm").read_text().rstrip("\n") == name:
                    return pid
            except (FileNotFoundError, ProcessLookupError, ValueError):
                return None
            return None

        return self.wait_for(read_pid, f"{name} PID in {pid_file.name}")

    def assert_sleep_status(self, line, pid):
        self.assertRegex(line, rf"^{STATUS_PREFIX}sleep {pid} {STATUS_FIELDS}\n?$")

    def load_plugin(self):
        self.tmux("run-shell", shlex.quote(str(LAUNCHER)))

    def attach(self):
        pid, terminal = pty.fork()
        if pid == 0:
            try:
                os.execvpe("tmux", self.tmux_args("attach-session", "-t", "test"), self.env)
            finally:
                os._exit(127)
        os.set_blocking(terminal, False)

        def close_client():
            os.close(terminal)
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            os.waitpid(pid, 0)

        self.addCleanup(close_client)
        fcntl.ioctl(terminal, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 120, 0, 0))
        self.wait_for(
            lambda: self.tmux("list-clients", "-F", "#{client_name}").stdout.strip(),
            "a client attached to the server",
        )
        return terminal

    def read_client(self, terminal, pattern):
        deadline = time.monotonic() + TIMEOUT
        output = bytearray()
        while time.monotonic() < deadline:
            remaining = max(0, deadline - time.monotonic())
            readable, _, _ = select.select([terminal], [], [], remaining)
            if not readable:
                break
            try:
                chunk = os.read(terminal, 4096)
            except BlockingIOError:
                continue
            except OSError as error:
                if error.errno == errno.EIO:
                    break
                raise
            if not chunk:
                break
            output.extend(chunk)
            if re.search(pattern.encode(), output):
                return
        self.fail(f"Client did not display {pattern!r}\nTerminal output: {output[-4000:]!r}")

    def test_selects_foreground_over_older_background_and_other_tty(self):
        self.tmux(
            "split-window", "-d", "-t", self.pane,
            "/bin/bash", "--noprofile", "--norc", "-i",
        )
        other, other_pid_file = self.sleep_command("other")
        self.command(other, pane="test:0.1")
        self.wait_for_sleep(other_pid_file)
        background, background_pid_file = self.sleep_command("background")
        foreground, foreground_pid_file = self.sleep_command("foreground")
        self.command(f"{background} & {foreground}")
        self.wait_for_sleep(background_pid_file)
        foreground_pid = self.wait_for_sleep(foreground_pid_file)

        self.assert_sleep_status(self.read_status().stdout, foreground_pid)

    def test_pane_pid_limits_selection_to_the_pane_session(self):
        self.tmux(
            "split-window", "-d", "-t", self.pane,
            "/bin/bash", "--noprofile", "--norc", "-i",
        )
        pane_pid = self.tmux(
            "display-message", "-p", "-t", self.pane, "#{pane_pid}",
        ).stdout.strip()
        other_pane_pid = self.tmux(
            "display-message", "-p", "-t", "test:0.1", "#{pane_pid}",
        ).stdout.strip()
        self.assertNotEqual(os.getsid(int(pane_pid)), os.getsid(int(other_pane_pid)))
        foreground, pid_file = self.sleep_command("foreground")
        self.command(foreground)
        foreground_pid = self.wait_for_sleep(pid_file)

        self.assert_sleep_status(
            self.read_status("--pane-pid", pane_pid).stdout, foreground_pid,
        )
        other = self.read_status("--pane-pid", other_pane_pid)
        self.assertRegex(other.stdout.lower(), r"no foreground|unavailable")

    def test_selects_surviving_pipeline_member_after_group_leader_exits(self):
        foreground, pid_file = self.sleep_command("survivor")
        leader_file = self.directory / "leader"
        leader = f'printf "%s\\n" "$$" > {shlex.quote(str(leader_file))}'
        self.command(f"/bin/sh -c {shlex.quote(leader)} | {foreground}")
        survivor = self.wait_for_sleep(pid_file)

        def read_leader_pid():
            try:
                return int(leader_file.read_text())
            except (FileNotFoundError, ValueError):
                return None

        leader_pid = self.wait_for(read_leader_pid, "the pipeline leader PID")
        self.wait_for(
            lambda: not Path(f"/proc/{leader_pid}").exists(),
            "the pipeline leader to exit",
        )

        self.assertNotEqual(survivor, leader_pid)
        self.assert_sleep_status(self.read_status().stdout, survivor)

    def test_existing_tty_without_foreground_process_returns_readable_message(self):
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)

        result = self.read_status(tty=os.ttyname(slave))
        lines = result.stdout.strip().splitlines()
        self.assertEqual(len(lines), 1)
        self.assertRegex(lines[0].lower(), r"no foreground|unavailable")

    def test_cli_validates_help_missing_tty_and_incomplete_client_destination(self):
        help_result = subprocess.run(
            (str(BINARY), "--help"), capture_output=True, text=True, timeout=TIMEOUT,
        )
        self.assertEqual(help_result.returncode, 0, help_result.stderr)
        self.assertIn("--tty", help_result.stdout + help_result.stderr)
        missing = subprocess.run(
            (str(BINARY), "--tty", str(self.directory / "missing")),
            capture_output=True, text=True, timeout=TIMEOUT,
        )
        self.assertNotEqual(missing.returncode, 0)
        self.assertTrue(missing.stderr.strip())
        for arg, value in (("--socket", str(self.socket)), ("--client", "terminal")):
            with self.subTest(arg=arg):
                result = self.read_status(arg, value, check=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertTrue(result.stderr.strip())
        for value in ((), ("0",), ("-1",), ("+1",), ("not-a-pid",), ("2147483648",)):
            with self.subTest(pane_pid=value):
                result = self.read_status("--pane-pid", *value, check=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertTrue(result.stderr.strip())
        missing_process = self.read_status("--pane-pid", "2147483647", check=False)
        self.assertNotEqual(missing_process.returncode, 0)
        self.assertTrue(missing_process.stderr.strip())

    def test_ctrl_t_displays_status_and_preserves_input(self):
        self.load_plugin()
        terminal = self.attach()
        foreground, pid_file = self.sleep_command("foreground")
        self.command(foreground)
        foreground_pid = self.wait_for_sleep(pid_file)

        os.write(terminal, b"\x14")
        self.read_client(terminal, rf"{STATUS_PREFIX}sleep {foreground_pid} {STATUS_FIELDS}")
        os.kill(foreground_pid, 0)

        # Send Ctrl-C ourselves, then check that the pane still receives input.
        os.write(terminal, b"\x03")
        self.wait_for(
            lambda: not Path(f"/proc/{foreground_pid}").exists(),
            "sleep to respond to Ctrl-C from the attached client",
        )
        os.write(terminal, b"printf '%s%s\\n' pane-input -works\r")
        self.wait_for(
            lambda: "pane-input-works" in self.capture(),
            "command output from the attached client",
        )

    def test_ctrl_t_displays_literal_process_name(self):
        self.load_plugin()
        terminal = self.attach()
        name = "%H#{host})"
        executable = self.directory / name
        shutil.copy2(shutil.which("sleep"), executable)
        foreground, pid_file = self.sleep_command("literal", executable)
        self.command(foreground)
        foreground_pid = self.wait_for_sleep(pid_file, name=name)
        pattern = rf"{STATUS_PREFIX}{re.escape(name)} {foreground_pid} {STATUS_FIELDS}"

        self.assertRegex(self.read_status().stdout, rf"^{pattern}\n?$")
        os.write(terminal, b"\x14")
        self.read_client(terminal, pattern)

    def test_cli_duration_bounds(self):
        for duration in ("1", "60000"):
            with self.subTest(valid=duration):
                result = self.read_status("--duration", duration)
                self.assertTrue(result.stdout.strip())
        for duration in ("0", "-1", "60001", "oops"):
            with self.subTest(invalid=duration):
                result = self.read_status("--duration", duration, check=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertTrue(result.stderr.strip())

    def test_custom_key_duration_and_repeat_load(self):
        self.tmux("set-option", "-g", "@procinfo-key", "C-y")
        self.tmux("set-option", "-g", "@procinfo-duration", "1750")
        self.load_plugin()
        first = self.tmux("list-keys", "-T", "root", "C-y").stdout
        self.load_plugin()
        second = self.tmux("list-keys", "-T", "root", "C-y").stdout
        self.assertEqual(second, first)
        self.assertEqual(len(second.strip().splitlines()), 1)
        self.assertIn("1750", second)
        self.assertIn("--pane-pid", second)

        terminal = self.attach()
        foreground, pid_file = self.sleep_command("foreground")
        self.command(foreground)
        foreground_pid = self.wait_for_sleep(pid_file)
        os.write(terminal, b"\x19")
        self.read_client(terminal, rf"{STATUS_PREFIX}sleep {foreground_pid} {STATUS_FIELDS}")

        self.tmux("set-option", "-g", "@procinfo-key", "none")
        self.load_plugin()
        self.assertNotEqual(
            self.tmux("list-keys", "-T", "root", "C-y", check=False).returncode,
            0,
        )

    def test_disable_preserves_binding_replaced_by_user(self):
        self.load_plugin()
        self.tmux("bind-key", "-T", "root", "C-t", "display-message", "custom binding")
        original = self.tmux("list-keys", "-T", "root", "C-t").stdout

        self.tmux("set-option", "-g", "@procinfo-key", "none")
        self.load_plugin()

        self.assertEqual(self.tmux("list-keys", "-T", "root", "C-t").stdout, original)


if __name__ == "__main__":
    unittest.main()
