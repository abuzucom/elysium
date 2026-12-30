#!/usr/bin/env python3
"""Pin the exit code and client scope of the prompt disclosure event (issue 318).

Exit code 2 on `UserPromptSubmit` rejects the human's prompt in Claude Code.
Each case here asserts exit code 0 on the hook process itself. The event
belongs to Claude Code. No other client writes the disclosure source file.
"""
import json
import os
import subprocess
import sys
import unittest

from tests.test_compaction_disclosure_divergence import SOURCE_FILE_NAME
from tests.test_compaction_disclosure_stop import (
    BOUNDARY, HOOK_PATH, HOOK_TIMEOUT_SECONDS, REPO_ROOT, SUMMARY_TEXT, assistant, summary)
from tests.test_compaction_disclosure_mismatch import disclosure_text
from tests.test_compaction_prompt_source import HUMAN_PROMPT, PROMPT_EVENT, PromptCase

PROMPT_PASSES_EXIT = 0
OTHER_CLIENTS = ("codex", "gemini", "antigravity", "pi")


class PromptProcessCase(PromptCase):
    """Run the hook process for one prompt event and keep the raw result."""

    def run_prompt(self, transcript_path: str, client: str = "claude"):
        """Return the completed hook process for one prompt event."""
        # Antigravity reads the project root from workspacePaths. Every other
        # client ignores that field.
        payload = {"cwd": str(REPO_ROOT), "workspacePaths": [str(REPO_ROOT)],
                   "session_id": self.session_id, "hook_event_name": PROMPT_EVENT, "prompt": "continue",
                   "transcript_path": transcript_path}
        environment = {**os.environ, "CLAUDE_PROJECT_DIR": str(REPO_ROOT)}
        return subprocess.run(
            [sys.executable, str(HOOK_PATH), "--client", client],
            input=json.dumps(payload), capture_output=True, text=True,
            env=environment, check=False, timeout=HOOK_TIMEOUT_SECONDS)

    def assertPromptPasses(self, result):
        """Assert the hook process accepts the prompt."""
        self.assertEqual(result.returncode, PROMPT_PASSES_EXIT, result.stderr)


class PromptExitTest(PromptProcessCase):
    """No Claude prompt outcome rejects the human's prompt."""

    def test_written_source_exits_zero(self):
        result = self.run_prompt(self.transcript([BOUNDARY, summary()]))
        self.assertPromptPasses(result)
        added = json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertIn(f".scratch/{self.session_id}/{SOURCE_FILE_NAME}", added)

    def test_failed_write_exits_zero(self):
        blocked_target = self.session_path / SOURCE_FILE_NAME
        blocked_target.mkdir(parents=True)
        partial = self.session_path / f"{SOURCE_FILE_NAME}.partial"
        self.addCleanup(partial.unlink, missing_ok=True)
        self.addCleanup(blocked_target.rmdir)
        result = self.run_prompt(self.transcript([BOUNDARY, summary()]))
        self.assertPromptPasses(result)
        self.assertEqual(list(json.loads(result.stdout)), ["systemMessage"])

    def test_unreadable_transcript_exits_zero(self):
        result = self.run_prompt(str(self.directory / "missing.jsonl"))
        self.assertPromptPasses(result)
        self.assertEqual(list(json.loads(result.stdout)), ["systemMessage"])

    def test_invalid_session_exits_zero(self):
        self.session_id = "../escape"
        result = self.run_prompt(self.transcript([BOUNDARY, summary()]))
        self.assertPromptPasses(result)
        self.assertEqual(result.stdout, "")
        self.assertFalse((REPO_ROOT / "escape").exists())

    def test_silent_cases_exit_zero(self):
        cases = {
            "no summary": [BOUNDARY],
            "summary without boundary": [summary(), HUMAN_PROMPT],
            "summary before boundary": [summary(), BOUNDARY, HUMAN_PROMPT],
            "disclosed": [BOUNDARY, summary(), assistant(disclosure_text(SUMMARY_TEXT))],
        }
        for name, entries in cases.items():
            with self.subTest(case=name):
                result = self.run_prompt(self.transcript(entries))
                self.assertPromptPasses(result)
                self.assertNotIn("additionalContext", result.stdout)
                self.assertNoSourceFile()


class PromptClientScopeTest(PromptProcessCase):
    """The prompt event writes the source file for Claude Code only."""

    def test_other_clients_write_nothing(self):
        transcript_path = self.transcript([BOUNDARY, summary()])
        for client in OTHER_CLIENTS:
            with self.subTest(client=client):
                result = self.run_prompt(transcript_path, client)
                self.assertPromptPasses(result)
                self.assertNotIn(f".scratch/{self.session_id}", result.stdout)
                self.assertNoSourceFile()


if __name__ == "__main__":
    unittest.main()
