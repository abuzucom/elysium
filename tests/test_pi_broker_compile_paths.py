#!/usr/bin/env python3
"""The broker compiles gate path modules and refuses a broken gate module."""
import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
BROKEN_MODULE = "    return 1\n"


def load_broker():
    """Load the Pi broker module from its checked-in path."""
    spec = importlib.util.spec_from_file_location(
        "pi_broker_compile_paths", ROOT / "broker" / "pi_broker.py")
    broker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(broker)
    return broker


class CompiledPathTest(unittest.TestCase):
    """compiled_snapshot_paths picks gate directories and gate modules only."""

    def setUp(self):
        self.broker = load_broker()
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.snapshot = Path(temporary.name)
        (self.snapshot / "hooks").mkdir()
        (self.snapshot / "hooks" / "gate.py").write_text("VALUE = 1\n", encoding="utf-8")
        (self.snapshot / "gate_entry.py").write_text("VALUE = 2\n", encoding="utf-8")
        (self.snapshot / "notes.md").write_text("text\n", encoding="utf-8")
        (self.snapshot / "cases").mkdir()
        (self.snapshot / "cases" / "input.py").write_text(BROKEN_MODULE, encoding="utf-8")

    def compiled(self) -> list:
        """Return the compiled paths under a fixed gate path list."""
        gate_paths = ("hooks", "gate_entry.py", "notes.md", "absent")
        with patch.object(self.broker, "GATE_PATHS", gate_paths):
            return self.broker.compiled_snapshot_paths(self.snapshot)

    def test_gate_file_entry_compiled(self):
        self.assertEqual(self.compiled(), [str(self.snapshot / "hooks"),
                                           str(self.snapshot / "gate_entry.py")])

    def test_fixture_outside_paths_ignored(self):
        with patch.object(self.broker, "GATE_PATHS", ("hooks",)):
            self.broker.precompile_snapshot(self.snapshot)
        self.assertFalse((self.snapshot / "cases" / "__pycache__").exists())
        self.assertTrue(any((self.snapshot / "hooks" / "__pycache__").iterdir()))

    def test_broken_gate_module_refused(self):
        (self.snapshot / "hooks" / "broken.py").write_text(BROKEN_MODULE, encoding="utf-8")
        with patch.object(self.broker, "GATE_PATHS", ("hooks",)):
            with self.assertRaises(OSError):
                self.broker.precompile_snapshot(self.snapshot)


if __name__ == "__main__":
    unittest.main()
