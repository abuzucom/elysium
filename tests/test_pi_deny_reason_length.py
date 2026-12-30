#!/usr/bin/env python3
"""A pi command-path deny keeps the whole gate reason inside the reason bound."""
import json
import os
import tempfile
import unittest
from pathlib import Path

try:
    from tests.test_pi_client_gate import adapter_worker, run_git
    from tests.test_pi_command_ask_reason import EXISTING_TEST, load_adapter
except ImportError:
    from test_pi_client_gate import adapter_worker, run_git
    from test_pi_command_ask_reason import EXISTING_TEST, load_adapter

REASON_BOUND = 512
# The Rule 3 consent reason runs to about 370 characters. 400 leaves margin
# for a gate reason of that size behind the prefix.
GATE_REASON_ROOM = 400
RULE_THREE_ENDING = "Allow it only if you decided this test should change."


class PiDenyReasonLengthTest(unittest.TestCase):
    """The prefix leaves room for the gate reason, and its last sentence survives."""

    @classmethod
    def setUpClass(cls):
        cls.adapter = load_adapter()

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.repository = Path(directory.name)
        run_git(self.repository, "init", "-q", "-b", "main")
        run_git(self.repository, "config", "user.name", "Test User")
        run_git(self.repository, "config", "user.email", "test@example.com")
        (self.repository / "README.md").write_text("# Fixture\n", encoding="utf-8")
        run_git(self.repository, "add", "README.md")
        run_git(self.repository, "commit", "-q", "-m", "feat: add fixture")
        run_git(self.repository, "checkout", "-q", "-b", "feat/pi-reason-length")

    def test_prefix_leaves_reason_room(self):
        self.assertEqual(self.adapter.MAX_REASON_CHARACTERS, REASON_BOUND)
        prefix_length = len(self.adapter.COMMAND_NO_CONSENT_REASON) + 1
        self.assertLessEqual(prefix_length + GATE_REASON_ROOM, REASON_BOUND)

    def test_rule_three_reason_whole(self):
        (self.repository / "tests").mkdir()
        (self.repository / EXISTING_TEST).write_text("def test_one():\n    pass\n",
                                                     encoding="utf-8")
        response = adapter_worker().request({
            "arguments": ["--event", "tool"],
            "stdin": json.dumps({"tool": "edit", "cwd": str(self.repository), "arguments": {
                "path": EXISTING_TEST, "edits": [{"oldText": "pass", "newText": "fail"}]}}),
            "cwd": str(self.repository),
            "environment": dict(os.environ),
        })
        decision = json.loads(response.get("stdout", ""))
        self.assertEqual(decision["decision"], "deny")
        self.assertTrue(decision["reason"].endswith(RULE_THREE_ENDING), decision["reason"])
        self.assertLessEqual(len(decision["reason"]), REASON_BOUND)


if __name__ == "__main__":
    unittest.main()
