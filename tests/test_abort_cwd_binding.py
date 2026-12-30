#!/usr/bin/env python3
"""Test that the merge-abort exit binds to the detected working tree.

The hook reads merge state from the policy root. The Bash command runs in
the tool call's cwd. An abort reaches the active human only when that cwd
sits in the same working tree. A nested linked worktree has its own .git
entry and counts as a different tree.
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
GIT_IDENTITY = ("-c", "user.name=test", "-c", "user.email=test@example.invalid")
MERGE_STATE = "0" * 40 + "\n"
ABORT_COMMAND = "git merge --abort"


def run_git(directory: Path, *arguments: str) -> subprocess.CompletedProcess:
    """Run one Git command in a scratch directory without a shell."""
    return subprocess.run(
        ["git", *GIT_IDENTITY, "-c", "commit.gpgsign=false", *arguments],
        cwd=directory, capture_output=True, text=True, check=False)


class AbortCwdBindingTest(unittest.TestCase):
    """Only a cwd inside the detected working tree reaches the human."""

    def make_repository(self) -> Path:
        """Return a scratch repository with one commit and merge state."""
        root = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, root, True)
        for arguments in (("init", "--quiet", "--initial-branch=main"),
                          ("commit", "--quiet", "--allow-empty", "-m", "base")):
            result = run_git(root, *arguments)
            self.assertEqual(result.returncode, 0, result.stderr)
        (root / ".git" / "MERGE_HEAD").write_text(MERGE_STATE, encoding="utf-8")
        return root

    def run_hook(self, root: Path, cwd: object) -> tuple:
        """Return the exit code and decision for the abort from one cwd."""
        environment = dict(os.environ)
        environment["TEST_HOOKS_DIR"] = str(HOOK_PATH.parent)
        environment["TEST_POLICY_ROOT"] = str(root)
        payload = {"tool_name": "Bash", "tool_input": {"command": ABORT_COMMAND},
                   "permission_mode": "default"}
        if cwd is not None:
            payload["cwd"] = str(cwd)
        result = subprocess.run(
            [sys.executable, "-c", PROCESS_RUNNER, "--client", "claude"],
            cwd=REPOSITORY_ROOT, env=environment, input=json.dumps(payload),
            text=True, encoding="utf-8", errors="replace",
            capture_output=True, check=False)
        lines = [line for line in result.stdout.splitlines() if line.strip()]
        self.assertTrue(lines, result.stderr)
        return result.returncode, json.loads(lines[-1])["hookSpecificOutput"]

    def assert_denied(self, root: Path, cwd: object) -> None:
        """Assert the abort from cwd gets a deny with exit code 2."""
        code, decision = self.run_hook(root, cwd)
        self.assertEqual(code, BLOCKING_EXIT_CODE)
        self.assertEqual(decision["permissionDecision"], "deny")

    def assert_asked(self, root: Path, cwd: object) -> None:
        """Assert the abort from cwd routes to the active human."""
        code, decision = self.run_hook(root, cwd)
        self.assertEqual(code, 0)
        self.assertEqual(decision["permissionDecision"], "ask")

    def test_other_repository_cwd_denies(self) -> None:
        root = self.make_repository()
        other = self.make_repository()
        self.assert_denied(root, other)

    def test_nested_worktree_cwd_denies(self) -> None:
        root = self.make_repository()
        nested = root / ".worktrees" / "session"
        result = run_git(root, "worktree", "add", "--quiet", "-b", "side", str(nested))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_denied(root, nested)

    def test_root_subdirectory_cwd_asks(self) -> None:
        root = self.make_repository()
        subdirectory = root / "hooks"
        subdirectory.mkdir()
        self.assert_asked(root, subdirectory)

    def test_symlinked_root_cwd_asks(self) -> None:
        root = self.make_repository()
        link = Path(tempfile.mkdtemp()).resolve() / "link"
        self.addCleanup(shutil.rmtree, link.parent, True)
        os.symlink(root, link)
        self.assert_asked(root, link)

    def test_missing_cwd_denies(self) -> None:
        root = self.make_repository()
        self.assert_denied(root, None)


if __name__ == "__main__":
    unittest.main()
