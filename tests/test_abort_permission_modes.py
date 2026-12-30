#!/usr/bin/env python3
"""Test which permission modes the merge-abort exit routes to a human.

Only an interactive session has a human to answer the ask. Plan mode forbids
the write the abort performs. Every other value, a missing one included,
denies.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
HOOK_PATH = REPOSITORY_ROOT / "hooks" / "enforce_gate_adoption.py"
BLOCKING_EXIT_CODE = 2
PROCESS_RUNNER = (
    "import os\n"
    "import sys\n"
    "sys.path.insert(0, os.environ['TEST_HOOKS_DIR'])\n"
    "import enforce_gate_adoption as hook\n"
    "hook.core.policy_root = lambda: os.environ['TEST_POLICY_ROOT']\n"
    "hook._check_complete_set = lambda: 'hooks/_gate_core.py holds unresolved merge conflict markers'\n"
    "sys.exit(hook.main())\n"
)
MERGE_STATE = "0" * 40 + "\n"
ASKING_MODES = ("default", "acceptEdits", "auto")
DENYING_MODES = ("plan", "bypassPermissions", "dontAsk", "unrecognized-mode")


class AbortPermissionModeTest(unittest.TestCase):
    """The abort reaches the human only in an interactive, non-plan mode."""

    def make_root(self) -> Path:
        """Return a scratch repository root holding merge state."""
        root = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, root, True)
        result = subprocess.run(
            ["git", "init", "--quiet", str(root)],
            capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        (root / ".git" / "MERGE_HEAD").write_text(MERGE_STATE, encoding="utf-8")
        return root

    def run_hook(self, mode: object) -> tuple:
        """Return the exit code and decision for the abort in one mode."""
        root = self.make_root()
        environment = dict(os.environ)
        environment["TEST_HOOKS_DIR"] = str(HOOK_PATH.parent)
        environment["TEST_POLICY_ROOT"] = str(root)
        payload = {"tool_name": "Bash", "tool_input": {"command": "git merge --abort"},
                   "cwd": str(root)}
        if mode is not None:
            payload["permission_mode"] = mode
        result = subprocess.run(
            [sys.executable, "-c", PROCESS_RUNNER, "--client", "claude"],
            cwd=REPOSITORY_ROOT, env=environment, input=json.dumps(payload),
            text=True, encoding="utf-8", errors="replace",
            capture_output=True, check=False)
        lines = [line for line in result.stdout.splitlines() if line.strip()]
        self.assertTrue(lines, result.stderr)
        return result.returncode, json.loads(lines[-1])["hookSpecificOutput"]

    def test_interactive_modes_ask(self) -> None:
        for mode in ASKING_MODES:
            with self.subTest(mode=mode):
                code, decision = self.run_hook(mode)
                self.assertEqual(code, 0)
                self.assertEqual(decision["permissionDecision"], "ask")

    def test_other_modes_deny(self) -> None:
        for mode in DENYING_MODES:
            with self.subTest(mode=mode):
                code, decision = self.run_hook(mode)
                self.assertEqual(code, BLOCKING_EXIT_CODE)
                self.assertEqual(decision["permissionDecision"], "deny")

    def test_missing_mode_denies(self) -> None:
        code, decision = self.run_hook(None)
        self.assertEqual(code, BLOCKING_EXIT_CODE)
        self.assertEqual(decision["permissionDecision"], "deny")


if __name__ == "__main__":
    unittest.main()
