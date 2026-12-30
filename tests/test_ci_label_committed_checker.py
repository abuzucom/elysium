#!/usr/bin/env python3
"""The CI label exemption reads protected paths from the committed checker.

A working-tree edit to the integrity checker costs nothing. The exemption
therefore reads the checker as committed at HEAD of the policy root and
parses it as data. It never executes the checker.
"""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPOSITORY_ROOT / "hooks"))
import _gate_core as core

from tests.shard_guard_timeout import read_guard_timeout_seconds

GIT_TIMEOUT_SECONDS = read_guard_timeout_seconds()
LABEL = sorted(core.CI_REQUIRED_LABELS)[0]
CHECKER_PATH = Path(*core.CI_LABEL_CHECKER_PARTS)
PATHSPEC = core.LITERAL_ICASE_PATHSPEC
VALID_CHECKER = ('PROTECTED_PREFIXES = (\n    "hooks/",\n)\n'
                 'PROTECTED_FILES = frozenset({\n    "AGENTS.md",\n})\n')
WIDENED_CHECKER = ('PROTECTED_PREFIXES = (\n    "hooks/",\n    "notes/",\n)\n'
                   'PROTECTED_FILES = frozenset({\n    "AGENTS.md",\n})\n')
IDENTITY = ["-c", "user.name=Example Tester", "-c", "user.email=tester@example.invalid",
            "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null"]


def run_git(root: Path, *arguments: str) -> None:
    """Run one Git command in `root` and fail the test on a nonzero exit."""
    subprocess.run(["git", "-C", str(root), *IDENTITY, *arguments], check=True,
                   capture_output=True, timeout=GIT_TIMEOUT_SECONDS)


def make_directory(test_case: unittest.TestCase) -> Path:
    """Return a temporary directory removed after the test."""
    temporary = tempfile.TemporaryDirectory()
    test_case.addCleanup(temporary.cleanup)
    return Path(temporary.name).resolve()


def write_checker(root: Path, source: str) -> None:
    """Write `source` as the integrity checker under `root`."""
    target = root / CHECKER_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(source, encoding="utf-8")


def policy_root_with(test_case: unittest.TestCase, committed: str) -> Path:
    """Return a Git policy root whose HEAD holds `committed` as the checker."""
    root = make_directory(test_case)
    run_git(root, "init", "-q", "-b", "main")
    write_checker(root, committed)
    run_git(root, "add", str(CHECKER_PATH))
    run_git(root, "commit", "-q", "-m", "checker")
    return root


def project_with_note_label(test_case: unittest.TestCase) -> Path:
    """Return a feature branch that adds a label line under notes/."""
    root = make_directory(test_case)
    run_git(root, "init", "-q", "-b", "main")
    run_git(root, "commit", "-q", "--allow-empty", "-m", "base")
    run_git(root, "switch", "-q", "-c", "feat/example-work")
    target = root / "notes" / "dummy.txt"
    target.parent.mkdir(parents=True)
    target.write_text(f"require {LABEL}\n", encoding="utf-8")
    run_git(root, "add", "notes/dummy.txt")
    run_git(root, "commit", "-q", "-m", "feature")
    return root


class CommittedCheckerTest(unittest.TestCase):
    """Only the committed checker defines the protected paths."""

    def setUp(self):
        core.label_check_pathspecs.cache_clear()
        self.addCleanup(core.label_check_pathspecs.cache_clear)

    def pathspecs_for(self, root: Path) -> tuple:
        """Return the pathspecs with `root` as the policy root."""
        with patch.object(core, "policy_root", return_value=str(root)):
            return core.label_check_pathspecs()

    def test_committed_checker_paths_load(self) -> None:
        root = policy_root_with(self, VALID_CHECKER)
        self.assertEqual(self.pathspecs_for(root), (f"{PATHSPEC}hooks/", f"{PATHSPEC}AGENTS.md"))

    def test_working_tree_edit_ignored(self) -> None:
        root = policy_root_with(self, VALID_CHECKER)
        write_checker(root, WIDENED_CHECKER)
        project = project_with_note_label(self)
        with patch.object(core, "policy_root", return_value=str(root)):
            self.assertNotIn(f"{PATHSPEC}notes/", core.label_check_pathspecs())
            self.assertFalse(core.branch_changes_ci_label(str(project)))

    def test_uncommitted_checker_yields_nothing(self) -> None:
        root = make_directory(self)
        run_git(root, "init", "-q", "-b", "main")
        run_git(root, "commit", "-q", "--allow-empty", "-m", "base")
        write_checker(root, VALID_CHECKER)
        self.assertEqual(self.pathspecs_for(root), ())

    def test_non_git_root_yields_nothing(self) -> None:
        root = make_directory(self)
        write_checker(root, VALID_CHECKER)
        self.assertEqual(self.pathspecs_for(root), ())


class CheckerShapeTest(unittest.TestCase):
    """A checker outside the expected literal shape yields no paths."""

    def assert_no_paths(self, source: str) -> None:
        """Assert `source` parses to no protected paths."""
        self.assertEqual(core.parse_protected_paths(source.encode("utf-8")), ())

    def test_nonliteral_prefixes_yield_nothing(self) -> None:
        self.assert_no_paths('PROTECTED_PREFIXES = tuple(["hooks/"])\n'
                             'PROTECTED_FILES = frozenset({"AGENTS.md"})\n')

    def test_plain_set_files_yield_nothing(self) -> None:
        self.assert_no_paths('PROTECTED_PREFIXES = ("hooks/",)\n'
                             'PROTECTED_FILES = {"AGENTS.md"}\n')

    def test_non_string_entry_yields_nothing(self) -> None:
        self.assert_no_paths('PROTECTED_PREFIXES = ("hooks/", 1)\n'
                             'PROTECTED_FILES = frozenset({"AGENTS.md"})\n')

    def test_missing_name_yields_nothing(self) -> None:
        self.assert_no_paths('PROTECTED_PREFIXES = ("hooks/",)\n')

    def test_invalid_syntax_yields_nothing(self) -> None:
        self.assert_no_paths("PROTECTED_PREFIXES = (\n")


if __name__ == "__main__":
    unittest.main()
