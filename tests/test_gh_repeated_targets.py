#!/usr/bin/env python3
"""Every repository target of a gh command reaches the external owner check."""
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "hooks"))

import _gate_core

OWNER = "example-owner"
OWN = OWNER + "/example-repo"
EXTERNAL = "other-owner/other-repo"
ALLOW = ("", "")
EXTERNAL_REASON = "targets other-owner, an owner outside this repository"
UNREADABLE_REASON = "repository target this gate cannot read"
PUBLIC = ("deny", "public repository visibility can expose private content")
SETTINGS = ("ask", "repository edits change hosted settings")


def decide(args: list) -> tuple:
    """Return the gate decision and reason for one GitHub CLI argument list."""
    return _gate_core.github_cli_verdict(args, repo_owner=OWNER)


class RepeatedTargetTest(unittest.TestCase):
    """gh keeps the last target. The gate asks for an external one at any position."""

    def assert_asks(self, args: list, expected: str) -> None:
        """Require a consent prompt with the expected reason."""
        decision, reason = decide(args)
        self.assertEqual(decision, "ask")
        self.assertIn(expected, reason)

    def test_last_external_target_asks(self):
        for args in (["issue", "create", "--title", "x", "-R", OWN, "-R", EXTERNAL],
                     ["issue", "create", "--title", "x", "--repo", OWN, "--repo=" + EXTERNAL],
                     ["pr", "comment", "1", "-R" + OWN, "--repo", EXTERNAL],
                     ["pr", "close", "1", "-R", OWN, "-dR", EXTERNAL]):
            with self.subTest(args=args):
                self.assert_asks(args, EXTERNAL_REASON)

    def test_first_external_target_asks(self):
        self.assert_asks(
            ["issue", "create", "--title", "x", "-R", EXTERNAL, "-R", OWN], EXTERNAL_REASON)

    def test_target_shaped_value_asks(self):
        # The comment text looks like a target. The real target follows it.
        self.assert_asks(["pr", "close", "1", "-c", "-dR" + OWN, "-R", EXTERNAL], EXTERNAL_REASON)

    def test_unreadable_target_asks(self):
        for targets in (["-R", OWN, "-R", "$TARGET"], ["-R", "$TARGET", "-R", OWN]):
            with self.subTest(targets=targets):
                self.assert_asks(["issue", "create", "--title", "x", *targets], UNREADABLE_REASON)

    def test_own_targets_pass(self):
        for args in (["issue", "create", "--title", "x", "-R", OWN],
                     ["issue", "create", "--title", "x", "-R", OWN, "-R", OWN.upper()]):
            with self.subTest(args=args):
                self.assertEqual(decide(args), ALLOW)


class RepeatedVisibilityTest(unittest.TestCase):
    """gh keeps the last visibility. The gate denies a public one at any position."""

    def test_any_public_value_denies(self):
        for values in (["--visibility", "private", "--visibility", "public"],
                       ["--visibility", "public", "--visibility", "private"],
                       ["--visibility=internal", "--visibility=PUBLIC"],
                       ["--visibility", "private", "--visibility", "$LEVEL"]):
            with self.subTest(values=values):
                self.assertEqual(decide(["repo", "edit", OWN, *values]), PUBLIC)

    def test_private_values_ask(self):
        for values in (["--visibility", "private"], ["--enable-wiki"],
                       ["--visibility", "private", "--visibility", "internal"]):
            with self.subTest(values=values):
                self.assertEqual(decide(["repo", "edit", OWN, *values]), SETTINGS)


if __name__ == "__main__":
    unittest.main()
