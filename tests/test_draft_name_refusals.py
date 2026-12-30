#!/usr/bin/env python3
"""Draft names stay inside the drafts folder, and Windows holds that folder."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import trusted_gh

ON_WINDOWS = os.name == "nt"
PREFIX = ".comment-drafts/"


class DraftNameTest(unittest.TestCase):
    """A draft argument names one file directly in the drafts folder."""

    def test_escaping_names_refused(self):
        for raw in (f"{PREFIX}../outside.md", f"{PREFIX}sub/body.md", f"{PREFIX}sub\\body.md",
                    f"{PREFIX}..", f"{PREFIX}.", PREFIX, "outside.md"):
            with self.subTest(raw=raw):
                with self.assertRaisesRegex(ValueError, "no subdirectory"):
                    trusted_gh._draft_name(raw)

    def test_plain_name_accepted(self):
        self.assertEqual(trusted_gh._draft_name(f"{PREFIX}body.md"), "body.md")


@unittest.skipUnless(ON_WINDOWS, "the Windows handle reader runs only on Windows")
class WindowsDraftFolderTest(unittest.TestCase):
    """The reader refuses device names, and the open folder resists a rename."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.drafts = self.root / ".comment-drafts"
        self.drafts.mkdir()

    def test_device_names_refused(self):
        for name in ("COM1", "LPT1", "AUX", "PRN"):
            with self.subTest(name=name):
                with self.assertRaises((OSError, ValueError)):
                    trusted_gh._read_draft_bytes(self.drafts, name)

    def test_open_folder_blocks_rename(self):
        kernel32 = trusted_gh._windows_draft_api()
        handle = trusted_gh._open_drafts_directory(kernel32, self.drafts)
        moved = self.root / "moved-drafts"
        try:
            with self.assertRaises(OSError):
                os.rename(self.drafts, moved)
        finally:
            kernel32.CloseHandle(handle)
        os.rename(self.drafts, moved)
        self.assertTrue(moved.is_dir())


if __name__ == "__main__":
    unittest.main()
