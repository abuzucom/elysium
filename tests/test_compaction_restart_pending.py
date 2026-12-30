#!/usr/bin/env python3
"""Pin the compact SessionStart note for the disclosure source file.

A compact `SessionStart` event fires before the new summary reaches the
transcript. The last summary there belongs to an earlier compaction. The
hook therefore writes no source file at restart. It always gives the
pending note, also for an unreadable transcript. The first Stop block
writes the file for the new summary. A session id the hook rules out gets
no note and no file.
"""
import unittest

from tests.test_compaction_disclosure_divergence import SOURCE_FILE_NAME, DivergenceCase
from tests.test_compaction_disclosure_stop import BOUNDARY, assistant, summary

PENDING_NOTE_TEXT = "The Stop check writes the disclosure source file on its first block."
WRITTEN_NOTE_TEXT = "The hook wrote the exact disclosure block"


class RestartPendingTest(DivergenceCase):
    """A compact restart writes no source file and gives the pending note."""

    def restart_context(self, transcript_path: str) -> str:
        """Run one compact SessionStart and return its additional context."""
        output = self.run_claude({"hook_event_name": "SessionStart", "source": "compact",
                                  "transcript_path": transcript_path})
        return output["hookSpecificOutput"]["additionalContext"]

    def assertNoSourceFile(self):
        """Assert the session folder holds no disclosure source file."""
        self.assertFalse((self.session_path / SOURCE_FILE_NAME).exists())

    def test_undisclosed_old_summary_writes_nothing(self):
        path = self.transcript([BOUNDARY, summary(), assistant("resumed")])
        context = self.restart_context(path)
        self.assertIn(PENDING_NOTE_TEXT, context)
        self.assertNotIn(WRITTEN_NOTE_TEXT, context)
        self.assertNotIn(SOURCE_FILE_NAME, context)
        self.assertNoSourceFile()

    def test_unreadable_transcript_gives_pending_note(self):
        missing = self.session_path.parent / f"{self.session_id}-missing.jsonl"
        context = self.restart_context(str(missing))
        self.assertIn(PENDING_NOTE_TEXT, context)
        self.assertNoSourceFile()

    def test_invalid_session_gives_no_note(self):
        self.session_id = "../escape"
        path = self.transcript([BOUNDARY, summary(), assistant("resumed")])
        context = self.restart_context(path)
        self.assertNotIn(PENDING_NOTE_TEXT, context)
        self.assertNotIn(SOURCE_FILE_NAME, context)


if __name__ == "__main__":
    unittest.main()
