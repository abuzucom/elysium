#!/usr/bin/env python3
"""Tests for inline aliases and attached file scopes in the identity gate.

An inline alias makes one name run a command the gate cannot read. An
attached file scope writes config outside the repository. Each payload
enters the real hook entrypoint without mocks.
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
NOREPLY_EMAIL = "12345+example-login@users.noreply.github.com"
DENY = "deny"
ASK = "ask"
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


class AliasScopeCase(unittest.TestCase):
    """Shared assertion across the three shell gates."""

    def assert_shells(self, command: str, expected: str, shells=SHELL_HOOKS):
        """Assert each listed shell gate returns `expected` for `command`."""
        for hook, tool in shells:
            with self.subTest(tool=tool, command=command):
                self.assertEqual(decide_command(hook, tool, command), expected)


class InlineAliasTest(AliasScopeCase):
    """Inline alias definitions deny on every git command."""

    def test_inline_alias_denied(self):
        self.assert_shells("git -c alias.co=commit co -m x", DENY)
        self.assert_shells("git --config-env alias.co=SOME_VARIABLE co", DENY)

    def test_vector_alias_denied(self):
        command = ("GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=alias.co "
                   "GIT_CONFIG_VALUE_0=commit git co -m x")
        self.assert_shells(command, DENY, ((BASH_HOOK, "Bash"),))


class AttachedFileScopeTest(AliasScopeCase):
    """Attached file scope spellings deny like the separated form."""

    def test_attached_file_scope_denied(self):
        self.assert_shells(f"git config -fother.cfg user.email {NOREPLY_EMAIL}", DENY)
        self.assert_shells(f"git config --file=other.cfg user.email {NOREPLY_EMAIL}", DENY)

    def test_local_noreply_write_asks(self):
        self.assert_shells(f"git config user.email {NOREPLY_EMAIL}", ASK)


if __name__ == "__main__":
    unittest.main()
