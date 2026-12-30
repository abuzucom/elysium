#!/usr/bin/env python3
"""The project pi directory is a protected gate path.

pi loads project extensions from `.pi/settings.json` and `.pi/extensions/`
after project trust. A write below `.pi/` decides whether the pi gates load
at all. The label gate, the consent hook, the staged edit gate, the Bash
gate, and the pi chain treat `.pi/` like `hooks/`.
"""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

# discover -s tests puts this directory on the path. A direct
# `unittest tests.<module>` run does not.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gate_corpus

REPO_ROOT = Path(__file__).resolve().parent.parent
BASH_HOOK = REPO_ROOT / "hooks" / "block_destructive_bash.py"
CONSENT_HOOK = REPO_ROOT / "hooks" / "require_consent.py"
STAGED_GATE = REPO_ROOT / "hooks" / "enforce_staged_gate_edits.py"
PI_GATE = REPO_ROOT / "hooks" / "pi_client_gate.py"
INTEGRITY_CHECKER = REPO_ROOT / "scripts" / "check_gate_pr_integrity.py"
# Each path is a pi project resource that loads after project trust.
PI_SETTINGS_PATHS = (".pi/settings.json", ".pi/extensions/gate.ts", ".pi/mcp.json")
GATE_TIMEOUT_SECONDS = 60
POLICY_DENIAL_EXIT_CODE = 2
ONLY_WAY = "The only allowed way"
GIT_IDENTITY = ("-c", "user.name=gate-test", "-c", "user.email=gate-test@invalid",
                "-c", "commit.gpgSign=false", "-c", "core.hooksPath=")


def hook_decision(hook: Path, payload: dict, cwd: Path) -> tuple:
    """Return the exit code and permission decision of one hook run."""
    environment = dict(os.environ)
    environment.pop("CLAUDE_PROJECT_DIR", None)
    result = subprocess.run(
        [sys.executable, str(hook)], input=json.dumps(payload), capture_output=True,
        text=True, cwd=cwd, env=environment, timeout=GATE_TIMEOUT_SECONDS, check=False)
    if not result.stdout.strip():
        return result.returncode, ""
    return result.returncode, json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"]


def write_payload(relative: str, root: Path) -> dict:
    """Return a Write tool payload for one path below `root`."""
    return {"hook_event_name": "PreToolUse", "tool_name": "Write",
            "permission_mode": "default", "cwd": str(root),
            "tool_input": {"file_path": str(root / relative), "content": "{}\n"}}


def bash_verdict(command: str) -> str:
    """Return the Bash gate decision for `command`."""
    worker = gate_corpus.HookWorker(BASH_HOOK)
    try:
        payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash",
                   "permission_mode": "default", "cwd": str(REPO_ROOT),
                   "tool_input": {"command": command}}
        return worker.read_decision(payload)
    finally:
        worker.close()


class LabelGateTest(unittest.TestCase):
    """Pull requests that touch `.pi/` need the protected change approval."""

    @classmethod
    def setUpClass(cls) -> None:
        spec = importlib.util.spec_from_file_location("pi_settings_integrity", INTEGRITY_CHECKER)
        cls.checker = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.checker)

    def test_pi_settings_require_approval(self) -> None:
        for path in PI_SETTINGS_PATHS:
            with self.subTest(path=path):
                self.assertTrue(self.checker.requires_approval([path]))


class ConsentHookTest(unittest.TestCase):
    """File tool writes below `.pi/` route to consent."""

    def test_pi_settings_writes_ask(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for relative in PI_SETTINGS_PATHS:
                with self.subTest(path=relative):
                    _code, decision = hook_decision(CONSENT_HOOK, write_payload(relative, root), root)
                    self.assertEqual(decision, "ask")


class StagedGateTest(unittest.TestCase):
    """File tool writes below `.pi/` deny and name the staging transaction."""

    def test_pi_settings_writes_deny(self) -> None:
        for relative in PI_SETTINGS_PATHS:
            with self.subTest(path=relative):
                code, decision = hook_decision(STAGED_GATE, write_payload(relative, REPO_ROOT),
                                               REPO_ROOT)
                self.assertEqual((code, decision), (POLICY_DENIAL_EXIT_CODE, "deny"))


class ShellGateTest(unittest.TestCase):
    """Shell writes below `.pi/` deny."""

    def test_pi_settings_shell_writes_deny(self) -> None:
        for relative in PI_SETTINGS_PATHS:
            with self.subTest(path=relative):
                self.assertEqual(bash_verdict(f"echo x > {relative}"), "deny")


class PiChainTest(unittest.TestCase):
    """A pi write tool call below `.pi/` denies through the pi chain."""

    def test_pi_write_denies(self) -> None:
        # The pi chain runs the branch gate in the session repository first.
        with tempfile.TemporaryDirectory() as directory:
            session = Path(directory)
            for arguments in (("init", "-q", "-b", "main"),
                              ("commit", "-q", "--allow-empty", "-m", "feat: add fixture"),
                              ("checkout", "-q", "-b", "feat/pi-gate-test")):
                subprocess.run(["git", *GIT_IDENTITY, *arguments], cwd=session, check=True,
                               capture_output=True, text=True)
            request = {"tool": "write", "cwd": str(session),
                       "arguments": {"path": str(REPO_ROOT / ".pi" / "settings.json"),
                                     "content": "{}\n"}}
            result = subprocess.run([sys.executable, str(PI_GATE)], input=json.dumps(request),
                                    capture_output=True, text=True, cwd=session,
                                    timeout=GATE_TIMEOUT_SECONDS, check=False)
        response = json.loads(result.stdout)
        self.assertEqual(response["decision"], "deny")
        self.assertIn(ONLY_WAY, response["reason"])


if __name__ == "__main__":
    unittest.main()
