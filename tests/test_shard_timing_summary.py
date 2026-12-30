#!/usr/bin/env python3
"""The suite runner records every shard time and prints a timing summary.

A Windows runner image moves the suite time by minutes. Per-class times
from one run let a fixture change be compared against a baseline on the
same image.
"""
import contextlib
import io
import tempfile
import unittest
from pathlib import Path

from scripts import run_tests

SUITE_TIMEOUT_SECONDS = 30
WORKER_COUNT = 2
SHORT_SHARD_SECONDS = 1.0
LONG_SHARD_SECONDS = 3.0
WALL_SECONDS = 2.0
LISTED_LIMIT = 1
# The slow synthetic class sleeps this long, so its recorded time must reach it.
SLOW_SHARD_SLEEP_SECONDS = 1.0
# The failing synthetic class sleeps this long before it fails.
FAILED_SHARD_SLEEP_SECONDS = 0.5
SUMMARY_PREFIX = run_tests.TIMING_SUMMARY_PREFIX


class TimingSummaryFormatTest(unittest.TestCase):
    """The summary states totals and lists the slowest shards first."""

    def setUp(self):
        self.timings = [("short.py::Short", SHORT_SHARD_SECONDS),
                        ("long.py::Long", LONG_SHARD_SECONDS)]

    def test_summary_reports_totals(self):
        lines = run_tests.format_timing_summary(self.timings, WALL_SECONDS)
        self.assertEqual(
            lines[0],
            f"{SUMMARY_PREFIX} 2 measured shards, 4.0 worker-seconds, "
            "2.0 shard wall seconds, 2.00 average busy workers")

    def test_summary_orders_slowest_first(self):
        lines = run_tests.format_timing_summary(self.timings, WALL_SECONDS)
        self.assertEqual(lines[1:], [
            f"{SUMMARY_PREFIX} 3.0s long.py::Long",
            f"{SUMMARY_PREFIX} 1.0s short.py::Short",
        ])

    def test_summary_limits_listed_shards(self):
        lines = run_tests.format_timing_summary(
            self.timings, WALL_SECONDS, limit=LISTED_LIMIT)
        self.assertEqual(lines[1:], [f"{SUMMARY_PREFIX} 3.0s long.py::Long"])

    def test_zero_wall_omits_average(self):
        lines = run_tests.format_timing_summary(self.timings, 0.0)
        self.assertEqual(
            lines[0],
            f"{SUMMARY_PREFIX} 2 measured shards, 4.0 worker-seconds, "
            "0.0 shard wall seconds")


class TimingCollectionTest(unittest.TestCase):
    """A real suite run records one time per shard, failures included."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        (self.root / "tests").mkdir()

    def write_test(self, name: str, body: str) -> None:
        """Write one synthetic test module."""
        (self.root / "tests" / name).write_text(body, encoding="utf-8")

    def test_suite_records_every_shard(self):
        self.write_test(
            "test_pair.py",
            "import time\nimport unittest\n\n"
            "class Fast(unittest.TestCase):\n"
            "    def test_fast(self):\n        self.assertTrue(True)\n\n"
            "class Slow(unittest.TestCase):\n"
            "    def test_slow(self):\n"
            f"        time.sleep({SLOW_SHARD_SLEEP_SECONDS})\n",
        )
        timings = []
        result = run_tests.run_suite(
            str(self.root), workers=WORKER_COUNT, timeout=SUITE_TIMEOUT_SECONDS,
            timings=timings)
        self.assertEqual(result, 0)
        recorded = dict(timings)
        self.assertEqual(sorted(recorded), ["test_pair.py::Fast", "test_pair.py::Slow"])
        self.assertGreaterEqual(recorded["test_pair.py::Slow"], SLOW_SHARD_SLEEP_SECONDS)
        self.assertLess(recorded["test_pair.py::Fast"], recorded["test_pair.py::Slow"])
        self.assertGreater(recorded["test_pair.py::Fast"], 0.0)

    def test_failed_shard_records_time(self):
        self.write_test(
            "test_failure.py",
            "import time\nimport unittest\n\n"
            "class Failure(unittest.TestCase):\n"
            "    def test_failure(self):\n"
            f"        time.sleep({FAILED_SHARD_SLEEP_SECONDS})\n"
            "        self.fail('expected failure')\n",
        )
        timings = []
        result = run_tests.run_suite(
            str(self.root), workers=1, timeout=SUITE_TIMEOUT_SECONDS, timings=timings)
        self.assertEqual(result, 1)
        self.assertEqual([label for label, _elapsed in timings],
                         ["test_failure.py::Failure"])
        self.assertGreaterEqual(timings[0][1], FAILED_SHARD_SLEEP_SECONDS)
        self.assertLess(timings[0][1], SUITE_TIMEOUT_SECONDS)

    def test_suite_prints_timing_summary(self):
        self.write_test(
            "test_single.py",
            "import unittest\n\n"
            "class Single(unittest.TestCase):\n"
            "    def test_single(self):\n        self.assertTrue(True)\n",
        )
        output = io.StringIO()
        timings = []
        with contextlib.redirect_stdout(output):
            result = run_tests.run_suite(
                str(self.root), workers=1, timeout=SUITE_TIMEOUT_SECONDS,
                timings=timings)
        self.assertEqual(result, 0)
        self.assertEqual([label for label, _elapsed in timings],
                         ["test_single.py::Single"])
        elapsed = timings[0][1]
        lines = output.getvalue().splitlines()
        summary = [line for line in lines if line.startswith(SUMMARY_PREFIX)]
        self.assertEqual(len(summary), 2)
        self.assertTrue(summary[0].startswith(
            f"{SUMMARY_PREFIX} 1 measured shards, {elapsed:.1f} worker-seconds, "))
        self.assertEqual(summary[1], f"{SUMMARY_PREFIX} {elapsed:.1f}s test_single.py::Single")

    def test_discovery_error_prints_no_summary(self):
        output = io.StringIO()
        errors = io.StringIO()
        timings = []
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            result = run_tests.run_suite(
                str(self.root), workers=1, timeout=SUITE_TIMEOUT_SECONDS,
                timings=timings)
        self.assertEqual(result, 1)
        self.assertEqual(timings, [])
        self.assertNotIn(SUMMARY_PREFIX, output.getvalue())
        self.assertIn("test discovery failed", errors.getvalue())


if __name__ == "__main__":
    unittest.main()
