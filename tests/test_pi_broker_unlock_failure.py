#!/usr/bin/env python3
"""A failed pi broker unlock never hides the error of the locked work."""
import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
BROKER = ROOT / "broker" / "pi_broker.py"
LOCK_NAME = "decisions.lock"
BODY_MESSAGE = "the locked work failed"
UNLOCK_MESSAGE = "the unlock failed"


def load_broker():
    """Return a fresh broker module loaded from the broker directory."""
    spec = importlib.util.spec_from_file_location("pi_broker_unlock_failure", BROKER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def failing_unlock(_stream) -> None:
    """Stand in for an unlock call that the operating system refuses."""
    raise OSError(UNLOCK_MESSAGE)


class UnlockFailureTest(unittest.TestCase):
    """The broker reports the first failure and still reports a lone unlock failure."""

    def test_body_error_survives_unlock_failure(self):
        broker = load_broker()
        with tempfile.TemporaryDirectory() as temporary, \
                mock.patch.object(broker, "_unlock_once", side_effect=failing_unlock):
            with self.assertRaises(ValueError) as caught:
                with broker.state_lock(Path(temporary), LOCK_NAME):
                    raise ValueError(BODY_MESSAGE)
        self.assertEqual(str(caught.exception), BODY_MESSAGE)
        notes = getattr(caught.exception, "__notes__", [])
        self.assertTrue(any(UNLOCK_MESSAGE in note for note in notes), notes)

    def test_lone_unlock_failure_raises(self):
        broker = load_broker()
        with tempfile.TemporaryDirectory() as temporary, \
                mock.patch.object(broker, "_unlock_once", side_effect=failing_unlock):
            with self.assertRaisesRegex(OSError, UNLOCK_MESSAGE):
                with broker.state_lock(Path(temporary), LOCK_NAME):
                    pass


if __name__ == "__main__":
    unittest.main()
