#!/usr/bin/env python3
"""A 64-character action pin passes only for a SHA-256 repository.

Both pin checkers ask the hash algorithm endpoint about each 64-character
pin. A SHA-1 answer or a failed lookup fails the pin. A 40-character pin
sends no request. The tests run the real checkers against a loopback
stand-in for the endpoint.
"""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

try:
    from tests.hash_algorithm_server import HashAlgorithmServer
except ImportError:
    from hash_algorithm_server import HashAlgorithmServer

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import check_action_pins
import check_compliance_tree

SHA256_REPOSITORY = "example-owner/sha256-action"
SHA1_REPOSITORY = "example-owner/sha1-action"
ABSENT_REPOSITORY = "example-owner/absent-action"
SHA1_HEX_LENGTH = 40
SHA256_HEX_LENGTH = 64
SHA1_PIN = "a1" * (SHA1_HEX_LENGTH // 2)
SHA256_PIN = "a1" * (SHA256_HEX_LENGTH // 2)
# The SHA-256 repository holds no commit with this ID. A branch or a tag
# with a 64-character name gets the same 404 answer.
ABSENT_SHA256_PIN = "b2" * (SHA256_HEX_LENGTH // 2)
WORKFLOW_PATH = ".github/workflows/x.yml"
CLIENT_TIMEOUT_SECONDS = 2.0


def step_workflow(reference: str) -> str:
    """Return workflow text with one step that uses the reference."""
    return f"jobs:\n  test:\n    steps:\n      - uses: {reference}\n"


class PinFixture(unittest.TestCase):
    """Start the loopback stand-in and build a reader for it."""

    def setUp(self):
        self.server = HashAlgorithmServer()
        self.addCleanup(self.server.stop)
        self.server.report(SHA256_REPOSITORY, "sha256")
        self.server.report(SHA1_REPOSITORY, "sha1")
        self.server.report_commit(SHA256_REPOSITORY, SHA256_PIN)

    def build_reader(self, reader_class: type) -> object:
        """Return a reader bound to the stand-in.

        Each checker loads its own copy of the reader module. A checker
        catches the error class of that copy. The reader must come from the
        same copy.
        """
        return reader_class(
            api_url=self.server.url, token="", timeout_seconds=CLIENT_TIMEOUT_SECONDS)


class ActionPinCheckerTest(PinFixture):
    """scripts/check_action_pins.py verifies each 64-character pin."""

    def setUp(self):
        super().setUp()
        self.reader = self.build_reader(check_action_pins.HashAlgorithmReader)

    def violations(self, reference: str) -> list:
        """Return the checker findings for one `uses:` reference."""
        return check_action_pins.find_violations(
            step_workflow(reference), WORKFLOW_PATH, self.reader)

    def test_sha256_repository_pin_passes(self):
        self.assertEqual(self.violations(f"{SHA256_REPOSITORY}@{SHA256_PIN}"), [])

    def test_reusable_workflow_pin_passes(self):
        reference = f"{SHA256_REPOSITORY}/.github/workflows/build.yml@{SHA256_PIN}"
        self.assertEqual(self.violations(reference), [])

    def test_sha1_repository_pin_fails(self):
        found = self.violations(f"{SHA1_REPOSITORY}@{SHA256_PIN}")
        self.assertEqual(len(found), 1)
        self.assertIn("GitHub reports sha1", found[0])

    def test_failed_lookup_fails_pin(self):
        found = self.violations(f"{ABSENT_REPOSITORY}@{SHA256_PIN}")
        self.assertEqual(len(found), 1)
        self.assertIn("GitHub did not verify", found[0])

    def test_absent_commit_fails_pin(self):
        found = self.violations(f"{SHA256_REPOSITORY}@{ABSENT_SHA256_PIN}")
        self.assertEqual(len(found), 1)
        self.assertIn("GitHub answered 404 for commit", found[0])

    def test_short_pin_sends_no_request(self):
        self.assertEqual(self.violations(f"{SHA1_REPOSITORY}@{SHA1_PIN}"), [])
        self.assertEqual(self.server.requests, [])

    def test_container_digest_sends_no_request(self):
        self.assertEqual(self.violations(f"docker://alpine@sha256:{SHA256_PIN}"), [])
        self.assertEqual(self.server.requests, [])


class ComplianceTreePinTest(PinFixture):
    """scripts/check_compliance_tree.py verifies each 64-character pin."""

    def setUp(self):
        super().setUp()
        self.reader = self.build_reader(
            check_compliance_tree._pin_module().HashAlgorithmReader)

    def violations(self, reference: str) -> list:
        """Return the trusted checker findings for one `uses:` reference."""
        document = {"jobs": {"test": {"steps": [{"uses": reference}]}}}
        with patch.object(check_compliance_tree, "_pin_reader", return_value=self.reader):
            return check_compliance_tree._action_violations(document, WORKFLOW_PATH)

    def parse_remote_target(self, target: str) -> tuple:
        """Parse one remote reusable workflow target of the exemptions manifest."""
        with patch.object(check_compliance_tree, "_pin_reader", return_value=self.reader):
            return check_compliance_tree._parse_reusable_workflows(WORKFLOW_PATH, [target])

    def test_sha256_repository_pin_passes(self):
        self.assertEqual(self.violations(f"{SHA256_REPOSITORY}@{SHA256_PIN}"), [])

    def test_sha1_repository_pin_fails(self):
        found = self.violations(f"{SHA1_REPOSITORY}@{SHA256_PIN}")
        self.assertEqual(len(found), 1)
        self.assertIn("GitHub reports sha1", found[0])

    def test_failed_lookup_fails_pin(self):
        found = self.violations(f"{ABSENT_REPOSITORY}@{SHA256_PIN}")
        self.assertEqual(len(found), 1)
        self.assertIn("GitHub did not verify", found[0])

    def test_short_pin_sends_no_request(self):
        self.assertEqual(self.violations(f"{SHA1_REPOSITORY}@{SHA1_PIN}"), [])
        self.assertEqual(self.server.requests, [])

    def test_absent_commit_fails_pin(self):
        found = self.violations(f"{SHA256_REPOSITORY}@{ABSENT_SHA256_PIN}")
        self.assertEqual(len(found), 1)
        self.assertIn("GitHub answered 404 for commit", found[0])

    def test_manifest_absent_commit_fails(self):
        target = f"{SHA256_REPOSITORY}/.github/workflows/build.yml@{ABSENT_SHA256_PIN}"
        with self.assertRaisesRegex(RuntimeError, "GitHub answered 404 for commit"):
            self.parse_remote_target(target)

    def test_unpinned_reference_still_fails(self):
        found = self.violations(f"{SHA256_REPOSITORY}@v4")
        self.assertEqual(len(found), 1)
        self.assertIn("must use a full commit SHA", found[0])
        self.assertEqual(self.server.requests, [])

    def test_manifest_target_passes_for_sha256(self):
        target = f"{SHA256_REPOSITORY}/.github/workflows/build.yml@{SHA256_PIN}"
        allowed, local_digests = self.parse_remote_target(target)
        self.assertEqual(allowed, frozenset((target,)))
        self.assertEqual(local_digests, ())

    def test_manifest_target_fails_for_sha1(self):
        target = f"{SHA1_REPOSITORY}/.github/workflows/build.yml@{SHA256_PIN}"
        with self.assertRaisesRegex(RuntimeError, "GitHub reports sha1"):
            self.parse_remote_target(target)

    def test_manifest_short_pin_sends_nothing(self):
        target = f"{SHA1_REPOSITORY}/.github/workflows/build.yml@{SHA1_PIN}"
        allowed, _local_digests = self.parse_remote_target(target)
        self.assertEqual(allowed, frozenset((target,)))
        self.assertEqual(self.server.requests, [])


if __name__ == "__main__":
    unittest.main()
