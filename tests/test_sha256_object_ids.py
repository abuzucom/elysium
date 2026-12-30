#!/usr/bin/env python3
"""Checkers accept SHA-256 object IDs alongside SHA-1 object IDs.

A SHA-256 repository names each object with 64 hexadecimal characters. The
range tests build real repositories in both object formats. A synthetic
revision string would skip the Git command.
"""
import io
import os
import subprocess
import sys
import unittest
from contextlib import redirect_stderr
from pathlib import Path

try:
    from tests.hash_algorithm_server import HashAlgorithmServer
    from tests.retrying_temp_directory import RetryingTemporaryDirectory
except ImportError:
    from hash_algorithm_server import HashAlgorithmServer
    from retrying_temp_directory import RetryingTemporaryDirectory

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import check_action_pins
import check_external_pr_refs
import check_test_first

SHA1_HEX_LENGTH = 40
SHA256_HEX_LENGTH = 64
MIN_REVISION_LENGTH = 7
# No Git object format produces a full ID of this length. An abbreviated
# SHA-256 ID can have it.
UNASSIGNED_HEX_LENGTH = 50
REVISION_BOUND_MESSAGE = "revision must contain 7 to 64 hexadecimal characters"
OWNER = "example-owner"
EXTERNAL_REPOSITORY = "other-owner/sample-repository"
PINNED_ACTION = "actions/checkout"
WORKFLOW_PREFIX = f"jobs:\n  test:\n    steps:\n      - uses: {PINNED_ACTION}@"
IDENTITY = (
    "-c", "user.name=Test",
    "-c", "user.email=1+test@users.noreply.github.com",
)


def run_test_first(base: str, head: str) -> tuple:
    """Return the exit status and error output for one revision range."""
    errors = io.StringIO()
    with redirect_stderr(errors):
        status = check_test_first.main(["--base", base, "--head", head])
    return status, errors.getvalue()


class RevisionRangeFixture(unittest.TestCase):
    """Build a throwaway repository in one object format."""

    object_format = "sha1"
    id_length = SHA1_HEX_LENGTH

    def setUp(self):
        self.tmp = RetryingTemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name)
        self._git("init", "-q", "-b", "main", f"--object-format={self.object_format}")
        self.assertEqual(self._git("rev-parse", "--show-object-format"), self.object_format)
        self.base = self._commit("docs: add notes", "README.md")
        original_directory = Path.cwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, original_directory)

    def _git(self, *arguments: str) -> str:
        """Return the output of one Git command in the fixture repository."""
        result = subprocess.run(
            ["git", *IDENTITY, *arguments],
            cwd=self.repo, capture_output=True, text=True, check=True,
        )
        return result.stdout.strip()

    def _commit(self, subject: str, *names: str) -> str:
        """Commit the named files and return the new commit ID."""
        for name in names:
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(name, encoding="utf-8")
        self._git("add", "--", *names)
        self._git("commit", "-q", "-m", subject)
        return self._git("rev-parse", "HEAD")


class RevisionRangeChecks:
    """Range checks that run once for each object format."""

    def test_tested_range_passes(self):
        head = self._commit("feat: add tool", "scripts/tool.py", "tests/test_tool.py")
        self.assertEqual(len(head), self.id_length)
        status, errors = run_test_first(self.base, head)
        self.assertEqual(status, 0, errors)

    def test_untested_range_fails(self):
        head = self._commit("feat: add tool", "scripts/tool.py")
        self.assertEqual(len(head), self.id_length)
        status, errors = run_test_first(self.base, head)
        self.assertEqual(status, 1)
        self.assertIn("executable changes require a behavioral test change", errors)

    def test_shortest_abbreviation_passes(self):
        head = self._commit("feat: add tool", "scripts/tool.py", "tests/test_tool.py")
        status, errors = run_test_first(
            self.base[:MIN_REVISION_LENGTH], head[:MIN_REVISION_LENGTH])
        self.assertEqual(status, 0, errors)


class Sha256RevisionRangeTest(RevisionRangeChecks, RevisionRangeFixture):
    """The test-first checker reads a range of 64-character commit IDs."""

    object_format = "sha256"
    id_length = SHA256_HEX_LENGTH

    def test_long_abbreviation_passes(self):
        head = self._commit("feat: add tool", "scripts/tool.py", "tests/test_tool.py")
        status, errors = run_test_first(
            self.base[:UNASSIGNED_HEX_LENGTH], head[:UNASSIGNED_HEX_LENGTH])
        self.assertEqual(status, 0, errors)


class Sha1RevisionRangeTest(RevisionRangeChecks, RevisionRangeFixture):
    """The test-first checker still reads a range of 40-character commit IDs."""

    object_format = "sha1"
    id_length = SHA1_HEX_LENGTH


class RevisionArgumentTest(unittest.TestCase):
    """The test-first checker bounds a hexadecimal revision argument."""

    def _assert_rejected(self, revision: str) -> None:
        """Assert the checker rejects one revision with the bound message."""
        status, errors = run_test_first(revision, revision)
        self.assertEqual(status, 1)
        self.assertEqual(errors, f"error: {REVISION_BOUND_MESSAGE}\n")

    def test_overlong_revision_fails(self):
        self._assert_rejected("a" * (SHA256_HEX_LENGTH + 1))

    def test_short_revision_fails(self):
        self._assert_rejected("a" * (MIN_REVISION_LENGTH - 1))

    def test_nonhexadecimal_revision_fails(self):
        self._assert_rejected("g" * SHA256_HEX_LENGTH)


class ExternalCommitReferenceTest(unittest.TestCase):
    """A 64-character commit reference to another owner is a finding."""

    def _findings(self, repository: str, length: int) -> list:
        """Return findings for one commit reference of the given length."""
        text = f"Ports {repository}@{'a1' * (length // 2)}{'a' * (length % 2)}."
        return check_external_pr_refs.find_external_references(text, OWNER, "body")

    def test_sha256_external_reference_blocks(self):
        findings = self._findings(EXTERNAL_REPOSITORY, SHA256_HEX_LENGTH)
        self.assertEqual(len(findings), 1)
        self.assertIn(EXTERNAL_REPOSITORY, findings[0])

    def test_sha1_external_reference_blocks(self):
        self.assertEqual(len(self._findings(EXTERNAL_REPOSITORY, SHA1_HEX_LENGTH)), 1)

    def test_abbreviated_sha256_reference_blocks(self):
        self.assertEqual(len(self._findings(EXTERNAL_REPOSITORY, UNASSIGNED_HEX_LENGTH)), 1)

    def test_shortest_reference_blocks(self):
        self.assertEqual(len(self._findings(EXTERNAL_REPOSITORY, MIN_REVISION_LENGTH)), 1)

    def test_sha256_same_owner_passes(self):
        self.assertEqual(self._findings(f"{OWNER}/agents", SHA256_HEX_LENGTH), [])

    def test_overlong_hex_reference_passes(self):
        self.assertEqual(self._findings(EXTERNAL_REPOSITORY, SHA256_HEX_LENGTH + 1), [])

    def test_short_hex_reference_passes(self):
        self.assertEqual(self._findings(EXTERNAL_REPOSITORY, MIN_REVISION_LENGTH - 1), [])


class Sha256ActionPinTest(unittest.TestCase):
    """An action pin names a full commit ID in either object format.

    A 64-character pin passes only when GitHub reports SHA-256 for its
    repository and holds a commit with that ID. A loopback stand-in gives
    both answers for the pinned action.
    """

    def setUp(self):
        self.server = HashAlgorithmServer()
        self.addCleanup(self.server.stop)
        self.server.report(PINNED_ACTION, "sha256")
        self.server.report_commit(PINNED_ACTION, "a" * SHA256_HEX_LENGTH)
        self.reader = check_action_pins.HashAlgorithmReader(
            api_url=self.server.url, token="")

    def _violations(self, length: int, character: str = "a") -> list:
        """Return pin violations for a revision of one repeated character."""
        return check_action_pins.find_violations(
            WORKFLOW_PREFIX + character * length, "x.yml", self.reader)

    def test_sha256_pin_passes(self):
        self.assertEqual(self._violations(SHA256_HEX_LENGTH), [])

    def test_unknown_sha256_pin_fails(self):
        self.assertEqual(len(self._violations(SHA256_HEX_LENGTH, "b")), 1)

    def test_sha1_pin_passes(self):
        self.assertEqual(self._violations(SHA1_HEX_LENGTH), [])

    def test_unassigned_length_pin_fails(self):
        self.assertEqual(len(self._violations(UNASSIGNED_HEX_LENGTH)), 1)

    def test_overlong_pin_fails(self):
        self.assertEqual(len(self._violations(SHA256_HEX_LENGTH + 1)), 1)

    def test_nonhexadecimal_pin_fails(self):
        self.assertEqual(len(self._violations(SHA256_HEX_LENGTH, "g")), 1)


if __name__ == "__main__":
    unittest.main()
