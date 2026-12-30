#!/usr/bin/env python3
"""Tests for identity override sources in the shell gates.

Every per-command identity override must equal the identity in the
repository config. Git also reads identity from GIT_CONFIG_COUNT vectors
and GIT_CONFIG_PARAMETERS. Each payload enters the real hook entrypoint
without mocks. A temporary repository supplies the operator identity.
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
OTHER_NOREPLY = "67890+other-login@users.noreply.github.com"
BOT_NOREPLY = "12345+example-login[bot]@users.noreply.github.com"
VENDOR_EMAIL = "noreply@anthropic.com"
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
    (git_dir / "HEAD").write_text("ref: refs/heads/feat/identity-fixture\n", encoding="utf-8")
    (git_dir / "config").write_text(config_text, encoding="utf-8")
    return str(root)


class OverrideSourceCase(unittest.TestCase):
    """Shared fixture with an operator repository and an empty one."""

    @classmethod
    def setUpClass(cls):
        cls.scratch = Path(tempfile.mkdtemp(prefix="identity-sources-"))
        cls.operator_repo = write_repository(
            cls.scratch / "operator",
            f"[user]\n\tname = {OPERATOR_NAME}\n\temail = {OPERATOR_EMAIL}\n")
        cls.bare_repo = write_repository(cls.scratch / "bare", "[core]\n\tbare = false\n")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.scratch)

    def assert_shells(self, command: str, expected: str, cwd: str, shells=SHELL_HOOKS):
        """Assert each listed shell gate returns `expected` for `command`."""
        for hook, tool in shells:
            with self.subTest(tool=tool, command=command):
                self.assertEqual(decide_command(hook, tool, command, cwd), expected)


class EnvironmentChannelTest(OverrideSourceCase):
    """GIT_CONFIG_COUNT and GIT_CONFIG_PARAMETERS carry identity too."""

    BASH_ONLY = ((BASH_HOOK, "Bash"),)

    def test_config_count_vendor_denied(self):
        command = (f"GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=user.email "
                   f"GIT_CONFIG_VALUE_0={VENDOR_EMAIL} git commit -m x")
        self.assert_shells(command, DENY, self.operator_repo, self.BASH_ONLY)

    def test_config_count_name_denied(self):
        command = ("GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=user.name "
                   "GIT_CONFIG_VALUE_0=Claude git commit -m x")
        self.assert_shells(command, DENY, self.operator_repo, self.BASH_ONLY)

    def test_config_parameters_commit_denied(self):
        command = "GIT_CONFIG_PARAMETERS=\"'user.email'='x@example.com'\" git commit -m x"
        self.assert_shells(command, DENY, self.operator_repo, self.BASH_ONLY)

    def test_author_name_environment_denied(self):
        command = "GIT_AUTHOR_NAME=Claude git commit -m x"
        self.assert_shells(command, DENY, self.operator_repo, self.BASH_ONLY)


class ExactOperatorTest(OverrideSourceCase):
    """Overrides must equal the operator identity in repository config."""

    def test_other_noreply_override_denied(self):
        self.assert_shells(f"git -c user.email={OTHER_NOREPLY} commit -m x",
                           DENY, self.operator_repo)
        self.assert_shells(f"git commit --author=\"Other <{OTHER_NOREPLY}>\" -m x",
                           DENY, self.operator_repo)

    def test_bot_noreply_config_denied(self):
        self.assert_shells(f"git config user.email {BOT_NOREPLY}", DENY, self.operator_repo)

    def test_operator_override_allowed(self):
        self.assert_shells(f"git -c user.email={OPERATOR_EMAIL} commit -m x",
                           "", self.operator_repo)
        self.assert_shells(f"git commit --author=\"{OPERATOR_NAME} <{OPERATOR_EMAIL}>\" -m x",
                           "", self.operator_repo)

    def test_override_without_operator_denied(self):
        self.assert_shells(f"git -c user.email={OPERATOR_EMAIL} commit -m x",
                           DENY, self.bare_repo)

    def test_name_override_denied(self):
        for key in ("user.name", "author.name", "committer.name"):
            self.assert_shells(f"git -c {key}=Claude commit -m x", DENY, self.operator_repo)
        self.assert_shells("git --config-env user.name=SOME_VARIABLE commit -m x",
                           DENY, self.operator_repo)

    def test_operator_name_override_allowed(self):
        self.assert_shells(f"git -c user.name={OPERATOR_NAME} commit -m x",
                           "", self.operator_repo)


class InheritedVariableTest(OverrideSourceCase):
    """Inherited identity variables gate only commands that write commits."""

    def test_inherited_variable_status_allowed(self):
        previous = os.environ.get("GIT_AUTHOR_EMAIL")
        os.environ["GIT_AUTHOR_EMAIL"] = VENDOR_EMAIL
        try:
            worker = gate_corpus.HookWorker(BASH_HOOK)
            payload = {
                "hook_event_name": "PreToolUse",
                "tool_name": "Bash",
                "permission_mode": "default",
                "tool_input": {"command": "git status"},
                "cwd": self.operator_repo,
            }
            decision = worker.read_decision(payload)
        finally:
            if previous is None:
                os.environ.pop("GIT_AUTHOR_EMAIL", None)
            else:
                os.environ["GIT_AUTHOR_EMAIL"] = previous
        self.assertNotEqual(decision, DENY)


if __name__ == "__main__":
    unittest.main()
