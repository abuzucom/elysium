#!/usr/bin/env python3
"""Cover checksum gate branches that hook coverage reports as unreached.

The tests reach each branch with real files in a temporary project:
- _checksum_path_verdict asks when stat fails for a reason other than a missing name
- _read_checksum_manifest refuses an escaping name, a failed lstat, and a swapped file
- _tag_line_name refuses a line without an opener, an algorithm, or a plain algorithm name
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.test_command_execution_gate import _load_gate_module

FILE_AS_DIRECTORY = "README.md/inner"
ESCAPING_NAME = "../outside.txt"
HEX_DIGEST = "abcd1234"
ON_WINDOWS = sys.platform == "win32"


class ChecksumBranchTestBase(unittest.TestCase):
    """Load the gate and build a temporary project with two regular files."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.gate = _load_gate_module()

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        # Byte writes keep LF on Windows, where text mode writes CRLF.
        (self.root / "README.md").write_bytes(b"readme\n")
        (self.root / "OTHER.md").write_bytes(b"other\n")


@unittest.skipIf(ON_WINDOWS, "Windows reports a file used as a folder as a missing path")
class ChecksumStatFailureTest(ChecksumBranchTestBase):
    """A path through a regular file fails stat with NotADirectoryError."""

    def test_file_as_folder_asks(self) -> None:
        verdict = self.gate._checksum_path_verdict(str(self.root), FILE_AS_DIRECTORY)
        self.assertEqual(verdict, self.gate.ASK)

    def test_file_as_folder_command_asks(self) -> None:
        with patch.object(self.gate, "_trusted_project", return_value=False):
            decision, _reason = self.gate.workflow_decision(
                f"sha256sum {FILE_AS_DIRECTORY}", str(self.root))
        self.assertEqual(decision, "ask")

    def test_manifest_lstat_failure_refused(self) -> None:
        content = self.gate._read_checksum_manifest(str(self.root), FILE_AS_DIRECTORY)
        self.assertIsNone(content)


class ChecksumManifestReadTest(ChecksumBranchTestBase):
    """The manifest reader returns None for a name it cannot bind to one regular file."""

    def test_escaping_manifest_refused(self) -> None:
        content = self.gate._read_checksum_manifest(str(self.root), ESCAPING_NAME)
        self.assertIsNone(content)

    def test_swapped_manifest_refused(self) -> None:
        # The lstat result names another file, as a swap between lstat and open would.
        other_details = os.lstat(self.root / "OTHER.md")
        with patch.object(self.gate.os, "lstat", return_value=other_details):
            content = self.gate._read_checksum_manifest(str(self.root), "README.md")
        self.assertIsNone(content)

    def test_directory_manifest_refused(self) -> None:
        (self.root / "folder").mkdir()
        content = self.gate._read_checksum_manifest(str(self.root), "folder")
        self.assertIsNone(content)

    def test_directory_manifest_command_unmatched(self) -> None:
        (self.root / "folder").mkdir()
        with patch.object(self.gate, "_trusted_project", return_value=False):
            verdict = self.gate.workflow_decision("sha256sum -c folder", str(self.root))
        self.assertEqual(verdict, ("", ""))

    def test_regular_manifest_read(self) -> None:
        content = self.gate._read_checksum_manifest(str(self.root), "README.md")
        self.assertEqual(content, b"readme\n")


class TagLineNameTest(unittest.TestCase):
    """The BSD tag parser refuses lines that do not match the tag shape."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.gate = _load_gate_module()

    def test_line_without_opener_refused(self) -> None:
        self.assertIsNone(self.gate._tag_line_name(f"SHA256x) = {HEX_DIGEST}"))

    def test_line_without_algorithm_refused(self) -> None:
        self.assertIsNone(self.gate._tag_line_name(f" (README.md) = {HEX_DIGEST}"))

    def test_symbol_algorithm_refused(self) -> None:
        self.assertIsNone(self.gate._tag_line_name(f"SHA$256 (README.md) = {HEX_DIGEST}"))

    def test_valid_tag_line_named(self) -> None:
        self.assertEqual(self.gate._tag_line_name(f"SHA256 (README.md) = {HEX_DIGEST}"),
                         "README.md")


if __name__ == "__main__":
    unittest.main()
