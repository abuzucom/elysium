#!/usr/bin/env python3
"""An adopter list on the base branch extends the protected gate paths."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CHECKER = ROOT / "scripts" / "check_gate_pr_integrity.py"
LOCAL_LIST = "hooks/protected-paths.local.txt"
TIMEOUT_SECONDS = 60
LABEL_FAILURE = "require the gate-change-approved label"
OVERSIZE_BYTES = 8193
OVERSIZE_ENTRIES = 257


def run_git(repository: Path, *arguments: str) -> str:
    """Run one real git command in a throwaway repository."""
    result = subprocess.run(["git", *arguments], cwd=repository, check=True,
                            capture_output=True, text=True)
    return result.stdout.strip()


class LocalPathsFixture(unittest.TestCase):
    """Build a base commit and a head commit in a scratch repository."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.repository = Path(temporary.name).resolve()
        run_git(self.repository, "init", "-q", "-b", "main")
        run_git(self.repository, "config", "user.name", "Test User")
        run_git(self.repository, "config", "user.email", "test@example.com")
        self.write("README.md", "# Fixture\n")

    def write(self, relative: str, text: str) -> None:
        """Write one file below the fixture repository."""
        path = self.repository / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")

    def commit(self) -> str:
        """Commit every change and return the commit SHA."""
        run_git(self.repository, "add", "-A")
        run_git(self.repository, "commit", "-q", "--allow-empty", "-m", "test: add fixture")
        return run_git(self.repository, "rev-parse", "HEAD")

    def check(self, base: str, head: str) -> subprocess.CompletedProcess:
        """Run the checker against one base and head with no labels."""
        return subprocess.run(
            [sys.executable, str(CHECKER), "--base", base, "--head", head,
             "--pr-number", "1", "--labels-json", json.dumps([])],
            cwd=self.repository, capture_output=True, text=True,
            timeout=TIMEOUT_SECONDS, check=False)

    def change_after(self, base_list, changed: str) -> subprocess.CompletedProcess:
        """Commit an optional base list, change one path, and run the checker."""
        if base_list is not None:
            self.write(LOCAL_LIST, base_list)
        base = self.commit()
        self.write(changed, "changed\n")
        head = self.commit()
        return self.check(base, head)


class LocalPathsTest(LocalPathsFixture):
    """Base entries widen the label gate. Head entries never count."""

    def test_prefix_entry_requires_label(self):
        result = self.change_after("tools/git-hooks/\n", "tools/git-hooks/pre-push")
        self.assertEqual(result.returncode, 1)
        self.assertIn(LABEL_FAILURE, result.stderr)

    def test_exact_entry_folds_case(self):
        result = self.change_after("tools/git_policy_hook.py\n", "Tools/Git_Policy_Hook.py")
        self.assertEqual(result.returncode, 1)
        self.assertIn(LABEL_FAILURE, result.stderr)

    def test_exact_entry_skips_siblings(self):
        result = self.change_after("tools/git_policy_hook.py\n", "tools/other.py")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_comment_lines_add_nothing(self):
        result = self.change_after("# tools/\n\n", "tools/other.py")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_missing_list_keeps_defaults(self):
        result = self.change_after(None, "tools/git-hooks/pre-push")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_working_tree_list_ignored(self):
        base = self.commit()
        self.write("tools/x.py", "changed\n")
        head = self.commit()
        self.write(LOCAL_LIST, "tools/\n")
        result = self.check(base, head)
        self.assertEqual(result.returncode, 0, result.stderr)


class InvalidListTest(LocalPathsFixture):
    """An unusable base list fails closed without echoing its entries."""

    def assert_rejected(self, base_list: str, marker: str) -> None:
        """Assert one invalid list fails and keeps its content out of stderr."""
        result = self.change_after(base_list, "README.md")
        self.assertEqual(result.returncode, 1)
        self.assertIn("protected-paths.local.txt", result.stderr)
        self.assertNotIn(marker, result.stderr)

    def test_parent_reference_rejected(self):
        self.assert_rejected("tools/../secret-marker\n", "secret-marker")

    def test_absolute_entry_rejected(self):
        self.assert_rejected("/abs-marker\n", "abs-marker")

    def test_backslash_entry_rejected(self):
        self.assert_rejected("tools\\slash-marker\n", "slash-marker")

    def test_non_ascii_entry_rejected(self):
        self.assert_rejected("tools/café-marker\n", "marker")

    def test_oversized_list_rejected(self):
        self.assert_rejected("a" * OVERSIZE_BYTES + "\n", "aaaa")

    def test_excess_entries_rejected(self):
        entries = "".join(f"tools/entry-{index}\n" for index in range(OVERSIZE_ENTRIES))
        self.assert_rejected(entries, "entry-1")


if __name__ == "__main__":
    unittest.main()
