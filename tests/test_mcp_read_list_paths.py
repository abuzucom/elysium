"""The read list resists a real swap, a failed stat, and allows a listed read end to end."""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

TESTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS_DIR.parent / "hooks"))
import deny_mcp_github_writes as gate

try:
    from tests.test_pi_client_gate import adapter_worker, run_git
    from tests.test_pi_command_ask_reason import EXISTING_TEST
except ImportError:
    from test_pi_client_gate import adapter_worker, run_git
    from test_pi_command_ask_reason import EXISTING_TEST

LISTED_SERVER = "github-enterprise"
OTHER_SERVER = "evil-server"
PI_PREFIX = "pi command path: no consent prompt."
BROKER_PATH = "broker/pi_broker.py"


class ReadListPathTest(unittest.TestCase):
    """The checked list must be the opened list, and a listed read passes."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.list_path = self.root / "mcp-read-servers.local.txt"
        self.list_path.write_text(f"{LISTED_SERVER}\n", encoding="utf-8", newline="\n")

    def servers(self) -> frozenset:
        """Return the parsed list read from the test path."""
        with patch.object(gate, "LOCAL_READ_SERVERS_PATH", str(self.list_path)):
            return gate.local_read_servers()

    def test_swap_before_open_adds_none(self):
        replacement = self.root / "replacement.txt"
        replacement.write_text(f"{OTHER_SERVER}\n", encoding="utf-8", newline="\n")
        real_open = os.open

        def open_after_swap(path, flags, *args, **kwargs):
            os.replace(replacement, self.list_path)
            return real_open(path, flags, *args, **kwargs)

        with patch.object(gate.os, "open", side_effect=open_after_swap):
            self.assertEqual(self.servers(), frozenset())

    def test_failed_stat_adds_none(self):
        with patch.object(gate.os, "lstat", side_effect=PermissionError("denied")):
            self.assertEqual(self.servers(), frozenset())

    def run_gate(self, server: str) -> tuple:
        """Return the exit code and stdout of the gate for one pi read payload."""
        payload = {"tool_name": f"mcp__{server}__get_me", "tool_input": {}}
        output = io.StringIO()
        with patch.object(gate, "LOCAL_READ_SERVERS_PATH", str(self.list_path)), \
                patch.object(gate.core, "read_payload", return_value=payload), \
                contextlib.redirect_stdout(output), contextlib.redirect_stderr(io.StringIO()):
            code = gate.main(["--client", "pi"])
        return code, output.getvalue()

    def test_listed_read_passes_through(self):
        self.assertEqual(self.run_gate(LISTED_SERVER), (0, ""))

    def test_unlisted_read_prints_decision(self):
        _code, output = self.run_gate(OTHER_SERVER)
        self.assertNotEqual(output, "")


class PiPrefixLiteralTest(unittest.TestCase):
    """The pi command-path deny names the missing prompt and the broker literally."""

    def test_prefix_names_broker(self):
        with tempfile.TemporaryDirectory() as directory:
            repository = Path(directory)
            run_git(repository, "init", "-q", "-b", "main")
            run_git(repository, "config", "user.name", "Test User")
            run_git(repository, "config", "user.email", "test@example.com")
            (repository / "README.md").write_text("# Fixture\n", encoding="utf-8")
            run_git(repository, "add", "README.md")
            run_git(repository, "commit", "-q", "-m", "feat: add fixture")
            run_git(repository, "checkout", "-q", "-b", "feat/pi-prefix-literal")
            (repository / "tests").mkdir()
            (repository / EXISTING_TEST).write_text("def test_one():\n    pass\n",
                                                    encoding="utf-8")
            response = adapter_worker().request({
                "arguments": ["--event", "tool"],
                "stdin": json.dumps({"tool": "edit", "cwd": str(repository), "arguments": {
                    "path": EXISTING_TEST,
                    "edits": [{"oldText": "pass", "newText": "fail"}]}}),
                "cwd": str(repository),
                "environment": dict(os.environ),
            })
        decision = json.loads(response.get("stdout", ""))
        self.assertEqual(decision["decision"], "deny")
        self.assertTrue(decision["reason"].startswith(PI_PREFIX), decision["reason"])
        self.assertIn(BROKER_PATH, decision["reason"])


if __name__ == "__main__":
    unittest.main()
