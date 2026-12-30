#!/usr/bin/env python3
"""Free text that starts with a dash is not an option group."""
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "hooks"))

import _gate_core

OWNER = "example-owner"
LABEL_REASON = "agents never add, remove, or change labels (Rule 23)"
TOKEN_REASON = "gh auth prints the account token into agent context"


def verdict(args: list) -> tuple:
    """Return the decision and reason for one GitHub CLI argument list."""
    return _gate_core.github_cli_verdict(args, repo_owner=OWNER)


class TextValueTest(unittest.TestCase):
    """gh rejects a group with a space, so such a token is always text."""

    def test_bullet_text_passes(self):
        for text in ("- closes login bug", "- used label names", "- see README", "-", "-- note"):
            with self.subTest(text=text):
                self.assertEqual(
                    verdict(["pr", "create", "--title", "x", "--body", text]), ("", ""))

    def test_bullet_text_keeps_base(self):
        with tempfile.TemporaryDirectory() as root:
            self.assertEqual(
                _gate_core.pull_request_base_verdict(
                    ["pr", "create", "--base", "main", "--body", "- see B side"], root),
                ("", ""))

    def test_option_after_text_denies(self):
        self.assertEqual(
            verdict(["pr", "create", "--body", "- closes login bug", "-dl", "bug"]),
            ("deny", LABEL_REASON))


class FlagValueTest(unittest.TestCase):
    """An `=` after a flag letter ends the group and hides no option."""

    def test_flag_value_keeps_token_denial(self):
        for option in ("-t=true", "-at=true", "-ta=true"):
            with self.subTest(option=option):
                self.assertEqual(verdict(["auth", "status", option]), ("deny", TOKEN_REASON))

    def test_flag_value_keeps_label_denial(self):
        self.assertEqual(
            verdict(["pr", "create", "-d=true", "-l", "bug"]), ("deny", LABEL_REASON))

    def test_api_flag_value_denies_method(self):
        self.assertEqual(
            verdict(["api", "repos/o/r", "-i=true", "-XDELETE"]),
            ("deny", "gh api can mutate hosted GitHub resources"))

    def test_leading_equals_denies(self):
        decision, reason = verdict(["api", "repos/o/r", "-=x"])
        self.assertEqual(decision, "deny")
        self.assertIn("outside the gate's reviewed list", reason)


if __name__ == "__main__":
    unittest.main()
