#!/usr/bin/env python3
"""Test the immutable compliance range scan on a branch behind its base."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CHECKER_PATH = REPO_ROOT / "scripts" / "check_compliance_tree.py"
ALTERNATES_VARIABLE = "GIT_ALTERNATE_OBJECT_DIRECTORIES"
ALTERNATES_RELATIVE_PATH = Path("objects") / "info" / "alternates"
CHECKER_TIMEOUT_SECONDS = 120
PINNED_WORKFLOWS = (
    ".github/workflows/gate-integrity.yml",
    ".github/workflows/immutable-conflict-check.yml",
)
TEST_IDENTITY = {
    "GIT_AUTHOR_NAME": "compliance test",
    "GIT_AUTHOR_EMAIL": "1234567+compliance-test@users.noreply.github.com",
    "GIT_COMMITTER_NAME": "compliance test",
    "GIT_COMMITTER_EMAIL": "1234567+compliance-test@users.noreply.github.com",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
}
# The workflow sets these. A local run must not reach the GitHub lookup.
WORKFLOW_ONLY_VARIABLES = ("PR_BASE_REPOSITORY", "GITHUB_EVENT_PATH")


def run_git(repo: Path, *args: str) -> str:
    """Run one isolated Git command in `repo` and return stripped stdout."""
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True, text=True, check=True,
        env={**os.environ, **TEST_IDENTITY},
    )
    return result.stdout.strip()


def commit_file(repo: Path, name: str, content: str, subject: str) -> str:
    """Commit one file and return the new commit ID."""
    (repo / name).write_text(content, encoding="utf-8")
    run_git(repo, "add", name)
    run_git(repo, "commit", "-q", "-m", subject)
    return run_git(repo, "rev-parse", "HEAD")


def build_stale_layout(workspace: Path) -> tuple[Path, Path, str, str]:
    """Build a trusted base and a PR head that lacks the newest base commit.

    Return the PR head path, the base objects path, the base ID, and the
    head ID. The head clone copies only the older base branch. The newer
    base commit exists only in the trusted base objects.
    """
    base_repo = workspace / "trusted-base"
    base_repo.mkdir()
    run_git(base_repo, "init", "-q", "-b", "main")
    # The repository manifest pins the LF blobs of these files, so the scan
    # needs both. A Windows checkout can hold CRLF.
    for name in PINNED_WORKFLOWS:
        target = base_repo / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((REPO_ROOT / name).read_bytes().replace(b"\r\n", b"\n"))
        run_git(base_repo, "add", name)
    commit_file(base_repo, "README.md", "first\n", "docs: add first readme")
    run_git(base_repo, "branch", "branch-point")
    base_id = commit_file(base_repo, "NOTES.md", "base\n", "docs: add base notes")
    head_repo = workspace / "pr-head"
    subprocess.run(
        ["git", "clone", "-q", "--no-local", "--single-branch",
         "--branch", "branch-point", str(base_repo), str(head_repo)],
        capture_output=True, check=True, env={**os.environ, **TEST_IDENTITY},
    )
    head_id = commit_file(head_repo, "HEAD.md", "head\n", "docs: add head notes")
    return head_repo, base_repo / ".git" / "objects", base_id, head_id


def run_checker(head_repo: Path, base_id: str, head_id: str,
                alternates: str | None) -> subprocess.CompletedProcess[str]:
    """Run the trusted checker CLI the way the immutable workflow does."""
    environment = {
        name: value for name, value in os.environ.items()
        if name not in WORKFLOW_ONLY_VARIABLES and name != ALTERNATES_VARIABLE
    }
    if alternates is not None:
        environment[ALTERNATES_VARIABLE] = alternates
    return subprocess.run(
        [sys.executable, str(CHECKER_PATH), "--repo", str(head_repo),
         "--tree", head_id, "--base", base_id, "--branch", "fix/clean",
         "--pr-author", "human"],
        cwd=REPO_ROOT, capture_output=True, text=True, check=False,
        env=environment, timeout=CHECKER_TIMEOUT_SECONDS,
    )


class StaleBaseRangeTest(unittest.TestCase):
    """The range scan reads base commits through the workflow alternates."""

    def test_stale_branch_range_scans(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            head_repo, objects, base_id, head_id = build_stale_layout(Path(temporary))
            result = run_checker(head_repo, base_id, head_id, str(objects))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_alternates_link_removed_after_scan(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            head_repo, objects, base_id, head_id = build_stale_layout(Path(temporary))
            alternates = head_repo / ".git" / ALTERNATES_RELATIVE_PATH
            for _ in range(2):
                result = run_checker(head_repo, base_id, head_id, str(objects))
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertFalse(alternates.exists())

    def test_unset_variable_writes_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            head_repo, _objects, base_id, head_id = build_stale_layout(Path(temporary))
            result = run_checker(head_repo, base_id, head_id, None)
            alternates = head_repo / ".git" / ALTERNATES_RELATIVE_PATH
            alternates_written = alternates.exists()
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(alternates_written)

    def test_relative_alternate_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            head_repo, _objects, base_id, head_id = build_stale_layout(Path(temporary))
            result = run_checker(head_repo, base_id, head_id, "relative/objects")
            alternates = head_repo / ".git" / ALTERNATES_RELATIVE_PATH
            alternates_written = alternates.exists()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("absolute", result.stderr)
        self.assertFalse(alternates_written)


if __name__ == "__main__":
    unittest.main()
