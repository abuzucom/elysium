"""Carry the npm view ask verdict for a nested shell directory to each client.

The gate asks when the shell directory differs from the repository root.
Claude Code and Gemini show that ask. Codex has no consent prompt and denies.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.test_npm_workflow_gate import _write_fake_npm

ROOT = Path(__file__).resolve().parent.parent
BRANCH_HOOK = ROOT / "hooks" / "enforce_branch_name.py"
TIMEOUT_SECONDS = 60
BLOCKING_EXIT = 2
VIEW_COMMAND = "npm view left-pad version"


class NpmViewHookAskTest(unittest.TestCase):
    """Run the registered command gate hook from a nested shell directory."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name).resolve()
        self.repository = base / "repository"
        subprocess.run(["git", "init", "-q", "-b", "feat/npm-view-fixture", str(self.repository)],
                       check=True, capture_output=True)
        self.nested = self.repository / "app"
        self.nested.mkdir()
        tools = base / "tools"
        _write_fake_npm(tools)
        self.environment = dict(os.environ, CLAUDE_PROJECT_DIR=str(self.repository))
        self.environment["PATH"] = os.pathsep.join((str(tools), os.environ.get("PATH", "")))

    def run_hook(self, client: str, event: str, tool: str) -> subprocess.CompletedProcess:
        """Send the view command from the nested directory to the hook for one client."""
        payload = {"hook_event_name": event, "permission_mode": "default", "cwd": str(self.nested),
                   "tool_name": tool, "tool_input": {"command": VIEW_COMMAND}}
        return subprocess.run([sys.executable, str(BRANCH_HOOK), "--client", client],
                              input=json.dumps(payload), capture_output=True, text=True,
                              encoding="utf-8", env=self.environment,
                              timeout=TIMEOUT_SECONDS, check=False)

    def test_claude_shows_nested_ask(self) -> None:
        result = self.run_hook("claude", "PreToolUse", "Bash")
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)["hookSpecificOutput"]
        self.assertEqual(output["permissionDecision"], "ask")
        self.assertIn("working directory", output["permissionDecisionReason"])

    def test_gemini_shows_nested_ask(self) -> None:
        result = self.run_hook("gemini", "BeforeTool", "run_shell_command")
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertEqual(output["decision"], "ask")
        self.assertIn("working directory", output["reason"])

    def test_codex_denies_nested_ask(self) -> None:
        result = self.run_hook("codex", "PreToolUse", "Bash")
        self.assertEqual(result.returncode, BLOCKING_EXIT, result.stdout)
        self.assertIn("working directory", result.stderr)


if __name__ == "__main__":
    unittest.main()
