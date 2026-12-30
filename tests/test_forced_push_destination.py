"""A forced push to a remote stable branch denies.

The branch gate reads only the local checked-out branch. A forced push from
a feature branch can still name a stable branch as its destination. The
shared gate in `hooks/_gate_core.py` therefore reads the refspec
destination. A `HEAD` or `@` with no colon resolves to the branch the target
repository's HEAD names. A forced push with no named destination denies,
because the configured upstream can be a stable branch. A forced push to a
feature destination keeps its consent route.
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

# discover -s tests puts this directory on the path; a direct
# `unittest tests.<module>` run does not, and CI uses both.
TESTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS_DIR))
sys.path.insert(0, str(TESTS_DIR.parent / "hooks"))
import _gate_core
from test_block_destructive_bash import BLOCKING_EXIT_CODE, run_hook, run_hook_in

STABLE_DESTINATION_PUSHES = (
    "git push --force-with-lease origin HEAD:main",
    "git push -f origin main",
    "git push origin +HEAD:main",
    "git push --force origin refs/heads/main",
    "git push --force-if-includes origin HEAD:develop",
    "git push --force origin feat/x:test",
    "git push --force origin HEAD:Main",
    "git push --force origin HEAD:master",
)

UNNAMED_DESTINATION_PUSHES = (
    "git push --force",
    "git push --force-with-lease",
    "git push --force origin",
    "git push --force origin 'refs/heads/*'",
    "git push --mirror origin",
    "git push --force --all origin",
)

FEATURE_DESTINATION_PUSHES = (
    "git push --force-with-lease origin feat/x",
    "git push --force origin HEAD:feat/x",
    "git push origin +feat/x",
)

MALFORMED_PRIMARY_BRANCH = b"one\ntwo\n"
PRIMARY_BRANCH_RECOVERY = "Fix hooks/primary-branch.txt, then name a feature branch destination"
REPOSITORY_LOCATION_RECOVERY = ("Fix the repository location, then name a feature "
                                "branch destination")
UNNAMED_REASON_TEXT = "without a named feature branch destination"
DETACHED_HEAD = "0" * 40
OVERSIZED_HEAD_BYTES = 5000
CURRENT_BRANCH_PUSHES = (
    ["push", "--force", "origin", "HEAD"],
    ["push", "--force-with-lease", "origin", "@"],
    ["push", "-f", "origin", "HEAD"],
)


def write_head(root: Path, head: str) -> None:
    """Create a minimal .git directory whose HEAD holds `head`."""
    git_dir = root / ".git"
    git_dir.mkdir()
    (git_dir / "HEAD").write_text(head + "\n", encoding="utf-8")


def push_verdict_in(root: Path, args: list, environment: list = ()) -> tuple:
    """Return the shared gate verdict for one git argument list in `root`."""
    return _gate_core.git_verdict(args, str(root), list(environment))


class ForcedPushDestinationTest(unittest.TestCase):
    """The destination of a forced push decides deny or ask."""

    def assert_denied(self, commands: tuple) -> None:
        """Assert that every command denies with the blocking exit code."""
        for command in commands:
            with self.subTest(command=command):
                code, decision = run_hook(command)
                self.assertEqual(decision, "deny")
                self.assertEqual(code, BLOCKING_EXIT_CODE)

    def test_forced_push_stable_destination_denies(self):
        self.assert_denied(STABLE_DESTINATION_PUSHES)

    def test_forced_push_without_destination_denies(self):
        self.assert_denied(UNNAMED_DESTINATION_PUSHES)

    def test_forced_push_feature_destination_asks(self):
        for command in FEATURE_DESTINATION_PUSHES:
            with self.subTest(command=command):
                code, decision = run_hook(command)
                self.assertEqual(decision, "ask")
                self.assertEqual(code, 0)

    def test_unforced_push_stable_unchanged(self):
        code, decision = run_hook("git push origin main")
        self.assertEqual(decision, "")
        self.assertEqual(code, 0)

    def test_malformed_primary_branch_denies(self):
        with tempfile.TemporaryDirectory() as directory:
            hooks = Path(directory) / "hooks"
            hooks.mkdir()
            (hooks / "primary-branch.txt").write_bytes(MALFORMED_PRIMARY_BRANCH)
            code, decision = run_hook_in(
                "git push --force-with-lease origin feat/x", directory)
        self.assertEqual(decision, "deny")
        self.assertEqual(code, BLOCKING_EXIT_CODE)

    def test_malformed_primary_branch_names_recovery(self):
        """The deny reason names the file and the recovery step."""
        with tempfile.TemporaryDirectory() as directory:
            hooks = Path(directory) / "hooks"
            hooks.mkdir()
            (hooks / "primary-branch.txt").write_bytes(MALFORMED_PRIMARY_BRANCH)
            decision, reason = _gate_core.git_verdict(
                ["push", "--force", "origin", "feat/x"], directory, [])
        self.assertEqual(decision, "deny")
        self.assertIn(PRIMARY_BRANCH_RECOVERY, reason)

    def test_unresolved_repository_location_denies(self):
        """An unresolved GIT_DIR leaves the stable branches unknown."""
        with tempfile.TemporaryDirectory() as directory:
            verdict = _gate_core.git_verdict(
                ["push", "--force", "origin", "feat/x"], directory, [("GIT_DIR", "")])
        self.assertEqual(verdict[0], "deny")
        self.assertIn(REPOSITORY_LOCATION_RECOVERY, verdict[1])

    def test_plain_directory_feature_push_asks(self):
        """The malformed file, not the plain directory, causes the deny above."""
        with tempfile.TemporaryDirectory() as directory:
            code, decision = run_hook_in(
                "git push --force-with-lease origin feat/x", directory)
        self.assertEqual(decision, "ask")
        self.assertEqual(code, 0)


class CurrentBranchDestinationTest(unittest.TestCase):
    """A HEAD or @ with no colon pushes the branch the target HEAD names."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def assert_all(self, expected: str) -> None:
        """Assert one verdict for every current branch push."""
        for args in CURRENT_BRANCH_PUSHES:
            with self.subTest(args=args):
                self.assertEqual(push_verdict_in(self.root, args)[0], expected)

    def test_current_branch_head_feature_asks(self):
        write_head(self.root, "ref: refs/heads/feat/x")
        self.assert_all("ask")

    def test_current_branch_head_stable_denies(self):
        write_head(self.root, "ref: refs/heads/main")
        for branch in ("main", "develop", "Test", "master"):
            with self.subTest(branch=branch):
                (self.root / ".git" / "HEAD").write_text(
                    f"ref: refs/heads/{branch}\n", encoding="utf-8")
                self.assert_all("deny")

    def test_detached_head_push_denies(self):
        write_head(self.root, DETACHED_HEAD)
        decision, reason = push_verdict_in(self.root, CURRENT_BRANCH_PUSHES[0])
        self.assertEqual(decision, "deny")
        self.assertIn(UNNAMED_REASON_TEXT, reason)

    def test_unreadable_head_push_denies(self):
        """No repository, a missing HEAD, or an oversized HEAD leaves no branch."""
        args = CURRENT_BRANCH_PUSHES[0]
        self.assertEqual(push_verdict_in(self.root, args)[0], "deny")
        empty_git_dir = self.root / "empty-git-dir"
        empty_git_dir.mkdir()
        self.assertEqual(push_verdict_in(
            self.root, args, [("GIT_DIR", str(empty_git_dir))])[0], "deny")
        write_head(self.root, "ref: refs/heads/" + "a" * OVERSIZED_HEAD_BYTES)
        self.assertEqual(push_verdict_in(self.root, args)[0], "deny")

    def test_worktree_pointer_head_asks(self):
        """A .git pointer file leads to the worktree git directory and its HEAD."""
        worktree_git_dir = self.root / "worktree-git-dir"
        worktree_git_dir.mkdir()
        (worktree_git_dir / "HEAD").write_text("ref: refs/heads/feat/x\n", encoding="utf-8")
        checkout = self.root / "checkout"
        checkout.mkdir()
        (checkout / ".git").write_text(f"gitdir: {worktree_git_dir}\n", encoding="utf-8")
        self.assertEqual(push_verdict_in(checkout, CURRENT_BRANCH_PUSHES[0])[0], "ask")

    def test_broken_pointer_head_denies(self):
        checkout = self.root / "checkout"
        checkout.mkdir()
        (checkout / ".git").write_text("not a pointer\n", encoding="utf-8")
        self.assertEqual(push_verdict_in(checkout, CURRENT_BRANCH_PUSHES[0])[0], "deny")

    def test_destination_named_head_denies(self):
        write_head(self.root, "ref: refs/heads/feat/x")
        args = ["push", "--force", "origin", "feat/x:HEAD"]
        self.assertEqual(push_verdict_in(self.root, args)[0], "deny")

    def test_head_push_hook_asks(self):
        """The Bash hook reaches the same verdict for a feature branch HEAD."""
        write_head(self.root, "ref: refs/heads/feat/x")
        code, decision = run_hook_in("git push --force-with-lease origin HEAD", str(self.root))
        self.assertEqual(decision, "ask")
        self.assertEqual(code, 0)


if __name__ == "__main__":
    unittest.main()
