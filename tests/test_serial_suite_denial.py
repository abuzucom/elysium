#!/usr/bin/env python3
"""The command gate denies serial full-suite unittest discovery."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.test_command_execution_gate import _load_gate_module
from tests.test_enforce_branch_name import REPO_ROOT

PROJECT_DIR = str(REPO_ROOT)
SERIAL_REASON_PREFIX = "Serial full-suite run."
PARALLEL_RUNNER = "python scripts/run_tests.py"

FULL_SUITE_COMMANDS = (
    "python -m unittest discover",
    "python3 -m unittest discover",
    "python -m unittest discover -v",
    "python -m unittest discover -s tests",
    "python -m unittest discover -s ./tests",
    "python -m unittest discover -s .",
    "python -m unittest discover --start-directory tests -q",
    "python -m unittest discover -s tests -t . -p test_*.py -v",
    "python -m unittest discover -p test*.py",
    "python -m unittest discover --pattern *.py",
    "python -m unittest discover -p *",
)
FOCUSED_COMMANDS = (
    "python -m unittest tests.test_gate_parity -v",
    "python -m unittest discover -s tests -p test_gate*.py",
    "python -m unittest discover --start-directory tests --pattern test_gate*.py",
    "python -m unittest discover -p test_serial_suite_denial.py",
)
CHAIN_COMMANDS = (
    "ruff check src && python -m unittest discover -s tests",
    "python -m unittest tests.test_gate_parity && python -m unittest discover",
)


class SerialSuiteDenialTest(unittest.TestCase):
    """Deny full-suite discovery when the parallel runner exists."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.gate = _load_gate_module()

    def decide(self, command: str, project_dir: str = PROJECT_DIR) -> tuple:
        """Return the untrusted gate decision for one command."""
        with patch.object(self.gate, "_trusted_project", return_value=False):
            return self.gate.workflow_decision(command, project_dir)

    def assert_serial_denial(self, command: str) -> None:
        """Require a deny verdict that names the parallel runner."""
        decision, reason = self.decide(command)
        self.assertEqual(decision, "deny")
        self.assertTrue(reason.startswith(SERIAL_REASON_PREFIX), reason)
        self.assertIn(PARALLEL_RUNNER, reason)
        self.assertIn("python -m unittest tests.<module>", reason)

    def test_full_suite_discovery_denied(self) -> None:
        for command in FULL_SUITE_COMMANDS:
            with self.subTest(command=command):
                self.assert_serial_denial(command)

    def test_focused_runs_stay_allowed(self) -> None:
        for command in FOCUSED_COMMANDS:
            with self.subTest(command=command):
                self.assertEqual(self.decide(command), ("allow", ""))

    def test_chain_with_full_suite_denied(self) -> None:
        for command in CHAIN_COMMANDS:
            with self.subTest(command=command):
                self.assert_serial_denial(command)

    def test_full_suite_never_read_only(self) -> None:
        for command in FULL_SUITE_COMMANDS:
            with self.subTest(command=command):
                self.assertFalse(self.gate.read_only_workflow(command, PROJECT_DIR))

    def test_missing_runner_keeps_allow(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            project = Path(temporary).resolve()
            (project / "tests").mkdir()
            for command in ("python -m unittest discover", "python -m unittest discover -s tests"):
                with self.subTest(command=command):
                    self.assertEqual(self.decide(command, str(project)), ("allow", ""))

    def test_runner_directory_keeps_allow(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            project = Path(temporary).resolve()
            (project / "tests").mkdir()
            (project / "scripts" / "run_tests.py").mkdir(parents=True)
            self.assertEqual(self.decide("python -m unittest discover", str(project)), ("allow", ""))

    def test_runner_file_enables_denial(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            project = Path(temporary).resolve()
            (project / "tests").mkdir()
            (project / "scripts").mkdir()
            (project / "scripts" / "run_tests.py").write_text("", encoding="utf-8")
            decision, reason = self.decide("python -m unittest discover -s tests", str(project))
            self.assertEqual(decision, "deny")
            self.assertTrue(reason.startswith(SERIAL_REASON_PREFIX), reason)


if __name__ == "__main__":
    unittest.main()
