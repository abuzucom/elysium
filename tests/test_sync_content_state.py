"""Behavior tests for the file state that sync.py compares around a copy."""

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import sync


class RegularStateContentTest(unittest.TestCase):
    """_regular_state detects rewrites that keep size and mtime."""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "policy.md"
        self.path.write_bytes(b"alpha\n")

    def test_equal_size_rewrite_detected(self):
        before = sync._regular_state(self.path)
        details = self.path.lstat()
        with open(self.path, "r+b") as handle:
            handle.write(b"omega\n")
        os.utime(self.path, ns=(details.st_atime_ns, details.st_mtime_ns))
        self.assertNotEqual(sync._regular_state(self.path), before)

    def test_unchanged_file_same_state(self):
        self.assertEqual(sync._regular_state(self.path), sync._regular_state(self.path))


if __name__ == "__main__":
    unittest.main()
