#!/usr/bin/env python3
"""The Windows test job alone raises the per-shard time limit.

A Windows runner starts processes and writes files many times slower than a
Linux runner. Healthy shards that take about one second on Linux took 30 to
32 seconds there and crossed the 30 second default. The Linux and macOS jobs
keep the default, so a shard that really slows down still fails there.
"""
import unittest
from pathlib import Path

import yaml

from scripts import check_hook_coverage

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "sync-check.yml"
WINDOWS_JOB = "tests-windows"
RUN_TESTS_COMMAND = "python scripts/run_tests.py"
WINDOWS_SHARD_TIMEOUT = "90"


def load_jobs() -> dict:
    """Return the jobs mapping of the sync check workflow."""
    document = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    return document["jobs"]


def run_tests_step(job: dict) -> dict:
    """Return the one step of a job that runs the parallel test runner."""
    steps = [step for step in job["steps"] if step.get("run") == RUN_TESTS_COMMAND]
    if len(steps) != 1:
        raise AssertionError(f"expected one run_tests.py step, found {len(steps)}")
    return steps[0]


class WindowsShardTimeoutTest(unittest.TestCase):
    """Only the Windows job sets the shard timeout variable."""

    def test_windows_step_sets_timeout(self):
        step = run_tests_step(load_jobs()[WINDOWS_JOB])
        variables = step.get("env", {})
        self.assertEqual(
            variables.get(check_hook_coverage.TIMEOUT_VARIABLE), WINDOWS_SHARD_TIMEOUT)

    def test_windows_timeout_passes_limits(self):
        environment = {check_hook_coverage.TIMEOUT_VARIABLE: WINDOWS_SHARD_TIMEOUT}
        _workers, timeout = check_hook_coverage.read_test_limits(environment)
        self.assertEqual(timeout, int(WINDOWS_SHARD_TIMEOUT))
        self.assertGreater(timeout, check_hook_coverage.TEST_SHARD_TIMEOUT_SECONDS)
        self.assertLess(timeout, check_hook_coverage.RESOURCE_SHARD_TIMEOUT_SECONDS)

    def test_other_jobs_keep_default(self):
        for name, job in load_jobs().items():
            if name == WINDOWS_JOB:
                continue
            for step in job.get("steps", ()):
                with self.subTest(job=name, step=step.get("name")):
                    self.assertNotIn(
                        check_hook_coverage.TIMEOUT_VARIABLE, step.get("env", {}))
            with self.subTest(job=name):
                self.assertNotIn(check_hook_coverage.TIMEOUT_VARIABLE, job.get("env", {}))


if __name__ == "__main__":
    unittest.main()
