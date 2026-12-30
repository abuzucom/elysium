#!/usr/bin/env python3
"""The pi command path names the missing consent prompt and the MCP shapes."""
import importlib.util
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

try:
    from tests.test_pi_client_gate import adapter_worker, run_git
except ImportError:
    from test_pi_client_gate import adapter_worker, run_git

ROOT = Path(__file__).resolve().parent.parent
ADAPTER = ROOT / "hooks" / "pi_client_gate.py"
EXISTING_TEST = "tests/test_existing.py"


def load_adapter():
    """Load the pi adapter module for its reason constants."""
    spec = importlib.util.spec_from_file_location("pi_client_gate_reasons", ADAPTER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class PiCommandReasonTest(unittest.TestCase):
    """A command-path deny states its cause and the route that fixes it."""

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
        run_git(self.repository, "checkout", "-q", "-b", "feat/pi-reason-test")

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

    def test_ask_names_missing_prompt(self):
        tests = self.repository / "tests"
        tests.mkdir()
        (self.repository / EXISTING_TEST).write_text("def test_one():\n    pass\n",
                                                     encoding="utf-8")
        decision = self.call("edit", {"path": EXISTING_TEST,
                                      "edits": [{"oldText": "pass", "newText": "fail"}]})
        self.assertEqual(decision["decision"], "deny")
        self.assertTrue(decision["reason"].startswith(self.adapter.COMMAND_NO_CONSENT_REASON),
                        decision["reason"])

    def test_unmapped_tool_names_shapes(self):
        decision = self.call("web_search", {"query": "anything"})
        self.assertEqual(decision, {
            "decision": "deny",
            "reason": self.adapter.UNMAPPED_TOOL_REASON.format("web_search"),
        })


if __name__ == "__main__":
    unittest.main()
