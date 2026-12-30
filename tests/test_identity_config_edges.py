#!/usr/bin/env python3
"""Tests for git config forms that name no identity key.

A git config call without a key operand writes no identity. The identity
gate returns no deny for it. Each payload enters the real hook entrypoint
without mocks.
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


class KeylessConfigTest(unittest.TestCase):
    """git config calls without a key operand pass the identity gate."""

    def test_keyless_unset_not_denied(self):
        for hook, tool in SHELL_HOOKS:
            with self.subTest(tool=tool):
                self.assertNotEqual(decide_command(hook, tool, "git config unset"), DENY)


if __name__ == "__main__":
    unittest.main()
