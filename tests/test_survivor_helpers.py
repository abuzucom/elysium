#!/usr/bin/env python3
"""The survivor helpers of the shard runner select and stop recorded descendants."""
import contextlib
import io
import os
import subprocess
import sys
import unittest
from unittest.mock import patch

from scripts import check_hook_coverage as shard_runner

LIVE_PID = 300
ZOMBIE_PID = 301
REUSED_PID = 302
ABSENT_PID = 303
RECORDED_STAMP = 10
REUSED_STAMP = 20
SLEEP_CODE = "import time; time.sleep(60)"
CHILD_EXIT_TIMEOUT_SECONDS = 10


class SurvivingPidsTest(unittest.TestCase):
    """surviving_pids keeps only live rows with the recorded start stamp."""

    def test_survivor_selection(self):
        table = {
            LIVE_PID: shard_runner.ProcessRecord(1, False, RECORDED_STAMP),
            ZOMBIE_PID: shard_runner.ProcessRecord(1, True, RECORDED_STAMP),
            REUSED_PID: shard_runner.ProcessRecord(1, False, REUSED_STAMP),
        }
        recorded = {pid: RECORDED_STAMP for pid in (LIVE_PID, ZOMBIE_PID, REUSED_PID, ABSENT_PID)}
        with patch.object(shard_runner, "read_process_table", return_value=table):
            self.assertEqual(shard_runner.surviving_pids(recorded), [LIVE_PID])


class StopSurvivorsTest(unittest.TestCase):
    """stop_surviving_descendants kills a live recorded process and reports nothing."""

    def test_empty_record_no_report(self):
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            shard_runner.stop_surviving_descendants({})
        self.assertEqual(stderr.getvalue(), "")

    def test_live_descendant_stopped(self):
        child = subprocess.Popen([sys.executable, "-c", SLEEP_CODE])
        self.addCleanup(child.wait, CHILD_EXIT_TIMEOUT_SECONDS)
        self.addCleanup(lambda: child.poll() is None and child.kill())
        record = shard_runner.read_process_table().get(child.pid)
        if record is None:
            self.skipTest("the process table holds no row for the child")
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            shard_runner.stop_surviving_descendants({child.pid: record.started})
        child.wait(timeout=CHILD_EXIT_TIMEOUT_SECONDS)
        self.assertIsNotNone(child.returncode)
        self.assertNotIn("did not exit", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
