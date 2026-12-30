#!/usr/bin/env python3
"""Test that the merge helper reports a merge commit Git refuses to create."""
import importlib.util
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPOSITORY_ROOT / "scripts" / "merge_checked.py"
BASE_BRANCH = "feat/base"
GIT_TIMEOUT_SECONDS = 60
FAILURE_EXIT_CODE = 1
SETUP_IDENTITY = {
    "GIT_AUTHOR_NAME": "Test Author",
    "GIT_AUTHOR_EMAIL": "author@example.invalid",
    "GIT_COMMITTER_NAME": "Test Author",
    "GIT_COMMITTER_EMAIL": "author@example.invalid",
}
IDENTITY_VARIABLES = (*SETUP_IDENTITY, "EMAIL")
# No global or system config reaches Git. user.useConfigOnly in the
# repository refuses an identity guessed from the host.
NO_IDENTITY_CONFIG = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def load_script():
    """Load the merge helper from its checked-in path."""
    spec = importlib.util.spec_from_file_location("merge_checked", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def run_git(root: Path, *args: str) -> str:
    """Run one setup Git command with the fixture identity and return stdout."""
    environment = {**os.environ, **NO_IDENTITY_CONFIG, **SETUP_IDENTITY}
    result = subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=environment,
        timeout=GIT_TIMEOUT_SECONDS,
        check=True,
    )
    return result.stdout.strip()


def commit_file(root: Path, relative: str, content: str) -> str:
    """Write one file, commit it, and return the new commit ID."""
    (root / relative).write_text(content, encoding="utf-8")
    run_git(root, "add", relative)
    run_git(root, "commit", "--quiet", "-m", relative)
    return run_git(root, "rev-parse", "HEAD")


def identity_free_environment() -> dict:
    """Return the process environment without any Git identity source."""
    environment = {key: value for key, value in os.environ.items()
                   if key not in IDENTITY_VARIABLES}
    environment.update(NO_IDENTITY_CONFIG)
    return environment


class MergeStartFailureTest(unittest.TestCase):
    """A merge commit that Git refuses to create leaves the branch unchanged."""

    def test_missing_identity_refuses_merge(self) -> None:
        script = load_script()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            run_git(root, "init", "--quiet", f"--initial-branch={BASE_BRANCH}")
            run_git(root, "config", "user.useConfigOnly", "true")
            commit_file(root, "base.txt", "base\n")
            run_git(root, "switch", "--quiet", "-c", "feat/clean")
            clean_id = commit_file(root, "added.txt", "new\n")
            run_git(root, "switch", "--quiet", BASE_BRANCH)
            head_id = commit_file(root, "other.txt", "other\n")
            message_file = root / ".scratch" / "merge-message.txt"
            message_file.parent.mkdir()
            message_file.write_text("chore: merge the clean branch\n", encoding="utf-8")
            with mock.patch.dict(os.environ, identity_free_environment(), clear=True):
                code, message = script.merge_checked(root, clean_id, message_file)
            current = run_git(root, "rev-parse", f"refs/heads/{BASE_BRANCH}")
            added = (root / "added.txt").exists()
        self.assertEqual(code, FAILURE_EXIT_CODE, message)
        self.assertIn("commit-tree", message)
        self.assertFalse(added)
        self.assertEqual(current, head_id)


if __name__ == "__main__":
    unittest.main()
