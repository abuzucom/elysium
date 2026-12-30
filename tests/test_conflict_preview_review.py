#!/usr/bin/env python3
"""Test the conflict preview against the forms a commit-only preview misses.

A stash applies onto the index and working tree, not onto HEAD alone. A
fork-point rebase replays a range the reflog picks. A rebase preview runs
many Git calls inside one hook timeout. Each form denies when the preview
cannot model it.
"""
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TESTS_DIRECTORY = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS_DIRECTORY.parent / "hooks"))
sys.path.insert(0, str(TESTS_DIRECTORY))
import _gate_core as core
import test_conflict_preview_gate as fixture

CLEAN_STASH = "stash@{1}"


def preview(repository: Path, *arguments: str) -> tuple:
    """Return the conflict preview verdict for one git argument list."""
    args = list(arguments)
    subcommand, rest = core.git_subcommand(args)
    return core.conflict_preview_verdict(subcommand, rest, args, str(repository))


class ReviewFormTest(unittest.TestCase):
    """Forms outside the commit-only preview model deny."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.repository = Path(tempfile.mkdtemp()).resolve()
        fixture.build_fixture(cls.repository)

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.repository, True)

    def dirty_conflict_file(self) -> None:
        """Change the tracked conflict file and restore it after the test."""
        (self.repository / fixture.CONFLICT_FILE).write_text("dirty\n", encoding="utf-8")
        self.addCleanup(fixture.run_git, self.repository, "checkout", "--", fixture.CONFLICT_FILE)

    def test_clean_stash_still_passes(self) -> None:
        self.assertEqual(preview(self.repository, "stash", "apply", CLEAN_STASH), ("", ""))

    def test_stash_dirty_tree_denies(self) -> None:
        self.dirty_conflict_file()
        for action in ("apply", "pop"):
            with self.subTest(action=action):
                decision, reason = preview(self.repository, "stash", action, CLEAN_STASH)
                self.assertEqual(decision, "deny", reason)
                self.assertIn("uncommitted", reason)

    def test_stash_index_mode_denies(self) -> None:
        decision, reason = preview(self.repository, "stash", "apply", "--index", CLEAN_STASH)
        self.assertEqual(decision, "deny", reason)
        self.assertIn("--index", reason)

    def test_rebase_fork_point_denies(self) -> None:
        for arguments in (("--fork-point", "clean"), ("--fork-point", "clean", "main")):
            with self.subTest(arguments=arguments):
                decision, reason = preview(self.repository, "rebase", *arguments)
                self.assertEqual(decision, "deny", reason)
                self.assertIn("fork-point", reason)

    def test_rebase_without_upstream_denies(self) -> None:
        decision, reason = preview(self.repository, "rebase")
        self.assertEqual(decision, "deny", reason)
        self.assertIn("fork-point", reason)

    def test_no_fork_point_keeps_preview(self) -> None:
        self.assertEqual(preview(self.repository, "rebase", "--no-fork-point", "clean"), ("", ""))

    def test_rebase_total_deadline_denies(self) -> None:
        with mock.patch.object(core, "CONFLICT_PREVIEW_TOTAL_SECONDS", 0, create=True):
            decision, reason = preview(self.repository, "rebase", "clean")
        self.assertEqual(decision, "deny", reason)
        self.assertIn("preview for git rebase failed", reason)


if __name__ == "__main__":
    unittest.main()
