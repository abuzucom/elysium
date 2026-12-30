#!/usr/bin/env python3
"""The shard descendant walk stops at its depth cap and refuses older rows."""
import unittest

from scripts import check_hook_coverage as shard_runner

ROOT_PID = 100
POSIX_STAMP = 0
PARENT_STAMP = 500
OLDER_STAMP = 400
NEWER_STAMP = 600


def chain_table(length: int) -> dict:
    """Return a process table with one parent chain of `length` descendants."""
    table = {ROOT_PID: shard_runner.ProcessRecord(1, False, POSIX_STAMP)}
    for offset in range(1, length + 1):
        table[ROOT_PID + offset] = shard_runner.ProcessRecord(
            ROOT_PID + offset - 1, False, POSIX_STAMP)
    return table


class DescendantWalkTest(unittest.TestCase):
    """descendant_pids bounds its walk and checks start stamps."""

    def test_depth_cap_stops_walk(self):
        depth = shard_runner.MAX_DESCENDANT_DEPTH
        found = shard_runner.descendant_pids(ROOT_PID, chain_table(depth + 3))
        self.assertEqual(sorted(found), list(range(ROOT_PID + 1, ROOT_PID + depth + 1)))

    def test_parent_cycle_terminates(self):
        table = {
            ROOT_PID: shard_runner.ProcessRecord(ROOT_PID + 1, False, POSIX_STAMP),
            ROOT_PID + 1: shard_runner.ProcessRecord(ROOT_PID, False, POSIX_STAMP),
        }
        self.assertEqual(shard_runner.descendant_pids(ROOT_PID, table),
                         {ROOT_PID + 1: POSIX_STAMP})

    def test_older_child_excluded(self):
        """A reused parent ID adopts no process older than the parent."""
        table = {
            ROOT_PID: shard_runner.ProcessRecord(1, False, PARENT_STAMP),
            ROOT_PID + 1: shard_runner.ProcessRecord(ROOT_PID, False, OLDER_STAMP),
            ROOT_PID + 2: shard_runner.ProcessRecord(ROOT_PID, False, NEWER_STAMP),
            ROOT_PID + 3: shard_runner.ProcessRecord(ROOT_PID, False, None),
        }
        self.assertEqual(shard_runner.descendant_pids(ROOT_PID, table),
                         {ROOT_PID + 2: NEWER_STAMP})

    def test_missing_root_finds_nothing(self):
        table = {ROOT_PID + 1: shard_runner.ProcessRecord(ROOT_PID, False, POSIX_STAMP)}
        self.assertEqual(shard_runner.descendant_pids(ROOT_PID, table), {})


if __name__ == "__main__":
    unittest.main()
