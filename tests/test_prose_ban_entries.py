#!/usr/bin/env python3
"""Cover the match rules of four global prose ban entries."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import prose_policy

CATEGORY = "controlled vocabulary"
WORD_ENTRY = "therefore"
PUNCTUATED_ENTRIES = ("lands,", "asks.", "these.")


def find_entry_matches(text: str, entry: str) -> list:
    """Return findings that name the live denylist line of one entry."""
    lines = [item.line for item in prose_policy.load_denylist()
             if item.text == entry]
    if len(lines) != 1:
        raise AssertionError(f"denylist holds {len(lines)} copies of {entry!r}")
    detail = f"{CATEGORY} (denylist line {lines[0]})"
    return [finding for finding in prose_policy.find_violations(text, "sample.md")
            if finding.endswith(detail)]


class ProseBanEntryTest(unittest.TestCase):
    """The live denylist rejects each entry and allows the near misses."""

    def test_word_entry_matches_prose(self):
        for text in ("The gate therefore denies.", "Therefore the gate denies."):
            with self.subTest(text=text):
                self.assertEqual(len(find_entry_matches(text, WORD_ENTRY)), 1)

    def test_word_entry_skips_substrings(self):
        for text in ("The gate denies thereforeward.", "Therefor names a purpose."):
            with self.subTest(text=text):
                self.assertEqual(find_entry_matches(text, WORD_ENTRY), [])

    def test_punctuated_entries_match_prose(self):
        for entry in PUNCTUATED_ENTRIES:
            for form in (entry, entry.capitalize()):
                with self.subTest(form=form):
                    text = f"The gate {form} The hook denies"
                    self.assertEqual(len(find_entry_matches(text, entry)), 1)

    def test_bare_words_pass(self):
        for entry in PUNCTUATED_ENTRIES:
            with self.subTest(entry=entry):
                text = f"The gate {entry[:-1]} first."
                self.assertEqual(find_entry_matches(text, entry), [])

    def test_other_punctuation_passes(self):
        for entry in PUNCTUATED_ENTRIES:
            with self.subTest(entry=entry):
                text = f"The gate {entry[:-1]}; the hook denies"
                self.assertEqual(find_entry_matches(text, entry), [])

    def test_entries_match_code(self):
        samples = (
            (WORD_ENTRY, "`therefore = True`"),
            ("lands,", "`(lands, seas)`"),
            ("asks.", "`asks.append(reason)`"),
            ("these.", "`these.append(reason)`"),
        )
        for entry, text in samples:
            with self.subTest(entry=entry):
                self.assertEqual(len(find_entry_matches(text, entry)), 1)


if __name__ == "__main__":
    unittest.main()
