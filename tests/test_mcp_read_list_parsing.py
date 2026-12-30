"""The local read server list widens reads only and matches exact names."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

TESTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS_DIR.parent / "hooks"))
import deny_mcp_github_writes as gate

LISTED_SERVER = "github-enterprise"
PADDED_LIST = f"# verified servers\n\n   \n  {LISTED_SERVER}  \n# other-server\n"


class ReadListParsingTest(unittest.TestCase):
    """Comments, blanks, padding, and case never widen the read set."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.list_path = Path(directory.name) / "mcp-read-servers.local.txt"
        self.list_path.write_text(PADDED_LIST, encoding="utf-8")

    def servers(self) -> frozenset:
        """Return the parsed list read from the test path."""
        with patch.object(gate, "LOCAL_READ_SERVERS_PATH", str(self.list_path)):
            return gate.local_read_servers()

    def decide(self, server: str, action: str) -> tuple:
        """Return the gate verdict with the list read from the test path."""
        payload = {"tool_name": f"mcp__{server}__{action}", "tool_input": {}}
        with patch.object(gate, "LOCAL_READ_SERVERS_PATH", str(self.list_path)):
            return gate.write_decision(payload, gate.PI)

    def test_comments_blanks_padding_dropped(self):
        self.assertEqual(self.servers(), frozenset({LISTED_SERVER}))

    def test_other_case_still_asks(self):
        self.assertEqual(self.decide(LISTED_SERVER.upper(), "get_me"),
                         ("ask", gate.READ_SERVER_REASON))

    def test_listed_comment_write_denied(self):
        self.assertEqual(self.decide(LISTED_SERVER, "add_reply_to_pull_request_comment"),
                         ("deny", gate.COMMENT_REASON))

    def test_listed_denied_action_denied(self):
        self.assertEqual(self.decide(LISTED_SERVER, "merge_pull_request"),
                         ("deny", gate.DENIED_REASON))

    def test_listed_destructive_action_denied(self):
        self.assertEqual(self.decide(LISTED_SERVER, "delete_repository"),
                         ("deny", gate.DESTRUCTIVE_REASON))


if __name__ == "__main__":
    unittest.main()
