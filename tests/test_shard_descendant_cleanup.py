#!/usr/bin/env python3
"""Descendants of a timed-out shard stop after a failed group stop."""
import contextlib
import ctypes
import io
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import check_hook_coverage as shard_runner

PID_FILE_VARIABLE = "SHARD_GRANDCHILD_PID_FILE"
SLEEP_SECONDS = 60
SHORT_TIMEOUT_SECONDS = 2
STARTUP_TIMEOUT_SECONDS = 30
POLL_SECONDS = 0.05
TASKKILL_FAILURE_CODE = 128
# The grandchild ignores SIGTERM on POSIX. Only a forced kill stops it.
# The grandchild keeps the inherited shard stdout and stderr pipes open.
GRANDCHILD_CODE = (
    "import os, signal, sys, time\n"
    "if os.name != 'nt':\n"
    "    signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
    "staged = sys.argv[1] + '.tmp'\n"
    "with open(staged, 'w') as handle:\n"
    "    handle.write(str(os.getpid()))\n"
    "os.replace(staged, sys.argv[1])\n"
    f"time.sleep({SLEEP_SECONDS})\n")
SPAWNER_MODULE = (
    "import os, subprocess, sys, time, unittest\n"
    f"GRANDCHILD_CODE = {GRANDCHILD_CODE!r}\n\n"
    "class Spawner(unittest.TestCase):\n"
    "    def test_spawn(self):\n"
    "        subprocess.Popen([sys.executable, '-c', GRANDCHILD_CODE,\n"
    f"                          os.environ[{PID_FILE_VARIABLE!r}]])\n"
    f"        time.sleep({SLEEP_SECONDS})\n")
WINDOWS_STILL_ACTIVE = 259
WINDOWS_QUERY_ACCESS = 0x1000
WINDOWS_TERMINATE_ACCESS = 0x0001


def windows_process_running(pid: int) -> bool:
    """Return whether a Windows process ID names a running process."""
    kernel32 = ctypes.WinDLL("kernel32")
    handle = kernel32.OpenProcess(WINDOWS_QUERY_ACCESS, False, pid)
    if not handle:
        return False
    code = ctypes.c_ulong()
    try:
        kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
    finally:
        kernel32.CloseHandle(handle)
    return code.value == WINDOWS_STILL_ACTIVE


def posix_process_running(pid: int) -> bool:
    """Return whether a POSIX process ID names a live process that is no zombie."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    stat_path = Path("/proc") / str(pid) / "stat"
    if stat_path.is_file():
        state = stat_path.read_text(encoding="utf-8").rpartition(")")[2].split()[0]
        return state != "Z"
    completed = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)],
                               capture_output=True, text=True, check=False)
    return bool(completed.stdout.strip()) and not completed.stdout.strip().startswith("Z")


def process_running(pid: int) -> bool:
    """Return whether a process ID names a running process on this platform."""
    if os.name == "nt":
        return windows_process_running(pid)
    return posix_process_running(pid)


def kill_by_pid(pid: int) -> None:
    """Force one leftover process to stop during cleanup."""
    if not process_running(pid):
        return
    if os.name == "nt":
        kernel32 = ctypes.WinDLL("kernel32")
        handle = kernel32.OpenProcess(WINDOWS_TERMINATE_ACCESS, False, pid)
        if handle:
            kernel32.TerminateProcess(handle, 1)
            kernel32.CloseHandle(handle)
        return
    os.kill(pid, signal.SIGKILL)


class DescendantCleanupTest(unittest.TestCase):
    """A real shard that starts a long-running grandchild loses no descendant."""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        root = Path(self.directory.name)
        tests = root / "tests"
        tests.mkdir()
        (tests / "test_spawner.py").write_text(SPAWNER_MODULE, encoding="utf-8")
        self.pid_file = root / "grandchild.pid"
        environment = dict(os.environ)
        environment["PYTHONPATH"] = str(tests)
        environment[PID_FILE_VARIABLE] = str(self.pid_file)
        self.process = shard_runner.start_shard_process(
            str(root), environment, "test_spawner.Spawner")
        self.addCleanup(self.stop_shard)
        self.grandchild = self.wait_for_grandchild()
        self.addCleanup(kill_by_pid, self.grandchild)

    def stop_shard(self):
        """Kill and reap the shard whatever the test left behind."""
        if self.process.poll() is None:
            self.process.kill()
        self.process.communicate(timeout=STARTUP_TIMEOUT_SECONDS)
        shard_runner.release_windows_job(self.process)

    def wait_for_grandchild(self) -> int:
        """Return the grandchild process ID once the grandchild records it."""
        deadline = time.monotonic() + STARTUP_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            if self.pid_file.is_file():
                return int(self.pid_file.read_text(encoding="utf-8"))
            time.sleep(POLL_SECONDS)
        self.fail("the shard grandchild never started")

    def failed_group_stop(self, stack: contextlib.ExitStack) -> None:
        """Make the platform's group stop fail the way the issue describes."""
        if os.name == "nt":
            failed = subprocess.CompletedProcess(["taskkill"], TASKKILL_FAILURE_CODE)
            stack.enter_context(patch.object(shard_runner.subprocess, "run",
                                             return_value=failed))
        else:
            stack.enter_context(patch.object(shard_runner.os, "killpg",
                                             side_effect=PermissionError("refused")))

    def test_failed_group_stop_stops_grandchild(self):
        stderr = io.StringIO()
        with contextlib.ExitStack() as stack:
            self.failed_group_stop(stack)
            stack.enter_context(contextlib.redirect_stderr(stderr))
            started = time.monotonic()
            _stdout, shard_stderr, timed_out = shard_runner.collect_shard_output(
                self.process, SHORT_TIMEOUT_SECONDS)
            elapsed = time.monotonic() - started
        self.assertTrue(timed_out)
        self.assertFalse(process_running(self.grandchild))
        self.assertNotIn("waiting for pipes", shard_stderr)
        self.assertLess(elapsed, SHORT_TIMEOUT_SECONDS
                        + shard_runner.PROCESS_SHUTDOWN_TIMEOUT_SECONDS)

    def refuse_grandchild_kill(self, stack: contextlib.ExitStack) -> None:
        """Make the forced kill of the grandchild fail and leave it running.

        On POSIX the real force_kill_pid runs, and os.kill raises
        PermissionError for the grandchild only. Every other process gets a
        real signal. The Windows kill path calls TerminateProcess, not
        os.kill, so Windows replaces force_kill_pid.
        """
        if os.name == "nt":
            stack.enter_context(patch.object(shard_runner, "force_kill_pid"))
            return
        real_kill = os.kill

        def refuse_grandchild(pid: int, signal_number: int) -> None:
            if pid == self.grandchild and signal_number == signal.SIGKILL:
                raise PermissionError("refused")
            real_kill(pid, signal_number)

        stack.enter_context(patch.object(shard_runner.os, "kill", refuse_grandchild))

    def test_unkillable_grandchild_is_reported(self):
        stderr = io.StringIO()
        with contextlib.ExitStack() as stack:
            self.failed_group_stop(stack)
            stack.enter_context(patch.object(shard_runner, "terminate_windows_job",
                                             return_value=False))
            self.refuse_grandchild_kill(stack)
            stack.enter_context(contextlib.redirect_stderr(stderr))
            shard_runner.terminate_process_tree(self.process)
        report = stderr.getvalue()
        self.assertIn(f"process {self.grandchild} did not exit after a forced kill", report)
        if os.name != "nt":
            self.assertIn(f"could not kill process {self.grandchild} (refused)", report)
        self.assertTrue(process_running(self.grandchild))


if __name__ == "__main__":
    unittest.main()
