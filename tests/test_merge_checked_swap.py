#!/usr/bin/env python3
"""Test the merge helper around the branch swap, its hooks, and its message file."""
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
LOCAL_EDIT = "local edit\n"
UNTRACKED_TEXT = "untracked in the way\n"
SIGN_OFF = "Signed-off-by: Test Author <author@example.invalid>"
REFUSING_PRE_COMMIT = "#!/bin/sh\necho pre-commit refused the fixture merge >&2\nexit 1\n"
SIGNING_COMMIT_MSG = f'#!/bin/sh\nprintf "\\n{SIGN_OFF}\\n" >> "$1"\n'


class MergeSwapTest(unittest.TestCase):
    """The branch moves only while the index and the working tree can follow."""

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

    def merge(self, message_file: Path | None = None, **hooks) -> tuple[int, str]:
        """Merge the clean fixture branch with the default or given message file."""
        return self.script.merge_checked(self.root, self.ids["clean"],
                                         message_file or self.message, **hooks)

    def branch_tip(self) -> str:
        """Return the commit ID that the base branch names."""
        return base.run_git(self.root, "rev-parse", f"refs/heads/{base.BASE_BRANCH}")

    def install_hook(self, name: str, body: str) -> None:
        """Install one fixture hook through core.hooksPath."""
        hooks = Path(self.directory.name) / "fixture-hooks"
        hooks.mkdir(exist_ok=True)
        script = hooks / name
        script.write_text(body, encoding="utf-8", newline="\n")
        script.chmod(0o755)
        base.run_git(self.root, "config", "core.hooksPath", str(hooks))

    def write_untracked_added(self) -> None:
        """Put an untracked file at the path the clean merge adds."""
        (self.root / "added.txt").write_text(UNTRACKED_TEXT, encoding="utf-8")

    def assert_rolled_back(self, message: str) -> None:
        """Assert that the branch is back on the checked HEAD after a refusal."""
        self.assertIn("rolled back", message)
        self.assertEqual(self.branch_tip(), self.ids["head"])
        self.assertEqual(base.run_git(self.root, "diff", "--cached", "--name-only",
                                      self.ids["head"]), "")

    def test_tracked_edit_refuses_swap(self) -> None:
        def edit_tracked() -> None:
            (self.root / "notes.txt").write_text(LOCAL_EDIT, encoding="utf-8")

        code, message = self.merge(before_update=edit_tracked)
        self.assertEqual(code, FAILURE_EXIT_CODE)
        self.assertIn("uncommitted", message)
        self.assertEqual(self.branch_tip(), self.ids["head"])
        self.assertEqual((self.root / "notes.txt").read_text(encoding="utf-8"), LOCAL_EDIT)

    def test_untracked_path_refuses_swap(self) -> None:
        code, message = self.merge(before_update=self.write_untracked_added)
        self.assertEqual(code, FAILURE_EXIT_CODE)
        self.assertIn("No ref changed", message)
        self.assertEqual(self.branch_tip(), self.ids["head"])
        self.assertEqual((self.root / "added.txt").read_text(encoding="utf-8"), UNTRACKED_TEXT)

    def test_head_switch_rolls_back(self) -> None:
        def switch_branch() -> None:
            base.run_git(self.root, "switch", "--quiet", base.OTHER_BRANCH)

        code, message = self.merge(after_update=switch_branch)
        self.assertEqual(code, FAILURE_EXIT_CODE)
        self.assertIn("HEAD left", message)
        self.assertIn("rolled back", message)
        self.assertEqual(self.branch_tip(), self.ids["head"])

    def test_tree_refusal_rolls_back(self) -> None:
        code, message = self.merge(after_update=self.write_untracked_added)
        self.assertEqual(code, FAILURE_EXIT_CODE)
        self.assertIn("read-tree", message)
        self.assert_rolled_back(message)
        self.assertEqual((self.root / "added.txt").read_text(encoding="utf-8"), UNTRACKED_TEXT)

    def test_moved_branch_reports_state(self) -> None:
        moved = {}

        def commit_late() -> None:
            moved["tip"] = base.commit_file(self.root, "late.txt", "late\n")

        code, message = self.merge(before_verify=commit_late)
        self.assertEqual(code, FAILURE_EXIT_CODE)
        self.assertIn(moved["tip"], message)
        self.assertNotIn("rolled back", message)
        self.assertEqual(self.branch_tip(), moved["tip"])

    def test_refusing_pre_commit_refuses_merge(self) -> None:
        self.install_hook("pre-commit", REFUSING_PRE_COMMIT)
        code, message = self.merge()
        self.assertEqual(code, FAILURE_EXIT_CODE)
        self.assertIn("pre-commit", message)
        self.assertEqual(self.branch_tip(), self.ids["head"])
        self.assertFalse((self.root / "added.txt").exists())

    def test_rewritten_message_reaches_commit(self) -> None:
        self.install_hook("commit-msg", SIGNING_COMMIT_MSG)
        code, message = self.merge()
        self.assertEqual(code, 0, message)
        self.assertIn(SIGN_OFF, base.run_git(self.root, "log", "-1", "--format=%B"))
        self.assertNotIn(SIGN_OFF, self.message.read_text(encoding="utf-8"))

    def test_message_outside_scratch_refused(self) -> None:
        inside_git = self.root / ".git" / "fixture-message.txt"
        at_root = self.root / "fixture-message.txt"
        for candidate in (inside_git, at_root, self.root / ".git" / "config"):
            if not candidate.exists():
                candidate.write_text(f"{base.MERGE_SUBJECT}\n", encoding="utf-8")
            with self.subTest(candidate=candidate.name):
                code, message = self.merge(message_file=candidate)
                self.assertEqual(code, FAILURE_EXIT_CODE)
                self.assertIn("message file", message)
                self.assertEqual(self.branch_tip(), self.ids["head"])

    def test_linked_message_refused(self) -> None:
        outside = Path(self.directory.name) / "outside-message.txt"
        outside.write_text(f"{base.MERGE_SUBJECT}\n", encoding="utf-8")
        link = self.root / ".scratch" / "linked-message.txt"
        try:
            link.symlink_to(outside)
        except OSError as error:
            self.skipTest(f"this platform cannot create a symbolic link: {error}")
        code, message = self.merge(message_file=link)
        self.assertEqual(code, FAILURE_EXIT_CODE)
        self.assertIn("message file", message)
        self.assertEqual(self.branch_tip(), self.ids["head"])


if __name__ == "__main__":
    unittest.main()
