#!/usr/bin/env python3
"""The CI label exemption matches the label in any letter case.

The outbound detector matches a CI-required label case-insensitively. The
branch diff probe must apply the same comparison, or a protected-path change
that spells the label in capitals keeps the block.
"""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPOSITORY_ROOT / "hooks"))
sys.path.insert(0, str(REPOSITORY_ROOT / "scripts"))
import _gate_core as core
import check_gate_pr_integrity

from tests.shard_guard_timeout import read_guard_timeout_seconds

GIT_TIMEOUT_SECONDS = read_guard_timeout_seconds()
LABEL = sorted(core.CI_REQUIRED_LABELS)[0]
IDENTITY = ["-c", "user.name=Example Tester", "-c", "user.email=tester@example.invalid",
            "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null"]


def run_git(root: Path, *arguments: str) -> None:
    """Run one Git command in `root` and fail the test on a nonzero exit."""
    subprocess.run(["git", "-C", str(root), *IDENTITY, *arguments], check=True,
                   capture_output=True, timeout=GIT_TIMEOUT_SECONDS)


def repository_with_line(test_case: unittest.TestCase, relative_path: str, line: str) -> Path:
    """Return a feature branch that adds `line` at `relative_path`."""
    temporary = tempfile.TemporaryDirectory()
    test_case.addCleanup(temporary.cleanup)
    root = Path(temporary.name).resolve()
    run_git(root, "init", "-q", "-b", "main")
    run_git(root, "commit", "-q", "--allow-empty", "-m", "base")
    run_git(root, "switch", "-q", "-c", "feat/example-work")
    target = root / relative_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(line + "\n", encoding="utf-8")
    run_git(root, "add", relative_path)
    run_git(root, "commit", "-q", "-m", "feature")
    # Stand in for a push. Only the pushed branch counts as label-check work.
    run_git(root, "update-ref", "refs/remotes/origin/feat/example-work", "HEAD")
    return root


class UppercaseLabelExemptionTest(unittest.TestCase):
    """The probe compares label spellings without regard to case."""

    def test_uppercase_protected_label_exempts(self) -> None:
        prefix = check_gate_pr_integrity.PROTECTED_PREFIXES[0]
        root = repository_with_line(self, f"{prefix}label_check.py",
                                    f"require {LABEL.upper()}")
        self.assertTrue(core.branch_changes_ci_label(str(root)))

    def test_mixed_case_unprotected_label_blocks(self) -> None:
        root = repository_with_line(self, "notes/dummy.txt", f"require {LABEL.title()}")
        self.assertFalse(core.branch_changes_ci_label(str(root)))
        self.assertTrue(core.ci_label_reminder_blocked(LABEL.upper(), str(root)))


if __name__ == "__main__":
    unittest.main()
