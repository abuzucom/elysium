"""The local read list widens reads only, for exact names, within its limits."""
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
SHORT_SERVER = "ghe"
READ_ACTION = "get_me"


class ReadListScopeTest(unittest.TestCase):
    """Writes keep their verdicts and near names keep asking."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.list_path = Path(directory.name) / "mcp-read-servers.local.txt"

    def write_list(self, text: str) -> None:
        """Write the test list as UTF-8 text with LF line endings on every platform.

        Windows text mode writes CRLF, which would shift the byte counts
        that the size limit cases compute.
        """
        self.list_path.write_text(text, encoding="utf-8", newline="\n")

    def servers(self) -> frozenset:
        """Return the parsed list read from the test path."""
        with patch.object(gate, "LOCAL_READ_SERVERS_PATH", str(self.list_path)):
            return gate.local_read_servers()

    def decide(self, server: str, action: str, tool_input: Optional[dict] = None) -> tuple:
        """Return the gate verdict with the list read from the test path."""
        payload = {"tool_name": f"mcp__{server}__{action}", "tool_input": tool_input or {}}
        with patch.object(gate, "LOCAL_READ_SERVERS_PATH", str(self.list_path)):
            return gate.write_decision(payload, gate.PI)

    def test_every_write_class_keeps_verdict(self):
        self.write_list(f"{LISTED_SERVER}\n")
        # A literal table, so a move between the gate's own lists fails here.
        ask_write = ("ask", gate.ASK_REASON)
        ask_comment = ("ask", gate.CONSENT_COMMENT_REASON)
        deny_comment = ("deny", gate.COMMENT_REASON)
        deny_merge = ("deny", gate.DENIED_REASON)
        expected = {
            "push_files": ask_write, "create_or_update_file": ask_write,
            "delete_file": ask_write, "fork_repository": ask_write,
            "create_repository": ask_write, "create_branch": ask_write,
            "issue_write": ask_write, "sub_issue_write": ask_write,
            "resolve_review_thread": ask_write, "unresolve_review_thread": ask_write,
            "request_copilot_review": ask_write, "assign_copilot_to_issue": ask_write,
            "actions_run_trigger": ask_write, "update_pull_request_branch": ask_write,
            "disable_pr_auto_merge": ask_write,
            "add_issue_comment": ask_comment, "update_issue_comment": ask_comment,
            "add_reply_to_pull_request_comment": deny_comment,
            "pull_request_review_write": deny_comment,
            "add_comment_to_pending_review": deny_comment,
            "merge_pull_request": deny_merge, "enable_pr_auto_merge": deny_merge,
            "create_pull_request_with_copilot": deny_merge,
        }
        for action, verdict in sorted(expected.items()):
            with self.subTest(action=action):
                self.assertEqual(self.decide(LISTED_SERVER, action), verdict)

    def test_listed_pull_requests_keep_verdict(self):
        self.write_list(f"{LISTED_SERVER}\n")
        self.assertEqual(self.decide(LISTED_SERVER, gate.CREATE_PULL_REQUEST),
                         ("deny", gate.DRAFT_REASON))
        self.assertEqual(self.decide(LISTED_SERVER, gate.UPDATE_PULL_REQUEST,
                                     {gate.DRAFT_FIELD: False}), ("deny", gate.READY_REASON))

    def test_near_names_still_ask(self):
        self.write_list("github\n")
        for server in ("github-evil", "githu", "evil-github", "GITHUB"):
            with self.subTest(server=server):
                self.assertEqual(self.decide(server, READ_ACTION),
                                 ("ask", gate.READ_SERVER_REASON))

    def test_oversized_name_list_ignored(self):
        line = f"{SHORT_SERVER}\n"
        repeats = gate.MAX_LOCAL_READ_SERVERS_BYTES // len(line) + 1
        self.write_list(line * repeats)
        self.assertGreater(self.list_path.stat().st_size, gate.MAX_LOCAL_READ_SERVERS_BYTES)
        self.assertEqual(self.servers(), frozenset())

    def test_list_at_limit_reads(self):
        line = f"{SHORT_SERVER}\n"
        filler = "#" * (gate.MAX_LOCAL_READ_SERVERS_BYTES - len(line) - 1)
        self.write_list(f"{line}{filler}\n")
        self.assertEqual(self.list_path.stat().st_size, gate.MAX_LOCAL_READ_SERVERS_BYTES)
        self.assertEqual(self.servers(), frozenset({SHORT_SERVER}))

    def test_non_ascii_comment_voids_list(self):
        self.write_list(f"# café servers\n{LISTED_SERVER}\n")
        self.assertEqual(self.servers(), frozenset())

    def test_duplicate_names_collapse(self):
        self.write_list(f"{LISTED_SERVER}\n{LISTED_SERVER}\n  {LISTED_SERVER}\n")
        self.assertEqual(self.servers(), frozenset({LISTED_SERVER}))


if __name__ == "__main__":
    unittest.main()
