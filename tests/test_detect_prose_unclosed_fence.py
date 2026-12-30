#!/usr/bin/env python3
"""Only a closed fence hides its content from the prose scan.

A message that opens a fence and never closes it would otherwise hide every
later line, a real question included. The scan treats the lines after an
unmatched opening fence as ordinary text.
"""
import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOOK_PATH = ROOT / "hooks" / "detect_prose_options.py"
TIMEOUT_SECONDS = 15
FENCE = "```"
UNCLOSED_QUESTION = "\n".join(("The log follows.", f"{FENCE}text", "build passed",
                               "Approve pushing the fix?"))
TILDE_UNCLOSED = "\n".join(("~~~", "Which option do you prefer?"))
CLOSED_QUESTION = "\n".join(("The log follows.", f"{FENCE}text", "Approve pushing the fix?",
                             FENCE, "No change is needed."))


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


class UnclosedFenceTest(unittest.TestCase):
    """An unclosed fence leaves its lines in the scan."""

    def test_unclosed_fence_blocks(self) -> None:
        for message in (UNCLOSED_QUESTION, TILDE_UNCLOSED):
            with self.subTest(message=message):
                self.assertEqual(stop_decision(message), "block")

    def test_closed_fence_passes(self) -> None:
        self.assertEqual(stop_decision(CLOSED_QUESTION), "")


if __name__ == "__main__":
    unittest.main()
