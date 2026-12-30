#!/usr/bin/env python3
"""Tests for config include sources in the identity gate.

Git loads identity keys from included config files. The gate cannot read
the identity an included file sets, so includes on identity-recording
commands deny. Each payload enters the real hook entrypoint without mocks.
"""
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gate_corpus

REPO_ROOT = Path(__file__).resolve().parent.parent
BASH_HOOK = REPO_ROOT / "hooks" / "block_destructive_bash.py"
POWERSHELL_HOOK = REPO_ROOT / "hooks" / "block_destructive_powershell.py"
CMD_HOOK = REPO_ROOT / "hooks" / "block_destructive_cmd.py"
OPERATOR_NAME = "example-login"
OPERATOR_EMAIL = "12345+example-login@users.noreply.github.com"
DENY = "deny"
ASK = "ask"
SHELL_HOOKS = (
    (BASH_HOOK, "Bash"),
    (POWERSHELL_HOOK, "PowerShell"),
    (CMD_HOOK, "Cmd"),
)
BASH_ONLY = ((BASH_HOOK, "Bash"),)
OPERATOR_CONFIG = f"[user]\n\tname = {OPERATOR_NAME}\n\temail = {OPERATOR_EMAIL}\n"
_HOOK_WORKERS = {}


def hook_worker(hook: Path):
    """Return one process-local persistent worker for `hook`."""
    worker = _HOOK_WORKERS.get(hook)
    if worker is None:
        worker = gate_corpus.HookWorker(hook)
        _HOOK_WORKERS[hook] = worker
    return worker


def decide_command(hook: Path, tool: str, command: str, cwd: str) -> str:
    """Return the permission decision one gate reaches for `command`."""
    payload = {
        "hook_event_name": "PreToolUse",
        "tool_name": tool,
        "permission_mode": "default",
        "tool_input": {"command": command},
        "cwd": cwd,
    }
    return hook_worker(hook).read_decision(payload)


def write_repository(root: Path, config_text: str) -> str:
    """Create a minimal repository whose config holds `config_text`."""
    git_dir = root / ".git"
    git_dir.mkdir(parents=True)
    (git_dir / "HEAD").write_text("ref: refs/heads/feat/include-fixture\n", encoding="utf-8")
    (git_dir / "config").write_text(config_text, encoding="utf-8")
    return str(root)


class IncludeSourceCase(unittest.TestCase):
    """Shared fixture with an operator repository and an included one."""

    @classmethod
    def setUpClass(cls):
        cls.scratch = Path(tempfile.mkdtemp(prefix="identity-includes-"))
        cls.operator_repo = write_repository(cls.scratch / "operator", OPERATOR_CONFIG)
        cls.included_repo = write_repository(
            cls.scratch / "included", OPERATOR_CONFIG + "[include]\n\tpath = extra.config\n")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.scratch)

    def assert_shells(self, command: str, expected: str, cwd: str, shells=SHELL_HOOKS):
        """Assert each listed shell gate returns `expected` for `command`."""
        for hook, tool in shells:
            with self.subTest(tool=tool, command=command):
                self.assertEqual(decide_command(hook, tool, command, cwd), expected)


class InlineIncludeTest(IncludeSourceCase):
    """Per-command includes on identity-recording commands deny."""

    def test_inline_include_commit_denied(self):
        for setting in ("include.path=extra.config", "includeIf.gitdir:/x/.path=extra.config"):
            self.assert_shells(f"git -c {setting} commit -m x", DENY, self.operator_repo)

    def test_config_env_include_denied(self):
        self.assert_shells("git --config-env include.path=SOME_VARIABLE commit -m x",
                           DENY, self.operator_repo)

    def test_vector_include_commit_denied(self):
        command = ("GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=include.path "
                   "GIT_CONFIG_VALUE_0=extra.config git commit -m x")
        self.assert_shells(command, DENY, self.operator_repo, BASH_ONLY)

    def test_include_status_unchanged(self):
        self.assert_shells("git -c include.path=extra.config status", ASK,
                           self.operator_repo, BASH_ONLY)


class IncludeWriteTest(IncludeSourceCase):
    """Include writes into config reach the active human or deny."""

    def test_include_config_write_asks(self):
        self.assert_shells("git config include.path extra.config", ASK, self.operator_repo)

    def test_global_include_write_denied(self):
        self.assert_shells("git config --global include.path extra.config",
                           DENY, self.operator_repo)


class RepositoryIncludeTest(IncludeSourceCase):
    """A repository config with an include supplies no operator identity."""

    def test_repo_include_override_denied(self):
        self.assert_shells(f"git -c user.email={OPERATOR_EMAIL} commit -m x",
                           DENY, self.included_repo)


if __name__ == "__main__":
    unittest.main()
