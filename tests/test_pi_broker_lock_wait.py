#!/usr/bin/env python3
"""The pi broker waits for a held state lock up to a deadline and unlocks."""
import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.shard_guard_timeout import read_guard_timeout_seconds

ROOT = Path(__file__).resolve().parent.parent
BROKER = ROOT / "broker" / "pi_broker.py"
LOCK_NAME = "decisions.lock"
# The earlier retry budget slept about two seconds in total. A three second
# hold therefore outlasts it and stays well inside the ten second deadline.
LONG_HOLD_SECONDS = 3.0
SHORT_DEADLINE_SECONDS = 0.3
DEADLINE_HOLD_SECONDS = 2.0
HOLDER_START_SECONDS = read_guard_timeout_seconds()
# A second process holds the lock through the broker's own lock code.
HOLDER_SOURCE = "\n".join((
    "import importlib.util",
    "import sys",
    "import time",
    "from pathlib import Path",
    "spec = importlib.util.spec_from_file_location('pi_broker_holder', sys.argv[1])",
    "broker = importlib.util.module_from_spec(spec)",
    "spec.loader.exec_module(broker)",
    "with broker.state_lock(Path(sys.argv[2]), sys.argv[3]):",
    "    print('held', flush=True)",
    "    time.sleep(float(sys.argv[4]))",
))


def load_broker():
    """Return a fresh broker module loaded from the broker directory."""
    spec = importlib.util.spec_from_file_location("pi_broker_lock_wait", BROKER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def start_holder(directory: str, seconds: float) -> subprocess.Popen:
    """Start a process that holds the lock and return once it holds it."""
    holder = subprocess.Popen(
        [sys.executable, "-I", "-c", HOLDER_SOURCE, str(BROKER), directory, LOCK_NAME,
         str(seconds)],
        stdout=subprocess.PIPE, text=True)
    # A holder that fails to start closes its output, so the read returns.
    line = holder.stdout.readline()
    if line.strip() != "held":
        holder.kill()
        holder.wait()
        raise AssertionError("the lock holder process never took the lock")
    return holder


def stop_holder(holder: subprocess.Popen) -> None:
    """Wait for the holder process and close its output."""
    holder.wait(timeout=HOLDER_START_SECONDS)
    holder.stdout.close()


class LockWaitTest(unittest.TestCase):
    """A held lock delays a broker call until the holder lets go."""

    def test_lock_wait_outlasts_hold(self):
        broker = load_broker()
        with tempfile.TemporaryDirectory() as temporary:
            holder = start_holder(temporary, LONG_HOLD_SECONDS)
            try:
                with broker.state_lock(Path(temporary), LOCK_NAME):
                    acquired = True
            finally:
                stop_holder(holder)
        self.assertTrue(acquired)

    def test_lock_deadline_raises(self):
        broker = load_broker()
        with tempfile.TemporaryDirectory() as temporary, \
                mock.patch.object(broker, "LOCK_WAIT_SECONDS", SHORT_DEADLINE_SECONDS):
            holder = start_holder(temporary, DEADLINE_HOLD_SECONDS)
            try:
                with self.assertRaisesRegex(OSError, "stayed held"):
                    with broker.state_lock(Path(temporary), LOCK_NAME):
                        pass
            finally:
                stop_holder(holder)


@unittest.skipIf(os.name == "nt", "flock exists only on POSIX")
class ExplicitUnlockTest(unittest.TestCase):
    """The broker releases the lock itself before the file closes."""

    def test_lock_released_explicitly(self):
        import fcntl
        broker = load_broker()
        with tempfile.TemporaryDirectory() as temporary, \
                mock.patch("fcntl.flock", wraps=fcntl.flock) as recorded:
            with broker.state_lock(Path(temporary), LOCK_NAME):
                pass
        operations = [call.args[1] for call in recorded.call_args_list]
        self.assertIn(fcntl.LOCK_UN, operations)


@unittest.skipUnless(os.name == "nt", "msvcrt exists only on Windows")
class WindowsExplicitUnlockTest(unittest.TestCase):
    """The broker releases the Windows byte lock itself before the file closes."""

    def test_windows_lock_released_explicitly(self):
        import msvcrt
        broker = load_broker()
        with tempfile.TemporaryDirectory() as temporary, \
                mock.patch("msvcrt.locking", wraps=msvcrt.locking) as recorded:
            with broker.state_lock(Path(temporary), LOCK_NAME):
                pass
        operations = [call.args[1] for call in recorded.call_args_list]
        self.assertEqual(operations, [msvcrt.LK_NBLCK, msvcrt.LK_UNLCK])


if __name__ == "__main__":
    unittest.main()
