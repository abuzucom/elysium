#!/usr/bin/env python3
"""Only label lines in approval-protected paths unlock the CI label exemption.

A change to a path in the integrity checker protected set needs the human
approval label. A label line elsewhere costs nothing to add, so it never
unlocks the Rule 23 exemption.
"""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPOSITORY_ROOT / "hooks"))
sys.path.insert(0, str(REPOSITORY_ROOT / "scripts"))
import _gate_core as core
import check_gate_pr_integrity

from tests.shard_guard_timeout import read_guard_timeout_seconds

GIT_TIMEOUT_SECONDS = read_guard_timeout_seconds()
LABEL = sorted(core.CI_REQUIRED_LABELS)[0]
REMINDER = f"Waiting on the {LABEL} label."
IDENTITY = ["-c", "user.name=Example Tester", "-c", "user.email=tester@example.invalid",
            "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null"]


def run_git(root: Path, *arguments: str) -> None:
    """Run one Git command in `root` and fail the test on a nonzero exit."""
    subprocess.run(["git", "-C", str(root), *IDENTITY, *arguments], check=True,
                   capture_output=True, timeout=GIT_TIMEOUT_SECONDS)


def repository_with_change(test_case: unittest.TestCase, relative_path: str) -> Path:
    """Return a feature branch that adds one label line at `relative_path`."""
    temporary = tempfile.TemporaryDirectory()
    test_case.addCleanup(temporary.cleanup)
    root = Path(temporary.name).resolve()
    run_git(root, "init", "-q", "-b", "main")
    run_git(root, "commit", "-q", "--allow-empty", "-m", "base")
    run_git(root, "switch", "-q", "-c", "feat/example-work")
    target = root / relative_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(f"require {LABEL}\n", encoding="utf-8")
    run_git(root, "add", relative_path)
    run_git(root, "commit", "-q", "-m", "feature")
    # Stand in for a push. Only the pushed branch counts as label-check work.
    run_git(root, "update-ref", "refs/remotes/origin/feat/example-work", "HEAD")
    return root


class ExemptionScopeTest(unittest.TestCase):
    """The exemption follows the integrity checker protected set."""

    def test_unprotected_label_line_blocks(self) -> None:
        root = repository_with_change(self, "notes/dummy.txt")
        self.assertFalse(core.branch_changes_ci_label(str(root)))
        self.assertTrue(core.ci_label_reminder_blocked(REMINDER, str(root)))

    def test_protected_prefix_line_exempts(self) -> None:
        prefix = check_gate_pr_integrity.PROTECTED_PREFIXES[0]
        root = repository_with_change(self, f"{prefix}label_check.py")
        self.assertTrue(core.branch_changes_ci_label(str(root)))

    def test_protected_file_line_exempts(self) -> None:
        root = repository_with_change(self, "scripts/check_gate_pr_integrity.py")
        self.assertTrue(core.branch_changes_ci_label(str(root)))

    def test_protected_case_variant_exempts(self) -> None:
        root = repository_with_change(self, ".GitHub/Workflows/gate.yml")
        self.assertTrue(core.branch_changes_ci_label(str(root)))


class CheckerLoadFailureTest(unittest.TestCase):
    """A checker that fails to load leaves no exemption."""

    def setUp(self):
        core.label_check_pathspecs.cache_clear()
        self.addCleanup(core.label_check_pathspecs.cache_clear)

    def assert_no_exemption(self, checker_parts: tuple) -> None:
        """Assert a protected label line exempts nothing with `checker_parts`."""
        root = repository_with_change(self, "scripts/check_gate_pr_integrity.py")
        with patch.object(core, "CI_LABEL_CHECKER_PARTS", checker_parts):
            self.assertEqual(core.label_check_pathspecs(), ())
            self.assertFalse(core.branch_changes_ci_label(str(root)))

    def test_missing_checker_keeps_block(self) -> None:
        self.assert_no_exemption(("scripts", "absent_checker.py"))

    def test_unloadable_checker_keeps_block(self) -> None:
        self.assert_no_exemption(("scripts", "absent_checker.txt"))


if __name__ == "__main__":
    unittest.main()
