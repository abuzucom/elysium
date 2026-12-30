#!/usr/bin/env python3
"""The digest backfill reads history in a SHA-1 or a SHA-256 repository.

`find_version_revisions` maps each changelog version to a commit. The tests
build real repositories in both object formats. A synthetic revision string
would skip the Git history read.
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
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import sync

SHA1_HEX_LENGTH = 40
SHA256_HEX_LENGTH = 64
DEFAULT_HASH_VARIABLE = "GIT_DEFAULT_HASH"
FIRST_VERSION = "1.0.0"
SECOND_VERSION = "1.1.0"
IDENTITY = (
    "-c", "user.name=Test",
    "-c", "user.email=1+test@users.noreply.github.com",
)


class VersionHistoryFixture(unittest.TestCase):
    """Build a throwaway repository with two changelog versions."""

    object_format = "sha1"
    id_length = SHA1_HEX_LENGTH

    def setUp(self):
        self.tmp = RetryingTemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name)
        self._git("init", "-q", "-b", "main", f"--object-format={self.object_format}")
        self.assertEqual(self._git("rev-parse", "--show-object-format"), self.object_format)
        self.first = self._commit_version(FIRST_VERSION)
        self.second = self._commit_version(SECOND_VERSION)

    def _git(self, *arguments: str) -> str:
        """Return the output of one Git command in the fixture repository."""
        environment = {name: value for name, value in os.environ.items()
                       if name != DEFAULT_HASH_VARIABLE}
        result = subprocess.run(
            ["git", *IDENTITY, *arguments], cwd=self.repo, env=environment,
            capture_output=True, text=True, check=True,
        )
        return result.stdout.strip()

    def _commit_version(self, version: str) -> str:
        """Commit a changelog that names one version and return the commit ID."""
        changelog = self.repo / sync.CHANGELOG
        changelog.write_text(f"# Changelog\n\n## [{version}] (2026-01-01)\n", encoding="utf-8")
        self._git("add", "--", sync.CHANGELOG)
        self._git("commit", "-q", "-m", f"docs: record {version}")
        return self._git("rev-parse", "HEAD")


class VersionHistoryChecks:
    """History checks that run once for each object format."""

    def test_each_version_maps_to_commit(self):
        self.assertEqual(len(self.second), self.id_length)
        self.assertEqual(
            sync.find_version_revisions(self.repo),
            {SECOND_VERSION: self.second, FIRST_VERSION: self.first})


class Sha256VersionHistoryTest(VersionHistoryChecks, VersionHistoryFixture):
    """The backfill maps versions to 64-character commit IDs."""

    object_format = "sha256"
    id_length = SHA256_HEX_LENGTH


class Sha1VersionHistoryTest(VersionHistoryChecks, VersionHistoryFixture):
    """The backfill still maps versions to 40-character commit IDs."""

    object_format = "sha1"
    id_length = SHA1_HEX_LENGTH


class RevisionPatternTest(unittest.TestCase):
    """The revision pattern accepts only a full lowercase object ID."""

    def test_full_object_ids_pass(self):
        for length in (SHA1_HEX_LENGTH, SHA256_HEX_LENGTH):
            with self.subTest(length=length):
                self.assertTrue(sync.REVISION_PATTERN.match("a1" * (length // 2)))

    def test_other_shapes_fail(self):
        rejected = (
            "a" * (SHA1_HEX_LENGTH - 1), "a" * (SHA1_HEX_LENGTH + 1),
            "a" * (SHA256_HEX_LENGTH - 1), "a" * (SHA256_HEX_LENGTH + 1),
            "A" * SHA256_HEX_LENGTH, "g" * SHA256_HEX_LENGTH, "",
        )
        for value in rejected:
            with self.subTest(value=value):
                self.assertFalse(sync.REVISION_PATTERN.match(value))


if __name__ == "__main__":
    unittest.main()
