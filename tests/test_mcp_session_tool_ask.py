#!/usr/bin/env python3
"""The MCP write gate asks for a listed session tool on its exact server.

`delete_trigger` on the `claude-code-remote` server cancels a session
reminder and touches no GitHub resource. That exact pair asks for consent.
The same action on any other server keeps the destructive denial. Clients
without a consent prompt still deny.
"""
import json
import subprocess
import sys
import unittest
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
HOOK_PATH = REPOSITORY_ROOT / "hooks" / "deny_mcp_github_writes.py"
sys.path.insert(0, str(REPOSITORY_ROOT / "hooks"))
import deny_mcp_github_writes as gate

HOOK_TIMEOUT_SECONDS = 15
POLICY_DENIAL_EXIT_CODE = 2
SESSION_SERVER = "claude-code-remote"
SESSION_ACTION = "delete_trigger"
OTHER_SERVERS = ("github", "Claude-Code-Remote", "claude-code-remote-evil", "octo", "")
ACTION_CASE_VARIANTS = ("DELETE_TRIGGER", "Delete_Trigger")
OTHER_DESTRUCTIVE_ACTIONS = ("delete_repository", "delete_session", "archive_session")
ASK_DECISION_MARKER = '"ask"'
SESSION_ASK_REASON = ("Repository workflow requires execution consent. The session tool "
                      "delete_trigger on MCP server claude-code-remote deletes a session "
                      "resource and touches no GitHub resource")
DESTRUCTIVE_DENY = ("deny", "the MCP tool name marks a destructive action the gate never clears")
NO_CONSENT_TEXT = "This client offers the hook no consent prompt, so the gate denies."
HOOK_PREFIX = "blocked by hooks/deny_mcp_github_writes.py: "


def claude_payload(action: str, server: str) -> dict:
    """Return a Claude Code PreToolUse payload for one MCP tool."""
    return {"hook_event_name": "PreToolUse", "permission_mode": "default",
            "tool_name": f"mcp__{server}__{action}", "tool_input": {"trigger_id": "trig_1"}}


def antigravity_payload(action: str, server: str) -> dict:
    """Return an Antigravity PreToolUse payload for a lazy-loaded MCP tool."""
    args = {"ServerName": server, "ToolName": action, "Arguments": {"trigger_id": "trig_1"}}
    return {"toolCall": {"name": "call_mcp_tool", "args": args}, "stepIdx": 0}


def gemini_payload(action: str, server: str) -> dict:
    """Return a Gemini BeforeTool payload with a flat MCP tool name."""
    return {"hook_event_name": "BeforeTool", "tool_input": {},
            "tool_name": f"mcp_{server}_{action}"}


def run_hook(client: str, payload: dict) -> tuple:
    """Run the hook for one client and return (exit code, stdout, stderr)."""
    result = subprocess.run([sys.executable, str(HOOK_PATH), "--client", client],
                            input=json.dumps(payload), text=True, capture_output=True,
                            timeout=HOOK_TIMEOUT_SECONDS, check=False, cwd=REPOSITORY_ROOT)
    return result.returncode, result.stdout, result.stderr


class SessionToolAskTest(unittest.TestCase):
    """Ask for the listed session tool and deny every other destructive name."""

    def test_session_trigger_delete_asks(self):
        for client, build in (("claude", claude_payload), ("pi", claude_payload),
                              ("antigravity", antigravity_payload)):
            with self.subTest(client=client):
                verdict = gate.write_decision(build(SESSION_ACTION, SESSION_SERVER), client)
                self.assertEqual(verdict, ("ask", SESSION_ASK_REASON))

    def test_ask_reason_names_server(self):
        _decision, reason = gate.write_decision(claude_payload(SESSION_ACTION, SESSION_SERVER))
        self.assertIn("MCP server claude-code-remote", reason)
        self.assertIn("session tool delete_trigger", reason)

    def test_other_servers_keep_denial(self):
        for server in OTHER_SERVERS:
            with self.subTest(server=server):
                verdict = gate.write_decision(claude_payload(SESSION_ACTION, server))
                self.assertEqual(verdict, DESTRUCTIVE_DENY)

    def test_action_case_variant_denies(self):
        for action in ACTION_CASE_VARIANTS:
            with self.subTest(action=action):
                verdict = gate.write_decision(claude_payload(action, SESSION_SERVER))
                self.assertEqual(verdict, DESTRUCTIVE_DENY)

    def test_other_session_actions_deny(self):
        for action in OTHER_DESTRUCTIVE_ACTIONS:
            with self.subTest(action=action):
                verdict = gate.write_decision(claude_payload(action, SESSION_SERVER))
                self.assertEqual(verdict, DESTRUCTIVE_DENY)

    def test_flat_gemini_name_denies(self):
        verdict = gate.write_decision(gemini_payload(SESSION_ACTION, SESSION_SERVER), "gemini")
        self.assertEqual(verdict, DESTRUCTIVE_DENY)

    def test_codex_session_delete_denies(self):
        code, stdout, _stderr = run_hook("codex", claude_payload(SESSION_ACTION, SESSION_SERVER))
        self.assertEqual(code, POLICY_DENIAL_EXIT_CODE)
        output = json.loads(stdout)["hookSpecificOutput"]
        self.assertEqual(output["permissionDecision"], "deny")
        self.assertTrue(output["permissionDecisionReason"].startswith(
            f"{HOOK_PREFIX}{SESSION_ASK_REASON}. {NO_CONSENT_TEXT}"))
        self.assertNotIn(ASK_DECISION_MARKER, stdout)

    def test_gemini_hook_emits_deny(self):
        code, stdout, _stderr = run_hook("gemini", gemini_payload(SESSION_ACTION, SESSION_SERVER))
        self.assertEqual(code, 0)
        output = json.loads(stdout)
        self.assertEqual(output["decision"], "deny")
        self.assertTrue(output["reason"].startswith(f"{HOOK_PREFIX}{DESTRUCTIVE_DENY[1]}"))

    def test_claude_hook_emits_ask(self):
        code, stdout, _stderr = run_hook("claude", claude_payload(SESSION_ACTION, SESSION_SERVER))
        self.assertEqual(code, 0)
        output = json.loads(stdout)["hookSpecificOutput"]
        self.assertEqual(output["permissionDecision"], "ask")
        self.assertIn(SESSION_ASK_REASON, output["permissionDecisionReason"])


if __name__ == "__main__":
    unittest.main()
