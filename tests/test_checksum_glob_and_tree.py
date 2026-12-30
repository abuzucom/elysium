#!/usr/bin/env python3
"""Checksum and comparison calls never reach outside files through globs or nested links.

The shell expands a glob after the gate judges the command, so a glob
operand keeps the opaque denial. A directory operand lets diff read every
entry below it, so the gate walks that tree before the command runs.
"""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.test_command_execution_gate import _load_gate_module
from tests.test_enforce_branch_name import REPO_ROOT
from tests.test_gate_hardening import CAN_SYMLINK

PROJECT_DIR = str(REPO_ROOT)
UNMATCHED = ("", "")
# Each fixture tree holds two entries, so a cap of one is exceeded.
SMALL_ENTRY_CAP = 1

GLOB_COMMANDS = (
    "sha256sum *",
    "sha256sum README.m?",
    "sha256sum [R]EADME.md",
    "md5sum hooks/*.py",
    "diff * README.md",
    "cmp README.md CHANGELOG.m?",
    "openssl dgst -sha256 *.md",
    "Get-FileHash -Path *",
    "Get-FileHash -LiteralPath README.m?",
    "certutil -hashfile *",
    "sha256sum -c SHA256SUMS*",
)


class ChecksumGateTestBase(unittest.TestCase):
    """Load the gate once and classify commands as an untrusted project."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.gate = _load_gate_module()

    def decide(self, command: str, project_dir: str = PROJECT_DIR) -> tuple:
        """Return the untrusted gate decision for one command."""
        with patch.object(self.gate, "_trusted_project", return_value=False):
            return self.gate.workflow_decision(command, project_dir)


class ChecksumGlobOperandTest(ChecksumGateTestBase):
    """A glob operand keeps the opaque denial."""

    def test_glob_operands_unmatched(self) -> None:
        for command in GLOB_COMMANDS:
            with self.subTest(command=command):
                self.assertEqual(self.decide(command), UNMATCHED)

    def test_glob_operands_not_read_only(self) -> None:
        for command in GLOB_COMMANDS:
            with self.subTest(command=command):
                self.assertFalse(self.gate.read_only_workflow(command, PROJECT_DIR))


class CompareTreeTest(ChecksumGateTestBase):
    """A directory operand allows only a tree of repository files and folders."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name).resolve()
        self.root = base / "project"
        self.outside = base / "outside.txt"
        self.outside.write_bytes(b"outside\n")
        for name in ("left", "right"):
            nested = self.root / name / "nested"
            nested.mkdir(parents=True)
            (nested / "same.txt").write_bytes(b"same\n")

    def compare(self, command: str = "diff -r left right") -> tuple:
        """Return the gate decision for one command in the temporary project."""
        return self.decide(command, str(self.root))

    def test_plain_trees_allowed(self) -> None:
        self.assertEqual(self.compare(), ("allow", ""))

    def test_repository_tree_allowed(self) -> None:
        self.assertEqual(self.decide("diff -r hooks scripts"), ("allow", ""))

    @unittest.skipUnless(CAN_SYMLINK, "symlinks need privileges on this platform")
    def test_nested_outside_link_asks(self) -> None:
        (self.root / "left" / "nested" / "leak.txt").symlink_to(self.outside)
        self.assertEqual(self.compare()[0], "ask")

    @unittest.skipUnless(CAN_SYMLINK, "symlinks need privileges on this platform")
    def test_top_level_outside_link_asks(self) -> None:
        (self.root / "left" / "leak.txt").symlink_to(self.outside)
        self.assertEqual(self.compare("diff left right")[0], "ask")

    @unittest.skipUnless(CAN_SYMLINK, "symlinks need privileges on this platform")
    def test_linked_folder_asks(self) -> None:
        (self.root / "left" / "linked").symlink_to(self.root / "right", target_is_directory=True)
        self.assertEqual(self.compare()[0], "ask")

    @unittest.skipUnless(CAN_SYMLINK, "symlinks need privileges on this platform")
    def test_inside_file_link_allowed(self) -> None:
        target = self.root / "right" / "nested" / "same.txt"
        (self.root / "left" / "nested" / "alias.txt").symlink_to(target)
        self.assertEqual(self.compare(), ("allow", ""))

    @unittest.skipUnless(hasattr(os, "mkfifo"), "FIFOs need a POSIX platform")
    def test_nested_fifo_asks(self) -> None:
        os.mkfifo(self.root / "left" / "nested" / "pipe")
        self.assertEqual(self.compare()[0], "ask")

    @unittest.skipUnless(CAN_SYMLINK, "symlinks need privileges on this platform")
    def test_checksum_folder_link_asks(self) -> None:
        (self.root / "left" / "nested" / "leak.txt").symlink_to(self.outside)
        self.assertEqual(self.compare("sha256sum left")[0], "ask")

    @unittest.skipUnless(CAN_SYMLINK, "symlinks need privileges on this platform")
    def test_broken_nested_link_asks(self) -> None:
        (self.root / "left" / "nested" / "broken").symlink_to(self.root / "missing.txt")
        self.assertEqual(self.compare()[0], "ask")

    @unittest.skipIf(not hasattr(os, "geteuid") or os.geteuid() == 0,
                     "folder permissions bind only an ordinary POSIX user")
    def test_unreadable_folder_unmatched(self) -> None:
        nested = self.root / "left" / "nested"
        nested.chmod(0)
        self.addCleanup(nested.chmod, 0o755)
        self.assertEqual(self.compare(), UNMATCHED)

    def test_oversized_tree_unmatched(self) -> None:
        with patch.object(self.gate, "MAX_COMPARED_TREE_ENTRIES", SMALL_ENTRY_CAP):
            self.assertEqual(self.compare(), UNMATCHED)


if __name__ == "__main__":
    unittest.main()
