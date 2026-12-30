#!/usr/bin/env python3
"""The pi broker retries only lock contention and waits the full deadline."""
import errno
import importlib.util
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from tests.test_pi_broker_lock_wait import LOCK_NAME, start_holder, stop_holder

ROOT = Path(__file__).resolve().parent.parent
BROKER = ROOT / "broker" / "pi_broker.py"
SHORT_DEADLINE_SECONDS = 0.3
# The hold outlasts the deadline by a wide margin. A wait that ends near the
# hold end would mean the broker ignored its deadline.
LONG_HOLD_SECONDS = 3.0
LATEST_DEADLINE_FAILURE_SECONDS = 2.5
# A permanent error must fail well before the patched deadline ends.
PERMANENT_ERROR_DEADLINE_SECONDS = 2.0
FAST_FAILURE_SECONDS = 1.0


def load_broker():
    """Return a fresh broker module loaded from the broker directory."""
    spec = importlib.util.spec_from_file_location("pi_broker_lock_errors", BROKER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def refuse_with_bad_descriptor(_stream) -> None:
    """Stand in for a lock call that fails for a reason other than contention."""
    raise OSError(errno.EBADF, "bad file descriptor")


class LockErrorTest(unittest.TestCase):
    """A permanent lock error fails at once with its own cause."""

    def test_permanent_error_fails_fast(self):
        broker = load_broker()
        with tempfile.TemporaryDirectory() as temporary, \
                mock.patch.object(broker, "LOCK_WAIT_SECONDS", PERMANENT_ERROR_DEADLINE_SECONDS), \
                mock.patch.object(broker, "_lock_once", side_effect=refuse_with_bad_descriptor):
            started = time.monotonic()
            with self.assertRaises(OSError) as caught:
                with broker.state_lock(Path(temporary), LOCK_NAME):
                    pass
            elapsed = time.monotonic() - started
        self.assertEqual(caught.exception.errno, errno.EBADF)
        self.assertNotIn("stayed held", str(caught.exception))
        self.assertLess(elapsed, FAST_FAILURE_SECONDS)


class LockDeadlineTimingTest(unittest.TestCase):
    """A held lock fails only after the configured deadline passes."""

    def test_deadline_waits_full_interval(self):
        broker = load_broker()
        with tempfile.TemporaryDirectory() as temporary, \
                mock.patch.object(broker, "LOCK_WAIT_SECONDS", SHORT_DEADLINE_SECONDS):
            holder = start_holder(temporary, LONG_HOLD_SECONDS)
            try:
                started = time.monotonic()
                with self.assertRaisesRegex(OSError, "stayed held"):
                    with broker.state_lock(Path(temporary), LOCK_NAME):
                        pass
                elapsed = time.monotonic() - started
            finally:
                stop_holder(holder)
        self.assertGreaterEqual(elapsed, SHORT_DEADLINE_SECONDS)
        self.assertLess(elapsed, LATEST_DEADLINE_FAILURE_SECONDS)


if __name__ == "__main__":
    unittest.main()
