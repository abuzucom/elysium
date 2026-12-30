#!/usr/bin/env python3
"""Test merge-abort recovery for a rebase on the apply backend.

`git rebase --apply` keeps its state in rebase-apply/ without the "applying"
marker that `git am` writes. The recovery exit must route `git rebase --abort`
for that state and keep `git am --abort` denied.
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


class RebaseApplyRecoveryTest(unittest.TestCase):
    """A rebase-apply directory without the am marker means a rebase."""

    def make_root(self) -> Path:
        """Return a scratch repository root holding a bare rebase-apply state."""
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        result = subprocess.run(
            ["git", "init", "--quiet", str(root)],
            capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        (root / ".git" / "rebase-apply").mkdir()
        return root

    def run_hook(self, root: Path, command: str) -> tuple:
        """Return the exit code and the decision object for one Bash call."""
        environment = dict(os.environ)
        environment["TEST_HOOKS_DIR"] = str(HOOK_PATH.parent)
        environment["TEST_POLICY_ROOT"] = str(root)
        payload = {"tool_name": "Bash", "tool_input": {"command": command},
                   "permission_mode": "default", "cwd": str(root)}
        result = subprocess.run(
            [sys.executable, "-c", PROCESS_RUNNER, "--client", "claude"],
            cwd=REPOSITORY_ROOT, env=environment, input=json.dumps(payload),
            text=True, encoding="utf-8", errors="replace",
            capture_output=True, check=False)
        lines = [line for line in result.stdout.splitlines() if line.strip()]
        self.assertTrue(lines, result.stderr)
        return result.returncode, json.loads(lines[-1])["hookSpecificOutput"]

    def test_apply_rebase_abort_routes(self) -> None:
        code, decision = self.run_hook(self.make_root(), "git rebase --abort")
        self.assertEqual(code, 0)
        self.assertEqual(decision["permissionDecision"], "ask")

    def test_apply_rebase_denies_am_abort(self) -> None:
        code, decision = self.run_hook(self.make_root(), "git am --abort")
        self.assertEqual(code, BLOCKING_EXIT_CODE)
        self.assertEqual(decision["permissionDecision"], "deny")
        self.assertIn("git rebase --abort", decision["permissionDecisionReason"])


if __name__ == "__main__":
    unittest.main()
