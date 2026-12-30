#!/usr/bin/env python3
"""Test the conflict preview branches the form tests leave unreached.

A mainline pick, a stash outside a repository, and a preview that carries
user settings and explicit locations each take their own branch.
"""
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

TESTS_DIRECTORY = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS_DIRECTORY.parent / "hooks"))
sys.path.insert(0, str(TESTS_DIRECTORY))
import _gate_core as core
import test_conflict_preview_gate as fixture


def preview(directory: Path, *arguments: str) -> tuple:
    """Return the conflict preview verdict for one git argument list."""
    args = list(arguments)
    subcommand, rest = core.git_subcommand(args)
    return core.conflict_preview_verdict(subcommand, rest, args, str(directory))


class PreviewBranchTest(unittest.TestCase):
    """Each remaining preview branch returns its verdict."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.repository = Path(tempfile.mkdtemp()).resolve()
        fixture.build_fixture(cls.repository)

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.repository, True)

    def test_mainline_pick_denies(self) -> None:
        for label, arguments in (("git cherry-pick", ("cherry-pick", "-m", "1", "other")),
                                 ("git revert", ("revert", "--mainline=1", "other"))):
            with self.subTest(arguments=arguments):
                decision, reason = preview(self.repository, *arguments)
                self.assertEqual(decision, "deny", reason)
                self.assertIn(label + " with a mainline", reason)

    def test_stash_outside_repository_passes(self) -> None:
        outside = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, outside, True)
        self.assertEqual(preview(outside, "stash", "apply"), ("", ""))

    def test_settings_reach_preview(self) -> None:
        decision, reason = preview(self.repository, "-c", "core.quotepath=false", "merge", "other")
        self.assertEqual(decision, "deny", reason)
        self.assertIn(fixture.CONFLICT_FILE, reason)

    def test_explicit_locations_reach_preview(self) -> None:
        git_dir = "--git-dir=" + str(self.repository / ".git")
        work_tree = "--work-tree=" + str(self.repository)
        decision, reason = preview(self.repository, git_dir, work_tree, "merge", "other")
        self.assertEqual(decision, "deny", reason)
        self.assertIn(fixture.CONFLICT_FILE, reason)


if __name__ == "__main__":
    unittest.main()
