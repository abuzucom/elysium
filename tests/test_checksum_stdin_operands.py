#!/usr/bin/env python3
"""A checksum or comparison call that would read standard input keeps the opaque denial.

These programs read standard input when a call names no file or names `-`.
The gate cannot inspect that input, so the call stays unmatched.
"""
import unittest
from unittest.mock import patch

from tests.test_command_execution_gate import _load_gate_module
from tests.test_enforce_branch_name import REPO_ROOT

PROJECT_DIR = str(REPO_ROOT)
UNMATCHED = ("", "")

STDIN_COMMANDS = (
    "sha256sum",
    "sha256sum -",
    "sha256sum README.md -",
    "sha512sum --tag",
    "md5sum -",
    "b2sum",
    "shasum -a 256",
    "shasum -",
    "md5 -q",
    "cksum",
    "sum",
    "cmp README.md -",
    "diff -u README.md -",
    "openssl dgst -sha256",
    "openssl dgst -sha256 -",
)
FILE_COMMANDS = (
    "sha256sum README.md",
    "cmp -s README.md CHANGELOG.md",
    "openssl dgst -sha256 README.md",
)


class ChecksumStdinOperandTest(unittest.TestCase):
    """Classify checksum calls that name no file or name standard input."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.gate = _load_gate_module()

    def decide(self, command: str) -> tuple:
        """Return the untrusted gate decision for one command."""
        with patch.object(self.gate, "_trusted_project", return_value=False):
            return self.gate.workflow_decision(command, PROJECT_DIR)

    def test_stdin_reading_calls_unmatched(self) -> None:
        for command in STDIN_COMMANDS:
            with self.subTest(command=command):
                self.assertEqual(self.decide(command), UNMATCHED)

    def test_stdin_calls_not_read_only(self) -> None:
        for command in STDIN_COMMANDS:
            with self.subTest(command=command):
                self.assertFalse(self.gate.read_only_workflow(command, PROJECT_DIR))

    def test_file_operand_calls_allowed(self) -> None:
        for command in FILE_COMMANDS:
            with self.subTest(command=command):
                self.assertEqual(self.decide(command), ("allow", ""))


if __name__ == "__main__":
    unittest.main()
