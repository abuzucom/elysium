#!/usr/bin/env python3
"""Skill-injected shell commands pass through the same shell gates as tool calls.

Claude Code sends a skill's injected command to PreSkillShellCommand hooks and
never to PreToolUse. Each test runs a real hook process with that event's
payload shape. A hook that treats the event as SessionStart exits 0 and lets
the command run, so every test asserts a block.
"""
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

try:
    from tests import test_enforce_branch_name as branch_tests
    from tests import test_enforce_git_identity as identity_tests
except ImportError:
    import test_enforce_branch_name as branch_tests
    import test_enforce_git_identity as identity_tests

REPO_ROOT = Path(__file__).resolve().parent.parent
HOOKS_DIR = REPO_ROOT / "hooks"
BASH_GATE = HOOKS_DIR / "block_destructive_bash.py"
POWERSHELL_GATE = HOOKS_DIR / "block_destructive_powershell.py"
SKILL_EVENT = "PreSkillShellCommand"
BLOCKING_EXIT_CODE = 2
BLOCKING_DECISIONS = ("deny", "ask")
OPAQUE_REASON = "Opaque command execution"


def skill_payload(command: str, tool_name: str = "Bash") -> dict:
    """Return a PreSkillShellCommand payload for one injected command."""
    return {
        "hook_event_name": SKILL_EVENT,
        "permission_mode": "default",
        "tool_name": tool_name,
        "tool_input": {"command": command},
        "tool_use_id": "skill-command-1",
        "command_name": "fixture-skill",
        "command_source": "projectSettings",
        "invoked_by": "claude",
    }


def run_gate(script: Path, payload: dict) -> subprocess.CompletedProcess:
    """Run one gate script as a fresh process against `payload`."""
    environment = dict(os.environ)
    environment["CLAUDE_PROJECT_DIR"] = str(REPO_ROOT)
    return subprocess.run(
        [sys.executable, str(script)],
        cwd=REPO_ROOT,
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        env=environment,
        check=False,
    )


def output_decision(result: subprocess.CompletedProcess) -> str:
    """Return the permission decision a hook printed, or ""."""
    if not result.stdout.strip():
        return ""
    output = json.loads(result.stdout)
    return output.get("hookSpecificOutput", {}).get("permissionDecision", "")


def is_blocked(result: subprocess.CompletedProcess) -> bool:
    """Return whether a hook result blocks a PreSkillShellCommand.

    Exit code 2 blocks. Claude Code also blocks an injected command on an
    ask or deny decision, because this event offers no prompt.
    """
    return (result.returncode == BLOCKING_EXIT_CODE
            or output_decision(result) in BLOCKING_DECISIONS)


class SkillDestructiveGateTest(unittest.TestCase):
    """The destructive shell gates classify skill commands by tool name."""

    def test_skill_destructive_command_denies(self) -> None:
        result = run_gate(BASH_GATE, skill_payload("rm -rf build"))
        self.assertTrue(is_blocked(result), result.stdout + result.stderr)

    def test_skill_powershell_destructive_denies(self) -> None:
        payload = skill_payload("Remove-Item -Recurse -Force build", tool_name="PowerShell")
        result = run_gate(POWERSHELL_GATE, payload)
        self.assertTrue(is_blocked(result), result.stdout + result.stderr)


class SkillBranchGateTest(unittest.TestCase):
    """The branch gate runs its PreToolUse checks for skill commands."""

    def test_skill_command_invalid_branch_denies(self) -> None:
        result = branch_tests.run_hook(skill_payload('git commit -m "feat: x"'),
                                       branch_tests.VIOLATING_BRANCH)
        self.assertEqual(result.returncode, BLOCKING_EXIT_CODE, result.stdout)
        self.assertIn(branch_tests.VIOLATING_BRANCH, result.stderr)

    def test_skill_opaque_command_denies(self) -> None:
        result = branch_tests.run_hook(skill_payload("sed -n 1p README.md"),
                                       branch_tests.CONFORMING_BRANCH)
        self.assertEqual(result.returncode, BLOCKING_EXIT_CODE, result.stdout)
        self.assertIn(OPAQUE_REASON, result.stderr)

    def test_skill_consent_command_blocks(self) -> None:
        result = branch_tests.run_hook(skill_payload("git branch -m feat/x"),
                                       branch_tests.VIOLATING_BRANCH)
        self.assertTrue(is_blocked(result), result.stdout + result.stderr)

    def test_skill_event_skips_session_start(self) -> None:
        result = branch_tests.run_hook(skill_payload("git status"),
                                       branch_tests.VIOLATING_BRANCH)
        self.assertNotIn('"SessionStart"', result.stdout)
        self.assertEqual(result.returncode, BLOCKING_EXIT_CODE, result.stdout)


class SkillIdentityGateTest(identity_tests.IdentityRepo):
    """The identity gate checks a skill's git commit before it runs."""

    def test_skill_git_commit_checks_identity(self) -> None:
        result = self.run_hook_process(skill_payload('git commit -m "feat: x"'))
        self.assertEqual(result.returncode, BLOCKING_EXIT_CODE, result.stdout)
        self.assertIn("enforce_git_identity.py", result.stderr)


if __name__ == "__main__":
    unittest.main()
