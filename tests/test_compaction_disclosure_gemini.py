#!/usr/bin/env python3
"""Pin the Gemini compaction disclosure check.

Gemini CLI exposes no compaction text to hooks. `PreCompress` reports only
that compression starts. The hook records a pending marker in the session
scratch zone. `BeforeModel` prepends the compaction directive while the
marker is pending. `AfterAgent` denies a response without a closed fenced
disclosure block while the marker is pending. The check verifies structure
only. It cannot compare an exact copy.
"""
import json
import os
import subprocess
import sys
import unittest
import uuid

from tests.test_compaction_disclosure_stop import (
    DISCLOSURE_MARKER, HOOK_PATH, HOOK_TIMEOUT_SECONDS, LONG_FENCE, REPO_ROOT)

MARKER_NAME = "compaction-pending"
DIRECTIVE_HEADING = "COMPACTION EVENT DETECTED"
SUPPORTED = (hasattr(os, "O_NOFOLLOW") and hasattr(os, "O_DIRECTORY")
             and os.mkdir in os.supports_dir_fd and os.open in os.supports_dir_fd)


def disclosure_text() -> str:
    """Return reply text that carries one closed disclosure block."""
    return "\n".join(["Disclosure follows.", LONG_FENCE, DISCLOSURE_MARKER,
                      "Summary text.", LONG_FENCE])


@unittest.skipUnless(SUPPORTED, "dir_fd and O_NOFOLLOW are required for the marker")
class GeminiDisclosureTest(unittest.TestCase):
    """The Gemini hooks track a pending disclosure through the session zone."""

    def setUp(self):
        self.session_id = f"test-285-{uuid.uuid4().hex}"
        self.created_id = self.session_id
        self.marker = REPO_ROOT / ".scratch" / self.session_id / MARKER_NAME
        self.addCleanup(self.remove_session_folders)

    def remove_session_folders(self):
        """Remove the marker and the empty session folders this test created.

        Cleanup uses the generated id only, so a test that swaps in an
        invalid id never reaches a path outside the zones.
        """
        if self.marker.is_file():
            self.marker.unlink()
        for zone in (".scratch", ".worktrees"):
            folder = REPO_ROOT / zone / self.created_id
            if folder.is_dir():
                folder.rmdir()

    def run_event(self, event: str, extra: dict = None) -> dict:
        """Send one Gemini event to the real hook and return parsed stdout."""
        payload = {"hook_event_name": event, "session_id": self.session_id,
                   "cwd": str(REPO_ROOT), "transcript_path": "",
                   "timestamp": "2026-12-07T00:00:00Z", **(extra or {})}
        environment = {**os.environ, "GEMINI_PROJECT_DIR": str(REPO_ROOT)}
        result = subprocess.run(
            [sys.executable, str(HOOK_PATH), "--client", "gemini"],
            input=json.dumps(payload), capture_output=True, text=True,
            env=environment, check=False, timeout=HOOK_TIMEOUT_SECONDS)
        if result.returncode != 0:
            raise AssertionError(f"hook failed: {result.stderr}")
        return json.loads(result.stdout) if result.stdout.strip() else {}

    def after_agent(self, response: str, active: bool = False) -> dict:
        """Send one AfterAgent event with `response` as the final text."""
        return self.run_event("AfterAgent", {"prompt": "continue",
                                             "prompt_response": response,
                                             "stop_hook_active": active})

    def model_context(self) -> str:
        """Return the system message BeforeModel prepends."""
        output = self.run_event("BeforeModel", {"llm_request": {"messages": []}})
        return output["hookSpecificOutput"]["llm_request"]["messages"][0]["content"]

    def test_precompress_writes_pending_marker(self):
        self.run_event("PreCompress", {"trigger": "auto"})
        self.assertEqual(self.marker.read_text(encoding="utf-8"), "pending")

    def test_before_model_prepends_pending_directive(self):
        self.assertNotIn(DIRECTIVE_HEADING, self.model_context())
        self.run_event("PreCompress", {"trigger": "manual"})
        self.assertTrue(self.model_context().startswith(DIRECTIVE_HEADING))

    def test_after_agent_denies_without_block(self):
        self.run_event("PreCompress", {"trigger": "auto"})
        output = self.after_agent("resumed work")
        self.assertEqual(output.get("decision"), "deny")
        self.assertIn("No fenced block starts with the marker line", output.get("reason", ""))

    def test_after_agent_disclosure_clears_pending(self):
        self.run_event("PreCompress", {"trigger": "auto"})
        self.assertNotEqual(self.after_agent(disclosure_text()).get("decision"), "deny")
        self.assertEqual(self.marker.read_text(encoding="utf-8"), "disclosed")
        self.assertNotIn(DIRECTIVE_HEADING, self.model_context())

    def test_unclosed_block_denies(self):
        self.run_event("PreCompress", {"trigger": "auto"})
        unclosed = "\n".join([LONG_FENCE, DISCLOSURE_MARKER, "Summary text."])
        output = self.after_agent(unclosed)
        self.assertEqual(output.get("decision"), "deny")
        self.assertIn("never closes", output.get("reason", ""))

    def test_repeat_after_agent_notice(self):
        self.run_event("PreCompress", {"trigger": "auto"})
        output = self.after_agent("resumed work", active=True)
        self.assertNotEqual(output.get("decision"), "deny")
        self.assertIn(DISCLOSURE_MARKER, output.get("systemMessage", ""))

    def test_no_marker_passes(self):
        self.assertNotEqual(self.after_agent("plain reply").get("decision"), "deny")

    def test_invalid_session_id_notice(self):
        self.session_id = "../escape"
        output = self.run_event("PreCompress", {"trigger": "auto"})
        self.assertIn("cannot verify", output.get("systemMessage", ""))


if __name__ == "__main__":
    unittest.main()
