#!/usr/bin/env python3
"""Pin the Stop check behavior from issue 285.

A disclosure can sit in the final assistant message of a turn. The Stop event
can fire before that message reaches the transcript file. The Stop payload
carries it as `last_assistant_message`. A worker restart can add entries
between the summary and the disclosure reply. A rejection names the first
mismatch with fixed wording, counts, and line numbers only.
"""
import json
import os
import subprocess
import sys
import unittest

from tests.test_compaction_disclosure_stop import (
    BOUNDARY, DISCLOSURE_MARKER, FENCE, FENCED_SUMMARY_TEXT, HOOK_PATH,
    HOOK_TIMEOUT_SECONDS, LONG_FENCE, REPO_ROOT, TranscriptCase, assistant,
    disclosure, summary)

TOOLS_FIRST = "<tools-used-before-summary>Bash, Read</tools-used-before-summary>"
TOOLS_RESTART = "<tools-used-before-summary>Bash, Edit, Read</tools-used-before-summary>"
SECRET_TOKEN = "UNTRUSTED-MARKER-4471"
SECRET_SUMMARY = f"Summary:\nfirst line\n{SECRET_TOKEN} second line\nthird line"
ALTERED_SUMMARY = f"Summary:\nfirst line\n{SECRET_TOKEN} changed line\nthird line"


def meta_reminder(text: str) -> dict:
    """Return a meta entry that carries one injected element."""
    return {"type": "user", "isMeta": True,
            "message": {"role": "user", "content": [{"type": "text", "text": text}]}}


def restart_entries() -> list:
    """Return entries a worker restart appends before the next reply."""
    return [
        {"type": "system", "subtype": "informational", "content": "Session resumed"},
        {"type": "attachment", "attachment": {
            "type": "hook_additional_context", "hookName": "SessionStart",
            "content": ["policy context"]}},
    ]


def disclosure_text(body: str, fence: str = LONG_FENCE) -> str:
    """Return reply text that carries one disclosure block."""
    return "\n".join(["Disclosure follows.", fence, DISCLOSURE_MARKER, body, fence])


def run_stop_with_message(transcript_path: str, last_message: str = None) -> dict:
    """Send one Claude Stop event with an optional final message."""
    environment = dict(os.environ)
    environment["CLAUDE_PROJECT_DIR"] = str(REPO_ROOT)
    payload = {"hook_event_name": "Stop", "cwd": str(REPO_ROOT),
               "transcript_path": transcript_path, "stop_hook_active": False}
    if last_message is not None:
        payload["last_assistant_message"] = last_message
    result = subprocess.run(
        [sys.executable, str(HOOK_PATH), "--client", "claude"],
        input=json.dumps(payload), capture_output=True, text=True,
        env=environment, check=False, timeout=HOOK_TIMEOUT_SECONDS)
    if result.returncode != 0:
        raise AssertionError(f"hook failed: {result.stderr}")
    return json.loads(result.stdout) if result.stdout.strip() else {}


class DisclosureMismatchTest(TranscriptCase):
    """The Stop check accepts late disclosures and names the first mismatch."""

    def blocked_reason(self, entries: list, last_message: str = None) -> str:
        """Return the block reason for one transcript."""
        output = run_stop_with_message(self.transcript(entries), last_message)
        self.assertBlocks(output)
        return output["reason"]

    def test_unflushed_final_disclosure_passes(self):
        path = self.transcript([BOUNDARY, summary(FENCED_SUMMARY_TEXT)])
        output = run_stop_with_message(path, disclosure_text(FENCED_SUMMARY_TEXT))
        self.assertPasses(output)

    def test_restart_before_disclosure_passes(self):
        entries = [BOUNDARY, summary(FENCED_SUMMARY_TEXT), *restart_entries(),
                   disclosure(body=FENCED_SUMMARY_TEXT, fence=LONG_FENCE)]
        self.assertPasses(run_stop_with_message(self.transcript(entries)))

    def test_restart_tool_list_mismatch_named(self):
        body = f"{FENCED_SUMMARY_TEXT}\n{TOOLS_FIRST}"
        entries = [BOUNDARY, summary(FENCED_SUMMARY_TEXT), meta_reminder(TOOLS_FIRST),
                   *restart_entries(), meta_reminder(TOOLS_RESTART),
                   disclosure(body=body, fence=LONG_FENCE)]
        reason = self.blocked_reason(entries)
        self.assertIn("Tool list element 2 of 2 is missing", reason)

    def test_mismatch_names_first_differing_line(self):
        entries = [BOUNDARY, summary(SECRET_SUMMARY),
                   disclosure(body=ALTERED_SUMMARY, fence=LONG_FENCE)]
        reason = self.blocked_reason(entries)
        self.assertIn("first differs at summary line 3", reason)

    def test_mismatch_reason_omits_untrusted_text(self):
        entries = [BOUNDARY, summary(SECRET_SUMMARY),
                   disclosure(body=ALTERED_SUMMARY, fence=LONG_FENCE)]
        reason = self.blocked_reason(entries)
        self.assertNotIn(SECRET_TOKEN, reason)
        self.assertNotIn("changed line", reason)

    def test_missing_block_reason_named(self):
        entries = [BOUNDARY, summary(), assistant("resumed")]
        reason = self.blocked_reason(entries)
        self.assertIn("No fenced block starts with the marker line", reason)

    def test_unclosed_fence_reason_named(self):
        entries = [BOUNDARY, summary(), disclosure(closing="")]
        reason = self.blocked_reason(entries)
        self.assertIn("The disclosure fence never closes", reason)

    def test_inner_fence_closing_reason_named(self):
        entries = [BOUNDARY, summary(FENCED_SUMMARY_TEXT),
                   disclosure(body=FENCED_SUMMARY_TEXT, fence=FENCE)]
        reason = self.blocked_reason(entries)
        self.assertIn("first differs at summary line 4", reason)

    def test_added_text_reason_named(self):
        body = f"{FENCED_SUMMARY_TEXT}\nextra commentary"
        entries = [BOUNDARY, summary(FENCED_SUMMARY_TEXT),
                   disclosure(body=body, fence=LONG_FENCE)]
        reason = self.blocked_reason(entries)
        self.assertIn("holds text beyond the required pieces", reason)


if __name__ == "__main__":
    unittest.main()
