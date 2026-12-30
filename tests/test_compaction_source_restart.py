#!/usr/bin/env python3
"""Pin the compact SessionStart behavior for the disclosure source file.

A compact `SessionStart` event fires before the new summary reaches the
transcript. The last summary there belongs to an earlier compaction. The
hook writes no file at restart, disclosed or not, and gives the pending
note. The Stop check writes the file on its first block.
"""
import unittest

from tests.test_compaction_disclosure_divergence import SOURCE_FILE_NAME, DivergenceCase
from tests.test_compaction_disclosure_mismatch import disclosure_text
from tests.test_compaction_disclosure_stop import BOUNDARY, SUMMARY_TEXT, assistant, summary

PENDING_NOTE_TEXT = "The Stop check writes the disclosure source file on its first block."
WRITTEN_NOTE_TEXT = "The hook wrote the exact disclosure block"


class RestartWriteTest(DivergenceCase):
    """A compact restart writes no source file and gives the pending note."""

    def restart_context(self, entries: list) -> str:
        """Run one compact SessionStart over `entries` and return its context."""
        output = self.run_claude({"hook_event_name": "SessionStart", "source": "compact",
                                  "transcript_path": self.transcript(entries)})
        return output["hookSpecificOutput"]["additionalContext"]

    def test_disclosed_summary_skips_restart_write(self):
        context = self.restart_context([BOUNDARY, summary(),
                                        assistant(disclosure_text(SUMMARY_TEXT))])
        self.assertNotIn(WRITTEN_NOTE_TEXT, context)
        self.assertNotIn(SOURCE_FILE_NAME, context)
        self.assertIn(PENDING_NOTE_TEXT, context)
        self.assertFalse((self.session_path / SOURCE_FILE_NAME).exists())

    def test_undisclosed_summary_not_written(self):
        context = self.restart_context([BOUNDARY, summary(), assistant("resumed")])
        self.assertNotIn(WRITTEN_NOTE_TEXT, context)
        self.assertIn(PENDING_NOTE_TEXT, context)
        self.assertFalse((self.session_path / SOURCE_FILE_NAME).exists())


if __name__ == "__main__":
    unittest.main()
