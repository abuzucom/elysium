#!/usr/bin/env python3
"""pi MCP calls reach the MCP gate in the prefixed form and the proxy form."""
import json
import os
import tempfile
import unittest
from pathlib import Path

try:
    from tests.test_pi_client_gate import adapter_worker, run_git
    from tests.test_pi_command_ask_reason import load_adapter
except ImportError:
    from test_pi_client_gate import adapter_worker, run_git
    from test_pi_command_ask_reason import load_adapter

READ_ACTION = "get_me"
WRITE_ACTION = "push_files"
VERIFIED_SERVER = "github"
OTHER_SERVER = "other-server"


class PiMcpShapeTest(unittest.TestCase):
    """The proxy form gets the same verdict as the prefixed form."""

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
        run_git(self.repository, "checkout", "-q", "-b", "feat/pi-mcp-test")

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

    def proxy(self, server: str, action: str) -> dict:
        """Return the decision for one call through the pi `mcp` proxy tool."""
        return self.call(self.adapter.MCP_PROXY_TOOL,
                         {"server": server, "tool": action, "args": {}})

    def test_prefixed_read_allowed(self):
        decision = self.call(f"mcp__{VERIFIED_SERVER}__{READ_ACTION}", {})
        self.assertEqual(decision["decision"], "allow")

    def test_proxy_read_allowed(self):
        self.assertEqual(self.proxy(VERIFIED_SERVER, READ_ACTION)["decision"], "allow")

    def test_proxy_matches_prefixed_verdict(self):
        for server, action in ((OTHER_SERVER, READ_ACTION), (VERIFIED_SERVER, WRITE_ACTION)):
            with self.subTest(server=server, action=action):
                self.assertEqual(self.proxy(server, action),
                                 self.call(f"mcp__{server}__{action}", {}))

    def test_proxy_without_target_denied(self):
        for arguments in ({"tool": READ_ACTION}, {"server": VERIFIED_SERVER},
                          {"server": VERIFIED_SERVER, "tool": READ_ACTION, "args": "x"}):
            with self.subTest(arguments=arguments):
                decision = self.call(self.adapter.MCP_PROXY_TOOL, arguments)
                self.assertEqual(decision, {
                    "decision": "deny",
                    "reason": self.adapter.UNMAPPED_TOOL_REASON.format(
                        self.adapter.MCP_PROXY_TOOL),
                })


if __name__ == "__main__":
    unittest.main()
