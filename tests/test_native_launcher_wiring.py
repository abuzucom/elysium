#!/usr/bin/env python3
"""The launcher check, adoption check, and PR integrity check know the native checker."""
import contextlib
import io
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import check_gate_adoption
import check_gate_pr_integrity
import check_hook_launchers

NATIVE_CHECKER = "scripts/check_native_hook_launchers.py"


class NativeLauncherWiringTest(unittest.TestCase):
    """A failed native launch fails the launcher check, and the checker stays protected."""

    def test_native_failure_fails_launcher_check(self):
        stderr = io.StringIO()
        with mock.patch.object(check_hook_launchers, "check_native_launchers",
                               side_effect=ValueError("stand-in failure")), \
                mock.patch.object(os, "getcwd", return_value=str(ROOT)), \
                contextlib.redirect_stderr(stderr):
            code = check_hook_launchers.main()
        self.assertEqual(code, 1)
        self.assertIn("native hook launch verification failed", stderr.getvalue())

    def test_checker_is_required(self):
        self.assertIn(NATIVE_CHECKER, check_gate_adoption.REQUIRED_CHECKERS)

    def test_checker_is_protected(self):
        self.assertTrue(check_gate_pr_integrity.requires_approval([NATIVE_CHECKER]))


if __name__ == "__main__":
    unittest.main()
