#!/usr/bin/env python3
"""Test the merge helper on an intermediate link swap and an unclean rollback."""
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_merge_checked as base

FAILURE_EXIT_CODE = 1
SUBDIRECTORY = "nested"
MESSAGE_NAME = "merge-message.txt"
OUTSIDE_TEXT = "chore: outside text\n"
# Descriptor-relative opens need dir_fd support, O_DIRECTORY, and O_NOFOLLOW.
DESCRIPTOR_RELATIVE = (os.open in os.supports_dir_fd and hasattr(os, "O_DIRECTORY")
                       and hasattr(os, "O_NOFOLLOW"))


class MergeTraversalTest(unittest.TestCase):
    """A swapped intermediate directory refuses, and a rollback reports leftover state."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.script = base.load_script()
        cls.template_directory = tempfile.TemporaryDirectory()
        cls.template = Path(cls.template_directory.name) / "template"
        cls.template.mkdir()
        cls.ids = base.build_template(cls.template)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.template_directory.cleanup()

    def setUp(self) -> None:
        identity = mock.patch.dict(os.environ, base.ISOLATED_ENVIRONMENT)
        identity.start()
        self.addCleanup(identity.stop)
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name) / "repository"
        shutil.copytree(self.template, self.root)
        self.nested = self.root / ".scratch" / SUBDIRECTORY
        self.nested.mkdir(parents=True)
        self.message = self.nested / MESSAGE_NAME
        self.message.write_text(f"{base.MERGE_SUBJECT}\n", encoding="utf-8")
        self.outside = Path(self.directory.name) / "outside"
        self.outside.mkdir()
        (self.outside / MESSAGE_NAME).write_text(OUTSIDE_TEXT, encoding="utf-8")

    def branch_tip(self) -> str:
        """Return the commit ID that the base branch names."""
        return base.run_git(self.root, "rev-parse", f"refs/heads/{base.BASE_BRANCH}")

    def swap_nested_for_link(self) -> None:
        """Replace the nested directory with a link to the outside directory."""
        self.nested.rename(Path(self.directory.name) / "moved-nested")
        self.nested.symlink_to(self.outside, target_is_directory=True)

    @unittest.skipUnless(DESCRIPTOR_RELATIVE,
                         "this platform has no descriptor-relative open with O_NOFOLLOW")
    def test_swapped_intermediate_refused(self) -> None:
        real_open = os.open
        triggers = {SUBDIRECTORY, os.path.abspath(self.message)}
        swapped = []

        def open_after_swap(path, flags, *args, **kwargs):
            # The nested directory turns into a link after the link check.
            if not swapped and os.fspath(path) in triggers:
                self.swap_nested_for_link()
                swapped.append(True)
            return real_open(path, flags, *args, **kwargs)

        with mock.patch.object(self.script.os, "open", side_effect=open_after_swap):
            code, message = self.script.merge_checked(self.root, self.ids["clean"], self.message)
        self.assertTrue(swapped)
        self.assertEqual(code, FAILURE_EXIT_CODE, message)
        self.assertIn("message file", message)
        self.assertEqual(self.branch_tip(), self.ids["head"])
        self.assertNotIn("outside text", base.run_git(self.root, "log", "-1", "--format=%B"))

    def test_unclean_rollback_reports_state(self) -> None:
        def stage_and_block() -> None:
            # A staged edit survives the rollback. An untracked file blocks the update.
            (self.root / "notes.txt").write_text("staged elsewhere\n", encoding="utf-8")
            base.run_git(self.root, "add", "notes.txt")
            (self.root / "added.txt").write_text("in the way\n", encoding="utf-8")

        code, message = self.script.merge_checked(self.root, self.ids["clean"], self.message,
                                                  after_update=stage_and_block)
        self.assertEqual(code, FAILURE_EXIT_CODE, message)
        self.assertIn("rolled back", message)
        self.assertIn("differ from HEAD", message)
        self.assertEqual(self.branch_tip(), self.ids["head"])


if __name__ == "__main__":
    unittest.main()
