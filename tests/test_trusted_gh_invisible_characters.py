#!/usr/bin/env python3
"""Invisible characters in drafts and label checks of the trusted wrapper (issue #325)."""
import io
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPOSITORY_ROOT / "scripts"))

import trusted_gh

USAGE_EXIT_CODE = 2
SAFE_DRAFT_OPEN = trusted_gh._safe_draft_open_supported()
NO_SAFE_DRAFT_OPEN = "this platform has no no-follow draft read, so body reads refuse"
# The literal lists pin the documented sets. A change to the wrapper fails here.
REFUSED_CODEPOINTS = (
    0x200B, *range(0x2060, 0x2065), *range(0x206A, 0x2070), 0xFEFF,
    *range(0xFFF9, 0xFFFC), *range(0xE0000, 0xE0080),
)
ACCEPTED_CODEPOINTS = (
    0x00AD, 0x034F, 0x115F, 0x1160, *range(0x180B, 0x1810), 0x200C, 0x200D, 0x3164,
    *range(0xFE00, 0xFE10), 0xFFA0, *range(0xE0100, 0xE01F0),
)
VISIBLE_TEXTS = {
    "emoji joiner": "\U0001f469\u200d\U0001f4bb\n",
    "variation selector": "\u2764\ufe0f\n",
    "Persian non-joiner": "\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645\n",
}


def split_label(label: str, codepoint: int) -> str:
    """Return the label with one character inserted after its first letter."""
    return f"{label[0]}{chr(codepoint)}{label[1:]}"


class InvisibleBodyTest(unittest.TestCase):
    """A draft refuses invisible characters and keeps those that visible text uses."""

    def test_invisible_characters_refused(self):
        for codepoint in REFUSED_CODEPOINTS:
            with self.subTest(codepoint=f"U+{codepoint:04X}"):
                with self.assertRaises(ValueError) as caught:
                    trusted_gh._decode_draft(f"text{chr(codepoint)}more\n".encode("utf-8"))
                self.assertEqual(
                    str(caught.exception),
                    f"comment body holds invisible character U+{codepoint:04X}; remove it")

    def test_language_characters_kept(self):
        for name, text in VISIBLE_TEXTS.items():
            with self.subTest(name=name):
                self.assertEqual(trusted_gh._decode_draft(text.encode("utf-8")), text)
        for codepoint in ACCEPTED_CODEPOINTS:
            with self.subTest(codepoint=f"U+{codepoint:04X}"):
                text = f"text{chr(codepoint)}more\n"
                self.assertEqual(trusted_gh._decode_draft(text.encode("utf-8")), text)


class SplitLabelTest(unittest.TestCase):
    """An invisible character inside a restricted label name does not hide the name."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.gate_core = trusted_gh._load_gate_core()
        self.label = sorted(self.gate_core.CI_REQUIRED_LABELS)[0]

    def test_split_label_refused(self):
        for codepoint in REFUSED_CODEPOINTS + ACCEPTED_CODEPOINTS:
            with self.subTest(codepoint=f"U+{codepoint:04X}"):
                with self.assertRaises(ValueError) as caught:
                    trusted_gh.refuse_ci_label_mention(
                        split_label(self.label, codepoint), self.root)
                self.assertEqual(str(caught.exception), self.gate_core.CI_LABEL_REASON)

    def test_unrelated_text_passes(self):
        for text in VISIBLE_TEXTS.values():
            with self.subTest(text=ascii(text)):
                self.assertIsNone(trusted_gh.refuse_ci_label_mention(text, self.root))

    @unittest.skipUnless(SAFE_DRAFT_OPEN, NO_SAFE_DRAFT_OPEN)
    def test_split_title_refused(self):
        (self.root / ".git").mkdir()
        (self.root / ".git" / "HEAD").write_bytes(b"ref: refs/heads/fix/sample-change\n")
        drafts = self.root / trusted_gh.COMMENT_DRAFT_DIRECTORY
        drafts.mkdir()
        (drafts / "body.md").write_bytes(b"Plain body.\n")
        title = split_label(self.label, 0x200D)
        argv = ["trusted_gh.py", "run", "issue", "create", "--title", title,
                "--body-file", ".comment-drafts/body.md"]
        sent = subprocess.CompletedProcess([], 0, "{}", "")
        stderr = io.StringIO()
        with patch.object(sys, "argv", argv), \
                patch.object(trusted_gh.os, "getcwd", return_value=str(self.root)), \
                patch.object(trusted_gh, "repository_target",
                             return_value="example-owner/example-repo"), \
                patch.object(trusted_gh, "verify_account", return_value=None), \
                patch.object(trusted_gh, "run_gh", return_value=sent) as run_gh, \
                redirect_stdout(io.StringIO()), redirect_stderr(stderr):
            code = trusted_gh.main()
        self.assertEqual(code, USAGE_EXIT_CODE)
        self.assertEqual(stderr.getvalue(), f"error: {self.gate_core.CI_LABEL_REASON}\n")
        run_gh.assert_not_called()


if __name__ == "__main__":
    unittest.main()
