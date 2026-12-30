"""The local read server list extends the verified GitHub MCP read servers."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

TESTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS_DIR.parent / "hooks"))
import deny_mcp_github_writes as gate

LISTED_SERVER = "github-enterprise"
UNLISTED_SERVER = "other-server"
LIST_TEXT = f"# verified GitHub MCP read servers\n\n{LISTED_SERVER}\n"


def payload(server: str, action: str) -> dict:
    """Return one Claude-shaped MCP pre-tool payload."""
    return {"tool_name": f"mcp__{server}__{action}", "tool_input": {}}


class ReadServerListTest(unittest.TestCase):
    """Listed servers pass reads. Writes and unlisted servers keep their verdicts."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.list_path = Path(directory.name) / "mcp-read-servers.local.txt"

    def decide(self, server: str, action: str) -> tuple:
        """Return the gate verdict with the list read from the test path."""
        with patch.object(gate, "LOCAL_READ_SERVERS_PATH", str(self.list_path)):
            return gate.write_decision(payload(server, action), gate.PI)

    def test_listed_server_read_passes(self):
        self.list_path.write_text(LIST_TEXT, encoding="utf-8")
        self.assertEqual(self.decide(LISTED_SERVER, "get_me"), ("", ""))

    def test_unlisted_server_read_asks(self):
        self.list_path.write_text(LIST_TEXT, encoding="utf-8")
        self.assertEqual(self.decide(UNLISTED_SERVER, "get_me"),
                         ("ask", gate.READ_SERVER_REASON))

    def test_missing_list_adds_none(self):
        self.assertEqual(self.decide(LISTED_SERVER, "get_me"),
                         ("ask", gate.READ_SERVER_REASON))
        self.assertEqual(self.decide("github", "get_me"), ("", ""))

    def test_listed_server_write_unchanged(self):
        self.list_path.write_text(LIST_TEXT, encoding="utf-8")
        self.assertEqual(self.decide(LISTED_SERVER, "push_files"), ("ask", gate.ASK_REASON))


if __name__ == "__main__":
    unittest.main()
