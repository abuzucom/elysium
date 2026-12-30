#!/usr/bin/env python3
"""Shard label matching and process termination reports in the shard runner."""
import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import check_hook_coverage as shard_runner

HEAVY_LABEL = "test_merge_checked.py::MergeCheckedTest"
ORDINARY_LABEL = "test_example.py::ExampleTest"
SLEEP_SECONDS = 60
# The child ignores SIGTERM. The forced kill then reaches a live process. A
# group of only an unreaped zombie makes macOS killpg raise PermissionError.
SLEEP_CODE = (
    "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
    f"time.sleep({SLEEP_SECONDS})")
TASKKILL_FAILURE_CODE = 128
CHILD_EXIT_TIMEOUT_SECONDS = 10
SHORT_TIMEOUT_SECONDS = 2


def start_sleeper() -> subprocess.Popen:
    """Start a child in its own process group, as the shard runner does."""
    creationflags = 0
    if os.name == "nt":
        creationflags = subprocess.CREATE_NEW_PROCESS_GROUP
    return subprocess.Popen(
        [sys.executable, "-c", SLEEP_CODE],
        start_new_session=os.name != "nt", creationflags=creationflags)


class ShardLabelMatchTest(unittest.TestCase):
    """Labels match a listed class exactly, with tests/, or as a method."""

    def test_heavy_label_variants_match(self):
        for label in (HEAVY_LABEL, "tests/" + HEAVY_LABEL, HEAVY_LABEL + ".test_case"):
            with self.subTest(label=label):
                self.assertTrue(shard_runner.is_resource_heavy(label))
                self.assertEqual(
                    shard_runner.matching_shard_label(
                        label, shard_runner.RESOURCE_HEAVY_TEST_SHARDS),
                    HEAVY_LABEL)

    def test_heavy_label_lookalikes_differ(self):
        for label in (HEAVY_LABEL + "Extra", ORDINARY_LABEL):
            with self.subTest(label=label):
                self.assertFalse(shard_runner.is_resource_heavy(label))
                self.assertEqual(
                    shard_runner.matching_shard_label(
                        label, shard_runner.RESOURCE_HEAVY_TEST_SHARDS),
                    "")

    def test_priority_follows_listed_order(self):
        index = shard_runner.PRIORITY_TEST_SHARDS.index(HEAVY_LABEL)
        ordinary = len(shard_runner.PRIORITY_TEST_SHARDS)
        self.assertEqual(shard_runner.shard_priority(HEAVY_LABEL, ordinary), index)
        self.assertEqual(
            shard_runner.shard_priority(HEAVY_LABEL + ".test_case", ordinary), index)
        self.assertEqual(shard_runner.shard_priority(ORDINARY_LABEL, ordinary), ordinary)

    def test_exclusive_label_variants_match(self):
        with patch.object(shard_runner, "EXCLUSIVE_TEST_SHARDS", frozenset((ORDINARY_LABEL,))):
            self.assertTrue(shard_runner.is_exclusive_shard("tests/" + ORDINARY_LABEL))
            self.assertTrue(shard_runner.is_exclusive_shard(ORDINARY_LABEL + ".test_case"))
            self.assertFalse(shard_runner.is_exclusive_shard(HEAVY_LABEL))


class ShardTimeoutTest(unittest.TestCase):
    """A shard past its limit stops and reports a timeout."""

    def test_slow_shard_reports_timeout(self):
        with tempfile.TemporaryDirectory() as temporary:
            tests = Path(temporary) / "tests"
            tests.mkdir()
            (tests / "test_sleeper.py").write_text(
                "import time\nimport unittest\n\n"
                "class Sleeper(unittest.TestCase):\n"
                f"    def test_sleep(self):\n        time.sleep({SLEEP_SECONDS})\n",
                encoding="utf-8")
            environment = dict(os.environ)
            environment["PYTHONPATH"] = str(tests)
            result = shard_runner.run_test_shard(
                temporary, environment, "test_sleeper.py::Sleeper",
                "test_sleeper.Sleeper", SHORT_TIMEOUT_SECONDS)
        self.assertTrue(result.timed_out)
        self.assertLess(result.elapsed, SLEEP_SECONDS)


class TerminationReportTest(unittest.TestCase):
    """A failed stop attempt names the process and the cause on stderr."""

    def setUp(self):
        self.process = start_sleeper()
        self.addCleanup(self.stop_child)

    def stop_child(self):
        """Kill and reap the child whatever the test left behind."""
        if self.process.poll() is None:
            self.process.kill()
        self.process.wait(timeout=CHILD_EXIT_TIMEOUT_SECONDS)

    def test_taskkill_error_names_cause(self):
        stderr = io.StringIO()
        with patch.object(shard_runner.subprocess, "run", side_effect=OSError("no taskkill")):
            with contextlib.redirect_stderr(stderr):
                shard_runner.terminate_windows_process_tree(self.process)
        self.process.wait(timeout=CHILD_EXIT_TIMEOUT_SECONDS)
        report = stderr.getvalue()
        self.assertIn(f"taskkill could not stop process {self.process.pid}", report)
        self.assertIn("no taskkill", report)

    def test_taskkill_exit_names_code(self):
        stderr = io.StringIO()
        completed = subprocess.CompletedProcess(["taskkill"], TASKKILL_FAILURE_CODE)
        with patch.object(shard_runner.subprocess, "run", return_value=completed):
            with contextlib.redirect_stderr(stderr):
                shard_runner.terminate_windows_process_tree(self.process)
        self.process.wait(timeout=CHILD_EXIT_TIMEOUT_SECONDS)
        self.assertIn(f"exit code {TASKKILL_FAILURE_CODE}", stderr.getvalue())

    def test_surviving_process_is_reported(self):
        stderr = io.StringIO()
        timeout = subprocess.TimeoutExpired(SLEEP_CODE, CHILD_EXIT_TIMEOUT_SECONDS)
        with patch.object(self.process, "wait", side_effect=timeout):
            with contextlib.redirect_stderr(stderr):
                shard_runner.terminate_process_tree(self.process)
        self.assertIn(f"process {self.process.pid} did not exit", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
