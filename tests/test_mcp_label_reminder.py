#!/usr/bin/env python3
"""An MCP write with a body or title naming a CI-required label denies (Rule 23)."""
import sys
import unittest
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPOSITORY_ROOT / "hooks"))
import deny_mcp_github_writes as gate

REMINDER = "Blocked until a person adds the gate-change-approved label."
CLEAN = "Adds the hook."
PREFIXED_CLIENTS = ("claude", "codex", "pi")
FLAT_CLIENTS = ("gemini",)
WRITE_CALLS = (
    ("create_pull_request", {"draft": True, "title": "feat: hook", "body": REMINDER}),
    ("update_pull_request", {"body": REMINDER}),
    ("create_pull_request", {"draft": True, "title": REMINDER, "body": CLEAN}),
    ("add_issue_comment", {"body": REMINDER}),
    ("update_issue_comment", {"body": REMINDER}),
    ("issue_write", {"method": "create", "title": "x", "body": REMINDER}),
)


def prefixed_payload(action: str, tool_input: dict) -> dict:
    """Return a Claude, Codex, or Pi payload for one GitHub MCP action."""
    return {"tool_name": f"mcp__github__{action}", "tool_input": tool_input}


def flat_payload(action: str, tool_input: dict) -> dict:
    """Return a Gemini payload for one GitHub MCP action."""
    return {"tool_name": f"mcp_github_{action}", "tool_input": tool_input}


def antigravity_payload(action: str, tool_input: dict) -> dict:
    """Return an Antigravity payload for one GitHub MCP action."""
    return {"toolCall": {"name": "call_mcp_tool",
                         "args": {"ServerName": "github", "ToolName": action,
                                  "Arguments": tool_input}}}


class McpLabelReminderTest(unittest.TestCase):
    """Every client denies a write that names a CI-required label."""

    def assert_denied(self, client: str, payload: dict) -> None:
        """Assert one payload denies with the fixed label reminder reason."""
        self.assertEqual(gate.write_decision(payload, client),
                         ("deny", gate.LABEL_REMINDER_REASON))

    def test_reminder_write_denies_everywhere(self) -> None:
        for action, tool_input in WRITE_CALLS:
            for client in PREFIXED_CLIENTS:
                with self.subTest(client=client, action=action):
                    self.assert_denied(client, prefixed_payload(action, tool_input))
            for client in FLAT_CLIENTS:
                with self.subTest(client=client, action=action):
                    self.assert_denied(client, flat_payload(action, tool_input))
            with self.subTest(client="antigravity", action=action):
                self.assert_denied("antigravity", antigravity_payload(action, tool_input))

    def test_clean_write_keeps_verdict(self) -> None:
        payload = prefixed_payload("add_issue_comment", {"body": CLEAN})
        self.assertEqual(gate.write_decision(payload, "claude"),
                         ("ask", gate.CONSENT_COMMENT_REASON))


if __name__ == "__main__":
    unittest.main()
