#!/usr/bin/env python3
"""Pin the Codex Stop check for the compaction disclosure block.

Codex writes its rollout as JSONL. Each line carries `timestamp`, `type`,
and `payload`. A `compacted` line holds the text the model sees after a
compaction in `payload.message`. Assistant replies are `response_item`
lines whose payload is a `message` with `output_text` blocks. The Codex
Stop payload carries `transcript_path` and `last_assistant_message`.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.test_compaction_disclosure_stop import (
    DISCLOSURE_MARKER, FENCED_SUMMARY_TEXT, HOOK_PATH, HOOK_TIMEOUT_SECONDS,
    LONG_FENCE, REPO_ROOT)

TIMESTAMP = "2026-12-07T00:00:00.000Z"
SUMMARY_PREFIX = "Another language model started to solve this problem."
COMPACTED_TEXT = f"{SUMMARY_PREFIX}\n{FENCED_SUMMARY_TEXT}"


def rollout_line(line_type: str, payload: dict) -> dict:
    """Return one rollout line in the Codex wrapper shape."""
    return {"timestamp": TIMESTAMP, "type": line_type, "payload": payload}


def compacted(message: str = COMPACTED_TEXT) -> dict:
    """Return the rollout line Codex writes for one local compaction."""
    return rollout_line("compacted", {"message": message, "replacement_history": []})


def reply(text: str, role: str = "assistant") -> dict:
    """Return one rollout message line holding `text`."""
    block_type = "output_text" if role == "assistant" else "input_text"
    return rollout_line("response_item", {
        "type": "message", "role": role,
        "content": [{"type": block_type, "text": text}]})


def disclosure_text(body: str = COMPACTED_TEXT) -> str:
    """Return reply text that carries one four-backtick disclosure block."""
    return "\n".join(["Disclosure follows.", LONG_FENCE, DISCLOSURE_MARKER, body, LONG_FENCE])


class CodexDisclosureTest(unittest.TestCase):
    """The Codex Stop check compares the disclosure with the compacted text."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "rollout.jsonl"

    def run_stop(self, lines: list, last_message=None, active: bool = False) -> dict:
        """Write `lines` as a rollout and send one Codex Stop event."""
        self.path.write_text("\n".join(json.dumps(line) for line in lines) + "\n",
                             encoding="utf-8")
        payload = {"hook_event_name": "Stop", "cwd": str(REPO_ROOT),
                   "session_id": "codex-session", "turn_id": "turn-1",
                   "model": "codex-model", "permission_mode": "default",
                   "transcript_path": str(self.path), "stop_hook_active": active,
                   "last_assistant_message": last_message}
        result = subprocess.run(
            [sys.executable, str(HOOK_PATH), "--client", "codex"],
            input=json.dumps(payload), capture_output=True, text=True,
            env=dict(os.environ), cwd=str(REPO_ROOT), check=False,
            timeout=HOOK_TIMEOUT_SECONDS)
        if result.returncode != 0:
            raise AssertionError(f"hook failed: {result.stderr}")
        return json.loads(result.stdout) if result.stdout.strip() else {}

    def assertBlocks(self, output: dict):
        """Assert one Codex Stop output blocks the turn end with a reason."""
        self.assertEqual(output.get("decision"), "block")
        self.assertIn(DISCLOSURE_MARKER, output.get("reason", ""))

    def assertPasses(self, output: dict):
        """Assert one Codex Stop output lets the turn end."""
        self.assertNotEqual(output.get("decision"), "block")

    def test_rollout_without_compaction_passes(self):
        self.assertPasses(self.run_stop([reply("plain reply")], "plain reply"))

    def test_matching_disclosure_passes(self):
        lines = [compacted(), reply(disclosure_text())]
        self.assertPasses(self.run_stop(lines, "done"))

    def test_missing_disclosure_blocks(self):
        lines = [compacted(), reply("resumed work")]
        self.assertBlocks(self.run_stop(lines, "resumed work"))

    def test_unflushed_final_disclosure_passes(self):
        self.assertPasses(self.run_stop([compacted()], disclosure_text()))

    def test_disclosure_before_last_compaction_blocks(self):
        lines = [compacted(), reply(disclosure_text()), compacted(), reply("next")]
        self.assertBlocks(self.run_stop(lines, "next"))

    def test_user_message_copy_blocks(self):
        lines = [compacted(), reply(disclosure_text(), role="user")]
        self.assertBlocks(self.run_stop(lines, "resumed"))

    def test_mismatch_reason_names_line(self):
        altered = COMPACTED_TEXT.replace("print(1)", "print(2)")
        lines = [compacted(), reply(disclosure_text(altered))]
        output = self.run_stop(lines, "done")
        self.assertBlocks(output)
        self.assertIn("first differs at summary line 4", output["reason"])
        self.assertNotIn("print(2)", output["reason"])

    def test_repeat_stop_passes_with_notice(self):
        output = self.run_stop([compacted(), reply("resumed")], "resumed", active=True)
        self.assertPasses(output)
        self.assertIn(DISCLOSURE_MARKER, output.get("systemMessage", ""))

    def test_empty_compacted_message_notice(self):
        output = self.run_stop([compacted(""), reply("resumed")], "resumed")
        self.assertPasses(output)
        self.assertIn("cannot verify", output.get("systemMessage", ""))

    def test_null_transcript_notice(self):
        payload_lines = [compacted()]
        self.path.write_text(json.dumps(payload_lines[0]) + "\n", encoding="utf-8")
        payload = {"hook_event_name": "Stop", "cwd": str(REPO_ROOT),
                   "transcript_path": None, "stop_hook_active": False,
                   "last_assistant_message": "resumed"}
        result = subprocess.run(
            [sys.executable, str(HOOK_PATH), "--client", "codex"],
            input=json.dumps(payload), capture_output=True, text=True,
            cwd=str(REPO_ROOT), check=False, timeout=HOOK_TIMEOUT_SECONDS)
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertNotEqual(output.get("decision"), "block")
        self.assertIn("cannot verify", output.get("systemMessage", ""))


if __name__ == "__main__":
    unittest.main()
