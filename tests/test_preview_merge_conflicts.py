#!/usr/bin/env python3
"""Test the merge conflict preview that the checked merge helper calls."""
import os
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

MISSING_COMMIT = "0" * 40


class PreviewMergeConflictsTest(unittest.TestCase):
    """The preview reports conflicts and every failure as data."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.repository = Path(tempfile.mkdtemp()).resolve()
        fixture.build_fixture(cls.repository)
        cls.head = fixture.run_git(cls.repository, "rev-parse", "HEAD")
        cls.other = fixture.run_git(cls.repository, "rev-parse", "other")

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.repository, True)

    def test_conflict_lists_path(self) -> None:
        paths, error = core.preview_merge_conflicts(str(self.repository), self.head, self.other)
        self.assertEqual(error, "")
        self.assertIn(fixture.CONFLICT_FILE, paths)

    def test_outside_repository_reports_error(self) -> None:
        outside = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, outside, True)
        paths, error = core.preview_merge_conflicts(str(outside), self.head, self.other)
        self.assertEqual(paths, [])
        self.assertIn("not inside a Git repository", error)

    def test_missing_commit_reports_error(self) -> None:
        paths, error = core.preview_merge_conflicts(
            str(self.repository), self.head, MISSING_COMMIT)
        self.assertEqual(paths, [])
        self.assertIn("does not resolve", error)

    def test_missing_git_reports_failure(self) -> None:
        with mock.patch.dict(os.environ, {"PATH": ""}):
            paths, error = core.preview_merge_conflicts(
                str(self.repository), self.head, self.other)
        self.assertEqual(paths, [])
        self.assertIn("preview for git merge failed", error)


if __name__ == "__main__":
    unittest.main()
