#!/usr/bin/env python3
"""Hidden characters in issue and pull request titles of the trusted wrapper (issue #325)."""
import io
import json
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

REPOSITORY = "example-owner/example-repo"
BODY_OPTION = ["--body-file", ".comment-drafts/body.md"]
USAGE_EXIT_CODE = 2
SAFE_DRAFT_OPEN = trusted_gh._safe_draft_open_supported()
NO_SAFE_DRAFT_OPEN = "this platform has no no-follow draft read, so body reads refuse"
CONTROL_REASON = "title holds a control or bidi character; remove it"
# Range edges, bidi samples, and the line characters that only a body allows.
REFUSED_CONTROLS = "\x01\x08\t\n\x0b\r\x1b\x7f\x9f\u061c\u200f\u202a\u202e\u2066\u2069"
REFUSED_INVISIBLES = "\u200b\u2060\u2065\ufeff\U0001d173\U000e0041"
ADDED_REFUSED_CODEPOINTS = (0x2065, *range(0x1D173, 0x1D17B))
BRAILLE_BLANK = "\u2800"
ACCEPTED_TITLES = (
    "Add caf\u00e9 support",
    "Fix \U0001f469\u200d\U0001f4bb and \u2764\ufe0f output",
)


def build_forms(title: str) -> dict:
    """Return each write form that carries a title over REST."""
    return {
        "issue create": ["issue", "create", "--title", title, *BODY_OPTION],
        "issue edit": ["issue", "edit", "5", "--title", title, *BODY_OPTION],
        "pr create": ["pr", "create", "--draft", "--title", title, *BODY_OPTION],
        "pr edit": ["pr", "edit", "5", "--title", title, *BODY_OPTION],
    }


@unittest.skipUnless(SAFE_DRAFT_OPEN, NO_SAFE_DRAFT_OPEN)
class TitleCharactersTest(unittest.TestCase):
    """A title follows the character rule of a body and holds one line."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        (self.root / ".git").mkdir()
        (self.root / ".git" / "HEAD").write_bytes(b"ref: refs/heads/fix/sample-change\n")
        drafts = self.root / trusted_gh.COMMENT_DRAFT_DIRECTORY
        drafts.mkdir()
        (drafts / "body.md").write_bytes(b"Plain body.\n")
        self.inputs = []

    def run_wrapper(self, argv: list) -> tuple[int, str]:
        """Run main() and return the exit code and stderr."""
        self.inputs.clear()

        def record(_repo_root, _arguments, **keywords):
            self.inputs.append(keywords.get("input_text"))
            return subprocess.CompletedProcess([], 0, "{}", "")

        stderr = io.StringIO()
        with patch.object(sys, "argv", ["trusted_gh.py", "run", *argv]), \
                patch.object(trusted_gh.os, "getcwd", return_value=str(self.root)), \
                patch.object(trusted_gh, "repository_target", return_value=REPOSITORY), \
                patch.object(trusted_gh, "verify_account", return_value=None), \
                patch.object(trusted_gh, "run_gh", side_effect=record), \
                redirect_stdout(io.StringIO()), redirect_stderr(stderr):
            code = trusted_gh.main()
        return code, stderr.getvalue()

    def assert_title_refused(self, title: str, reason: str) -> None:
        """Assert every title form exits 2 with the reason and no CLI call."""
        for name, argv in build_forms(title).items():
            with self.subTest(form=name, title=ascii(title)):
                code, stderr = self.run_wrapper(argv)
                self.assertEqual(code, USAGE_EXIT_CODE)
                self.assertEqual(stderr, f"error: {reason}\n")
                self.assertEqual(self.inputs, [])

    def test_control_titles_refused(self):
        for character in REFUSED_CONTROLS:
            self.assert_title_refused(f"Fix{character}title", CONTROL_REASON)

    def test_invisible_titles_refused(self):
        for character in REFUSED_INVISIBLES:
            self.assert_title_refused(
                f"Fix{character}title",
                f"title holds invisible character U+{ord(character):04X}; remove it")

    def test_visible_titles_kept(self):
        for title in ACCEPTED_TITLES:
            for name, argv in build_forms(title).items():
                with self.subTest(form=name, title=ascii(title)):
                    code, stderr = self.run_wrapper(argv)
                    self.assertEqual(code, 0, stderr)
                    self.assertEqual(json.loads(self.inputs[0])["title"], title)


class AddedCodePointsTest(unittest.TestCase):
    """Code points that the first invisible sets omitted."""

    def test_added_codepoints_refused(self):
        for codepoint in ADDED_REFUSED_CODEPOINTS:
            with self.subTest(codepoint=f"U+{codepoint:04X}"):
                with self.assertRaises(ValueError) as caught:
                    trusted_gh._decode_draft(f"text{chr(codepoint)}\n".encode("utf-8"))
                self.assertEqual(
                    str(caught.exception),
                    f"comment body holds invisible character U+{codepoint:04X}; remove it")

    def test_braille_blank_kept(self):
        text = f"\u2813\u2811{BRAILLE_BLANK}\u2813\n"
        self.assertEqual(trusted_gh._decode_draft(text.encode("utf-8")), text)

    def test_braille_split_label_refused(self):
        gate_core = trusted_gh._load_gate_core()
        label = sorted(gate_core.CI_REQUIRED_LABELS)[0]
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaises(ValueError) as caught:
                trusted_gh.refuse_ci_label_mention(f"{label[0]}{BRAILLE_BLANK}{label[1:]}", root)
        self.assertEqual(str(caught.exception), gate_core.CI_LABEL_REASON)


if __name__ == "__main__":
    unittest.main()
