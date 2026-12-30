#!/usr/bin/env python3
"""A start directory that resolves outside the project never counts as the full suite."""
import os
import tempfile
import unittest
from pathlib import Path

from tests.test_command_execution_gate import _load_gate_module


class OutsideStartDirectoryTest(unittest.TestCase):
    """Reject a start link whose target leaves the project tree."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.gate = _load_gate_module()

    def test_outside_link_not_full_suite(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            project = root / "project"
            outside = root / "outside"
            (project / "tests").mkdir(parents=True)
            outside.mkdir()
            try:
                os.symlink(outside, project / "escape", target_is_directory=True)
            except (OSError, NotImplementedError) as error:
                self.skipTest(f"directory symlinks unavailable: {error}")
            self.assertFalse(self.gate._full_suite_directory("escape", str(project)))

    def test_project_root_is_full_suite(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            project = Path(temporary).resolve()
            (project / "tests").mkdir()
            self.assertTrue(self.gate._full_suite_directory(".", str(project)))
            self.assertTrue(self.gate._full_suite_directory("tests", str(project)))


if __name__ == "__main__":
    unittest.main()
