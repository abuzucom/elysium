#!/usr/bin/env python3
"""Pin the edge branches of the Codex and Gemini compaction disclosure checks.

A Codex rollout can hold malformed lines, non-object lines, and response
items that are not assistant messages. None of them counts as a boundary
or a candidate. A rollout past the scan cap without a compaction line ends
the turn with a notice. The Gemini marker reader treats a session folder
without a marker as no pending disclosure. An unreadable marker state
leaves policy delivery intact. A closed but empty disclosure block fails
the structural check.
"""
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import uuid
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from tests.test_compaction_disclosure_codex import (
    COMPACTED_TEXT, compacted, disclosure_text, reply, rollout_line)
from tests.test_compaction_disclosure_gemini import (
    DIRECTIVE_HEADING, MARKER_NAME, SUPPORTED)
from tests.test_compaction_disclosure_stop import (
    DISCLOSURE_MARKER, HOOK_PATH, HOOK_TIMEOUT_SECONDS, LONG_FENCE, REPO_ROOT,
    SMALL_CHUNK_BYTES, SMALL_SCAN_CAP_BYTES, load_hook)

# A truncated line keeps the raw boundary token but fails to parse.
TRUNCATED_COMPACTED_LINE = '{"type": "compacted", "payload": {"message": '
NON_OBJECT_LINE = "[1]"
PADDING_TEXT_CHARS = 40


def function_call() -> dict:
    """Return one rollout response item that is not a message."""
    return rollout_line("response_item", {"type": "function_call", "name": "shell",
                                          "arguments": "{}", "call_id": "call-1"})


class CodexRolloutBranchTest(unittest.TestCase):
    """Malformed and foreign rollout lines never count as a disclosure."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "rollout.jsonl"

    def run_stop(self, raw_lines: list, last_message: str) -> dict:
        """Write `raw_lines` verbatim as a rollout and send one Codex Stop event."""
        self.path.write_text("\n".join(raw_lines) + "\n", encoding="utf-8")
        payload = {"hook_event_name": "Stop", "cwd": str(REPO_ROOT),
                   "transcript_path": str(self.path), "stop_hook_active": False,
                   "last_assistant_message": last_message}
        result = subprocess.run(
            [sys.executable, str(HOOK_PATH), "--client", "codex"],
            input=json.dumps(payload), capture_output=True, text=True,
            cwd=str(REPO_ROOT), check=False, timeout=HOOK_TIMEOUT_SECONDS)
        if result.returncode != 0:
            raise AssertionError(f"hook failed: {result.stderr}")
        return json.loads(result.stdout) if result.stdout.strip() else {}

    def test_malformed_lines_still_block(self):
        lines = [json.dumps(compacted()), TRUNCATED_COMPACTED_LINE, NON_OBJECT_LINE,
                 json.dumps(reply("resumed work"))]
        output = self.run_stop(lines, "resumed work")
        self.assertEqual(output.get("decision"), "block")
        self.assertIn(DISCLOSURE_MARKER, output.get("reason", ""))

    def test_malformed_lines_keep_disclosure(self):
        lines = [json.dumps(compacted()), TRUNCATED_COMPACTED_LINE, NON_OBJECT_LINE,
                 json.dumps(reply(disclosure_text()))]
        self.assertNotEqual(self.run_stop(lines, "done").get("decision"), "block")

    def test_function_call_item_blocks(self):
        lines = [json.dumps(compacted()), json.dumps(function_call())]
        self.assertEqual(self.run_stop(lines, "resumed").get("decision"), "block")


class CodexScanLimitTest(unittest.TestCase):
    """A rollout past the scan cap without a compaction line ends with a notice."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "rollout.jsonl"
        self.hook = load_hook()
        for name, value in (("TRANSCRIPT_CHUNK_BYTES", SMALL_CHUNK_BYTES),
                            ("MAX_TRANSCRIPT_SCAN_BYTES", SMALL_SCAN_CAP_BYTES)):
            limit = patch.object(self.hook, name, value)
            limit.start()
            self.addCleanup(limit.stop)

    def test_scan_limit_passes_with_notice(self):
        line = json.dumps(reply("y" * PADDING_TEXT_CHARS))
        line_count = SMALL_SCAN_CAP_BYTES * 2 // len(line) + 1
        self.path.write_text("\n".join([line] * line_count) + "\n", encoding="utf-8")
        payload = {"hook_event_name": "Stop", "transcript_path": str(self.path),
                   "stop_hook_active": False, "last_assistant_message": "resumed"}
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            self.assertEqual(self.hook.emit_codex_stop(payload), 0)
        output = json.loads(stdout.getvalue())
        self.assertNotEqual(output.get("decision"), "block")
        self.assertEqual(output.get("systemMessage"), self.hook.SCAN_LIMIT_NOTICE)


class DisclosureHelperTest(unittest.TestCase):
    """The pure comparison helpers return fixed results for edge inputs."""

    def setUp(self):
        self.hook = load_hook()

    def test_identical_copy_returns_last_line(self):
        summary_text = COMPACTED_TEXT
        line_count = len(summary_text.split("\n"))
        self.assertEqual(self.hook._first_differing_line(summary_text, summary_text),
                         line_count)

    def test_empty_block_names_empty(self):
        text = "\n".join([LONG_FENCE, DISCLOSURE_MARKER, LONG_FENCE])
        self.assertEqual(self.hook.structural_disclosure_defect(text),
                         self.hook.MISMATCH_EMPTY)

    def test_gemini_without_root_omits_directive(self):
        payload = {"hook_event_name": "SessionStart", "session_id": "any"}
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            self.assertEqual(self.hook.emit_gemini(payload, "policy text", "digest"), 0)
        context = json.loads(stdout.getvalue())["hookSpecificOutput"]["additionalContext"]
        self.assertNotIn(DIRECTIVE_HEADING, context)


@unittest.skipUnless(SUPPORTED, "dir_fd and O_NOFOLLOW are required for the marker")
class GeminiMarkerStateTest(unittest.TestCase):
    """The Gemini marker reader handles a missing marker and an unreadable zone."""

    def setUp(self):
        self.session_id = f"test-285-{uuid.uuid4().hex}"
        self.session_path = REPO_ROOT / ".scratch" / self.session_id
        self.addCleanup(self.remove_session_entry)

    def remove_session_entry(self):
        """Remove only the session entry this test created under `.scratch/`."""
        marker = self.session_path / MARKER_NAME
        if marker.is_file():
            marker.unlink()
        if self.session_path.is_dir():
            self.session_path.rmdir()
        elif self.session_path.is_file():
            self.session_path.unlink()

    def run_event(self, event: str, extra: dict) -> subprocess.CompletedProcess:
        """Send one Gemini event to the real hook and return the finished process."""
        payload = {"hook_event_name": event, "session_id": self.session_id,
                   "cwd": str(REPO_ROOT), **extra}
        environment = {**os.environ, "GEMINI_PROJECT_DIR": str(REPO_ROOT)}
        result = subprocess.run(
            [sys.executable, str(HOOK_PATH), "--client", "gemini"],
            input=json.dumps(payload), capture_output=True, text=True,
            env=environment, check=False, timeout=HOOK_TIMEOUT_SECONDS)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def test_folder_without_marker_passes(self):
        self.session_path.mkdir(parents=True)
        result = self.run_event("AfterAgent", {"prompt_response": "plain reply",
                                               "stop_hook_active": False})
        output = json.loads(result.stdout) if result.stdout.strip() else {}
        self.assertNotEqual(output.get("decision"), "deny")

    def test_unreadable_state_keeps_policy(self):
        self.session_path.parent.mkdir(parents=True, exist_ok=True)
        self.session_path.write_text("not a folder", encoding="utf-8")
        result = self.run_event("BeforeModel", {"llm_request": {"messages": []}})
        messages = json.loads(result.stdout)["hookSpecificOutput"]["llm_request"]["messages"]
        self.assertNotIn(DIRECTIVE_HEADING, messages[0]["content"])
        self.assertIn("Gemini disclosure state unreadable", result.stderr)


if __name__ == "__main__":
    unittest.main()
