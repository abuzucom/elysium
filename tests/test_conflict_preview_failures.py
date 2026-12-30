#!/usr/bin/env python3
"""Test the failure paths and bounds of the conflict preview.

A preview that cannot finish must deny, never pass. The tests drive the real
core in-process. They shrink the timeout and output limits to force the real
failure branches, and they build repositories that cross each bound.
"""
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

TESTS_DIRECTORY = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS_DIRECTORY.parent / "hooks"))
sys.path.insert(0, str(TESTS_DIRECTORY))
import _gate_core as core
import test_conflict_preview_gate as fixture

# One more conflicting path than the deny text lists.
LISTED_PLUS_ONE = core.MAX_LISTED_CONFLICTS + 1
# One more commit than a rebase preview replays.
REPLAYED_PLUS_ONE = core.MAX_REBASE_PREVIEW_COMMITS + 1
# A merge that passes the preview still denies and names the checked helper.
MERGE_HELPER = fixture.MERGE_HELPER
# The final arguments of the first Git call a preview makes.
PREVIEW_PROBE_TAIL = ["--git-path", "objects"]
# A child that outlives every preview limit. Popen.wait checks the child state
# before the timeout. A real git that exits first would finish the preview
# instead of timing out.
HANG_SECONDS = 5
HANGING_CHILD = [sys.executable, "-c", f"__import__('time').sleep({HANG_SECONDS})"]


def build_hanging_popen(real_popen, children: list):
    """Return a Popen stand-in that runs a sleeping child for the preview probe.

    Every other command runs unchanged. The child inherits the test process
    environment. The sleep ignores the environment, and the preview's reduced
    environment can stop Python from starting on Windows. Each substituted
    child joins `children`.
    """
    def start_process(command, *args, **kwargs):
        if list(command[-len(PREVIEW_PROBE_TAIL):]) != PREVIEW_PROBE_TAIL:
            return real_popen(command, *args, **kwargs)
        kwargs["env"] = None
        child = real_popen(HANGING_CHILD, *args, **kwargs)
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


class PreviewFailureTest(unittest.TestCase):
    """A preview that cannot finish denies with the cause."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.repository = Path(tempfile.mkdtemp()).resolve()
        fixture.build_fixture(cls.repository)

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.repository, True)

    def assert_failure_denies(self, verdict: tuple) -> None:
        """Assert a preview failure produced a deny that names the failure."""
        self.assertEqual(verdict[0], "deny", verdict)
        self.assertIn("preview for git merge failed", verdict[1])

    def test_timeout_denies(self) -> None:
        children = []
        self.addCleanup(stop_children, children)
        start_process = build_hanging_popen(core.subprocess.Popen, children)
        child_exit = time.monotonic() + HANG_SECONDS
        with mock.patch.object(core, "CONFLICT_PREVIEW_TIMEOUT_SECONDS", 0), \
                mock.patch.object(core.subprocess, "Popen", start_process):
            verdict = preview(self.repository, "merge", "clean")
        returned = time.monotonic()
        # A preview that stops spawning its probe through core.subprocess
        # would run the real Git and bring back the race.
        self.assertEqual(len(children), 1, "the preview probe was not substituted")
        # The core reports a timeout and a failed probe with one message. Only
        # a timeout returns before the sleeping child exits.
        self.assertLess(returned, child_exit, "the preview waited for the probe")
        self.assert_failure_denies(verdict)

    def test_output_overflow_denies(self) -> None:
        with mock.patch.object(core, "MAX_CONFIG_BYTES", 1):
            self.assert_failure_denies(preview(self.repository, "merge", "clean"))

    def test_unresolved_location_denies(self) -> None:
        self.assert_failure_denies(preview(self.repository, "-C", "$TARGET", "merge", "clean"))

    def test_missing_trusted_git_denies(self) -> None:
        with mock.patch.dict(os.environ, {"PATH": ""}):
            self.assert_failure_denies(preview(self.repository, "merge", "clean"))

    def test_outside_repository_routes_helper(self) -> None:
        outside = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, outside, True)
        verdict = preview(outside, "merge", "clean")
        self.assertEqual(verdict[0], "deny")
        self.assertIn(MERGE_HELPER, verdict[1])


class PreviewFormTest(unittest.TestCase):
    """Argument forms reach the intended preview or passthrough."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.repository = Path(tempfile.mkdtemp()).resolve()
        fixture.build_fixture(cls.repository)

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.repository, True)

    def test_passthrough_forms(self) -> None:
        for arguments in (("cherry-pick",),
                          ("rebase", "no-such-revision"), ("am", "--abort"), ("stash",),
                          ("stash", "apply", "1"), ("checkout", "--", "file.txt")):
            with self.subTest(arguments=arguments):
                self.assertEqual(preview(self.repository, *arguments), ("", ""))

    def test_clean_merge_forms_route_helper(self) -> None:
        for arguments in (("merge", "--", "clean"), ("merge", "-")):
            with self.subTest(arguments=arguments):
                verdict = preview(self.repository, *arguments)
                self.assertEqual(verdict[0], "deny")
                self.assertIn(MERGE_HELPER, verdict[1])

    def test_attached_strategy_option_denies(self) -> None:
        verdict = preview(self.repository, "merge", "-Xours", "clean")
        self.assertEqual(verdict[0], "deny")
        self.assertIn("cannot be previewed", verdict[1])

    def test_extra_rebase_operands_deny(self) -> None:
        verdict = preview(self.repository, "rebase", "clean", "other", "main")
        self.assertEqual(verdict[0], "deny")
        self.assertIn("extra operands", verdict[1])


class PreviewBoundTest(unittest.TestCase):
    """The deny text and the rebase replay both stay bounded."""

    def make_repository(self) -> Path:
        """Return an empty scratch repository on branch main."""
        repository = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, repository, True)
        fixture.run_git(repository, "init", "--quiet", "--initial-branch=main")
        return repository

    def test_long_conflict_list_truncates(self) -> None:
        repository = self.make_repository()
        names = [f"file{index:02d}.txt" for index in range(LISTED_PLUS_ONE)]
        for content, branch in (("base", None), ("main", None), ("side", "side")):
            if branch:
                fixture.run_git(repository, "switch", "--quiet", "-c", branch, "HEAD~1")
            for name in names:
                (repository / name).write_text(content + "\n", encoding="utf-8")
            fixture.run_git(repository, "add", "--all")
            fixture.run_git(repository, "commit", "--quiet", "-m", content)
        fixture.run_git(repository, "switch", "--quiet", "main")
        verdict = preview(repository, "merge", "side")
        self.assertEqual(verdict[0], "deny")
        self.assertIn("and 1 more", verdict[1])

    def test_long_rebase_denies(self) -> None:
        repository = self.make_repository()
        fixture.write_and_commit(repository, fixture.CONFLICT_FILE, "base\n", "base")
        fixture.run_git(repository, "branch", "base")
        for index in range(REPLAYED_PLUS_ONE):
            fixture.run_git(repository, "commit", "--quiet", "--allow-empty", "-m", str(index))
        verdict = preview(repository, "rebase", "base")
        self.assertEqual(verdict[0], "deny")
        self.assertIn(f"more than {core.MAX_REBASE_PREVIEW_COMMITS} commits", verdict[1])


if __name__ == "__main__":
    unittest.main()
