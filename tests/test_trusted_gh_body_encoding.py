#!/usr/bin/env python3
"""UTF-8 bodies and the byte cap of the trusted wrapper (issue #325)."""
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
DRAFT_ARGUMENT = ".comment-drafts/body.md"
USAGE_EXIT_CODE = 2
FORMER_CAP_BYTES = 65536
BODY_CAP_BYTES = 262144
SIZE_REASON = "comment body must hold 1 to 262144 bytes"
FOUR_BYTE_BODY_AT_CAP = "\U0001f600".encode("utf-8") * (BODY_CAP_BYTES // 4)
# Each invalid draft maps to the offset of the first byte that fails to decode.
INVALID_UTF8_OFFSETS = {
    b"caf\xe9\n": 3,
    b"\xc0\xaf\n": 0,
    b"\xed\xa0\x80\n": 0,
    b"text \xe2\x82": 5,
}
# The edges of each refused control range, plus bell, escape, and next line.
REFUSED_CONTROLS = "\x00\x07\x08\x0b\x0c\x0e\x1b\x1f\x7f\x80\x85\x9f"
REFUSED_BIDI_CONTROLS = ("\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e"
                         "\u2066\u2067\u2068\u2069")
SAFE_DRAFT_OPEN = trusted_gh._safe_draft_open_supported()
NO_SAFE_DRAFT_OPEN = "this platform has no no-follow draft read, so body reads refuse"
WRITE_FORMS = {
    "comment": ["comment", "issue", "5", "--body-file", DRAFT_ARGUMENT],
    "issue edit": ["run", "issue", "edit", "5", "--body-file", DRAFT_ARGUMENT],
    "issue create": ["run", "issue", "create", "--title", "T", "--body-file", DRAFT_ARGUMENT],
    "pr create": ["run", "pr", "create", "--draft", "--title", "T",
                  "--body-file", DRAFT_ARGUMENT],
    "pr edit": ["run", "pr", "edit", "5", "--body-file", DRAFT_ARGUMENT],
}


@unittest.skipUnless(SAFE_DRAFT_OPEN, NO_SAFE_DRAFT_OPEN)
class BodyEncodingTest(unittest.TestCase):
    """Every write form shares one encoding rule and one byte cap."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        (self.root / ".git").mkdir()
        (self.root / ".git" / "HEAD").write_bytes(b"ref: refs/heads/fix/sample-change\n")
        drafts = self.root / trusted_gh.COMMENT_DRAFT_DIRECTORY
        drafts.mkdir()
        self.draft = drafts / "body.md"
        self.inputs = []

    def run_wrapper(self, argv: list, content: bytes) -> tuple[int, str]:
        """Write the draft, run main(), and return the exit code and stderr."""
        self.draft.write_bytes(content)
        self.inputs.clear()

        def record(_repo_root, _arguments, **keywords):
            self.inputs.append(keywords.get("input_text"))
            return subprocess.CompletedProcess([], 0, "{}", "")

        stderr = io.StringIO()
        with patch.object(sys, "argv", ["trusted_gh.py", *argv]), \
                patch.object(trusted_gh.os, "getcwd", return_value=str(self.root)), \
                patch.object(trusted_gh, "repository_target", return_value=REPOSITORY), \
                patch.object(trusted_gh, "verify_account", return_value=None), \
                patch.object(trusted_gh, "run_gh", side_effect=record), \
                redirect_stdout(io.StringIO()), redirect_stderr(stderr):
            code = trusted_gh.main()
        return code, stderr.getvalue()

    def assert_sent(self, argv: list, content: bytes) -> None:
        """Assert the request carries the exact draft bytes."""
        code, stderr = self.run_wrapper(argv, content)
        self.assertEqual(code, 0, stderr)
        self.assertEqual(len(self.inputs), 1)
        self.assertEqual(json.loads(self.inputs[0])["body"].encode("utf-8"), content)

    def assert_refused(self, content: bytes, reason: str) -> None:
        """Assert every write form exits 2 with the reason and no CLI call."""
        for name, argv in WRITE_FORMS.items():
            with self.subTest(form=name):
                code, stderr = self.run_wrapper(argv, content)
                self.assertEqual(code, USAGE_EXIT_CODE)
                self.assertEqual(stderr, f"error: {reason}\n")
                self.assertEqual(self.inputs, [])

    def test_utf8_body_kept_exactly(self):
        content = "Row \u00b7 one\r\n\tcaf\u00e9 \u2014 \U0001f600\n".encode("utf-8")
        for name, argv in WRITE_FORMS.items():
            with self.subTest(form=name):
                self.assert_sent(argv, content)

    def test_body_above_former_cap(self):
        for name, argv in WRITE_FORMS.items():
            with self.subTest(form=name):
                self.assert_sent(argv, b"a" * (FORMER_CAP_BYTES + 1))

    def test_body_at_cap(self):
        self.assert_sent(WRITE_FORMS["issue edit"], b"a" * BODY_CAP_BYTES)
        self.assert_sent(WRITE_FORMS["issue edit"],
                         "\u00e9".encode("utf-8") * (BODY_CAP_BYTES // 2))
        self.assert_sent(WRITE_FORMS["issue edit"], FOUR_BYTE_BODY_AT_CAP)

    def test_cap_counts_bytes(self):
        self.assert_refused(b"a" * (BODY_CAP_BYTES + 1), SIZE_REASON)
        self.assert_refused("\u00e9".encode("utf-8") * (BODY_CAP_BYTES // 2 + 1), SIZE_REASON)
        self.assert_refused(FOUR_BYTE_BODY_AT_CAP + b"a", SIZE_REASON)

    def test_empty_draft_refused(self):
        self.assert_refused(b"", SIZE_REASON)

    def test_invalid_utf8_refused(self):
        for content, offset in INVALID_UTF8_OFFSETS.items():
            with self.subTest(content=content):
                self.assert_refused(content,
                                    f"comment body must be valid UTF-8; fix byte {offset}")

    def test_control_characters_refused(self):
        for character in REFUSED_CONTROLS + REFUSED_BIDI_CONTROLS:
            with self.subTest(character=ascii(character)):
                self.assert_refused(f"text{character}more\r\n\t\n".encode("utf-8"),
                                    "comment body holds a control or bidi character; remove it")

    def test_literal_escape_refused(self):
        self.assert_refused("caf\u00e9 one\\ntwo\n".encode("utf-8"),
                            "comment body contains literal escape text; use real newlines")

    def test_label_mention_refused(self):
        gate_core = trusted_gh._load_gate_core()
        for label in sorted(gate_core.CI_REQUIRED_LABELS):
            with self.subTest(label=label):
                self.assert_refused(f"caf\u00e9 {label}\n".encode("utf-8"),
                                    gate_core.CI_LABEL_REASON)


if __name__ == "__main__":
    unittest.main()
