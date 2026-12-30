#!/usr/bin/env python3
"""The folder walk stops at its budget, linked folder operands ask, and rg braces ask.

A walk that lists a whole folder before the budget applies costs time in
proportion to the folder size. A folder operand that is a link gets the same
answer as a linked folder below an operand. Bash expands an rg brace operand
into words the gate never judged.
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
DIGEST = "0" * 64
MANIFEST_NAME = "SHA256SUMS"
LARGE_FOLDER_FILES = 50
SMALL_BUDGET = 3
# The walk may pull one entry past the budget before the budget check stops it.
MAX_PULLED_ENTRIES = SMALL_BUDGET + 1
SMALL_FOLDER_FILES = 20
DOUBLED_FOLDER_FILES = 40
REPEATED_COPIES = 1000
# One judgment and one bounded read each resolve the manifest name once.
MAX_MANIFEST_RESOLUTIONS = 2
REAL_SCANDIR = os.scandir
REAL_REALPATH = os.path.realpath

BRACE_SEARCHES = (
    "rg x {/etc/hosts,README.md}",
    "rg x {a,b}",
    "rg x {1..3}",
    "rg x README.{md,txt}",
    "rg x {a{2},b}",
)
PLAIN_SEARCHES = (
    "rg 'a{2}' README.md",
    "rg -n branch README.md",
)


class CountingScandir:
    """Wrap one `os.scandir` iterator and record every entry it yields."""

    def __init__(self, path, pulled: list) -> None:
        self.inner = REAL_SCANDIR(path)
        self.pulled = pulled

    def __enter__(self):
        return self

    def __exit__(self, *details) -> None:
        self.inner.close()

    def __iter__(self):
        return self

    def __next__(self):
        entry = next(self.inner)
        self.pulled.append(entry.name)
        return entry

    def close(self) -> None:
        """Close the wrapped iterator."""
        self.inner.close()


class GateTestBase(unittest.TestCase):
    """Load the gate once and classify commands in a temporary project."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.gate = _load_gate_module()

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()

    def decide(self, command: str, project_dir: str = "") -> tuple:
        """Return the untrusted gate decision for one command."""
        with patch.object(self.gate, "_trusted_project", return_value=False):
            return self.gate.workflow_decision(command, project_dir or str(self.root))

    def make_folder(self, name: str, count: int) -> Path:
        """Create one folder of `count` small files below the project."""
        folder = self.root / name
        folder.mkdir()
        for index in range(count):
            (folder / f"file{index}.txt").write_bytes(b"x\n")
        return folder

    def write_manifest(self, names: list) -> None:
        """Write a checksum manifest that lists each name once per entry."""
        lines = "".join(f"{DIGEST}  {name}\n" for name in names)
        (self.root / MANIFEST_NAME).write_bytes(lines.encode("ascii"))

    def realpath_count(self, command: str) -> int:
        """Return the number of `os.path.realpath` calls one decision makes."""
        with patch("os.path.realpath", wraps=REAL_REALPATH) as resolver:
            self.decide(command)
        return resolver.call_count


class BoundedWalkTest(GateTestBase):
    """The walk pulls entries one at a time and stops at the budget."""

    def test_walk_stops_near_budget(self) -> None:
        self.make_folder("large", LARGE_FOLDER_FILES)
        pulled = []
        with patch.object(self.gate, "MAX_COMPARED_TREE_ENTRIES", SMALL_BUDGET), \
                patch("os.scandir", side_effect=lambda path: CountingScandir(path, pulled)):
            decision = self.decide("sha256sum large")
        self.assertEqual(decision, UNMATCHED)
        self.assertLessEqual(len(pulled), MAX_PULLED_ENTRIES)

    def test_listing_failure_unmatched(self) -> None:
        self.make_folder("blocked", 1)
        denied = PermissionError("listing denied")
        with patch("os.scandir", side_effect=denied):
            self.assertEqual(self.decide("sha256sum blocked"), UNMATCHED)

    def test_entry_cost_stays_constant(self) -> None:
        self.make_folder("small", SMALL_FOLDER_FILES)
        self.make_folder("doubled", DOUBLED_FOLDER_FILES)
        small = self.realpath_count("sha256sum small")
        doubled = self.realpath_count("sha256sum doubled")
        self.assertEqual(small, doubled)


@unittest.skipUnless(CAN_SYMLINK, "symlinks need privileges on this platform")
class LinkedFolderOperandTest(GateTestBase):
    """A folder operand that is a link asks."""

    def setUp(self) -> None:
        super().setUp()
        self.make_folder("left", 1)
        self.make_folder("right", 1)
        (self.root / "link").symlink_to(self.root / "left", target_is_directory=True)

    def test_linked_operand_asks(self) -> None:
        self.assertEqual(self.decide("diff -r link right")[0], "ask")

    def test_trailing_separator_asks(self) -> None:
        self.assertEqual(self.decide("diff -r link/ right")[0], "ask")

    def test_manifest_linked_folder_asks(self) -> None:
        self.write_manifest(["link"])
        self.assertEqual(self.decide(f"sha256sum -c {MANIFEST_NAME}")[0], "ask")

    def test_plain_operand_allowed(self) -> None:
        self.assertEqual(self.decide("diff -r left right"), ("allow", ""))


class ManifestCostTest(GateTestBase):
    """Repeated manifest names and the manifest itself resolve a bounded number of times."""

    def setUp(self) -> None:
        super().setUp()
        (self.root / "same.txt").write_bytes(b"same\n")

    def test_repeated_names_cost_constant(self) -> None:
        self.write_manifest(["same.txt"])
        single = self.realpath_count(f"sha256sum -c {MANIFEST_NAME}")
        self.write_manifest(["same.txt"] * REPEATED_COPIES)
        repeated = self.realpath_count(f"sha256sum -c {MANIFEST_NAME}")
        self.assertEqual(single, repeated)

    def test_manifest_resolved_once(self) -> None:
        self.write_manifest(["same.txt"])
        with patch.object(self.gate.core, "resolved_under", wraps=self.gate.core.resolved_under) as resolver:
            decision = self.decide(f"sha256sum -c {MANIFEST_NAME}")
        named = [call for call in resolver.call_args_list if MANIFEST_NAME in call.args[1:]]
        self.assertEqual(decision, ("allow", ""))
        self.assertLessEqual(len(named), MAX_MANIFEST_RESOLUTIONS)


class SearchBraceTest(GateTestBase):
    """An rg operand that Bash can expand asks."""

    def test_brace_searches_ask(self) -> None:
        for command in BRACE_SEARCHES:
            with self.subTest(command=command):
                self.assertEqual(self.decide(command, PROJECT_DIR)[0], "ask")

    def test_plain_searches_allowed(self) -> None:
        for command in PLAIN_SEARCHES:
            with self.subTest(command=command):
                self.assertEqual(self.decide(command, PROJECT_DIR), ("allow", ""))


if __name__ == "__main__":
    unittest.main()
