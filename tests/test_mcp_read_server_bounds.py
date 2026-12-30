"""A bad local read server list adds no server."""
import builtins
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

TESTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS_DIR.parent / "hooks"))
import deny_mcp_github_writes as gate

LISTED_SERVER = "github-enterprise"


class ReadServerBoundsTest(unittest.TestCase):
    """A linked, oversized, non-ASCII, or unreadable list widens no read."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.list_path = self.root / "mcp-read-servers.local.txt"

    def servers(self) -> frozenset:
        """Return the server names read from the test list path."""
        with patch.object(gate, "LOCAL_READ_SERVERS_PATH", str(self.list_path)):
            return gate.local_read_servers()

    @unittest.skipUnless(hasattr(os, "symlink"), "the platform creates no links")
    def test_linked_list_ignored(self):
        target = self.root / "target.txt"
        target.write_text(f"{LISTED_SERVER}\n", encoding="utf-8")
        try:
            os.symlink(target, self.list_path)
        except OSError as error:
            self.skipTest(f"the platform refused a link: {error}")
        self.assertEqual(self.servers(), frozenset())

    def test_oversized_list_ignored(self):
        filler = "#" * gate.MAX_LOCAL_READ_SERVERS_BYTES
        self.list_path.write_text(f"{LISTED_SERVER}\n{filler}\n", encoding="utf-8")
        self.assertEqual(self.servers(), frozenset())

    def test_non_ascii_list_ignored(self):
        self.list_path.write_text(f"{LISTED_SERVER}\ngithüb\n", encoding="utf-8")
        self.assertEqual(self.servers(), frozenset())

    def test_unreadable_list_ignored(self):
        self.list_path.write_text(f"{LISTED_SERVER}\n", encoding="utf-8")
        with patch.object(builtins, "open", side_effect=PermissionError("denied")):
            self.assertEqual(self.servers(), frozenset())


if __name__ == "__main__":
    unittest.main()
