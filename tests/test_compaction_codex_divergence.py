#!/usr/bin/env python3
"""Pin the divergence note in the Codex Stop reason.

The Codex Stop check compares the disclosure with the `compacted` rollout
message. It shares the divergence classification with the Claude Stop
check. Each rejected copy names one class and a character offset in the
expected body. The reason still quotes no compaction text.

The expected body is `COMPACTED_TEXT` from the Codex test module:

    Another language model started to solve this problem.
    Summary:
    ```python
    print(1)
    ```
    Done.

The body holds 91 characters. Each offset below is a literal count.
"""
import unittest

# The module import keeps unittest from collecting the Codex test class twice.
from tests import test_compaction_disclosure_codex as codex_tests
from tests.test_compaction_disclosure_codex import (
    COMPACTED_TEXT, SUMMARY_PREFIX, compacted, disclosure_text, reply)

# Characters 0 through 52 hold the first line. Character 53 is its newline.
FIRST_LINE_END = 53
# Character 54 starts the second line, `Summary:`.
SECOND_LINE_START = 54
# Character 79 holds the `1` inside `print(1)`.
PRINT_DIGIT = 79
# The whole expected body holds 91 characters.
BODY_LENGTH = 91


def divergence_note(kind: str, offset: int) -> str:
    """Return the divergence sentence the Codex Stop reason carries."""
    return f"Divergence: {kind} at character {offset} of the expected block body."


class CodexDivergenceTest(unittest.TestCase):
    """The Codex Stop reason names the divergence class and offset."""

    setUp = codex_tests.CodexDisclosureTest.setUp
    run_stop = codex_tests.CodexDisclosureTest.run_stop
    assertBlocks = codex_tests.CodexDisclosureTest.assertBlocks

    def blocked_reason(self, draft: str) -> str:
        """Return the Codex Stop block reason for one reply holding `draft`."""
        output = self.run_stop([compacted(), reply(draft)], "done")
        self.assertBlocks(output)
        return output["reason"]

    def test_changed_span_names_offset(self):
        altered = COMPACTED_TEXT.replace("print(1)", "print(2)")
        reason = self.blocked_reason(disclosure_text(altered))
        self.assertIn(divergence_note("changed span", PRINT_DIGIT), reason)
        self.assertNotIn("print(2)", reason)

    def test_missing_tail_names_offset(self):
        reason = self.blocked_reason(disclosure_text(SUMMARY_PREFIX))
        self.assertIn(divergence_note("missing tail", FIRST_LINE_END), reason)

    def test_missing_head_names_offset(self):
        headless = COMPACTED_TEXT.split("\n", 1)[1]
        reason = self.blocked_reason(disclosure_text(headless))
        self.assertIn(divergence_note("missing head", SECOND_LINE_START), reason)

    def test_added_text_names_offset(self):
        reason = self.blocked_reason(disclosure_text(f"{COMPACTED_TEXT}\nextra commentary"))
        self.assertIn(divergence_note("added text", BODY_LENGTH), reason)

    def test_missing_block_names_marker(self):
        reason = self.blocked_reason("resumed without a block")
        self.assertIn(divergence_note("missing marker line", 0), reason)


if __name__ == "__main__":
    unittest.main()
