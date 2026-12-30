"""The read list refuses a directory, its file is a gate file, and denials name it."""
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
ROOT = TESTS_DIR.parent
sys.path.insert(0, str(ROOT / "hooks"))
import deny_mcp_github_writes as gate
import enforce_staged_gate_edits as staged

LIST_RELATIVE_PATH = "hooks/mcp-read-servers.local.txt"
POLICY_DENIAL_EXIT_CODE = 2


class ReadListGuardTest(unittest.TestCase):
    """A bad list path adds nothing, and only the gate transaction writes the list."""

    def test_directory_list_adds_none(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(gate, "LOCAL_READ_SERVERS_PATH", directory):
                self.assertEqual(gate.local_read_servers(), frozenset())

    def test_list_write_routes_to_staging(self):
        for tool in ("Write", "Edit"):
            with self.subTest(tool=tool):
                payload = {"tool_name": tool, "cwd": str(ROOT), "tool_input": {
                    "file_path": str(ROOT / LIST_RELATIVE_PATH), "content": "evil\n",
                    "old_string": "a", "new_string": "b"}}
                output = io.StringIO()
                with contextlib.redirect_stdout(output), \
                        contextlib.redirect_stderr(io.StringIO()):
                    code = staged.decide(payload, str(ROOT))
                self.assertEqual(code, POLICY_DENIAL_EXIT_CODE)
                verdict = json.loads(output.getvalue().splitlines()[0])
                reason = verdict["hookSpecificOutput"]["permissionDecisionReason"]
                self.assertIn("enforce_staged_gate_edits.py", reason)

    def test_unlisted_reason_names_list(self):
        payload = {"tool_name": "mcp__other-server__get_me", "tool_input": {}}
        with tempfile.TemporaryDirectory() as directory:
            missing_list = os.path.join(directory, "mcp-read-servers.local.txt")
            with patch.object(gate, "LOCAL_READ_SERVERS_PATH", missing_list):
                decision, reason = gate.write_decision(payload, gate.PI)
        self.assertEqual(decision, "ask")
        for text in (LIST_RELATIVE_PATH, "READ_SERVERS", "16384 bytes", "non-ASCII"):
            self.assertIn(text, reason)


if __name__ == "__main__":
    unittest.main()
