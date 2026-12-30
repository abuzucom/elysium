#!/usr/bin/env python3
"""The conflict marker tree mode reads a commit in either object format.

scripts/merge_checked.py runs the tree mode on every checked merge. The
tests run the real command against throwaway repositories. A synthetic
object ID would skip the scratch store that the tree mode builds.
"""
import os
import subprocess
import sys
import unittest
from pathlib import Path

try:
    from tests.retrying_temp_directory import RetryingTemporaryDirectory
except ImportError:
    from retrying_temp_directory import RetryingTemporaryDirectory

REPO_ROOT = Path(__file__).resolve().parent.parent
CHECKER_PATH = REPO_ROOT / "scripts" / "check_conflict_markers.py"
SHA1_HEX_LENGTH = 40
SHA256_HEX_LENGTH = 64
DEFAULT_HASH_VARIABLE = "GIT_DEFAULT_HASH"
CONFLICT_BLOCK = "<<<<<<< ours\nleft\n=======\nright\n>>>>>>> theirs\n"
IDENTITY = (
    "-c", "user.name=Test",
    "-c", "user.email=1+test@users.noreply.github.com",
)


class TreeModeFixture(unittest.TestCase):
    """Build a throwaway repository in one object format."""

    object_format = "sha1"
    other_format = "sha256"
    id_length = SHA1_HEX_LENGTH

    def setUp(self):
        self.tmp = RetryingTemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name)
        self._git("init", "-q", "-b", "main", f"--object-format={self.object_format}")
        self.assertEqual(self._git("rev-parse", "--show-object-format"), self.object_format)

    def _git(self, *arguments: str) -> str:
        """Return the output of one Git command in the fixture repository."""
        environment = {name: value for name, value in os.environ.items()
                       if name != DEFAULT_HASH_VARIABLE}
        result = subprocess.run(
            ["git", *IDENTITY, *arguments], cwd=self.repo, env=environment,
            capture_output=True, text=True, check=True,
        )
        return result.stdout.strip()

    def _commit(self, name: str, content: str) -> str:
        """Commit one file and return the new commit ID."""
        (self.repo / name).write_text(content, encoding="utf-8")
        self._git("add", "--", name)
        self._git("commit", "-q", "-m", "test: add tree")
        return self._git("rev-parse", "HEAD")

    def _run_tree_mode(self, commit: str, default_hash: str = "") -> subprocess.CompletedProcess:
        """Run the checker tree mode the way merge_checked.py runs it."""
        environment = {name: value for name, value in os.environ.items()
                       if name != DEFAULT_HASH_VARIABLE}
        if default_hash:
            environment[DEFAULT_HASH_VARIABLE] = default_hash
        return subprocess.run(
            [sys.executable, str(CHECKER_PATH), "--tree", commit, "--repo", str(self.repo)],
            cwd=self.repo, env=environment, capture_output=True, text=True, check=False,
        )


class TreeModeChecks:
    """Tree mode checks that run once for each object format."""

    def test_clean_tree_passes(self):
        commit = self._commit("notes.txt", "notes\n")
        self.assertEqual(len(commit), self.id_length)
        result = self._run_tree_mode(commit)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_conflict_block_is_reported(self):
        commit = self._commit("merged.txt", CONFLICT_BLOCK)
        result = self._run_tree_mode(commit)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("unresolved conflict block", result.stderr)

    def test_other_default_hash_passes(self):
        commit = self._commit("notes.txt", "notes\n")
        result = self._run_tree_mode(commit, default_hash=self.other_format)
        self.assertEqual(result.returncode, 0, result.stderr)


class Sha256TreeModeTest(TreeModeChecks, TreeModeFixture):
    """The tree mode scans a commit named by a 64-character object ID."""

    object_format = "sha256"
    other_format = "sha1"
    id_length = SHA256_HEX_LENGTH


class Sha1TreeModeTest(TreeModeChecks, TreeModeFixture):
    """The tree mode still scans a commit named by a 40-character object ID."""

    object_format = "sha1"
    other_format = "sha256"
    id_length = SHA1_HEX_LENGTH


if __name__ == "__main__":
    unittest.main()
