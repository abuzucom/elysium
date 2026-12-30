#!/usr/bin/env python3
"""The compaction disclosure must reproduce the tool list block.

Claude Code injects a `<tools-used-before-summary>` element after a
compaction. The element can arrive outside the `isCompactSummary` entry.
The Stop check requires each such element that arrives after the last
boundary and before the first assistant reply inside the disclosure block.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
HOOK_PATH = REPO_ROOT / "hooks" / "reinject_agents_policy.py"
HOOK_TIMEOUT_SECONDS = 30
DISCLOSURE_MARKER = "COMPACTION TEXT DISCLOSURE"
FENCE = "```"
SUMMARY_TEXT = "Summary:\n1. Primary request.\n   Fix the gate."
TOOLS_USED_BLOCK = ("<tools-used-before-summary>Agent, AskUserQuestion, Bash, Edit, Read, "
                    "Write</tools-used-before-summary>")
REMINDER_TEXT = f"<system-reminder>\n{TOOLS_USED_BLOCK}\n</system-reminder>"
BOUNDARY = {"type": "system", "subtype": "compact_boundary",
            "content": "Conversation compacted"}


def summary(text: str = SUMMARY_TEXT) -> dict:
    """Return the compaction summary entry Claude writes after a boundary."""
    return {"type": "user", "isCompactSummary": True,
            "message": {"role": "user", "content": text}}


def meta_reminder(text: str = REMINDER_TEXT) -> dict:
    """Return a separate meta entry that carries the tool list block."""
    return {"type": "user", "isMeta": True,
            "message": {"role": "user", "content": [{"type": "text", "text": text}]}}


def user_message(text: str) -> dict:
    """Return one ordinary user transcript entry."""
    return {"type": "user", "message": {"role": "user", "content": text}}


def disclosure(body: str) -> dict:
    """Return an assistant entry that carries one disclosure block."""
    text = "\n".join(["Disclosure follows.", FENCE, DISCLOSURE_MARKER, body, FENCE])
    return {"type": "assistant",
            "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}}


def run_stop(transcript_path: str) -> dict:
    """Send one Claude Stop event to the real hook and return parsed stdout."""
    environment = dict(os.environ)
    environment["CLAUDE_PROJECT_DIR"] = str(REPO_ROOT)
    payload = {"hook_event_name": "Stop", "cwd": str(REPO_ROOT),
               "transcript_path": transcript_path, "stop_hook_active": False}
    result = subprocess.run([sys.executable, str(HOOK_PATH), "--client", "claude"],
                            input=json.dumps(payload), capture_output=True, text=True,
                            env=environment, check=False, timeout=HOOK_TIMEOUT_SECONDS)
    if result.returncode != 0:
        raise AssertionError(f"hook failed: {result.stderr}")
    return json.loads(result.stdout) if result.stdout.strip() else {}


class ToolsUsedBlockTest(unittest.TestCase):
    """Rule 21 disclosure covers the injected tool list block."""

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "session.jsonl"

    def stop_output(self, entries: list) -> dict:
        """Write entries as JSONL and return the Stop hook output."""
        lines = [json.dumps(entry) for entry in entries]
        self.path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return run_stop(str(self.path))

    def test_omitted_tools_block_blocks(self) -> None:
        output = self.stop_output([BOUNDARY, summary(), meta_reminder(),
                                   disclosure(SUMMARY_TEXT)])
        self.assertEqual(output.get("decision"), "block")
        self.assertIn("tools-used-before-summary", output.get("reason", ""))

    def test_complete_disclosure_passes(self) -> None:
        body = SUMMARY_TEXT + "\n" + REMINDER_TEXT
        output = self.stop_output([BOUNDARY, summary(), meta_reminder(), disclosure(body)])
        self.assertNotEqual(output.get("decision"), "block")

    def test_tools_block_in_summary_counts(self) -> None:
        combined = SUMMARY_TEXT + "\n" + REMINDER_TEXT
        output = self.stop_output([BOUNDARY, summary(combined), disclosure(SUMMARY_TEXT)])
        self.assertEqual(output.get("decision"), "block")

    def test_later_quoted_block_ignored(self) -> None:
        output = self.stop_output([BOUNDARY, summary(), disclosure(SUMMARY_TEXT),
                                   user_message(REMINDER_TEXT)])
        self.assertNotEqual(output.get("decision"), "block")

    def test_transcript_without_block_passes(self) -> None:
        output = self.stop_output([BOUNDARY, summary(), disclosure(SUMMARY_TEXT)])
        self.assertNotEqual(output.get("decision"), "block")


if __name__ == "__main__":
    unittest.main()
