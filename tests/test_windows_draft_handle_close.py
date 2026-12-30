#!/usr/bin/env python3
"""The Windows draft reader closes every handle when the descriptor fails."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import trusted_gh

DRAFT_NAME = "body.md"
ON_WINDOWS = os.name == "nt"


class RecordingKernel:
    """Delegate to the real kernel32 and record each closed handle."""

    def __init__(self, kernel32):
        self._kernel32 = kernel32
        self.closed = []

    def __getattr__(self, name):
        return getattr(self._kernel32, name)

    def CloseHandle(self, handle):
        """Record the handle, then close it through the real API."""
        self.closed.append(handle)
        return self._kernel32.CloseHandle(handle)


@unittest.skipUnless(ON_WINDOWS, "the Windows handle reader runs only on Windows")
class WindowsHandleCloseTest(unittest.TestCase):
    """A failed descriptor conversion leaks neither the draft nor the folder."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.drafts = Path(directory.name) / ".comment-drafts"
        self.drafts.mkdir()
        (self.drafts / DRAFT_NAME).write_bytes(b"draft body\n")

    def test_failed_descriptor_closes_handles(self):
        import msvcrt
        kernel = RecordingKernel(trusted_gh._windows_draft_api())
        with patch.object(trusted_gh, "_windows_draft_api", return_value=kernel), \
                patch.object(msvcrt, "open_osfhandle", side_effect=OSError("no descriptor")):
            with self.assertRaises(OSError):
                trusted_gh._read_draft_bytes(self.drafts, DRAFT_NAME)
        self.assertEqual(len(kernel.closed), 2)
        self.assertEqual(len(set(kernel.closed)), 2)


if __name__ == "__main__":
    unittest.main()
