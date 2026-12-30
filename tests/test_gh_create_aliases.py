#!/usr/bin/env python3
"""The gh gate denies `new`, the alias of `create`, for every resource."""
import contextlib
import io
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "hooks"))

import _gate_core
from scripts import trusted_gh

OWNER = "example-owner"
POLICY_DENIAL_EXIT_CODE = 2
ALIAS_COMMANDS = (
    ["pr", "new", "--label", "bug"],
    ["pr", "new", "--base", "feature/x"],
    ["issue", "new", "--title", "x"],
    ["repo", "new", "example", "--public"],
    ["gist", "new", "notes.txt"],
    ["pr", "-R", "example-owner/example-repo", "new"],
)


class CreateAliasTest(unittest.TestCase):
    """An alias never skips the checks on the canonical command."""

    def test_create_alias_denies(self):
        for args in ALIAS_COMMANDS:
            with self.subTest(args=args):
                decision, reason = _gate_core.github_cli_verdict(args, repo_owner=OWNER)
                self.assertEqual(decision, "deny")
                self.assertIn(f"gh {args[0]} new is denied", reason)

    def test_canonical_create_keeps_verdict(self):
        for args in (["pr", "create", "--draft"], ["issue", "create", "--title", "new"]):
            with self.subTest(args=args):
                self.assertEqual(
                    _gate_core.github_cli_verdict(args, repo_owner=OWNER), ("", ""))

    def test_wrapper_refuses_alias(self):
        for args in ALIAS_COMMANDS:
            with self.subTest(args=args), patch.object(trusted_gh, "run_gh") as run_gh, \
                    contextlib.redirect_stderr(io.StringIO()) as stderr:
                code = trusted_gh._run_requested_command(REPO_ROOT, args)
                self.assertEqual(code, POLICY_DENIAL_EXIT_CODE)
                self.assertIn(f"gh {args[0]} new is denied", stderr.getvalue())
                run_gh.assert_not_called()


if __name__ == "__main__":
    unittest.main()
