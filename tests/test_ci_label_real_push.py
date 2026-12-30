#!/usr/bin/env python3
"""The pushed branch probe follows a real push and rejects bad input.

A local bare repository stands in for `origin`, so `git push` moves the
tracking ref the same way a push to GitHub does.
"""
import contextlib
import io
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPOSITORY_ROOT / "hooks"))
import _gate_core as core
import _git_probe

from tests.shard_guard_timeout import read_guard_timeout_seconds

GIT_TIMEOUT_SECONDS = read_guard_timeout_seconds()
LABEL = sorted(core.CI_REQUIRED_LABELS)[0]
FEATURE_BRANCH = "feat/example-work"
# A non-ASCII branch name. Strict UTF-8 decoding must still resolve it.
UNICODE_BRANCH = "feat/café-work"
FIXTURE_PATH = "hooks/check.txt"
MISSING_REF_NOTE = "no origin tracking ref"
IDENTITY = ["-c", "user.name=Example Tester", "-c", "user.email=tester@example.invalid",
            "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null"]


def run_git(root: Path, *arguments: str) -> None:
    """Run one Git command in `root` and fail the test on a nonzero exit."""
    subprocess.run(["git", "-C", str(root), *IDENTITY, *arguments], check=True,
                   capture_output=True, timeout=GIT_TIMEOUT_SECONDS)


def labeled_branch(test_case: unittest.TestCase, branch: str, with_remote: bool) -> Path:
    """Return a work tree whose `branch` commits a label line on a protected path."""
    temporary = tempfile.TemporaryDirectory()
    test_case.addCleanup(temporary.cleanup)
    base = Path(temporary.name).resolve()
    root = base / "work"
    root.mkdir()
    run_git(root, "init", "-q", "-b", "main")
    run_git(root, "commit", "-q", "--allow-empty", "-m", "base")
    run_git(root, "switch", "-q", "-c", branch)
    fixture = root / FIXTURE_PATH
    fixture.parent.mkdir(parents=True)
    fixture.write_text(f"require {LABEL}\n", encoding="utf-8")
    run_git(root, "add", FIXTURE_PATH)
    run_git(root, "commit", "-q", "-m", "feature")
    if with_remote:
        remote = base / "origin.git"
        run_git(base, "init", "-q", "--bare", str(remote))
        run_git(root, "remote", "add", "origin", str(remote))
    return root


def probe_with_stderr(root: Path) -> tuple:
    """Return the exemption verdict and the stderr text it printed."""
    captured = io.StringIO()
    with contextlib.redirect_stderr(captured):
        verdict = core.branch_changes_ci_label(str(root))
    return verdict, captured.getvalue()


class RealPushTest(unittest.TestCase):
    """A real push to a local bare remote unlocks the exemption."""

    def test_real_push_exempts(self) -> None:
        root = labeled_branch(self, FEATURE_BRANCH, with_remote=True)
        self.assertFalse(core.branch_changes_ci_label(str(root)))
        run_git(root, "push", "-q", "-u", "origin", FEATURE_BRANCH)
        self.assertTrue(core.branch_changes_ci_label(str(root)))

    def test_unicode_branch_push_exempts(self) -> None:
        root = labeled_branch(self, UNICODE_BRANCH, with_remote=True)
        run_git(root, "push", "-q", "-u", "origin", UNICODE_BRANCH)
        self.assertTrue(core.branch_changes_ci_label(str(root)))


class MissingRemoteTest(unittest.TestCase):
    """A branch without an origin tracking ref blocks and says why."""

    def test_no_remote_names_reason(self) -> None:
        root = labeled_branch(self, FEATURE_BRANCH, with_remote=False)
        verdict, stderr = probe_with_stderr(root)
        self.assertFalse(verdict)
        self.assertIn(MISSING_REF_NOTE, stderr)


class ProbeInputTest(unittest.TestCase):
    """The probe rejects an option-shaped head and undecodable ref output."""

    def test_option_head_rejected(self) -> None:
        root = labeled_branch(self, FEATURE_BRANCH, with_remote=False)
        # The wrap keeps real Git behavior and records each call. Without the
        # guard, the merge base lookup would reach Git before failing.
        with patch.object(_git_probe, "_run_bounded",
                          wraps=_git_probe._run_bounded) as git_runner:
            verdict = _git_probe.diff_changes_lines(
                str(root), ("refs/heads/main",), LABEL, (), "--output=probe.txt")
        self.assertIsNone(verdict)
        git_runner.assert_not_called()
        self.assertFalse((root / "probe.txt").exists())

    def test_undecodable_branch_rejected(self) -> None:
        root = labeled_branch(self, FEATURE_BRANCH, with_remote=False)
        original = _git_probe._run_bounded

        def fake_symbolic_ref(command: list):
            """Return invalid UTF-8 for symbolic-ref and run every other command."""
            if "symbolic-ref" in command:
                return b"refs/heads/\xff\n"
            return original(command)

        with patch.object(_git_probe, "_run_bounded", side_effect=fake_symbolic_ref):
            self.assertIsNone(_git_probe.pushed_head(str(root)))


if __name__ == "__main__":
    unittest.main()
