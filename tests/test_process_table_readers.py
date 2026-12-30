#!/usr/bin/env python3
"""The POSIX process table readers parse rows and skip malformed ones."""
import contextlib
import io
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import check_hook_coverage as shard_runner

PARENT_PID = 77
STARTTIME = 4242
LSTART_TEXT = "Mon Dec 14 23:41:27 2026"
LSTART_FORMAT = "%a %b %d %H:%M:%S %Y"
LSTART_EPOCH = int(time.mktime(time.strptime(LSTART_TEXT, LSTART_FORMAT)))
PS_LISTING = (f" 10  1 S {LSTART_TEXT}\n 11 10 Z+ {LSTART_TEXT}\nbad row\n"
              f" 12 x S {LSTART_TEXT}\n 13 10 S\n 14 10 S Mon Xyz 14 23:41:27 2026\n")
# /proc/<pid>/stat field 22, starttime, sits at index 19 after the
# closing parenthesis. The filler fields stand for fields 5 to 21.
STAT_FILLER_FIELDS = 17


def stat_line(pid: int, name: str, state: str) -> str:
    """Return one full /proc stat row with the fixed parent and start time."""
    filler = " ".join(["0"] * STAT_FILLER_FIELDS)
    return f"{pid} ({name}) {state} {PARENT_PID} {filler} {STARTTIME} 0 0\n"


def write_stat(directory: Path, text: str) -> str:
    """Write one stat file below a new process directory and return its path."""
    directory.mkdir()
    (directory / "stat").write_text(text, encoding="utf-8")
    return str(directory)


class ProcRecordTest(unittest.TestCase):
    """read_proc_record reads the fields after the last closing parenthesis."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_parenthesis_in_name(self):
        path = write_stat(self.root / "1", stat_line(1, "odd) name)", "S"))
        self.assertEqual(shard_runner.read_proc_record(path),
                         shard_runner.ProcessRecord(PARENT_PID, False, STARTTIME))

    def test_zombie_state_read(self):
        path = write_stat(self.root / "2", stat_line(2, "gone", "Z"))
        self.assertEqual(shard_runner.read_proc_record(path),
                         shard_runner.ProcessRecord(PARENT_PID, True, STARTTIME))

    def test_running_state_not_zombie(self):
        path = write_stat(self.root / "4", stat_line(4, "live", "R"))
        self.assertEqual(shard_runner.read_proc_record(path),
                         shard_runner.ProcessRecord(PARENT_PID, False, STARTTIME))

    def test_malformed_row_none(self):
        path = write_stat(self.root / "3", "3 (short) S\n")
        self.assertIsNone(shard_runner.read_proc_record(path))

    def test_missing_starttime_none(self):
        path = write_stat(self.root / "5", f"5 (cut) S {PARENT_PID} 1 1\n")
        self.assertIsNone(shard_runner.read_proc_record(path))

    def test_missing_stat_none(self):
        self.assertIsNone(shard_runner.read_proc_record(str(self.root / "absent")))


class PsTableTest(unittest.TestCase):
    """read_ps_process_table keeps well-formed rows and survives a failed ps."""

    def test_rows_parsed(self):
        completed = subprocess.CompletedProcess(["ps"], 0, stdout=PS_LISTING)
        with patch.object(shard_runner.subprocess, "run", return_value=completed):
            table = shard_runner.read_ps_process_table()
        self.assertEqual(table, {
            10: shard_runner.ProcessRecord(1, False, LSTART_EPOCH),
            11: shard_runner.ProcessRecord(10, True, LSTART_EPOCH),
        })

    def test_failed_ps_reports(self):
        stderr = io.StringIO()
        with patch.object(shard_runner.subprocess, "run", side_effect=OSError("no ps")):
            with contextlib.redirect_stderr(stderr):
                self.assertEqual(shard_runner.read_ps_process_table(), {})
        self.assertIn("could not list processes (no ps)", stderr.getvalue())


@unittest.skipUnless(os.name != "nt", "the POSIX readers run only on POSIX")
class LiveTableTest(unittest.TestCase):
    """read_process_table lists the running test process."""

    def test_current_process_listed(self):
        table = shard_runner.read_process_table()
        self.assertIn(os.getpid(), table)
        self.assertEqual(table[os.getpid()].parent, os.getppid())


if __name__ == "__main__":
    unittest.main()
