#!/usr/bin/env python3
"""Checksum calls reject brace operands, one-sided comparisons, and unbounded tree walks.

Bash expands braces after the gate judges the literal operand. cmp reads
standard input for an omitted second file. The folder walk runs once per
distinct folder against one entry budget for the whole command.
"""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.test_command_execution_gate import _load_gate_module
from tests.test_enforce_branch_name import REPO_ROOT

PROJECT_DIR = str(REPO_ROOT)
UNMATCHED = ("", "")
DIGEST = "0" * 64
MANIFEST_NAME = "SHA256SUMS"
REPEATED_ENTRIES = 5
# Each fixture tree holds two entries. Two trees exceed three, and one does not.
SHARED_ENTRY_CAP = 3

BRACE_COMMANDS = (
    "sha256sum {/etc/passwd,README.md}",
    "sha256sum {../../secret,README.md}",
    "sha256sum README.{md,txt}",
    "diff {README.md,CHANGELOG.md}",
    "md5sum README.md}",
    "Get-FileHash -Path {README.md}",
)
OPERAND_COUNT_COMMANDS = (
    "cmp README.md",
    "diff README.md",
    "diff -u README.md",
    "cmp README.md CHANGELOG.md AGENTS.md",
    "cmp README.md CHANGELOG.md 10 20",
    "diff -u README.md CHANGELOG.md AGENTS.md",
)
TWO_OPERAND_COMMANDS = (
    "cmp README.md CHANGELOG.md",
    "diff README.md CHANGELOG.md",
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


class BraceOperandTest(ChecksumGateTestBase):
    """A brace operand keeps the opaque denial."""

    def test_brace_operands_unmatched(self) -> None:
        for command in BRACE_COMMANDS:
            with self.subTest(command=command):
                self.assertEqual(self.decide(command), UNMATCHED)


class ComparisonOperandCountTest(ChecksumGateTestBase):
    """cmp and diff pass only with exactly two file operands."""

    def test_other_counts_unmatched(self) -> None:
        for command in OPERAND_COUNT_COMMANDS:
            with self.subTest(command=command):
                self.assertEqual(self.decide(command), UNMATCHED)

    def test_two_operands_allowed(self) -> None:
        for command in TWO_OPERAND_COMMANDS:
            with self.subTest(command=command):
                self.assertEqual(self.decide(command), ("allow", ""))


class TreeWalkBudgetTest(ChecksumGateTestBase):
    """Distinct folders are walked once against one budget per command."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        for name in ("left", "right"):
            nested = self.root / name / "nested"
            nested.mkdir(parents=True)
            (nested / "same.txt").write_bytes(b"same\n")

    def walk_count(self, command: str) -> tuple:
        """Return the decision and the number of folder walks for one command."""
        with patch.object(self.gate, "_tree_entries", wraps=self.gate._tree_entries) as walker:
            decision = self.decide(command, str(self.root))
        return decision, walker.call_count

    def test_shared_budget_exceeded_unmatched(self) -> None:
        with patch.object(self.gate, "MAX_COMPARED_TREE_ENTRIES", SHARED_ENTRY_CAP):
            self.assertEqual(self.decide("diff -r left right", str(self.root)), UNMATCHED)

    def test_single_tree_within_budget(self) -> None:
        with patch.object(self.gate, "MAX_COMPARED_TREE_ENTRIES", SHARED_ENTRY_CAP):
            self.assertEqual(self.decide("sha256sum left", str(self.root)), ("allow", ""))

    def test_repeated_manifest_folder_walked_once(self) -> None:
        lines = "".join(f"{DIGEST}  left\n" for _ in range(REPEATED_ENTRIES))
        (self.root / MANIFEST_NAME).write_bytes(lines.encode("ascii"))
        decision, walks = self.walk_count(f"sha256sum -c {MANIFEST_NAME}")
        self.assertEqual((decision, walks), (("allow", ""), 1))

    def test_same_folder_spellings_walked_once(self) -> None:
        decision, walks = self.walk_count("diff -r left ./left")
        self.assertEqual((decision, walks), (("allow", ""), 1))


if __name__ == "__main__":
    unittest.main()
