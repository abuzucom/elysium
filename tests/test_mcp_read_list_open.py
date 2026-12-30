"""The read list refuses a link or a swapped file at open time."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Optional
from unittest.mock import patch

TESTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS_DIR.parent / "hooks"))
import deny_mcp_github_writes as gate

LISTED_SERVER = "github-enterprise"
LIST_TEXT = f"{LISTED_SERVER}\n"


class ReadListOpenTest(unittest.TestCase):
    """The checked file and the opened file must be the same plain file."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.list_path = self.root / "mcp-read-servers.local.txt"
        self.other = self.root / "other.txt"
        self.other.write_text(LIST_TEXT, encoding="utf-8")

    def servers(self, checked: Optional[Path] = None) -> frozenset:
        """Return the parsed list, with the pre-open check seeing `checked`."""
        with patch.object(gate, "LOCAL_READ_SERVERS_PATH", str(self.list_path)):
            if checked is None:
                return gate.local_read_servers()
            checked_stat = os.lstat(checked)
            with patch.object(gate.os, "lstat", return_value=checked_stat):
                return gate.local_read_servers()

    def test_plain_list_reads_names(self):
        self.list_path.write_text(LIST_TEXT, encoding="utf-8")
        self.assertEqual(self.servers(), frozenset({LISTED_SERVER}))

    def test_swapped_file_adds_none(self):
        self.list_path.write_text(LIST_TEXT, encoding="utf-8")
        self.assertEqual(self.servers(checked=self.other), frozenset())

    @unittest.skipUnless(getattr(os, "O_NOFOLLOW", 0) and hasattr(os, "symlink"),
                         "the platform has no no-follow open or no links")
    def test_link_at_open_adds_none(self):
        os.symlink(self.other, self.list_path)
        self.assertEqual(self.servers(checked=self.other), frozenset())


if __name__ == "__main__":
    unittest.main()
