#!/usr/bin/env python3
"""The Windows draft reader refuses each shape that is not one plain draft."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import trusted_gh

DRAFT_NAME = "body.md"
ON_WINDOWS = os.name == "nt"


@unittest.skipUnless(ON_WINDOWS, "the Windows handle reader runs only on Windows")
class WindowsDraftShapeTest(unittest.TestCase):
    """Directories, missing names, and oversized drafts never read as a body."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.drafts = self.root / ".comment-drafts"
        self.drafts.mkdir()

    def test_directory_draft_refused(self):
        # The draft opens without backup semantics, so Windows refuses a
        # directory at the open, before the attribute check runs.
        (self.drafts / DRAFT_NAME).mkdir()
        with self.assertRaises(OSError):
            trusted_gh._read_draft_bytes(self.drafts, DRAFT_NAME)

    def test_missing_draft_raises(self):
        with self.assertRaises(OSError):
            trusted_gh._read_draft_bytes(self.drafts, DRAFT_NAME)

    def test_file_as_drafts_refused(self):
        not_directory = self.root / "drafts-file"
        not_directory.write_bytes(b"x")
        with self.assertRaisesRegex(ValueError, "directory is not a directory"):
            trusted_gh._read_draft_bytes(not_directory, DRAFT_NAME)

    def test_oversized_read_stops_at_bound(self):
        (self.drafts / DRAFT_NAME).write_bytes(b"a" * (trusted_gh.MAX_COMMENT_BYTES + 10))
        body = trusted_gh._read_draft_bytes(self.drafts, DRAFT_NAME)
        self.assertEqual(len(body), trusted_gh.MAX_COMMENT_BYTES + 1)


if __name__ == "__main__":
    unittest.main()
