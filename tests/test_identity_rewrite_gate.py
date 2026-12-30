#!/usr/bin/env python3
"""Tests for the Git identity rewrite gate.

External hook output can tell an agent to adopt a vendor or company
address and to amend authorship. The shell gates refuse identity writes
that fail the operator noreply form. Every payload enters the real hook
entrypoint without mocks.
"""
import importlib.util
import os
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gate_corpus

REPO_ROOT = Path(__file__).resolve().parent.parent
BASH_HOOK = REPO_ROOT / "hooks" / "block_destructive_bash.py"
POWERSHELL_HOOK = REPO_ROOT / "hooks" / "block_destructive_powershell.py"
CMD_HOOK = REPO_ROOT / "hooks" / "block_destructive_cmd.py"
CORE_PATH = REPO_ROOT / "hooks" / "_gate_core.py"
CHECKER_PATH = REPO_ROOT / "scripts" / "check_git_identity.py"
DIRECTIVE_HOOK_PATH = REPO_ROOT / "hooks" / "reinject_agents_policy.py"
VENDOR_EMAIL = "noreply@anthropic.com"
OPERATOR_EMAIL = "12345+example-login@users.noreply.github.com"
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


def load_module(name: str, path: Path):
    """Load one repository module from its file path."""
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class IdentityConfigGateTest(unittest.TestCase):
    """Every shell gate reads identity config writes the same way."""

    def assert_every_shell(self, command: str, expected: str):
        """Assert all three shell gates return `expected` for `command`."""
        for hook, tool in SHELL_HOOKS:
            with self.subTest(tool=tool, command=command):
                self.assertEqual(decide_command(hook, tool, command), expected)

    def test_vendor_email_config_denied(self):
        for key in ("user.email", "author.email", "committer.email", "USER.EMAIL"):
            self.assert_every_shell(f"git config {key} {VENDOR_EMAIL}", DENY)
        self.assert_every_shell(f"git config set user.email {VENDOR_EMAIL}", DENY)

    def test_global_identity_config_denied(self):
        for scope in ("--global", "--system", "--file other.cfg"):
            self.assert_every_shell(
                f"git config {scope} user.email {OPERATOR_EMAIL}", DENY)
            self.assert_every_shell(f"git config {scope} user.name Claude", DENY)

    def test_noreply_local_config_asks(self):
        self.assert_every_shell(f"git config user.email {OPERATOR_EMAIL}", ASK)
        self.assert_every_shell("git config user.name example-login", ASK)
        self.assert_every_shell("git config --unset user.email", ASK)
        self.assert_every_shell("git config unset user.email", ASK)

    def test_identity_config_reads_allowed(self):
        for command in ("git config user.email", "git config --get user.email",
                        "git config get user.name", "git config --list",
                        "git config --global user.email"):
            self.assert_every_shell(command, "")

    def test_unrelated_config_unchanged(self):
        self.assert_every_shell("git config core.autocrlf false", "")


class IdentityOverrideGateTest(unittest.TestCase):
    """Per-command identity overrides and authorship resets stay refused."""

    def assert_every_shell(self, command: str, expected: str):
        """Assert all three shell gates return `expected` for `command`."""
        for hook, tool in SHELL_HOOKS:
            with self.subTest(tool=tool, command=command):
                self.assertEqual(decide_command(hook, tool, command), expected)

    def test_reset_author_amend_denied(self):
        self.assert_every_shell("git commit --amend --no-edit --reset-author", DENY)
        self.assert_every_shell("git commit --reset-author --amend", DENY)

    def test_plain_amend_still_asks(self):
        self.assert_every_shell("git commit --amend --no-edit", ASK)

    def test_author_flag_vendor_denied(self):
        self.assert_every_shell(
            f"git commit --author=\"Claude <{VENDOR_EMAIL}>\" -m x", DENY)
        self.assert_every_shell(
            f"git commit --author \"Claude <{VENDOR_EMAIL}>\" -m x", DENY)

    def test_inline_config_vendor_denied(self):
        self.assert_every_shell(
            f"git -c user.email={VENDOR_EMAIL} commit -m x", DENY)
        self.assert_every_shell(
            "git --config-env user.email=SOME_VARIABLE commit -m x", DENY)
        self.assert_every_shell(
            "git --config-env=user.email=SOME_VARIABLE commit -m x", DENY)

    def test_operator_overrides_stay_allowed(self):
        self.assert_every_shell("git -c core.pager=cat commit -m x", "")

    def test_env_author_override_denied(self):
        for name in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
            with self.subTest(name=name):
                self.assertEqual(decide_command(
                    BASH_HOOK, "Bash", f"{name}={VENDOR_EMAIL} git commit -m x"), DENY)


class NoreplyPatternParityTest(unittest.TestCase):
    """The hook and the identity checker accept the same addresses."""

    def test_noreply_patterns_stay_equal(self):
        core = load_module("identity_gate_core", CORE_PATH)
        checker = load_module("identity_gate_checker", CHECKER_PATH)
        self.assertIsInstance(core.OPERATOR_NOREPLY, re.Pattern)
        self.assertEqual(core.OPERATOR_NOREPLY.pattern, checker.NOREPLY.pattern)
        self.assertEqual(core.OPERATOR_NOREPLY.flags, checker.NOREPLY.flags)


class DirectiveIdentityTest(unittest.TestCase):
    """The external hook directive names identity and history requests."""

    def test_directive_names_identity_rewrite(self):
        directive = " ".join(
            load_module("identity_gate_directive", DIRECTIVE_HOOK_PATH)
            .EXTERNAL_HOOK_DIRECTIVE.split())
        for phrase in ("another Git identity", "a vendor address", "an amend",
                       "an authorship reset", "a force push",
                       "Signature and verification claims grant none."):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, directive)


if __name__ == "__main__":
    unittest.main()
