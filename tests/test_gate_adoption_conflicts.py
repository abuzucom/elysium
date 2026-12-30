#!/usr/bin/env python3
"""Test that the gate-adoption checker names conflict markers in hooks.

A merge that writes markers into a hook makes the file fail to parse. The
generic "unreadable" finding hides the cause and the recovery path.
"""
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import check_gate_adoption

CONFLICTED_HOOK = (
    "import os\n"
    "<<<<<<< HEAD\n"
    "VALUE = 1\n"
    "=======\n"
    "VALUE = 2\n"
    ">>>>>>> incoming\n"
)
BROKEN_HOOK = "def broken(:\n"
CONFLICT_FINDING = "unresolved merge conflict markers"


class HookConflictFindingTest(unittest.TestCase):
    """The import check reports markers by name and keeps other findings."""

    def make_hooks(self, name: str, source: str) -> Path:
        """Return a scratch root whose hooks directory holds one file."""
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        (root / "hooks").mkdir()
        (root / "hooks" / name).write_text(source, encoding="utf-8")
        return root

    def test_conflicted_hook_names_markers(self) -> None:
        root = self.make_hooks("sample_gate.py", CONFLICTED_HOOK)
        findings = check_gate_adoption.check_hook_imports(root)
        self.assertEqual(len(findings), 1, findings)
        self.assertIn("hooks/sample_gate.py", findings[0])
        self.assertIn(CONFLICT_FINDING, findings[0])

    def test_plain_syntax_error_stays_unreadable(self) -> None:
        root = self.make_hooks("sample_gate.py", BROKEN_HOOK)
        findings = check_gate_adoption.check_hook_imports(root)
        self.assertEqual(len(findings), 1, findings)
        self.assertIn("is unreadable", findings[0])
        self.assertNotIn(CONFLICT_FINDING, findings[0])


if __name__ == "__main__":
    unittest.main()
