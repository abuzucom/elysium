#!/usr/bin/env python3
"""Regression tests for case variants of Git identity keys.

Git reads config section and variable names without regard to case. The
identity gate must deny an uppercase or mixed-case identity key the same
way it denies the lowercase spelling. Each payload enters the real hook
entrypoint without mocks.
"""
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gate_corpus

REPO_ROOT = Path(__file__).resolve().parent.parent
BASH_HOOK = REPO_ROOT / "hooks" / "block_destructive_bash.py"
POWERSHELL_HOOK = REPO_ROOT / "hooks" / "block_destructive_powershell.py"
CMD_HOOK = REPO_ROOT / "hooks" / "block_destructive_cmd.py"
VENDOR_EMAIL = "noreply@anthropic.com"
CASE_VARIANTS = ("USER.EMAIL", "User.Email", "uSeR.eMaIl", "COMMITTER.EMAIL", "Author.Email")
DENY = "deny"
SHELL_HOOKS = (
    (BASH_HOOK, "Bash"),
    (POWERSHELL_HOOK, "PowerShell"),
    (CMD_HOOK, "Cmd"),
)
_HOOK_WORKERS = {}


def hook_worker(hook: Path):
    """Return one process-local persistent worker for `hook`."""
    worker = _HOOK_WORKERS.get(hook)
    if worker is None:
        worker = gate_corpus.HookWorker(hook)
        _HOOK_WORKERS[hook] = worker
    return worker


def decide_command(hook: Path, tool: str, command: str) -> str:
    """Return the permission decision one gate reaches for `command`."""
    payload = {
        "hook_event_name": "PreToolUse",
        "tool_name": tool,
        "permission_mode": "default",
        "tool_input": {"command": command},
    }
    return hook_worker(hook).read_decision(payload)


class IdentityKeyCaseTest(unittest.TestCase):
    """Case variants of identity keys deny on every channel."""

    def test_vector_key_case_denied(self):
        for key in CASE_VARIANTS:
            command = (f"GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0={key} "
                       f"GIT_CONFIG_VALUE_0={VENDOR_EMAIL} git commit -m x")
            with self.subTest(key=key):
                self.assertEqual(decide_command(BASH_HOOK, "Bash", command), DENY)

    def test_inline_key_case_denied(self):
        for key in CASE_VARIANTS:
            for hook, tool in SHELL_HOOKS:
                with self.subTest(key=key, tool=tool):
                    self.assertEqual(
                        decide_command(hook, tool, f"git -c {key}={VENDOR_EMAIL} commit -m x"),
                        DENY)

    def test_config_write_case_denied(self):
        for key in CASE_VARIANTS:
            for hook, tool in SHELL_HOOKS:
                with self.subTest(key=key, tool=tool):
                    self.assertEqual(
                        decide_command(hook, tool, f"git config {key} {VENDOR_EMAIL}"), DENY)

    def test_include_key_case_denied(self):
        for key in ("INCLUDE.PATH", "Include.Path", "IncludeIf.gitdir:/x/.Path"):
            for hook, tool in SHELL_HOOKS:
                with self.subTest(key=key, tool=tool):
                    self.assertEqual(
                        decide_command(hook, tool, f"git -c {key}=extra.config commit -m x"),
                        DENY)


if __name__ == "__main__":
    unittest.main()
