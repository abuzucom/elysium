#!/usr/bin/env python3
"""The serial-suite gate compares start directories by file identity."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.test_command_execution_gate import _load_gate_module

SERIAL_REASON_PREFIX = "Serial full-suite run."
DISCOVER = "python -m unittest discover"
CASE_VARIANT = "TESTS"


def _runner_project(root: Path, with_tests: bool = True) -> str:
    """Create a project with the parallel runner and an optional tests tree."""
    if with_tests:
        (root / "tests" / "unit").mkdir(parents=True)
    (root / "scripts").mkdir()
    (root / "scripts" / "run_tests.py").write_text("", encoding="utf-8")
    return str(root)


def _link_or_skip(case: unittest.TestCase, link: Path, target: Path) -> None:
    """Create a directory symlink or skip where the platform refuses it."""
    try:
        os.symlink(target, link, target_is_directory=True)
    except (OSError, NotImplementedError) as error:
        case.skipTest(f"directory symlinks unavailable: {error}")


class SerialSuiteDirectoryIdentityTest(unittest.TestCase):
    """Deny every spelling and link that reaches the full-suite directory."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.gate = _load_gate_module()

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()

    def decide(self, command: str, project_dir: str) -> tuple:
        """Return the untrusted gate decision for one command."""
        with patch.object(self.gate, "_trusted_project", return_value=False):
            return self.gate.workflow_decision(command, project_dir)

    def assert_serial_denial(self, command: str, project_dir: str) -> None:
        """Require the serial full-suite deny verdict."""
        decision, reason = self.decide(command, project_dir)
        self.assertEqual(decision, "deny")
        self.assertTrue(reason.startswith(SERIAL_REASON_PREFIX), reason)

    def test_tests_symlink_denied(self) -> None:
        project = _runner_project(self.root)
        _link_or_skip(self, self.root / "alias", self.root / "tests")
        self.assert_serial_denial(f"{DISCOVER} -s alias", project)

    def test_subdirectory_symlink_allowed(self) -> None:
        project = _runner_project(self.root)
        _link_or_skip(self, self.root / "unit_alias", self.root / "tests" / "unit")
        self.assertEqual(self.decide(f"{DISCOVER} -s unit_alias", project), ("allow", ""))

    def test_case_variant_denied_insensitive(self) -> None:
        project = _runner_project(self.root)
        if not (self.root / CASE_VARIANT).exists():
            self.skipTest("temporary filesystem is case-sensitive")
        self.assert_serial_denial(f"{DISCOVER} -s {CASE_VARIANT}", project)

    def test_case_variant_allowed_sensitive(self) -> None:
        project = _runner_project(self.root)
        if (self.root / CASE_VARIANT).exists():
            self.skipTest("temporary filesystem is case-insensitive")
        self.assertEqual(self.decide(f"{DISCOVER} -s {CASE_VARIANT}", project), ("allow", ""))

    def test_plain_spellings_still_denied(self) -> None:
        project = _runner_project(self.root)
        for command in (DISCOVER, f"{DISCOVER} -s tests", f"{DISCOVER} -s ./tests"):
            with self.subTest(command=command):
                self.assert_serial_denial(command, project)

    def test_missing_tests_root_denied(self) -> None:
        project = _runner_project(self.root, with_tests=False)
        self.assert_serial_denial(DISCOVER, project)


if __name__ == "__main__":
    unittest.main()
