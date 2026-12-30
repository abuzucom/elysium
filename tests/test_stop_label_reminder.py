#!/usr/bin/env python3
"""The Claude Stop check blocks a turn report that names a CI-required label.

The check reads assistant text after the latest human prompt. A prompt that
names the label grants no exemption (Rule 23). The repeat Stop only warns.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.shard_guard_timeout import read_guard_timeout_seconds

REPO_ROOT = Path(__file__).resolve().parent.parent
HOOK_PATH = REPO_ROOT / "hooks" / "reinject_agents_policy.py"
HOOK_TIMEOUT_SECONDS = read_guard_timeout_seconds()
REMINDER = "Done. CI stays red until a person adds the gate-change-approved label."
CLEAN = "Done. The hook refuses label reminders."


def human(text: str) -> dict:
    """Return one human prompt transcript entry."""
    return {"type": "user", "message": {"role": "user", "content": text}}


def assistant(text: str) -> dict:
    """Return one assistant transcript entry holding `text`."""
    return {"type": "assistant",
            "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}}


def tool_result() -> dict:
    """Return one tool result entry, which Claude records as a user entry."""
    return {"type": "user",
            "message": {"role": "user",
                        "content": [{"type": "tool_result", "tool_use_id": "t1",
                                     "content": "ok"}]}}


class StopLabelReminderTest(unittest.TestCase):
    """Run the Stop hook on temporary transcripts."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "transcript.jsonl"

    def run_stop(self, entries: list, stop_hook_active: bool = False,
                 last_message: str = None) -> dict:
        """Write `entries`, send one Stop event, and return the parsed output."""
        self.path.write_text("\n".join(json.dumps(entry) for entry in entries) + "\n",
                             encoding="utf-8")
        # A directory outside any repository has no branch diff, so no
        # label-work exemption applies.
        payload = {"hook_event_name": "Stop", "cwd": str(self.path.parent),
                   "transcript_path": str(self.path), "stop_hook_active": stop_hook_active}
        if last_message is not None:
            payload["last_assistant_message"] = last_message
        environment = dict(os.environ, CLAUDE_PROJECT_DIR=str(REPO_ROOT))
        result = subprocess.run(
            [sys.executable, str(HOOK_PATH), "--client", "claude"],
            input=json.dumps(payload), capture_output=True, text=True,
            env=environment, check=False, timeout=HOOK_TIMEOUT_SECONDS)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout) if result.stdout.strip() else {}

    def test_stop_blocks_label_reminder(self) -> None:
        output = self.run_stop([human("Add the hook."), tool_result(), assistant(REMINDER)])
        self.assertEqual(output.get("decision"), "block")
        self.assertIn("Rule 23", output.get("reason", ""))

    def test_stop_reads_last_message_field(self) -> None:
        output = self.run_stop([human("Add the hook.")], last_message=REMINDER)
        self.assertEqual(output.get("decision"), "block")

    def test_stop_passes_clean_report(self) -> None:
        output = self.run_stop([human("Add the hook."), assistant(CLEAN)])
        self.assertEqual(output, {})

    def test_stop_blocks_human_question(self) -> None:
        prompt = "What does gate-change-approved do?"
        output = self.run_stop([human(prompt), assistant(REMINDER)])
        self.assertEqual(output.get("decision"), "block")

    def test_stop_ignores_earlier_turns(self) -> None:
        entries = [human("Old task."), assistant(REMINDER), human("New task."), assistant(CLEAN)]
        self.assertEqual(self.run_stop(entries), {})

    def test_repeat_stop_downgrades_notice(self) -> None:
        output = self.run_stop([human("Add the hook."), assistant(REMINDER)],
                               stop_hook_active=True)
        self.assertNotIn("decision", output)
        self.assertIn("systemMessage", output)


if __name__ == "__main__":
    unittest.main()
