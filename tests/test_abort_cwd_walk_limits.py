#!/usr/bin/env python3
"""Test the limits of the repository walk behind the merge-abort binding.

The hook walks up from the tool call's cwd to the nearest .git entry. A cwd
with no repository above it, and a cwd deeper than the walk bound, both
leave no repository top. The abort then stays denied.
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
# One level more than the hook's walk bound.
BEYOND_WALK_BOUND = 65


class AbortCwdWalkLimitTest(unittest.TestCase):
    """A cwd without a reachable repository top denies the abort."""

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

    def make_plain_directory(self) -> Path:
        """Return a scratch directory with no .git entry inside it."""
        directory = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, directory, True)
        return directory

    def run_hook(self, root: Path, cwd: Path) -> tuple:
        """Return the exit code and decision for the abort from one cwd."""
        environment = dict(os.environ)
        environment["TEST_HOOKS_DIR"] = str(HOOK_PATH.parent)
        environment["TEST_POLICY_ROOT"] = str(root)
        payload = {"tool_name": "Bash", "tool_input": {"command": "git merge --abort"},
                   "permission_mode": "default", "cwd": str(cwd)}
        result = subprocess.run(
            [sys.executable, "-c", PROCESS_RUNNER, "--client", "claude"],
            cwd=REPOSITORY_ROOT, env=environment, input=json.dumps(payload),
            text=True, encoding="utf-8", errors="replace",
            capture_output=True, check=False)
        lines = [line for line in result.stdout.splitlines() if line.strip()]
        self.assertTrue(lines, result.stderr)
        return result.returncode, json.loads(lines[-1])["hookSpecificOutput"]

    def assert_denied(self, root: Path, cwd: Path) -> None:
        """Assert the abort from cwd gets a deny with exit code 2."""
        code, decision = self.run_hook(root, cwd)
        self.assertEqual(code, BLOCKING_EXIT_CODE)
        self.assertEqual(decision["permissionDecision"], "deny")

    def test_cwd_without_repository_denies(self) -> None:
        plain = self.make_plain_directory()
        if any((parent / ".git").exists() for parent in (plain, *plain.parents)):
            self.skipTest("a .git entry sits above the scratch directory")
        self.assert_denied(self.make_root(), plain)

    def test_cwd_beyond_walk_bound_denies(self) -> None:
        deep = self.make_plain_directory()
        for level in range(BEYOND_WALK_BOUND):
            deep = deep / f"d{level}"
        deep.mkdir(parents=True)
        self.assert_denied(self.make_root(), deep)


if __name__ == "__main__":
    unittest.main()
