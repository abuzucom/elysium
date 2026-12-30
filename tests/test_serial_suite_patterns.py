#!/usr/bin/env python3
"""Broad discovery patterns count as a serial full-suite run."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.test_command_execution_gate import _load_gate_module
from tests.test_enforce_branch_name import REPO_ROOT

PROJECT_DIR = str(REPO_ROOT)
SERIAL_REASON_PREFIX = "Serial full-suite run."
BROAD_PATTERNS = ("t*.py", "*test*.py", "te*", "test*a.py", "testgate*.py")
NARROW_PATTERNS = ("test_gate*.py", "test_serial_suite_denial.py")
FULL_SUITE_STARTS = ((), ("-s", "tests"), ("-s", "."))


def _discover_command(start: tuple, pattern: str) -> str:
    """Return one discovery command with an optional start directory."""
    return " ".join(("python", "-m", "unittest", "discover", *start, "-p", pattern))


class SerialSuitePatternTest(unittest.TestCase):
    """Deny broad patterns and keep literal test_ prefixes allowed."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.gate = _load_gate_module()

    def decide(self, command: str, project_dir: str = PROJECT_DIR) -> tuple:
        """Return the untrusted gate decision for one command."""
        with patch.object(self.gate, "_trusted_project", return_value=False):
            return self.gate.workflow_decision(command, project_dir)

    def test_broad_patterns_denied(self) -> None:
        for start in FULL_SUITE_STARTS:
            for pattern in BROAD_PATTERNS:
                command = _discover_command(start, pattern)
                with self.subTest(command=command):
                    decision, reason = self.decide(command)
                    self.assertEqual(decision, "deny")
                    self.assertTrue(reason.startswith(SERIAL_REASON_PREFIX), reason)

    def test_denial_names_narrow_form(self) -> None:
        _decision, reason = self.decide(_discover_command(("-s", "tests"), "t*.py"))
        self.assertIn("-p test_<name>*.py", reason)

    def test_narrow_patterns_stay_allowed(self) -> None:
        for start in FULL_SUITE_STARTS:
            for pattern in NARROW_PATTERNS:
                command = _discover_command(start, pattern)
                with self.subTest(command=command):
                    self.assertEqual(self.decide(command), ("allow", ""))

    def test_subdirectory_broad_pattern_allowed(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            project = Path(temporary).resolve()
            (project / "tests" / "unit").mkdir(parents=True)
            (project / "scripts").mkdir()
            (project / "scripts" / "run_tests.py").write_text("", encoding="utf-8")
            command = _discover_command(("-s", "tests/unit"), "t*.py")
            self.assertEqual(self.decide(command, str(project)), ("allow", ""))

    def test_missing_runner_allows_broad(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            project = Path(temporary).resolve()
            (project / "tests").mkdir()
            command = _discover_command(("-s", "tests"), "t*.py")
            self.assertEqual(self.decide(command, str(project)), ("allow", ""))


if __name__ == "__main__":
    unittest.main()
