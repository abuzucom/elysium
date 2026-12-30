#!/usr/bin/env python3
"""Process group signal failures in the shard runner stop the shard process."""
import contextlib
import io
import os
import subprocess
import sys
import unittest
from unittest.mock import patch

from scripts import check_hook_coverage as shard_runner

SLEEP_SECONDS = 60
SLEEP_CODE = f"import time; time.sleep({SLEEP_SECONDS})"
CHILD_EXIT_TIMEOUT_SECONDS = 10


@unittest.skipUnless(os.name != "nt", "process groups exist only on POSIX")
class GroupSignalFailureTest(unittest.TestCase):
    """A refused or missing group still ends with the shard process stopped."""

    def setUp(self):
        self.process = subprocess.Popen(
            [sys.executable, "-c", SLEEP_CODE], start_new_session=True)
        self.addCleanup(self.stop_child)

    def stop_child(self):
        """Kill and reap the child whatever the test left behind."""
        if self.process.poll() is None:
            self.process.kill()
        self.process.wait(timeout=CHILD_EXIT_TIMEOUT_SECONDS)

    def terminate_with_group_error(self, error: OSError) -> str:
        """Run the runner's termination with every killpg raising `error`."""
        stderr = io.StringIO()
        with patch.object(shard_runner.os, "killpg", side_effect=error):
            with contextlib.redirect_stderr(stderr):
                shard_runner.terminate_process_tree(self.process)
        return stderr.getvalue()

    def test_refused_group_stops_process(self):
        report = self.terminate_with_group_error(PermissionError("refused"))
        self.assertIsNotNone(self.process.poll())
        self.assertIn(f"could not signal process group {self.process.pid}", report)
        self.assertIn("refused", report)

    def test_missing_group_stops_process(self):
        report = self.terminate_with_group_error(ProcessLookupError("gone"))
        self.assertIsNotNone(self.process.poll())
        self.assertIn(f"could not signal process group {self.process.pid}", report)
        self.assertIn("gone", report)


if __name__ == "__main__":
    unittest.main()
