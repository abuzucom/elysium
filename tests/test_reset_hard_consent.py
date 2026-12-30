#!/usr/bin/env python3
"""Tests for the Rule 2 consent route on `git reset --hard`.

AGENTS.md Rule 2 routes `git reset --hard` on a feature branch to active
human consent. An unattended session has no human to answer, so the ask
becomes a deny there. The branch gate refuses the command on a stable branch.
tests/test_primary_branch_read_only.py covers that refusal.
"""
import os
import sys
import unittest

# A direct `unittest tests.<module>` run does not put this directory on the
# path. CI uses both discovery and direct runs.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_block_destructive_bash import BLOCKING_EXIT_CODE, run_hook

RESET_COMMAND = "git reset --hard origin/main"
UNATTENDED_MODES = ("bypassPermissions", "dontAsk")


class ResetHardConsentTest(unittest.TestCase):
    """The Bash gate asks for consent and never runs the reset silently."""

    def test_reset_hard_feature_branch_asks(self):
        """An attended session routes the reset to the human."""
        code, decision = run_hook(RESET_COMMAND)
        self.assertEqual(decision, "ask")
        self.assertNotEqual(code, BLOCKING_EXIT_CODE)

    def test_reset_hard_unattended_denies(self):
        """An unattended session has no human to consent, so the gate denies."""
        for mode in UNATTENDED_MODES:
            with self.subTest(mode=mode):
                code, decision = run_hook(RESET_COMMAND, mode)
                self.assertEqual(decision, "deny")
                self.assertEqual(code, BLOCKING_EXIT_CODE)


if __name__ == "__main__":
    unittest.main()
