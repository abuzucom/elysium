"""sync.py refuses file state for a path that is no regular file."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import sync


class UnreadableStateTest(unittest.TestCase):
    """_regular_state reads no bytes through a link, a directory, or a gap."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_missing_file_raises(self):
        with self.assertRaises(FileNotFoundError):
            sync._regular_state(self.root / "absent.md")

    def test_directory_rejected(self):
        with self.assertRaises(ValueError):
            sync._regular_state(self.root)

    @unittest.skipUnless(hasattr(os, "symlink"), "the platform creates no links")
    def test_link_rejected(self):
        target = self.root / "policy.md"
        target.write_text("text\n", encoding="utf-8")
        link = self.root / "linked.md"
        try:
            os.symlink(target, link)
        except OSError as error:
            self.skipTest(f"the platform refused a link: {error}")
        with self.assertRaises(ValueError):
            sync._regular_state(link)


if __name__ == "__main__":
    unittest.main()
