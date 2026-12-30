#!/usr/bin/env python3
"""The pi adapter keeps a session ask and refuses an ask from a failed gate."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_pi_adapter_failures as failures

ASK_OUTPUT = ('{"hookSpecificOutput": {"permissionDecision": "ask", '
              '"permissionDecisionReason": "stand-in ask"}}')
SILENT = failures.gate_source("")


class SessionAskTest(failures.StandInGateTest):
    """A session gate that asks leaves the session check as an ask."""

    def install_session(self, adoption: str, branch: str, identity: str) -> tuple:
        """Install the three session gates and return the session verdict."""
        self.install(self.adapter.ADOPTION_GATE, adoption)
        self.install(self.adapter.BRANCH_GATE, branch)
        self.install(self.adapter.IDENTITY_GATE, identity)
        return self.adapter.inspect_session(str(self.hooks))

    def test_adoption_ask_stays_ask(self):
        verdict = self.install_session(failures.gate_source(ASK_OUTPUT), SILENT, SILENT)
        self.assertEqual(verdict[:2], ("ask", "stand-in ask"))

    def test_branch_ask_stays_ask(self):
        verdict = self.install_session(SILENT, failures.gate_source(ASK_OUTPUT), SILENT)
        self.assertEqual(verdict[:2], ("ask", "stand-in ask"))

    def test_identity_ask_stays_ask(self):
        verdict = self.install_session(SILENT, SILENT, failures.gate_source(ASK_OUTPUT))
        self.assertEqual(verdict[:2], ("ask", "stand-in ask"))

    def test_later_deny_beats_ask(self):
        verdict = self.install_session(failures.gate_source(ASK_OUTPUT), SILENT,
                                       failures.gate_source(failures.DENY_OUTPUT))
        self.assertEqual(verdict, ("deny", "stand-in deny", "", ""))


class FailedAskTest(failures.StandInGateTest):
    """An ask from a gate that exits nonzero is a gate failure."""

    def test_ask_error_exit_raises(self):
        with self.assertRaisesRegex(ValueError, "stand-in error"):
            self.run_stand_in(failures.gate_source(ASK_OUTPUT, failures.DENY_EXIT,
                                                   "stand-in error"))

    def test_ask_clean_exit_passes(self):
        verdict = self.run_stand_in(failures.gate_source(ASK_OUTPUT))
        self.assertEqual(verdict, ("ask", "stand-in ask", ""))


if __name__ == "__main__":
    unittest.main()
