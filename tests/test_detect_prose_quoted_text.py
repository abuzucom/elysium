#!/usr/bin/env python3
"""Questions inside quoted or code text do not count as prose choices.

A report that quotes a reviewer finding or an example question asks the
active human nothing. The detector skips fenced code blocks, blockquote
lines, inline code spans, and double-quoted text. A real question outside
those regions still blocks.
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
QUOTED_MESSAGES = (
    "\n".join(("The bot posted this finding:", f"{FENCE}untrusted",
               "A status question such as Did CI approve the patch? blocks.", FENCE,
               "No change is needed.")),
    'The hook now blocks "Can you approve this change?" and "Approve?". Tests pass.',
    "The hook now blocks “Would you approve this?”. Tests pass.",
    "> Which option do you prefer?\n\nThe reviewer asked that. The fix is in.",
    "The test covers `Shall I push the branch?` now. Lint is clean.",
)
REAL_QUESTIONS = (
    'The hook skips "Approve?" in quotes. Approve pushing the fix?',
    "\n".join((f"{FENCE}text", "plain output", FENCE, "Which option do you prefer?")),
)


def stop_decision(message: str) -> str:
    """Return the decision the hook prints for one Codex final message."""
    payload = {"hook_event_name": "Stop", "stop_hook_active": False, "cwd": str(ROOT),
               "transcript_path": None, "last_assistant_message": message}
    result = subprocess.run([sys.executable, str(HOOK_PATH), "--client", "codex"],
                            input=json.dumps(payload), text=True, capture_output=True,
                            encoding="utf-8", timeout=TIMEOUT_SECONDS, check=False, cwd=ROOT)
    if result.returncode:
        raise AssertionError(result.stderr)
    return json.loads(result.stdout).get("decision", "") if result.stdout.strip() else ""


class QuotedTextTest(unittest.TestCase):
    """Quoted questions pass. Questions outside quotes still block."""

    def test_quoted_questions_pass(self) -> None:
        for message in QUOTED_MESSAGES:
            with self.subTest(message=message):
                self.assertEqual(stop_decision(message), "")

    def test_unquoted_question_blocks(self) -> None:
        for message in REAL_QUESTIONS:
            with self.subTest(message=message):
                self.assertEqual(stop_decision(message), "block")


if __name__ == "__main__":
    unittest.main()
