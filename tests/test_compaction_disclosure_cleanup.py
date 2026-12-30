#!/usr/bin/env python3
"""Pin the lifetime of the compaction disclosure source file.

A blocked Claude Stop check writes `.scratch/<session id>/compaction-disclosure.txt`
with a copy of the compaction summary. No hook deletes that file. A
passing disclosure leaves it in place. The next blocked Stop overwrites it.
A person deletes it by hand.
"""
import unittest

from tests.test_compaction_disclosure_divergence import (
    SOURCE_FILE_NAME, DivergenceCase, expected_block)
from tests.test_compaction_disclosure_mismatch import disclosure_text
from tests.test_compaction_disclosure_stop import (
    BOUNDARY, FENCE, SUMMARY_TEXT, assistant, summary)


class SourceFileLifetimeTest(DivergenceCase):
    """A passing Stop keeps the source file. A blocked Stop rewrites it."""

    def source_path(self):
        """Return the disclosure source file path for the test session."""
        return self.session_path / SOURCE_FILE_NAME

    def test_passing_stop_keeps_source(self):
        entries = [BOUNDARY, summary(), assistant("resumed")]
        self.blocked_reason(entries)
        self.assertTrue(self.source_path().is_file())
        self.assertPasses(self.stop([*entries, assistant(disclosure_text(SUMMARY_TEXT))]))
        self.assertTrue(self.source_path().is_file())

    def test_blocked_stop_keeps_source(self):
        entries = [BOUNDARY, summary(), assistant("resumed")]
        self.blocked_reason(entries)
        reason = self.blocked_reason([*entries, assistant("still no block")])
        self.assertIn(f".scratch/{self.session_id}/{SOURCE_FILE_NAME}", reason)
        self.assertEqual(self.source_text(), expected_block(SUMMARY_TEXT, FENCE))

    def test_pass_without_source_succeeds(self):
        self.assertPasses(self.stop([BOUNDARY, summary(),
                                     assistant(disclosure_text(SUMMARY_TEXT))]))
        self.assertFalse(self.source_path().exists())

    def test_pass_with_empty_folder(self):
        self.session_path.mkdir(parents=True)
        self.assertPasses(self.stop([BOUNDARY, summary(),
                                     assistant(disclosure_text(SUMMARY_TEXT))]))


class SourceFileFailureTest(DivergenceCase):
    """A failed write never blocks the turn or names a missing file."""

    def occupy_session_path(self):
        """Put a regular file where the session folder belongs."""
        self.session_path.parent.mkdir(exist_ok=True)
        self.session_path.write_text("not a folder", encoding="utf-8")
        self.addCleanup(self.session_path.unlink)

    def test_failed_write_omits_path(self):
        self.occupy_session_path()
        output = self.stop([BOUNDARY, summary(), assistant("resumed")])
        self.assertBlocks(output)
        self.assertNotIn(SOURCE_FILE_NAME, output["reason"])

    def test_unreadable_compact_transcript_skips(self):
        missing = self.session_path.parent / f"{self.session_id}-missing.jsonl"
        output = self.run_claude({"hook_event_name": "SessionStart", "source": "compact",
                                  "transcript_path": str(missing)})
        context = output["hookSpecificOutput"]["additionalContext"]
        self.assertTrue(context.startswith("COMPACTION EVENT DETECTED"))
        self.assertNotIn(SOURCE_FILE_NAME, context)


if __name__ == "__main__":
    unittest.main()
