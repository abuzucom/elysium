"""Behavioral tests for the merge attribute on the policy digest index."""
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.shard_guard_timeout import read_guard_timeout_seconds

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
DIGEST_INDEX = "policy-digests.json"
MERGE_CONFLICT_EXIT_CODE = 1
CONFLICT_MARKER = "<" * 7
GIT_TIMEOUT_SECONDS = read_guard_timeout_seconds()
ISOLATED_ENVIRONMENT = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "Test Author",
    "GIT_AUTHOR_EMAIL": "author@example.invalid",
    "GIT_COMMITTER_NAME": "Test Author",
    "GIT_COMMITTER_EMAIL": "author@example.invalid",
}


def run_git(root: Path, *args: str) -> subprocess.CompletedProcess:
    """Run one isolated Git command in a repository and return the result."""
    return subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env={**os.environ, **ISOLATED_ENVIRONMENT},
        timeout=GIT_TIMEOUT_SECONDS,
        check=False,
    )


def commit_index(root: Path, content: dict, message: str) -> None:
    """Write the digest index and commit it on the current branch."""
    index = root / DIGEST_INDEX
    index.write_text(json.dumps(content, indent=2) + "\n", encoding="utf-8")
    run_git(root, "add", DIGEST_INDEX)
    run_git(root, "commit", "--quiet", "-m", message)


class DigestIndexMergeAttributeTest(unittest.TestCase):
    """A digest index conflict keeps a parseable working copy."""

    def test_digest_index_declares_binary_merge(self) -> None:
        result = run_git(REPOSITORY_ROOT, "check-attr", "merge", "--", DIGEST_INDEX)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), f"{DIGEST_INDEX}: merge: binary")

    def test_conflicted_index_stays_parseable(self) -> None:
        attributes = (REPOSITORY_ROOT / ".gitattributes").read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            run_git(root, "init", "--quiet", "--initial-branch=feat/base")
            (root / ".gitattributes").write_text(attributes, encoding="utf-8")
            run_git(root, "add", ".gitattributes")
            commit_index(root, {"versions": {"1.0.0": "a"}}, "base")
            run_git(root, "switch", "--quiet", "-c", "feat/other")
            commit_index(root, {"versions": {"1.0.0": "b"}}, "other")
            run_git(root, "switch", "--quiet", "feat/base")
            commit_index(root, {"versions": {"1.0.0": "c"}}, "base edit")
            merge = run_git(root, "merge", "--no-edit", "feat/other")
            text = (root / DIGEST_INDEX).read_text(encoding="utf-8")
        self.assertEqual(merge.returncode, MERGE_CONFLICT_EXIT_CODE, merge.stdout)
        self.assertNotIn(CONFLICT_MARKER, text)
        self.assertEqual(json.loads(text), {"versions": {"1.0.0": "c"}})


if __name__ == "__main__":
    unittest.main()
