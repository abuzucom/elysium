#!/usr/bin/env python3
"""Revision verification skips an unsupported script outside the gate set.

The Bash gate runs as a subprocess in a scratch repository.
"""
import tempfile
import unittest
from pathlib import Path

from tests.test_staged_gate_edits import VALID_MODULE, run_git, run_shell_gate

UNSUPPORTED_SCRIPT = "scripts/bad-name.py"
IMPORTED_SCRIPT = "scripts/trusted_git.py"
TRANSACTION_SCRIPT = "scripts/complete_gate_adoption.py"
CHANGED_MODULE = VALID_MODULE + "\n\nEXTRA = 2\n"


class UnsupportedScriptTest(unittest.TestCase):
    """A badly named script outside the gate set does not block a branch move."""

    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.repository = Path(self.directory.name)
        run_git(self.repository, "init", "-q", "-b", "main")
        (self.repository / "hooks").mkdir()
        (self.repository / "scripts").mkdir()
        self.module = self.repository / "hooks" / "_sample.py"
        self.module.write_text(VALID_MODULE, encoding="utf-8")
        (self.repository / TRANSACTION_SCRIPT).write_text("import trusted_git\n", encoding="utf-8")
        (self.repository / IMPORTED_SCRIPT).write_text("VALUE = 1\n", encoding="utf-8")
        (self.repository / UNSUPPORTED_SCRIPT).write_text("VALUE = 1\n", encoding="utf-8")
        run_git(self.repository, "add", "-A")
        run_git(self.repository, "commit", "-q", "-m", "scripts")
        run_git(self.repository, "branch", "with-scripts")
        self.module.write_text(CHANGED_MODULE, encoding="utf-8")
        run_git(self.repository, "commit", "-q", "-am", "changed hook")

    def tearDown(self) -> None:
        self.directory.cleanup()

    def test_unsupported_script_name_skipped(self) -> None:
        decision, reason = run_shell_gate("git switch with-scripts", self.repository)
        self.assertNotEqual(decision, "deny", reason)


if __name__ == "__main__":
    unittest.main()
