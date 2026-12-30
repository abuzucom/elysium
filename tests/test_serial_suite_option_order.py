#!/usr/bin/env python3
"""The serial-suite gate reads repeated discovery options like unittest does."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.test_command_execution_gate import _load_gate_module
from tests.test_enforce_branch_name import REPO_ROOT

PROJECT_DIR = str(REPO_ROOT)
SERIAL_REASON_PREFIX = "Serial full-suite run."
DISCOVER = "python -m unittest discover"
# unittest's argparse keeps the last value of each option, whatever spelling set it.
LAST_VALUE_FULL_SUITE = (
    f"{DISCOVER} -s tests/unit --start-directory .",
    f"{DISCOVER} --start-directory tests/unit -s .",
    f"{DISCOVER} -p test_gate*.py --pattern t*.py",
    f"{DISCOVER} --pattern test_gate*.py -p t*.py",
)
LAST_VALUE_NARROW = (
    f"{DISCOVER} -s . --start-directory tests/unit",
    f"{DISCOVER} --start-directory . -s tests/unit",
    f"{DISCOVER} --pattern t*.py -p test_gate*.py",
    f"{DISCOVER} -p t*.py --pattern test_gate*.py",
)
# The top-level option sets the import root. Discovery still starts at the default directory.
TOP_LEVEL_ONLY = (
    f"{DISCOVER} -t tests",
    f"{DISCOVER} -t .",
    f"{DISCOVER} --top-level-directory .",
)
# These glob characters fall outside the accepted pattern alphabet.
UNACCEPTED_GLOBS = (
    f"{DISCOVER} -p test_?.py",
    f"{DISCOVER} -p test_[a-z]*.py",
)


def _runner_project(root: Path) -> str:
    """Create a project with the parallel runner and a test subdirectory."""
    (root / "tests" / "unit").mkdir(parents=True)
    (root / "scripts").mkdir()
    (root / "scripts" / "run_tests.py").write_text("", encoding="utf-8")
    return str(root)


class SerialSuiteOptionOrderTest(unittest.TestCase):
    """Classify discovery by the effective option values."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.gate = _load_gate_module()

    def decide(self, command: str, project_dir: str = PROJECT_DIR) -> tuple:
        """Return the untrusted gate decision for one command."""
        with patch.object(self.gate, "_trusted_project", return_value=False):
            return self.gate.workflow_decision(command, project_dir)

    def assert_serial_denial(self, command: str, project_dir: str) -> None:
        """Require the serial full-suite deny verdict."""
        decision, reason = self.decide(command, project_dir)
        self.assertEqual(decision, "deny")
        self.assertTrue(reason.startswith(SERIAL_REASON_PREFIX), reason)

    def test_last_full_value_denied(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            project = _runner_project(Path(temporary).resolve())
            for command in LAST_VALUE_FULL_SUITE:
                with self.subTest(command=command):
                    self.assert_serial_denial(command, project)

    def test_last_narrow_value_allowed(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            project = _runner_project(Path(temporary).resolve())
            for command in LAST_VALUE_NARROW:
                with self.subTest(command=command):
                    self.assertEqual(self.decide(command, project), ("allow", ""))

    def test_top_level_alone_denied(self) -> None:
        for command in TOP_LEVEL_ONLY:
            with self.subTest(command=command):
                self.assert_serial_denial(command, PROJECT_DIR)

    def test_unaccepted_globs_stay_unmatched(self) -> None:
        for command in UNACCEPTED_GLOBS:
            with self.subTest(command=command):
                self.assertEqual(self.decide(command), ("", ""))


if __name__ == "__main__":
    unittest.main()
