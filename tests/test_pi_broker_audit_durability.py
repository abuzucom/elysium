#!/usr/bin/env python3
"""The pi broker syncs each audit record before it prints a decision."""
import contextlib
import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
BROKER = ROOT / "broker" / "pi_broker.py"
ALLOW_OUTCOME = ("allow", "", "", "")
DIGEST = "0" * 64


def load_broker():
    """Return a fresh broker module loaded from the broker directory."""
    spec = importlib.util.spec_from_file_location("pi_broker_durability", BROKER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def held_lock(directory, name):
    """Stand in for the state lock, which syncs its own file."""
    return contextlib.nullcontext()


class AuditDurabilityTest(unittest.TestCase):
    """An allow leaves the broker only after its record reaches the disk."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.state = Path(temporary.name).resolve()
        self.broker = load_broker()

    def test_failed_sync_blocks_allow(self):
        with mock.patch.object(self.broker, "state_lock", held_lock), \
                mock.patch.object(self.broker.os, "fsync", side_effect=OSError("sync failed")), \
                mock.patch("builtins.print") as printed:
            with self.assertRaises(OSError):
                self.broker.report_decision(self.state, DIGEST, "bash", ALLOW_OUTCOME)
        printed.assert_not_called()

    def test_record_is_synced(self):
        with mock.patch.object(self.broker, "state_lock", held_lock), \
                mock.patch.object(self.broker.os, "fsync") as synced, \
                mock.patch("builtins.print"):
            code = self.broker.report_decision(self.state, DIGEST, "bash", ALLOW_OUTCOME)
        self.assertEqual(code, 0)
        self.assertGreaterEqual(synced.call_count, 1)


if __name__ == "__main__":
    unittest.main()
