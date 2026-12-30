#!/usr/bin/env python3
"""Test that the shell gate previews conflict-capable Git operations.

An agent never starts a merge, pull, rebase, cherry-pick, revert, am, stash
apply, or merge checkout that would conflict. The gate previews the result
in an isolated object store and denies a conflicting or unpreviewable form.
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
BASH_GATE = REPOSITORY_ROOT / "hooks" / "block_destructive_bash.py"
GIT_IDENTITY = ("-c", "user.name=test", "-c", "user.email=test@example.invalid",
                "-c", "commit.gpgsign=false")
CONFLICT_FILE = "file.txt"
# A merge that passes the preview still denies and names the checked helper.
MERGE_HELPER = "scripts/merge_checked.py"
CLEAN_FILE = "other.txt"


def run_git(repository: Path, *arguments: str) -> str:
    """Run one Git command in the scratch repository and return stdout."""
    result = subprocess.run(["git", *GIT_IDENTITY, *arguments], cwd=repository,
                            capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise AssertionError(f"git {arguments}: {result.stderr}")
    return result.stdout.strip()


def write_and_commit(repository: Path, relative: str, text: str, message: str) -> str:
    """Write one file, commit it, and return the new commit id."""
    (repository / relative).write_text(text, encoding="utf-8")
    run_git(repository, "add", relative)
    run_git(repository, "commit", "--quiet", "-m", message)
    return run_git(repository, "rev-parse", "HEAD")


def build_fixture(repository: Path) -> dict:
    """Return commit ids for a repository with clean and conflicting branches.

    main edits file.txt three times after the base. Branch "other" edits the same
    line. Branch "clean" edits only other.txt. Two stashes sit on main:
    stash@{1} changes other.txt and stash@{0} changes file.txt before a
    later main commit edits file.txt again.
    """
    run_git(repository, "init", "--quiet", "--initial-branch=main")
    write_and_commit(repository, CONFLICT_FILE, "base\n", "base")
    write_and_commit(repository, CLEAN_FILE, "base\n", "base other")
    run_git(repository, "branch", "other")
    run_git(repository, "branch", "clean")
    first = write_and_commit(repository, CONFLICT_FILE, "main one\n", "main one")
    write_and_commit(repository, CONFLICT_FILE, "main two\n", "main two")
    (repository / CLEAN_FILE).write_text("stashed clean\n", encoding="utf-8")
    run_git(repository, "stash", "push", "--quiet", "-m", "clean")
    (repository / CONFLICT_FILE).write_text("stashed conflict\n", encoding="utf-8")
    run_git(repository, "stash", "push", "--quiet", "-m", "conflict")
    write_and_commit(repository, CONFLICT_FILE, "main three\n", "main three")
    run_git(repository, "switch", "--quiet", "other")
    write_and_commit(repository, CONFLICT_FILE, "other\n", "other")
    run_git(repository, "switch", "--quiet", "clean")
    write_and_commit(repository, CLEAN_FILE, "clean\n", "clean")
    run_git(repository, "switch", "--quiet", "main")
    return {"first": first}


def loose_object_count(repository: Path) -> str:
    """Return the loose object count line from git count-objects."""
    return run_git(repository, "count-objects")


class ConflictPreviewGateTest(unittest.TestCase):
    """Each conflict-capable form gets its preview verdict."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.repository = Path(tempfile.mkdtemp()).resolve()
        cls.commits = build_fixture(cls.repository)

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.repository, True)

    def run_gate(self, command: str) -> tuple:
        """Return (exit code, decision, reason) for one command in the fixture."""
        environment = dict(os.environ)
        environment["CLAUDE_PROJECT_DIR"] = str(self.repository)
        payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash",
                   "permission_mode": "default", "cwd": str(self.repository),
                   "tool_input": {"command": command}}
        result = subprocess.run([sys.executable, str(BASH_GATE)], cwd=self.repository,
                                env=environment, input=json.dumps(payload),
                                capture_output=True, text=True, check=False)
        if not result.stdout.strip():
            return result.returncode, "", ""
        output = json.loads(result.stdout)["hookSpecificOutput"]
        return result.returncode, output["permissionDecision"], output["permissionDecisionReason"]

    def assert_denied(self, command: str, fragment: str = "") -> None:
        """Assert the command denies and its reason holds `fragment`."""
        _code, decision, reason = self.run_gate(command)
        self.assertEqual(decision, "deny", f"{command}: {reason}")
        self.assertIn(fragment, reason)

    def assert_passes(self, command: str, expected: str = "") -> None:
        """Assert the command keeps the expected existing verdict."""
        _code, decision, reason = self.run_gate(command)
        self.assertEqual(decision, expected, f"{command}: {reason}")

    def test_conflicting_merge_names_path(self) -> None:
        self.assert_denied("git merge other", CONFLICT_FILE)

    def test_clean_merge_routes_helper(self) -> None:
        self.assert_denied("git merge clean", MERGE_HELPER)

    def test_unknown_revision_routes_helper(self) -> None:
        self.assert_denied("git merge no-such-revision", MERGE_HELPER)

    def test_merge_control_passes(self) -> None:
        for command in ("git merge --abort", "git merge --continue", "git merge --quit"):
            with self.subTest(command=command):
                self.assert_passes(command)

    def test_unpreviewable_merge_denies(self) -> None:
        for command in ("git merge other clean", "git merge -s ours clean",
                        "git merge --strategy=recursive clean"):
            with self.subTest(command=command):
                self.assert_denied(command, "preview")

    def test_merging_pull_denies(self) -> None:
        for command in ("git pull --no-tags --no-prune", "git pull --rebase --no-tags --no-prune"):
            with self.subTest(command=command):
                self.assert_denied(command, "--ff-only")

    def test_fast_forward_pull_denies(self) -> None:
        self.assert_denied("git pull --ff-only --no-tags --no-prune", "trusted_git.py fetch")

    def test_cherry_pick_preview(self) -> None:
        self.assert_denied("git cherry-pick other", CONFLICT_FILE)
        self.assert_passes("git cherry-pick clean")

    def test_multi_commit_pick_denies(self) -> None:
        for command in ("git cherry-pick clean other", "git cherry-pick main..other",
                        "git revert main~2..main"):
            with self.subTest(command=command):
                self.assert_denied(command, "preview")

    def test_revert_preview(self) -> None:
        self.assert_denied(f"git revert {self.commits['first']}", CONFLICT_FILE)
        self.assert_passes("git revert --no-edit main")

    def test_rebase_preview(self) -> None:
        self.assert_denied("git rebase other", CONFLICT_FILE)
        self.assert_passes("git rebase clean", "ask")
        self.assert_passes("git rebase --onto main main clean", "ask")

    def test_unpreviewable_rebase_denies(self) -> None:
        for command in ("git rebase -i clean", "git rebase --exec true clean",
                        "git rebase --root", "git rebase --rebase-merges clean"):
            with self.subTest(command=command):
                self.assert_denied(command, "preview")

    def test_rebase_control_keeps_ask(self) -> None:
        self.assert_passes("git rebase --abort", "ask")

    def test_am_denies(self) -> None:
        self.assert_denied("git am change.patch", "preview")

    def test_stash_preview(self) -> None:
        self.assert_denied("git stash pop", CONFLICT_FILE)
        self.assert_denied("git stash apply stash@{0}", CONFLICT_FILE)
        self.assert_passes("git stash apply stash@{1}")
        self.assert_passes("git stash list")

    def test_merge_checkouts_deny(self) -> None:
        for command in ("git checkout -m other", "git checkout --merge other",
                        "git switch -m other", "git switch --merge other",
                        "git restore --merge file.txt", "git checkout --conflict=diff3 file.txt"):
            with self.subTest(command=command):
                self.assert_denied(command, "merge")

    def test_preview_writes_no_objects(self) -> None:
        before = loose_object_count(self.repository)
        self.assert_denied("git merge clean", MERGE_HELPER)
        self.assert_denied("git merge other", CONFLICT_FILE)
        self.assertEqual(loose_object_count(self.repository), before)


if __name__ == "__main__":
    unittest.main()
