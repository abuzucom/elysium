#!/usr/bin/env python3
"""Test the scanner contract behind the conflict-marker finding.

scripts/check_gate_adoption.py loads check_content from
scripts/check_conflict_markers.py. A scanner that is absent or lacks the
function must leave the generic finding in place, so the checker still fails.
"""
import functools
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS_DIRECTORY = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS_DIRECTORY))
import check_conflict_markers
import check_gate_adoption

CONFLICTED_SOURCE = "<<<<<<< HEAD\nVALUE = 1\n=======\nVALUE = 2\n>>>>>>> incoming\n"
BROKEN_SOURCE = "def broken(:\n"
HOOK_RELATIVE = "hooks/sample_gate.py"


class ScannerContractTest(unittest.TestCase):
    """The scanner reports markers and stays silent on plain syntax errors."""

    def test_markers_yield_findings(self) -> None:
        findings = check_conflict_markers.check_content(CONFLICTED_SOURCE, HOOK_RELATIVE)
        self.assertTrue(findings)
        self.assertIn(HOOK_RELATIVE, findings[0])

    def test_syntax_error_yields_nothing(self) -> None:
        self.assertEqual(check_conflict_markers.check_content(BROKEN_SOURCE, HOOK_RELATIVE), [])


class ScannerFallbackTest(unittest.TestCase):
    """A missing or malformed scanner keeps the generic unreadable finding."""

    def setUp(self) -> None:
        check_gate_adoption._load_conflict_module.cache_clear()
        self.addCleanup(check_gate_adoption._load_conflict_module.cache_clear)

    def make_checker_root(self, scanner_source: str | None) -> Path:
        """Return a scratch checker root holding an optional scanner file."""
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        (root / "scripts").mkdir()
        if scanner_source is not None:
            (root / check_gate_adoption.CONFLICT_MODULE).write_text(
                scanner_source, encoding="utf-8")
        return root

    def finding_for(self, checker_root: Path) -> str:
        """Return the finding for a conflicted hook under one checker root."""
        error = SyntaxError("invalid syntax")
        with patch.object(check_gate_adoption, "CHECKER_ROOT", checker_root):
            return check_gate_adoption._unreadable_hook_finding(
                "sample_gate.py", CONFLICTED_SOURCE, error)

    def test_absent_scanner_keeps_unreadable(self) -> None:
        finding = self.finding_for(self.make_checker_root(None))
        self.assertIn("is unreadable", finding)

    def test_scanner_without_function_unreadable(self) -> None:
        finding = self.finding_for(self.make_checker_root("VALUE = 1\n"))
        self.assertIn("is unreadable", finding)

    def test_broken_scanner_keeps_unreadable(self) -> None:
        finding = self.finding_for(self.make_checker_root(CONFLICTED_SOURCE))
        self.assertIn("is unreadable", finding)


if __name__ == "__main__":
    unittest.main()
