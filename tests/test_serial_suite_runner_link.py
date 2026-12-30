#!/usr/bin/env python3
"""A parallel runner reached through a symlink still enables the serial-suite denial."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.test_command_execution_gate import _load_gate_module

SERIAL_REASON_PREFIX = "Serial full-suite run."
DISCOVER = "python -m unittest discover"


class RunnerLinkTest(unittest.TestCase):
    """Follow a runner link to its target before deciding the runner exists."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.gate = _load_gate_module()

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        (self.root / "tests").mkdir()
        (self.root / "scripts").mkdir()
        self.runner = self.root / "scripts" / "run_tests.py"

    def link_runner_or_skip(self, target: Path, is_directory: bool = False) -> None:
        """Point the runner path at a target or skip where links are unavailable."""
        try:
            os.symlink(target, self.runner, target_is_directory=is_directory)
        except (OSError, NotImplementedError) as error:
            self.skipTest(f"symlinks unavailable: {error}")

    def decide(self, command: str) -> tuple:
        """Return the untrusted gate decision for one command."""
        with patch.object(self.gate, "_trusted_project", return_value=False):
            return self.gate.workflow_decision(command, str(self.root))

    def test_file_link_enables_denial(self) -> None:
        target = self.root / "runner_impl.py"
        target.write_text("", encoding="utf-8")
        self.link_runner_or_skip(target)
        decision, reason = self.decide(DISCOVER)
        self.assertEqual(decision, "deny")
        self.assertTrue(reason.startswith(SERIAL_REASON_PREFIX), reason)

    def test_directory_link_keeps_allow(self) -> None:
        target = self.root / "runner_dir"
        target.mkdir()
        self.link_runner_or_skip(target, is_directory=True)
        self.assertEqual(self.decide(DISCOVER), ("allow", ""))

    def test_dangling_link_keeps_allow(self) -> None:
        self.link_runner_or_skip(self.root / "missing_runner.py")
        self.assertEqual(self.decide(DISCOVER), ("allow", ""))


if __name__ == "__main__":
    unittest.main()
