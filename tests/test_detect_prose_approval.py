#!/usr/bin/env python3
"""Approval wording counts as a prose choice only inside an approval question.

A bare `approve` substring also matches status text such as "Approved by
CI". The detector must block an approval question and pass a status report
that merely ends with an unrelated question.
"""
import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOOK_PATH = ROOT / "hooks" / "detect_prose_options.py"
TIMEOUT_SECONDS = 15
BLOCKED_MESSAGES = (
    "main is at eac8a21. Approve committing the fix and pushing it?",
    "The fix is ready. Do you approve this change?",
    "Tests pass. Shall I push the branch?",
    "Lint is clean. OK to proceed with the push?",
)
PASSED_MESSAGES = (
    "Approved by CI. Want a summary?",
    "The approval flow now records the actor. Anything else?",
    "Reviewers may disapprove. Should the PR stay a draft?",
    "The `approve()` helper validates the token. Need the diff?",
)


def stop_decision(message: str) -> str:
    """Return the decision the hook prints for one Codex final message."""
    payload = {"hook_event_name": "Stop", "stop_hook_active": False, "cwd": str(ROOT),
               "transcript_path": None, "last_assistant_message": message}
    result = subprocess.run([sys.executable, str(HOOK_PATH), "--client", "codex"],
                            input=json.dumps(payload), text=True, capture_output=True,
                            timeout=TIMEOUT_SECONDS, check=False, cwd=ROOT)
    if result.returncode:
        raise AssertionError(result.stderr)
    return json.loads(result.stdout).get("decision", "") if result.stdout.strip() else ""


class ApprovalPhraseTest(unittest.TestCase):
    """Approval questions block. Approval status text passes."""

    def test_approval_question_blocks(self) -> None:
        for message in BLOCKED_MESSAGES:
            with self.subTest(message=message):
                self.assertEqual(stop_decision(message), "block")

    def test_approval_status_passes(self) -> None:
        for message in PASSED_MESSAGES:
            with self.subTest(message=message):
                self.assertEqual(stop_decision(message), "")


if __name__ == "__main__":
    unittest.main()
