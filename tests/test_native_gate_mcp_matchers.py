#!/usr/bin/env python3
"""The native gate skips only the MCP names that the client's MCP matcher catches."""
import importlib.util
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "hooks"))
import check_gate_adoption
import test_native_client_gate as cases


def load_gate():
    """Return a fresh native gate module loaded from the hooks directory."""
    spec = importlib.util.spec_from_file_location("native_gate_mcp", ROOT / "hooks" / "native_client_gate.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class McpMatcherTest(cases.NativeGateCase):
    """An MCP-shaped name outside the client MCP matcher takes the native routing."""

    def test_codex_single_underscore_denies(self):
        self.assert_denied("codex", "mcp_github_delete_repository", {"path": cases.CREDENTIAL})

    def test_matched_names_still_pass(self):
        for client, tool in (("codex", "mcp__github__delete_repository"),
                             ("gemini", "mcp_github_delete_repository"),
                             ("antigravity", "call_mcp_tool"),
                             ("antigravity", "mcp_github_delete_repository")):
            with self.subTest(client=client, tool=tool):
                self.assert_passed(client, tool, {"ServerName": "github", "ToolName": "x"})

    def test_matchers_equal_registrations(self):
        gate = load_gate()
        for client, (_relative, _event, matcher) in check_gate_adoption.MCP_GATE_CONFIGS.items():
            with self.subTest(client=client):
                self.assertEqual(gate.MCP_MATCHERS[client].pattern, matcher)


if __name__ == "__main__":
    unittest.main()
