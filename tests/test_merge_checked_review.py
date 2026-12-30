#!/usr/bin/env python3
"""Test the merge helper on staged hook edits, message paths, and links."""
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
HOOKED_FILE = "hooked.txt"
STAGING_PRE_COMMIT = (f"#!/bin/sh\necho hooked > {HOOKED_FILE}\n"
                      f"git add {HOOKED_FILE}\n")
OUTSIDE_TEXT = "chore: outside text\n"


class MergeReviewTest(unittest.TestCase):
    """The commit holds staged hook edits, and the message stays below .scratch/."""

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
        self.message = self.root / ".scratch" / "merge-message.txt"
        self.message.parent.mkdir()
        self.message.write_text(f"{base.MERGE_SUBJECT}\n", encoding="utf-8")
        self.outside = Path(self.directory.name) / "outside"
        self.outside.mkdir()
        (self.outside / "merge-message.txt").write_text(OUTSIDE_TEXT, encoding="utf-8")

    def branch_tip(self) -> str:
        """Return the commit ID that the base branch names."""
        return base.run_git(self.root, "rev-parse", f"refs/heads/{base.BASE_BRANCH}")

    def assert_refused(self, code: int, message: str) -> None:
        """Assert a message file refusal that moves no ref."""
        self.assertEqual(code, FAILURE_EXIT_CODE, message)
        self.assertIn("message file", message)
        self.assertEqual(self.branch_tip(), self.ids["head"])

    def test_staged_hook_change_reaches_commit(self) -> None:
        hooks = Path(self.directory.name) / "fixture-hooks"
        hooks.mkdir()
        script = hooks / "pre-commit"
        script.write_text(STAGING_PRE_COMMIT, encoding="utf-8", newline="\n")
        script.chmod(0o755)
        base.run_git(self.root, "config", "core.hooksPath", str(hooks))
        code, message = self.script.merge_checked(self.root, self.ids["clean"], self.message)
        self.assertEqual(code, 0, message)
        tree = base.run_git(self.root, "ls-tree", "--name-only", "HEAD")
        self.assertIn(HOOKED_FILE, tree.splitlines())
        self.assertTrue((self.root / HOOKED_FILE).exists())
        self.assertEqual(base.run_git(self.root, "status", "--porcelain", "--untracked-files=no"), "")

    def test_relative_message_uses_root(self) -> None:
        elsewhere = Path(self.directory.name) / "elsewhere"
        (elsewhere / ".scratch").mkdir(parents=True)
        (elsewhere / ".scratch" / "merge-message.txt").write_text(OUTSIDE_TEXT, encoding="utf-8")
        previous = Path.cwd()
        os.chdir(elsewhere)
        self.addCleanup(os.chdir, previous)
        code = self.script.main([self.ids["clean"], "--message-file", ".scratch/merge-message.txt",
                                 "--root", str(self.root)])
        self.assertEqual(code, 0)
        self.assertEqual(base.run_git(self.root, "log", "-1", "--format=%s"), base.MERGE_SUBJECT)

    def test_linked_scratch_refused(self) -> None:
        shutil.rmtree(self.root / ".scratch")
        try:
            (self.root / ".scratch").symlink_to(self.outside, target_is_directory=True)
        except OSError as error:
            self.skipTest(f"this platform cannot create a symbolic link: {error}")
        code, message = self.script.merge_checked(self.root, self.ids["clean"],
                                                  self.root / ".scratch" / "merge-message.txt")
        self.assert_refused(code, message)

    def test_swapped_message_refused(self) -> None:
        real_open = os.open
        swapped = str(self.outside / "merge-message.txt")
        # The helper opens the unresolved spelling. macOS resolves /var to /private/var.
        target = os.path.abspath(self.message)

        def open_swapped(path, flags, *args, **kwargs):
            # The message path is replaced after the link check and before the open.
            chosen = swapped if os.fspath(path) == target else path
            return real_open(chosen, flags, *args, **kwargs)

        # The swap targets the single path open that Windows uses on every platform.
        with mock.patch.object(self.script, "DESCRIPTOR_RELATIVE", False), \
                mock.patch.object(self.script.os, "open", side_effect=open_swapped):
            code, message = self.script.merge_checked(self.root, self.ids["clean"], self.message)
        self.assert_refused(code, message)


if __name__ == "__main__":
    unittest.main()
