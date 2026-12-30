#!/usr/bin/env python3
"""Pi proxy names must be text, and command-path reasons keep the gate cause."""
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


class ProxyTextTest(unittest.TestCase):
    """A proxy server or tool that is not a string maps to no MCP name."""

    @classmethod
    def setUpClass(cls):
        cls.adapter = load_adapter()

    def test_non_text_names_rejected(self):
        for server, action in ((1, "get_me"), (True, "get_me"), ("github", None),
                               ("github", ["get_me"])):
            with self.subTest(server=server, action=action):
                arguments = {"server": server, "tool": action, "args": {}}
                self.assertIsNone(self.adapter.proxy_target(arguments))
                self.assertIsNone(self.adapter.gate_plan(self.adapter.MCP_PROXY_TOOL,
                                                         arguments))


class CommandReasonDetailTest(unittest.TestCase):
    """The ask reason carries the gate cause. A gate deny keeps its own reason."""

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
        run_git(self.repository, "checkout", "-q", "-b", "feat/pi-reason-detail")

    def call(self, tool: str, arguments: dict) -> dict:
        """Return the adapter decision for one pi tool call."""
        response = adapter_worker().request({
            "arguments": ["--event", "tool"],
            "stdin": json.dumps({"tool": tool, "arguments": arguments,
                                 "cwd": str(self.repository)}),
            "cwd": str(self.repository),
            "environment": dict(os.environ),
        })
        return json.loads(response.get("stdout", ""))

    def test_ask_reason_keeps_gate_cause(self):
        (self.repository / "tests").mkdir()
        (self.repository / EXISTING_TEST).write_text("def test_one():\n    pass\n",
                                                     encoding="utf-8")
        decision = self.call("edit", {"path": EXISTING_TEST,
                                      "edits": [{"oldText": "pass", "newText": "fail"}]})
        prefix = f"{self.adapter.COMMAND_NO_CONSENT_REASON} "
        self.assertTrue(decision["reason"].startswith(prefix), decision["reason"])
        self.assertIn("test", decision["reason"][len(prefix):].casefold())

    def test_gate_deny_keeps_own_reason(self):
        decision = self.call("bash", {"command": "rm -rf /"})
        self.assertEqual(decision["decision"], "deny")
        self.assertFalse(decision["reason"].startswith(self.adapter.COMMAND_NO_CONSENT_REASON),
                         decision["reason"])


if __name__ == "__main__":
    unittest.main()
