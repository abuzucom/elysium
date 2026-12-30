#!/usr/bin/env python3
"""Test that the merge helper bounds Git and hook output and run time."""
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
TEST_OUTPUT_LIMIT = 4096
TEST_HOOK_TIMEOUT_SECONDS = 2
FLOOD_BYTES = 200_000
SLEEP_SECONDS = 30
FLOODING_HOOK = f"#!/bin/sh\nhead -c {FLOOD_BYTES} /dev/zero | tr '\\0' x >&2\nexit 0\n"
SLEEPING_HOOK = f"#!/bin/sh\nexec sleep {SLEEP_SECONDS}\n"


class MergeOutputBoundTest(unittest.TestCase):
    """A hook that floods output or hangs refuses the merge and moves no ref."""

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

    def install_pre_commit(self, body: str) -> None:
        """Install one fixture pre-commit hook through core.hooksPath."""
        hooks = Path(self.directory.name) / "fixture-hooks"
        hooks.mkdir()
        script = hooks / "pre-commit"
        script.write_text(body, encoding="utf-8", newline="\n")
        script.chmod(0o755)
        base.run_git(self.root, "config", "core.hooksPath", str(hooks))

    def assert_refused_unchanged(self, code: int, message: str, cause: str) -> None:
        """Assert a pre-commit refusal that names the cause and moves no ref."""
        self.assertEqual(code, FAILURE_EXIT_CODE, message)
        self.assertIn("pre-commit", message)
        self.assertIn(cause, message)
        tip = base.run_git(self.root, "rev-parse", f"refs/heads/{base.BASE_BRANCH}")
        self.assertEqual(tip, self.ids["head"])
        self.assertFalse((self.root / "added.txt").exists())

    def test_flooding_hook_refuses_merge(self) -> None:
        self.install_pre_commit(FLOODING_HOOK)
        with mock.patch.object(self.script, "MAX_OUTPUT_BYTES", TEST_OUTPUT_LIMIT):
            code, message = self.script.merge_checked(self.root, self.ids["clean"], self.message)
        self.assert_refused_unchanged(code, message, "exceeded")
        self.assertLess(len(message), TEST_OUTPUT_LIMIT)

    def test_hanging_hook_refuses_merge(self) -> None:
        self.install_pre_commit(SLEEPING_HOOK)
        with mock.patch.object(self.script, "HOOK_TIMEOUT_SECONDS", TEST_HOOK_TIMEOUT_SECONDS):
            code, message = self.script.merge_checked(self.root, self.ids["clean"], self.message)
        self.assert_refused_unchanged(code, message, "timed out")


if __name__ == "__main__":
    unittest.main()
