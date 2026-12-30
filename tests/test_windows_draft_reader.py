#!/usr/bin/env python3
"""Draft reads refuse links on Windows through no-follow file handles."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import trusted_gh

DRAFT_NAME = "body.md"
DRAFT_TEXT = b"draft body\n"
ON_WINDOWS = os.name == "nt"


class DraftReaderSupportTest(unittest.TestCase):
    """Every supported platform reads drafts through a no-follow path."""

    def test_draft_reads_supported(self):
        if ON_WINDOWS:
            expected = trusted_gh._windows_draft_api() is not None
        else:
            expected = os.open in os.supports_dir_fd and bool(trusted_gh.DRAFT_NO_FOLLOW)
        self.assertTrue(expected)
        self.assertEqual(trusted_gh._safe_draft_open_supported(), expected)

    def test_no_safe_read_unsupported(self):
        with patch.object(trusted_gh.os, "supports_dir_fd", set()), \
                patch.object(trusted_gh, "_windows_draft_api", return_value=None):
            self.assertFalse(trusted_gh._safe_draft_open_supported())


@unittest.skipUnless(ON_WINDOWS, "the Windows handle reader runs only on Windows")
class WindowsDraftReaderTest(unittest.TestCase):
    """The Windows reader returns a plain draft and refuses every link shape."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.drafts = self.root / ".comment-drafts"
        self.drafts.mkdir()
        (self.drafts / DRAFT_NAME).write_bytes(DRAFT_TEXT)

    def test_plain_draft_read(self):
        self.assertEqual(trusted_gh._read_draft_bytes(self.drafts, DRAFT_NAME), DRAFT_TEXT)

    def test_hard_link_refused(self):
        os.link(self.drafts / DRAFT_NAME, self.root / "other.md")
        with self.assertRaises(ValueError):
            trusted_gh._read_draft_bytes(self.drafts, DRAFT_NAME)

    def test_junction_directory_refused(self):
        import _winapi
        junction = self.root / "linked-drafts"
        _winapi.CreateJunction(str(self.drafts), str(junction))
        with self.assertRaises((OSError, ValueError)):
            trusted_gh._read_draft_bytes(junction, DRAFT_NAME)

    def test_file_symlink_refused(self):
        link_name = "linked.md"
        try:
            os.symlink(self.drafts / DRAFT_NAME, self.drafts / link_name)
        except OSError as error:
            self.skipTest(f"the runner refused a symbolic link: {error}")
        with self.assertRaises((OSError, ValueError)):
            trusted_gh._read_draft_bytes(self.drafts, link_name)

    def test_stream_and_device_names_refused(self):
        for name in (f"{DRAFT_NAME}:hidden", "NUL", "con.md"):
            with self.subTest(name=name):
                with self.assertRaises((OSError, ValueError)):
                    trusted_gh._read_draft_bytes(self.drafts, name)


if __name__ == "__main__":
    unittest.main()
