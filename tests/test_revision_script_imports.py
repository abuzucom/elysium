#!/usr/bin/env python3
"""Revision verification resolves transaction script imports at the target.

The Bash gate runs as a subprocess in a scratch repository.
"""
import tempfile
import unittest
from pathlib import Path

from tests.test_staged_gate_edits import VALID_MODULE, run_git, run_shell_gate

TRANSACTION_SCRIPT = "scripts/complete_gate_adoption.py"
IMPORTED_SCRIPT = "scripts/trusted_git.py"
IMPORTING_SOURCE = "import trusted_git\n"
CHANGED_MODULE = VALID_MODULE + "\n\nEXTRA = 2\n"


class RevisionScriptImportTest(unittest.TestCase):
    """A target revision passes only when its script imports exist there."""

    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.repository = Path(self.directory.name)
        run_git(self.repository, "init", "-q", "-b", "main")
        (self.repository / "hooks").mkdir()
        (self.repository / "scripts").mkdir()
        self.module = self.repository / "hooks" / "_sample.py"
        self.module.write_text(VALID_MODULE, encoding="utf-8")
        (self.repository / TRANSACTION_SCRIPT).write_text(IMPORTING_SOURCE, encoding="utf-8")
        (self.repository / IMPORTED_SCRIPT).write_text("VALUE = 1\n", encoding="utf-8")
        run_git(self.repository, "add", "-A")
        run_git(self.repository, "commit", "-q", "-m", "with script")
        run_git(self.repository, "branch", "with-script")
        run_git(self.repository, "rm", "-q", IMPORTED_SCRIPT)
        run_git(self.repository, "commit", "-q", "-m", "without script")
        run_git(self.repository, "branch", "without-script")
        self.module.write_text(CHANGED_MODULE, encoding="utf-8")
        (self.repository / IMPORTED_SCRIPT).write_text("VALUE = 1\n", encoding="utf-8")
        run_git(self.repository, "add", "-A")
        run_git(self.repository, "commit", "-q", "-m", "changed hook")

    def tearDown(self) -> None:
        self.directory.cleanup()

    def test_present_script_import_passes(self) -> None:
        decision, reason = run_shell_gate("git switch with-script", self.repository)
        self.assertNotEqual(decision, "deny", reason)

    def test_absent_script_import_denies(self) -> None:
        decision, reason = run_shell_gate("git switch without-script", self.repository)
        self.assertEqual(decision, "deny")
        self.assertIn("fail static verification", reason)


if __name__ == "__main__":
    unittest.main()
