#!/usr/bin/env python3
"""A one-word approval question blocks like a longer approval question.

The shortest approval request is a bare "Approve?". A statement that ends
with "Approve." asks nothing and passes.
"""
import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOOK_PATH = ROOT / "hooks" / "detect_prose_options.py"
TIMEOUT_SECONDS = 15
BLOCKED_MESSAGES = ("Approve?", "Tests pass. Approve?", "The fix is staged. Approve, or hold?")
PASSED_MESSAGES = ("Tests pass. Approve.", "The reviewer will approve. Want the diff link?")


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


class BareApproveTest(unittest.TestCase):
    """The bare approval question blocks. Approval statements pass."""

    def test_bare_approve_blocks(self) -> None:
        for message in BLOCKED_MESSAGES:
            with self.subTest(message=message):
                self.assertEqual(stop_decision(message), "block")

    def test_approve_statement_passes(self) -> None:
        for message in PASSED_MESSAGES:
            with self.subTest(message=message):
                self.assertEqual(stop_decision(message), "")


if __name__ == "__main__":
    unittest.main()
