#!/usr/bin/env python3
"""POSIX process rows carry a real start stamp, so a reused ID never matches."""
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import check_hook_coverage as shard_runner

PROC_SELF_STAT = Path("/proc/self/stat")
# /proc/<pid>/stat field 22 is starttime. Field 3, the state, comes first
# after the closing parenthesis of the command name.
STARTTIME_OFFSET = 22 - 3
PARENT_PID = 77
STARTTIME = 123456
FULL_STAT = ("5 (sleeper) S {parent} " + " ".join(["0"] * (STARTTIME_OFFSET - 2))
             + " {start} 0 0\n")
LSTART_TEXT = "Mon Dec 14 23:41:27 2026"
LSTART_FORMAT = "%a %b %d %H:%M:%S %Y"
SLEEP_CODE = "import time; time.sleep(60)"
CHILD_EXIT_TIMEOUT_SECONDS = 10


class ProcStartStampTest(unittest.TestCase):
    """read_proc_record returns the starttime field as the start stamp."""

    def test_starttime_field_read(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary) / "5"
            directory.mkdir()
            (directory / "stat").write_text(
                FULL_STAT.format(parent=PARENT_PID, start=STARTTIME), encoding="utf-8")
            record = shard_runner.read_proc_record(str(directory))
        self.assertEqual(record, shard_runner.ProcessRecord(PARENT_PID, False, STARTTIME))

    @unittest.skipUnless(PROC_SELF_STAT.is_file(), "the platform has no /proc")
    def test_live_stamp_matches_proc(self):
        fields = PROC_SELF_STAT.read_text(encoding="utf-8").rpartition(")")[2].split()
        expected = int(fields[STARTTIME_OFFSET])
        self.assertEqual(shard_runner.read_process_table()[os.getpid()].started, expected)


class PsStartStampTest(unittest.TestCase):
    """read_ps_process_table converts lstart to epoch seconds."""

    def test_lstart_converted(self):
        listing = f" 10  1 S {LSTART_TEXT}\n"
        completed = subprocess.CompletedProcess(["ps"], 0, stdout=listing)
        with patch.object(shard_runner.subprocess, "run", return_value=completed):
            table = shard_runner.read_ps_process_table()
        expected = int(time.mktime(time.strptime(LSTART_TEXT, LSTART_FORMAT)))
        self.assertEqual(table, {10: shard_runner.ProcessRecord(1, False, expected)})


@unittest.skipUnless(os.name != "nt", "the POSIX readers run only on POSIX")
class ReusedIdTest(unittest.TestCase):
    """A live process with a different start stamp is no survivor."""

    def test_reused_id_not_killed(self):
        child = subprocess.Popen([sys.executable, "-c", SLEEP_CODE])
        self.addCleanup(child.wait, CHILD_EXIT_TIMEOUT_SECONDS)
        self.addCleanup(lambda: child.poll() is None and child.kill())
        record = shard_runner.read_process_table().get(child.pid)
        if record is None:
            self.skipTest("the process table holds no row for the child")
        stale_stamp = record.started - 1
        shard_runner.stop_surviving_descendants({child.pid: stale_stamp})
        self.assertIsNone(child.poll())


if __name__ == "__main__":
    unittest.main()
