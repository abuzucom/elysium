#!/usr/bin/env python3
"""A fence closes only on its own marker. Code spans of any backtick width hide text.

Markdown closes a fence only with the opening character at the opening
length or longer. A shorter or different marker inside the fence is content.
Treating it as a close would hide a real question from the prose scan.
"""
import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOOK_PATH = ROOT / "hooks" / "detect_prose_options.py"
TIMEOUT_SECONDS = 15
QUESTION = "Approve pushing the fix?"
TICKS_THREE = "`" * 3
TICKS_FOUR = "`" * 4
TICKS_FIVE = "`" * 5
TICKS_TWO = "`" * 2
BLOCKED_MESSAGES = (
    "\n".join((TICKS_FOUR, QUESTION, TICKS_THREE, "Done.")),
    "\n".join((TICKS_THREE, QUESTION, "~~~", "Done.")),
    "\n".join((TICKS_THREE, QUESTION, f"{TICKS_THREE}python", "Done.")),
)
PASSED_MESSAGES = (
    "\n".join((TICKS_FOUR, QUESTION, TICKS_FOUR, "Done.")),
    "\n".join((TICKS_THREE, QUESTION, TICKS_FIVE, "Done.")),
    f"The test covers {TICKS_TWO}{QUESTION}{TICKS_TWO} now.",
    f"Run {TICKS_THREE}{QUESTION}{TICKS_THREE} in the shell.",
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


class FenceMatchingTest(unittest.TestCase):
    """Mismatched markers leave the fence open. Matched markers close it."""

    def test_mismatched_fence_blocks(self) -> None:
        for message in BLOCKED_MESSAGES:
            with self.subTest(message=message):
                self.assertEqual(stop_decision(message), "block")

    def test_matched_fence_passes(self) -> None:
        for message in PASSED_MESSAGES:
            with self.subTest(message=message):
                self.assertEqual(stop_decision(message), "")


if __name__ == "__main__":
    unittest.main()
