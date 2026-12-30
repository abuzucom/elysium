#!/usr/bin/env python3
"""Pin the session folder scope of the disclosure checker.

The checker reads the hook's expected file and one saved draft. Both must
sit directly inside one `.scratch/<session id>/` folder. The expected file
must carry the hook's file name. No path component may be a link. A
rejection exits 2 and prints no content of the refused file.
"""
import os
import shutil
import subprocess
import sys
import unittest

from tests.test_compaction_disclosure_divergence import (
    CHECKER_PATH, CHECKER_USAGE_EXIT, HOOK_TIMEOUT_SECONDS, REPO_ROOT, SOURCE_FILE_NAME,
    DivergenceCase)
from tests.test_compaction_disclosure_stop import BOUNDARY, SUMMARY_TEXT, assistant, summary

DRAFT_NAME = "scope-draft.txt"
RENAMED_SOURCE_NAME = "renamed-disclosure.txt"
# The fixture summary opens with this line. A rejection must not print it.
SUMMARY_FIRST_LINE = SUMMARY_TEXT.split("\n", 1)[0]


class CheckerScopeTest(DivergenceCase):
    """The checker reads only the hook file and a draft from one session folder."""

    def setUp(self):
        super().setUp()
        self.blocked_reason([BOUNDARY, summary(), assistant("resumed")])

    def run_checker_paths(self, expected: str, disclosure: str):
        """Run the checker on two raw path arguments and return the result."""
        return subprocess.run(
            [sys.executable, str(CHECKER_PATH), "--expected", expected,
             "--disclosure", disclosure],
            capture_output=True, text=True, cwd=str(REPO_ROOT), check=False,
            timeout=HOOK_TIMEOUT_SECONDS)

    def assertRejected(self, result, message: str):
        """Assert one checker run exits 2 with `message` and prints no summary text."""
        self.assertEqual(result.returncode, CHECKER_USAGE_EXIT, result.stdout)
        self.assertIn(message, result.stderr)
        self.assertNotIn(SUMMARY_FIRST_LINE, result.stdout + result.stderr)

    def make_folder(self, name: str):
        """Create one extra folder below `.scratch/` and remove it after the test."""
        folder = REPO_ROOT / ".scratch" / name
        folder.mkdir()
        self.addCleanup(shutil.rmtree, folder)
        return folder

    def test_draft_in_other_session_rejected(self):
        other = self.make_folder(f"{self.session_id}-other")
        (other / DRAFT_NAME).write_text("draft", encoding="utf-8")
        result = self.run_checker_paths(f".scratch/{self.session_id}/{SOURCE_FILE_NAME}",
                                        f".scratch/{other.name}/{DRAFT_NAME}")
        self.assertRejected(result, "same session folder")

    def test_renamed_expected_file_rejected(self):
        renamed = self.session_path / RENAMED_SOURCE_NAME
        shutil.copyfile(self.session_path / SOURCE_FILE_NAME, renamed)
        self.addCleanup(renamed.unlink)
        draft = self.session_path / DRAFT_NAME
        draft.write_text("draft", encoding="utf-8")
        self.addCleanup(draft.unlink)
        result = self.run_checker_paths(f".scratch/{self.session_id}/{RENAMED_SOURCE_NAME}",
                                        f".scratch/{self.session_id}/{DRAFT_NAME}")
        self.assertRejected(result, SOURCE_FILE_NAME)

    def test_nested_expected_file_rejected(self):
        nested = self.session_path / "nested"
        nested.mkdir()
        self.addCleanup(shutil.rmtree, nested)
        shutil.copyfile(self.session_path / SOURCE_FILE_NAME, nested / SOURCE_FILE_NAME)
        (nested / DRAFT_NAME).write_text("draft", encoding="utf-8")
        result = self.run_checker_paths(f".scratch/{self.session_id}/nested/{SOURCE_FILE_NAME}",
                                        f".scratch/{self.session_id}/nested/{DRAFT_NAME}")
        self.assertRejected(result, "directly inside one .scratch/<session id>/ folder")

    @unittest.skipUnless(hasattr(os, "symlink"), "symbolic links are required")
    def test_linked_session_folder_rejected(self):
        link = REPO_ROOT / ".scratch" / f"{self.session_id}-link"
        link.symlink_to(self.session_path, target_is_directory=True)
        self.addCleanup(link.unlink)
        draft = self.session_path / DRAFT_NAME
        draft.write_text("draft", encoding="utf-8")
        self.addCleanup(draft.unlink)
        result = self.run_checker_paths(f".scratch/{link.name}/{SOURCE_FILE_NAME}",
                                        f".scratch/{link.name}/{DRAFT_NAME}")
        self.assertRejected(result, "passes through a link")

    def test_parent_step_rejected(self):
        draft = self.session_path / DRAFT_NAME
        draft.write_text("draft", encoding="utf-8")
        self.addCleanup(draft.unlink)
        stepped = f".scratch/{self.session_id}/../{self.session_id}/{SOURCE_FILE_NAME}"
        result = self.run_checker_paths(stepped, f".scratch/{self.session_id}/{DRAFT_NAME}")
        self.assertRejected(result, "parent step")


if __name__ == "__main__":
    unittest.main()
