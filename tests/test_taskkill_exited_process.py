#!/usr/bin/env python3
"""A taskkill failure for a process that already exited prints no report."""
import contextlib
import io
import subprocess
import sys
import unittest
from unittest.mock import patch

from scripts import check_hook_coverage as shard_runner

# taskkill exits 128 when the process ID no longer exists.
TASKKILL_NOT_FOUND_CODE = 128
CHILD_EXIT_TIMEOUT_SECONDS = 10


class ExitedProcessTaskkillTest(unittest.TestCase):
    """The runner reports a taskkill failure only for a live shard process."""

    def test_exited_process_prints_nothing(self):
        process = subprocess.Popen([sys.executable, "-c", "pass"])
        process.wait(timeout=CHILD_EXIT_TIMEOUT_SECONDS)
        completed = subprocess.CompletedProcess(["taskkill"], TASKKILL_NOT_FOUND_CODE)
        stderr = io.StringIO()
        with patch.object(shard_runner.subprocess, "run", return_value=completed):
            with contextlib.redirect_stderr(stderr):
                shard_runner.terminate_windows_process_tree(process)
        self.assertEqual(stderr.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
