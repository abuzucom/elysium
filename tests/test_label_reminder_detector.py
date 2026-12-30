#!/usr/bin/env python3
"""Pin the shared detector for CI-required label mentions (Rule 23)."""
import sys
import unittest
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPOSITORY_ROOT / "hooks"))
sys.path.insert(0, str(REPOSITORY_ROOT / "scripts"))
import _gate_core as core
import check_gate_pr_integrity

MATCHING_TEXTS = (
    "`protected-gate-changes` fails until a person adds the "
    "`gate-change-approved` label after the latest push.",
    "Blocker: missing gate-change-approved label.",
    "Waiting on GATE-CHANGE-APPROVED.",
)
CLEAN_TEXTS = (
    "",
    "Summary: add a hook that refuses label reminders.",
    "gate change approved",
    "gate-change-approval",
)


class LabelReminderDetectorTest(unittest.TestCase):
    """The detector flags every CI-required label name in any case."""

    def test_detector_flags_label_names(self) -> None:
        for text in MATCHING_TEXTS:
            with self.subTest(text=text):
                self.assertTrue(core.mentions_ci_label(text))

    def test_detector_passes_clean_text(self) -> None:
        for text in CLEAN_TEXTS:
            with self.subTest(text=text):
                self.assertFalse(core.mentions_ci_label(text))

    def test_labels_cover_integrity_checker(self) -> None:
        self.assertIn(check_gate_pr_integrity.APPROVAL_LABEL, core.CI_REQUIRED_LABELS)


if __name__ == "__main__":
    unittest.main()
