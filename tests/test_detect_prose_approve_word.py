#!/usr/bin/env python3
"""Approval questions block wherever the word sits. Unknown clients pass with a note.

"Can you approve this change?" asks for approval as clearly as "Approve?".
A misspelled `--client` value must not silently run the Claude transcript
path on a Codex payload.
"""
import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOOK_PATH = ROOT / "hooks" / "detect_prose_options.py"
TIMEOUT_SECONDS = 15
APPROVAL_QUESTION = "Can you approve this change?"
BLOCKED_MESSAGES = (APPROVAL_QUESTION, "The push is staged. Please approve the push?",
                    "Would you approve this?")
PASSED_MESSAGES = ("The reviewers approved it. Anything else?",
                   "Approved by CI. Want a summary?")


def run_hook(message: str, arguments: tuple = ("--client", "codex")) -> tuple:
    """Return (exit code, decision, stderr) for one Codex final message."""
    payload = {"hook_event_name": "Stop", "stop_hook_active": False, "cwd": str(ROOT),
               "transcript_path": None, "last_assistant_message": message}
    result = subprocess.run([sys.executable, str(HOOK_PATH), *arguments],
                            input=json.dumps(payload), text=True, capture_output=True,
                            timeout=TIMEOUT_SECONDS, check=False, cwd=ROOT)
    decision = json.loads(result.stdout).get("decision", "") if result.stdout.strip() else ""
    return result.returncode, decision, result.stderr


class ApproveWordTest(unittest.TestCase):
    """The approval word blocks anywhere in a question sentence."""

    def test_approve_word_blocks(self) -> None:
        for message in BLOCKED_MESSAGES:
            with self.subTest(message=message):
                self.assertEqual(run_hook(message)[:2], (0, "block"))

    def test_approved_status_passes(self) -> None:
        for message in PASSED_MESSAGES:
            with self.subTest(message=message):
                self.assertEqual(run_hook(message)[:2], (0, ""))


class UnknownClientTest(unittest.TestCase):
    """An unknown client passes with a note instead of a silent fallback."""

    def test_unknown_client_notes(self) -> None:
        code, decision, stderr = run_hook(APPROVAL_QUESTION, ("--client", "codx"))
        self.assertEqual((code, decision), (0, ""))
        self.assertIn("detect_prose_options.py", stderr)
        self.assertIn("--client", stderr)

    def test_missing_client_value_notes(self) -> None:
        code, decision, stderr = run_hook(APPROVAL_QUESTION, ("--client",))
        self.assertEqual((code, decision), (0, ""))
        self.assertIn("--client", stderr)


if __name__ == "__main__":
    unittest.main()
