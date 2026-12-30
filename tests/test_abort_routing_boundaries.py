#!/usr/bin/env python3
"""Test the boundaries of the merge-abort recovery exit.

The recovery exit routes one exact abort command to the active human. A
linked worktree keeps its merge state in its own Git directory, and any
spelling other than the exact command stays denied.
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
NON_EXACT_ABORTS = (
    "git merge --abort ",
    " git merge --abort",
    "git  merge --abort",
    "git merge --abort;",
    "git -C . merge --abort",
    "git merge --abort --quiet",
)


def run_git(directory: Path, *arguments: str) -> subprocess.CompletedProcess:
    """Run one Git command in a scratch directory without a shell."""
    return subprocess.run(
        ["git", *GIT_IDENTITY, "-c", "commit.gpgsign=false", *arguments],
        cwd=directory, capture_output=True, text=True, check=False)


class AbortRoutingBoundaryTest(unittest.TestCase):
    """Worktree state reaches the exit, and inexact commands never do."""

    def make_repository(self) -> Path:
        """Return a scratch repository with one commit on main."""
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        for arguments in (("init", "--quiet", "--initial-branch=main"),
                          ("commit", "--quiet", "--allow-empty", "-m", "base")):
            result = run_git(root, *arguments)
            self.assertEqual(result.returncode, 0, result.stderr)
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

    def test_linked_worktree_merge_routes(self) -> None:
        main = self.make_repository()
        linked = main.parent / f"{main.name}-linked"
        self.addCleanup(shutil.rmtree, linked, True)
        result = run_git(main, "worktree", "add", "--quiet", "-b", "side", str(linked))
        self.assertEqual(result.returncode, 0, result.stderr)
        git_dir = run_git(linked, "rev-parse", "--absolute-git-dir").stdout.strip()
        Path(git_dir, "MERGE_HEAD").write_text(MERGE_STATE, encoding="utf-8")
        code, decision = self.run_hook(linked, "git merge --abort")
        self.assertEqual(code, 0)
        self.assertEqual(decision["permissionDecision"], "ask")

    def test_main_merge_skips_linked_worktree(self) -> None:
        main = self.make_repository()
        linked = main.parent / f"{main.name}-linked"
        self.addCleanup(shutil.rmtree, linked, True)
        result = run_git(main, "worktree", "add", "--quiet", "-b", "side", str(linked))
        self.assertEqual(result.returncode, 0, result.stderr)
        (main / ".git" / "MERGE_HEAD").write_text(MERGE_STATE, encoding="utf-8")
        code, decision = self.run_hook(linked, "git merge --abort")
        self.assertEqual(code, BLOCKING_EXIT_CODE)
        self.assertEqual(decision["permissionDecision"], "deny")

    def test_inexact_abort_spellings_deny(self) -> None:
        root = self.make_repository()
        (root / ".git" / "MERGE_HEAD").write_text(MERGE_STATE, encoding="utf-8")
        for command in NON_EXACT_ABORTS:
            with self.subTest(command=command):
                code, decision = self.run_hook(root, command)
                self.assertEqual(code, BLOCKING_EXIT_CODE)
                self.assertEqual(decision["permissionDecision"], "deny")


if __name__ == "__main__":
    unittest.main()
