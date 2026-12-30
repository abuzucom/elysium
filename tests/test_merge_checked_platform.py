#!/usr/bin/env python3
"""Test the merge helper on a linked root spelling and a stopped hook tree."""
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_merge_checked as base

FAILURE_EXIT_CODE = 1
TEST_HOOK_TIMEOUT_SECONDS = 2
SLEEP_SECONDS = 30
EXIT_WAIT_SECONDS = 5
EXIT_POLL_SECONDS = 0.1
PID_FILE = "hook.pid"


def process_alive(pid: int) -> bool:
    """Return whether a POSIX process with this ID still exists."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


class MergePlatformTest(unittest.TestCase):
    """A linked root spelling works, and a timed-out hook leaves no process."""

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
        (self.root / ".scratch").mkdir()
        self.message = self.root / ".scratch" / "merge-message.txt"
        self.message.write_text(f"{base.MERGE_SUBJECT}\n", encoding="utf-8")

    def test_linked_root_accepts_message(self) -> None:
        alias = Path(self.directory.name) / "alias"
        try:
            alias.symlink_to(self.root, target_is_directory=True)
        except OSError as error:
            self.skipTest(f"this platform cannot create a symbolic link: {error}")
        message = alias / ".scratch" / "merge-message.txt"
        code = self.script.main([self.ids["clean"], "--message-file", str(message),
                                 "--root", str(alias)])
        self.assertEqual(code, 0)
        self.assertEqual(base.run_git(self.root, "log", "-1", "--format=%s"), base.MERGE_SUBJECT)

    @unittest.skipIf(os.name == "nt", "POSIX process IDs from the hook shell")
    def test_timed_out_hook_leaves_nothing(self) -> None:
        pid_file = Path(self.directory.name) / PID_FILE
        hooks = Path(self.directory.name) / "fixture-hooks"
        hooks.mkdir()
        script = hooks / "pre-commit"
        script.write_text(f'#!/bin/sh\necho $$ > "{pid_file}"\nexec sleep {SLEEP_SECONDS}\n',
                          encoding="utf-8", newline="\n")
        script.chmod(0o755)
        base.run_git(self.root, "config", "core.hooksPath", str(hooks))
        with mock.patch.object(self.script, "HOOK_TIMEOUT_SECONDS", TEST_HOOK_TIMEOUT_SECONDS):
            code, message = self.script.merge_checked(self.root, self.ids["clean"], self.message)
        self.assertEqual(code, FAILURE_EXIT_CODE, message)
        self.assertIn("timed out", message)
        pid = int(pid_file.read_text(encoding="utf-8").strip())
        deadline = time.monotonic() + EXIT_WAIT_SECONDS
        while process_alive(pid) and time.monotonic() < deadline:
            time.sleep(EXIT_POLL_SECONDS)
        self.assertFalse(process_alive(pid))


if __name__ == "__main__":
    unittest.main()
