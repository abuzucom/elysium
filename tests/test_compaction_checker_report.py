#!/usr/bin/env python3
"""Pin the checker report text for each divergence shape.

The checker prints the divergence class, the offset, and excerpts of at
most 120 characters from the expected body and the draft. An unclosed
fence reports the same class as the Stop reason. A reply with two
disclosure blocks reports the divergence of the latest block.
"""
import unittest

from tests.test_compaction_disclosure_divergence import (
    CHECKER_MISMATCH_EXIT, DivergenceCase, divergence_note)
from tests.test_compaction_disclosure_mismatch import disclosure_text
from tests.test_compaction_disclosure_stop import (
    BOUNDARY, DISCLOSURE_MARKER, LONG_FENCE, SUMMARY_TEXT, assistant, summary)

EXCERPT_LIMIT = 120
TAIL_SUMMARY = "Summary:\nfirst line\nsecond line"
TAIL_COPY = "Summary:\nfirst line"
# The copy ends after "first line", at character 19 of the expected body.
TAIL_OFFSET = 19
TAIL_REMAINDER = "\nsecond line"
LONG_RUN = 200
LONG_SUMMARY = "Summary:\n" + "a" * LONG_RUN
LONG_COPY = "Summary:\n" + "b" + "a" * (LONG_RUN - 1)
# The copies differ first at character 9, right after "Summary:" and its newline.
LONG_OFFSET = 9


class CheckerReportTest(DivergenceCase):
    """The checker report carries the class, offset, and bounded excerpts."""

    def report(self, expected_summary: str, draft: str) -> str:
        """Write the source file for one summary and return the checker report."""
        self.blocked_reason([BOUNDARY, summary(expected_summary), assistant("resumed")])
        result = self.run_checker(draft)
        self.assertEqual(result.returncode, CHECKER_MISMATCH_EXIT, result.stderr)
        return result.stdout

    def test_missing_tail_excerpts(self):
        output = self.report(TAIL_SUMMARY, disclosure_text(TAIL_COPY))
        self.assertIn(divergence_note("missing tail", TAIL_OFFSET), output)
        self.assertIn(f"Expected: {TAIL_REMAINDER!r}", output)
        # The copy ends at the offset, so its excerpt is empty.
        self.assertIn("Actual: ''", output)

    def test_excerpt_stops_at_limit(self):
        output = self.report(LONG_SUMMARY, disclosure_text(LONG_COPY))
        self.assertIn(divergence_note("changed span", LONG_OFFSET), output)
        self.assertIn(f"Expected: {'a' * EXCERPT_LIMIT!r}", output)
        self.assertNotIn("a" * (EXCERPT_LIMIT + 1), output)
        self.assertIn(f"Actual: {'b' + 'a' * (EXCERPT_LIMIT - 1)!r}", output)

    def test_unclosed_fence_reported(self):
        unclosed = "\n".join([LONG_FENCE, DISCLOSURE_MARKER, SUMMARY_TEXT])
        output = self.report(SUMMARY_TEXT, unclosed)
        self.assertIn(divergence_note("unclosed fence", 0), output)


class LatestBlockTest(DivergenceCase):
    """The Stop reason classifies the latest disclosure block in a reply."""

    def test_latest_block_is_classified(self):
        changed = disclosure_text(TAIL_SUMMARY.replace("second", "other"))
        truncated = disclosure_text(TAIL_COPY)
        reason = self.blocked_reason([BOUNDARY, summary(TAIL_SUMMARY),
                                      assistant(f"{changed}\n{truncated}")])
        self.assertIn(divergence_note("missing tail", TAIL_OFFSET), reason)


if __name__ == "__main__":
    unittest.main()
