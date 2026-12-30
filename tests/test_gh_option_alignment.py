#!/usr/bin/env python3
"""An option value never hides the option after it from the gh gate."""
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "hooks"))

import _gate_core

OWNER = "example-owner"
MUTATION_REASON = "gh api can mutate hosted GitHub resources"
FIELD_REASON = "gh api fields default to a state-changing request"


def verdict(args: list) -> tuple:
    """Return the decision and reason for one GitHub CLI argument list."""
    return _gate_core.github_cli_verdict(args, repo_owner=OWNER)


class OptionAlignmentTest(unittest.TestCase):
    """The reader consumes exactly the tokens that gh consumes as values."""

    def test_group_shaped_value_keeps_method(self):
        # gh reads the whole token after -q or -t as the value.
        for args in (["api", "repos/o/r", "-q", "-iq", "-X", "DELETE"],
                     ["api", "repos/o/r", "--jq", "-iq", "-XDELETE"],
                     ["api", "repos/o/r", "-t", "-it", "--method", "DELETE"]):
            with self.subTest(args=args):
                self.assertEqual(verdict(args), ("deny", MUTATION_REASON))

    def test_lone_equals_value_keeps_method(self):
        # gh reads -t= as the value "=", so the next token stays an option.
        for args in (["api", "repos/o/r", "-t=", "-XDELETE"],
                     ["api", "repos/o/r", "-q=", "-X", "DELETE"],
                     ["api", "repos/o/r", "-p=", "--method=DELETE"]):
            with self.subTest(args=args):
                self.assertEqual(verdict(args), ("deny", MUTATION_REASON))

    def test_missing_method_value_denies(self):
        for args in (["api", "repos/o/r", "-X"], ["api", "repos/o/r", "--method"],
                     ["api", "repos/o/r", "-iX"], ["api", "repos/o/r", "-X="],
                     ["api", "repos/o/r", "--method="]):
            with self.subTest(args=args):
                self.assertEqual(verdict(args), ("deny", MUTATION_REASON))

    def test_missing_field_value_denies(self):
        for option in ("-f", "-iF", "--field", "--input"):
            with self.subTest(option=option):
                self.assertEqual(verdict(["api", "repos/o/r", option]), ("deny", FIELD_REASON))

    def test_separator_ends_options(self):
        # gh reads every token after -- as an argument.
        self.assertEqual(verdict(["api", "repos/o/r", "--", "-XDELETE"]), ("", ""))
        self.assertEqual(
            verdict(["api", "-XDELETE", "--", "repos/o/r"]), ("deny", MUTATION_REASON))

    def test_unlisted_group_letter_denies(self):
        # The unlisted letter denies even when the rest of the group is a GET.
        for args in (["api", "repos/o/r", "-zXGET"], ["api", "repos/o/r", "-izq", ".id"]):
            with self.subTest(args=args):
                decision, reason = verdict(args)
                self.assertEqual(decision, "deny")
                self.assertIn("outside the gate's reviewed list", reason)

    def test_method_shaped_value_passes(self):
        self.assertEqual(verdict(["api", "repos/o/r", "-q", "-XDELETE"]), ("", ""))


if __name__ == "__main__":
    unittest.main()
