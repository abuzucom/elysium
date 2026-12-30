#!/usr/bin/env python3
"""Both pin checkers verify 64-character pins through their own readers.

`main` in scripts/check_action_pins.py builds one reader for every workflow
file. `_pin_reader` in scripts/check_compliance_tree.py builds one reader for
a whole run. The tests bind the loopback stand-in URL into each checker's
reader class. Each checker then constructs its reader itself. No test here
hands a reader to a checker.
"""
import contextlib
import functools
import io
import os
import sys
import tempfile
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
SHA256_HEX_LENGTH = 64
VERIFIED_PIN = "a1" * (SHA256_HEX_LENGTH // 2)
# The SHA-256 repository holds no commit with this ID.
ABSENT_PIN = "b2" * (SHA256_HEX_LENGTH // 2)
ALGORITHM_PATH = f"/repos/{SHA256_REPOSITORY}/hash-algorithm"
COMMIT_PATH = f"/repos/{SHA256_REPOSITORY}/git/commits/{VERIFIED_PIN}"
SHA1_ALGORITHM_PATH = f"/repos/{SHA1_REPOSITORY}/hash-algorithm"
CLIENT_TIMEOUT_SECONDS = 2.0
WORKFLOW_PATH = ".github/workflows/x.yml"
EXIT_CLEAN = 0
EXIT_VIOLATION = 1


def step_workflow(reference: str) -> str:
    """Return workflow text with one step that uses the reference."""
    return f"jobs:\n  test:\n    steps:\n      - uses: {reference}\n"


class StandInFixture(unittest.TestCase):
    """Start the loopback stand-in with one SHA-256 and one SHA-1 repository."""

    def setUp(self):
        self.server = HashAlgorithmServer()
        self.addCleanup(self.server.stop)
        self.server.report(SHA256_REPOSITORY, "sha256")
        self.server.report(SHA1_REPOSITORY, "sha1")
        self.server.report_commit(SHA256_REPOSITORY, VERIFIED_PIN)

    def bind_reader(self, module: object, **options) -> None:
        """Bind the stand-in URL into the reader class of one module.

        The checker under test still calls the class with no argument.
        """
        reader_class = functools.partial(
            module.HashAlgorithmReader, api_url=self.server.url, token="",
            timeout_seconds=CLIENT_TIMEOUT_SECONDS, **options)
        patcher = patch.object(module, "HashAlgorithmReader", reader_class)
        patcher.start()
        self.addCleanup(patcher.stop)

    def request_paths(self) -> list:
        """Return the recorded request paths in arrival order."""
        return [path for path, _authorization in self.server.requests]


class ActionPinMainTest(StandInFixture):
    """`main` in scripts/check_action_pins.py checks a workflow directory."""

    def setUp(self):
        super().setUp()
        self.bind_reader(check_action_pins)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.workflows = Path(directory.name) / ".github" / "workflows"
        self.workflows.mkdir(parents=True)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(directory.name)

    def write_workflow(self, name: str, reference: str) -> None:
        """Write one workflow file with one step that uses the reference."""
        (self.workflows / name).write_text(step_workflow(reference), encoding="utf-8")

    def run_main(self) -> tuple:
        """Return the exit status and the error output of one checker run."""
        output = io.StringIO()
        with contextlib.redirect_stderr(output):
            status = check_action_pins.main()
        return status, output.getvalue()

    def test_verified_pin_passes(self):
        self.write_workflow("a.yml", f"{SHA256_REPOSITORY}@{VERIFIED_PIN}")
        self.assertEqual(self.run_main(), (EXIT_CLEAN, ""))
        self.assertEqual(self.request_paths(), [ALGORITHM_PATH, COMMIT_PATH])

    def test_absent_commit_fails_run(self):
        self.write_workflow("a.yml", f"{SHA256_REPOSITORY}@{ABSENT_PIN}")
        status, errors = self.run_main()
        self.assertEqual(status, EXIT_VIOLATION)
        self.assertIn("a.yml", errors)
        self.assertIn("GitHub answered 404 for commit", errors)

    def test_files_share_one_reader(self):
        self.write_workflow("a.yml", f"{SHA256_REPOSITORY}@{VERIFIED_PIN}")
        self.write_workflow("b.yml", f"{SHA256_REPOSITORY}@{VERIFIED_PIN}")
        self.assertEqual(self.run_main(), (EXIT_CLEAN, ""))
        self.assertEqual(self.request_paths(), [ALGORITHM_PATH, COMMIT_PATH])

    def test_repositories_keep_separate_answers(self):
        self.write_workflow("a.yml", f"{SHA256_REPOSITORY}@{VERIFIED_PIN}")
        self.write_workflow("b.yml", f"{SHA1_REPOSITORY}@{VERIFIED_PIN}")
        status, errors = self.run_main()
        self.assertEqual(status, EXIT_VIOLATION)
        self.assertEqual(len(errors.splitlines()), 1)
        self.assertIn("b.yml", errors)
        self.assertIn(f"GitHub reports sha1 for {SHA1_REPOSITORY}", errors)
        self.assertEqual(
            self.request_paths(), [ALGORITHM_PATH, COMMIT_PATH, SHA1_ALGORITHM_PATH])


class TrustedReaderTest(StandInFixture):
    """scripts/check_compliance_tree.py builds its reader through `_pin_reader`."""

    def bind_trusted_reader(self, **options) -> None:
        """Bind the stand-in into the trusted module copy and drop any cached reader."""
        self.bind_reader(check_compliance_tree._pin_module(), **options)
        check_compliance_tree._pin_reader.cache_clear()
        self.addCleanup(check_compliance_tree._pin_reader.cache_clear)

    def violations(self, reference: str) -> list:
        """Return the trusted checker findings for one `uses:` reference."""
        document = {"jobs": {"test": {"steps": [{"uses": reference}]}}}
        return check_compliance_tree._action_violations(document, WORKFLOW_PATH)

    def test_verified_pin_passes(self):
        self.bind_trusted_reader()
        self.assertEqual(self.violations(f"{SHA256_REPOSITORY}@{VERIFIED_PIN}"), [])
        self.assertEqual(self.request_paths(), [ALGORITHM_PATH, COMMIT_PATH])

    def test_sha1_repository_fails(self):
        self.bind_trusted_reader()
        found = self.violations(f"{SHA1_REPOSITORY}@{VERIFIED_PIN}")
        self.assertEqual(len(found), 1)
        self.assertIn(f"GitHub reports sha1 for {SHA1_REPOSITORY}", found[0])

    def test_run_shares_one_reader(self):
        self.bind_trusted_reader()
        for _attempt in range(2):
            self.assertEqual(self.violations(f"{SHA256_REPOSITORY}@{VERIFIED_PIN}"), [])
        self.assertEqual(self.request_paths(), [ALGORITHM_PATH, COMMIT_PATH])

    def test_run_honors_request_bound(self):
        self.bind_trusted_reader(max_requests=1)
        found = self.violations(f"{SHA256_REPOSITORY}@{VERIFIED_PIN}")
        self.assertEqual(len(found), 1)
        self.assertIn("limit of 1 requests", found[0])
        self.assertEqual(self.request_paths(), [ALGORITHM_PATH])

    def test_manifest_target_uses_reader(self):
        self.bind_trusted_reader()
        target = f"{SHA256_REPOSITORY}/.github/workflows/build.yml@{VERIFIED_PIN}"
        allowed, _local_digests = check_compliance_tree._parse_reusable_workflows(
            WORKFLOW_PATH, [target])
        self.assertEqual(allowed, frozenset((target,)))
        self.assertEqual(self.request_paths(), [ALGORITHM_PATH, COMMIT_PATH])


if __name__ == "__main__":
    unittest.main()
