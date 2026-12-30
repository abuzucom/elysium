#!/usr/bin/env python3
"""Test the merge-abort recovery exit of the gate-adoption hook.

A merge that breaks a protected hook fails the gate-adoption check. The hook
then denies ordinary tools. Without a fixed abort path the agent stays locked
until a human repairs the tree. The hook names the in-progress operation and
routes its one abort command to the active human.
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
STATE_FILES = {
    "merge": ("MERGE_HEAD", "git merge --abort"),
    "cherry-pick": ("CHERRY_PICK_HEAD", "git cherry-pick --abort"),
    "revert": ("REVERT_HEAD", "git revert --abort"),
}


class MergeAbortRecoveryTest(unittest.TestCase):
    """Only the abort command for the detected operation reaches the human."""

    def make_root(self) -> Path:
        """Return a scratch repository root with an initialized .git."""
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        result = subprocess.run(
            ["git", "init", "--quiet", str(root)],
            capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        return root

    def run_hook(self, root: Path, command: str, mode: str = "default") -> tuple:
        """Return the exit code and the decision object for one Bash call."""
        environment = dict(os.environ)
        environment["TEST_HOOKS_DIR"] = str(HOOK_PATH.parent)
        environment["TEST_POLICY_ROOT"] = str(root)
        payload = {"tool_name": "Bash", "tool_input": {"command": command},
                   "permission_mode": mode, "cwd": str(root)}
        result = subprocess.run(
            [sys.executable, "-c", PROCESS_RUNNER, "--client", "claude"],
            cwd=REPOSITORY_ROOT, env=environment, input=json.dumps(payload),
            text=True, encoding="utf-8", errors="replace",
            capture_output=True, check=False)
        lines = [line for line in result.stdout.splitlines() if line.strip()]
        self.assertTrue(lines, result.stderr)
        return result.returncode, json.loads(lines[-1])["hookSpecificOutput"]

    def test_merge_abort_routes_to_consent(self) -> None:
        for operation, (state_file, abort) in STATE_FILES.items():
            with self.subTest(operation=operation):
                root = self.make_root()
                (root / ".git" / state_file).write_text("0" * 40 + "\n", encoding="utf-8")
                code, decision = self.run_hook(root, abort)
                self.assertEqual(code, 0)
                self.assertEqual(decision["permissionDecision"], "ask")

    def test_rebase_abort_routes_to_consent(self) -> None:
        root = self.make_root()
        (root / ".git" / "rebase-merge").mkdir()
        code, decision = self.run_hook(root, "git rebase --abort")
        self.assertEqual(code, 0)
        self.assertEqual(decision["permissionDecision"], "ask")

    def test_am_abort_routes_to_consent(self) -> None:
        root = self.make_root()
        (root / ".git" / "rebase-apply").mkdir()
        (root / ".git" / "rebase-apply" / "applying").write_text("", encoding="utf-8")
        code, decision = self.run_hook(root, "git am --abort")
        self.assertEqual(code, 0)
        self.assertEqual(decision["permissionDecision"], "ask")

    def test_mismatched_abort_denies_with_hint(self) -> None:
        root = self.make_root()
        (root / ".git" / "MERGE_HEAD").write_text("0" * 40 + "\n", encoding="utf-8")
        code, decision = self.run_hook(root, "git rebase --abort")
        self.assertEqual(code, BLOCKING_EXIT_CODE)
        self.assertEqual(decision["permissionDecision"], "deny")
        self.assertIn("git merge --abort", decision["permissionDecisionReason"])

    def test_chained_abort_is_denied(self) -> None:
        root = self.make_root()
        (root / ".git" / "MERGE_HEAD").write_text("0" * 40 + "\n", encoding="utf-8")
        code, decision = self.run_hook(root, "git merge --abort && git status")
        self.assertEqual(code, BLOCKING_EXIT_CODE)
        self.assertEqual(decision["permissionDecision"], "deny")

    def test_unattended_abort_is_denied(self) -> None:
        root = self.make_root()
        (root / ".git" / "MERGE_HEAD").write_text("0" * 40 + "\n", encoding="utf-8")
        code, decision = self.run_hook(root, "git merge --abort", mode="bypassPermissions")
        self.assertEqual(code, BLOCKING_EXIT_CODE)
        self.assertEqual(decision["permissionDecision"], "deny")

    def test_plan_mode_abort_is_denied(self) -> None:
        root = self.make_root()
        (root / ".git" / "MERGE_HEAD").write_text("0" * 40 + "\n", encoding="utf-8")
        code, decision = self.run_hook(root, "git merge --abort", mode="plan")
        self.assertEqual(code, BLOCKING_EXIT_CODE)
        self.assertEqual(decision["permissionDecision"], "deny")

    def test_abort_without_operation_denied(self) -> None:
        root = self.make_root()
        code, decision = self.run_hook(root, "git merge --abort")
        self.assertEqual(code, BLOCKING_EXIT_CODE)
        self.assertEqual(decision["permissionDecision"], "deny")


if __name__ == "__main__":
    unittest.main()
