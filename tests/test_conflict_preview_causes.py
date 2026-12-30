#!/usr/bin/env python3
"""A failed conflict preview names its cause, and one slow Git call can finish.

The tests drive the real core in-process against a real fixture repository.
Only the merge-tree child changes. It exits with a fixed code, sleeps, or
runs the real merge-tree after a delay.
"""
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TESTS_DIRECTORY = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS_DIRECTORY.parent / "hooks"))
sys.path.insert(0, str(TESTS_DIRECTORY))
import _gate_core as core
import test_conflict_preview_gate as fixture

MERGE_TREE = "merge-tree"
FAILED_EXIT_CODE = 128
EXIT_CODE = f"import sys; sys.exit({FAILED_EXIT_CODE})"
HANG_SECONDS = 5
HANG_CODE = f"import time; time.sleep({HANG_SECONDS})"
SHORT_CALL_SECONDS = 1
# Longer than a 5 s per-call limit and shorter than the 10 s preview total.
SLOW_CALL_SECONDS = 6
# The slow-call test lifts the total so only the per-call limit applies.
LIFTED_TOTAL_SECONDS = 60
DELAYED_GIT_CODE = ("import subprocess, sys, time; time.sleep(float(sys.argv[1])); "
                    "sys.exit(subprocess.call(sys.argv[2:]))")


def build_merge_tree_popen(real_popen, child_command, children: list, delayed: bool = False):
    """Return a Popen stand-in that replaces only the merge-tree child.

    A delayed child runs the real merge-tree command after its sleep. Each
    child gets the test environment plus the preview variables. The
    preview's reduced environment can stop Python from starting on Windows.
    """
    def start_process(command, *args, **kwargs):
        if MERGE_TREE not in command:
            return real_popen(command, *args, **kwargs)
        environment = dict(os.environ)
        environment.update(kwargs.get("env") or {})
        kwargs["env"] = environment
        replacement = list(child_command) + (list(command) if delayed else [])
        child = real_popen(replacement, *args, **kwargs)
        children.append(child)
        return child
    return start_process


def stop_children(children: list) -> None:
    """Kill and reap every substituted child that still runs."""
    for child in children:
        if child.poll() is None:
            child.kill()
        child.wait()


def preview(repository: Path, *arguments: str) -> tuple:
    """Return the conflict preview verdict for one git argument list."""
    args = list(arguments)
    subcommand, rest = core.git_subcommand(args)
    return core.conflict_preview_verdict(subcommand, rest, args, str(repository))


class PreviewCauseTest(unittest.TestCase):
    """Each failure names the cause the preview observed."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.repository = Path(tempfile.mkdtemp()).resolve()
        fixture.build_fixture(cls.repository)

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.repository, True)

    def preview_with_child(self, child_command: list, delayed: bool = False) -> tuple:
        """Run a clean merge preview with the merge-tree child replaced."""
        children = []
        self.addCleanup(stop_children, children)
        start_process = build_merge_tree_popen(
            core.subprocess.Popen, child_command, children, delayed)
        with mock.patch.object(core.subprocess, "Popen", start_process):
            verdict = preview(self.repository, "merge", "clean")
        self.assertEqual(len(children), 1, "the merge-tree child was not substituted")
        return verdict

    def test_exit_code_names_code(self) -> None:
        verdict = self.preview_with_child([sys.executable, "-c", EXIT_CODE])
        self.assertEqual(verdict[0], "deny", verdict)
        self.assertIn("did not finish within its limits", verdict[1])
        self.assertIn(f"exit code {FAILED_EXIT_CODE}", verdict[1])

    def test_timeout_names_timeout(self) -> None:
        with mock.patch.object(core, "CONFLICT_PREVIEW_TIMEOUT_SECONDS", SHORT_CALL_SECONDS):
            verdict = self.preview_with_child([sys.executable, "-c", HANG_CODE])
        self.assertEqual(verdict[0], "deny", verdict)
        self.assertIn("timed out", verdict[1])

    def test_output_overflow_names_output(self) -> None:
        with mock.patch.object(core, "MAX_CONFIG_BYTES", 1):
            verdict = preview(self.repository, "merge", "clean")
        self.assertEqual(verdict[0], "deny", verdict)
        self.assertIn("output", verdict[1])


class SlowGitCallTest(unittest.TestCase):
    """One Git call can use the whole preview total, not a smaller share."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.repository = Path(tempfile.mkdtemp()).resolve()
        fixture.build_fixture(cls.repository)

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.repository, True)

    def test_slow_merge_tree_finishes(self) -> None:
        children = []
        self.addCleanup(stop_children, children)
        delay = [sys.executable, "-c", DELAYED_GIT_CODE, str(SLOW_CALL_SECONDS)]
        start_process = build_merge_tree_popen(
            core.subprocess.Popen, delay, children, delayed=True)
        with mock.patch.object(core, "CONFLICT_PREVIEW_TOTAL_SECONDS", LIFTED_TOTAL_SECONDS), \
                mock.patch.object(core.subprocess, "Popen", start_process):
            verdict = preview(self.repository, "merge", "clean")
        self.assertEqual(len(children), 1, "the merge-tree child was not substituted")
        self.assertEqual(verdict[0], "deny", verdict)
        self.assertIn(fixture.MERGE_HELPER, verdict[1])


if __name__ == "__main__":
    unittest.main()
