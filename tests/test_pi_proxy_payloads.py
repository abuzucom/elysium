#!/usr/bin/env python3
"""Pi proxy arguments reach the MCP gate, and pi deny reasons name their cause."""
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

VERIFIED_SERVER = "github"
CREATE_PULL_REQUEST = "create_pull_request"
SHAPE_TEXTS = ("mcp__<server>__<tool>", "server, tool, and args fields")


class PiProxyPayloadTest(unittest.TestCase):
    """Proxy payloads, unmapped reasons, and ask causes stay visible."""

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
        run_git(self.repository, "checkout", "-q", "-b", "feat/pi-proxy-payload")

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

    def proxy(self, arguments) -> dict:
        """Return the decision for one pi `mcp` proxy call on a pull request create."""
        return self.call(self.adapter.MCP_PROXY_TOOL, {
            "server": VERIFIED_SERVER, "tool": CREATE_PULL_REQUEST, "args": arguments})

    def assert_names_shapes(self, reason: str) -> None:
        """Check that a reason names both MCP call shapes in literal text."""
        for text in SHAPE_TEXTS:
            self.assertIn(text, reason)

    def test_payload_reaches_gate(self):
        not_draft = self.proxy({"draft": False})
        self.assertEqual(not_draft["decision"], "deny")
        self.assertIn("draft (Rule 5)", not_draft["reason"])
        draft = self.proxy({"draft": True})
        self.assertEqual(draft["decision"], "deny")
        self.assertTrue(draft["reason"].startswith(self.adapter.COMMAND_NO_CONSENT_REASON),
                        draft["reason"])

    def test_non_dict_args_denied(self):
        for arguments in ([], ["draft"], None):
            with self.subTest(arguments=arguments):
                decision = self.proxy(arguments)
                self.assertEqual(decision["decision"], "deny")
                self.assert_names_shapes(decision["reason"])

    def test_unmapped_reason_names_shapes(self):
        decision = self.call("web_search", {"query": "anything"})
        self.assertEqual(decision["decision"], "deny")
        self.assert_names_shapes(decision["reason"])

    def test_ask_cause_names_edited_path(self):
        (self.repository / "tests").mkdir()
        (self.repository / EXISTING_TEST).write_text("def test_one():\n    pass\n",
                                                     encoding="utf-8")
        decision = self.call("edit", {"path": EXISTING_TEST,
                                      "edits": [{"oldText": "pass", "newText": "fail"}]})
        prefix = f"{self.adapter.COMMAND_NO_CONSENT_REASON} "
        self.assertTrue(decision["reason"].startswith(prefix), decision["reason"])
        cause = decision["reason"][len(prefix):]
        for text in ("hooks/require_consent.py", Path(EXISTING_TEST).name, "Rule 3"):
            self.assertIn(text, cause)

    def test_second_gate_ask_prefixed(self):
        decision = self.call("bash", {"command": "git commit --amend -m 'fix: amend fixture'"})
        prefix = f"{self.adapter.COMMAND_NO_CONSENT_REASON} "
        self.assertEqual(decision["decision"], "deny")
        self.assertTrue(decision["reason"].startswith(prefix), decision["reason"])
        self.assertGreater(len(decision["reason"]), len(prefix))


if __name__ == "__main__":
    unittest.main()
