"""Push config lookups match subsection names by exact case.

Git treats config section and variable names as case-insensitive. A
subsection, such as the branch in `branch.<name>.pushRemote` or the remote in
`remote.<name>.push`, is case-sensitive. The push gate in
`hooks/_gate_core.py` follows the same rule. A key for another branch or
remote that differs only by case does not steer the verdict.
"""
import os
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

# discover -s tests puts this directory on the path; a direct
# `unittest tests.<module>` run does not, and CI uses both.
TESTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS_DIR))
sys.path.insert(0, str(TESTS_DIR.parent / "hooks"))
import _gate_core
from test_configured_push_refspec import isolated_environment, run_git

LOWER_BRANCH = "feat/x"
MIXED_BRANCH = "Feat/X"
STABLE_REFSPEC = "+refs/heads/main:refs/heads/main"
FEATURE_REFSPEC = "+refs/heads/feat/x:refs/heads/feat/x"


class PushConfigSubsectionCaseTest(unittest.TestCase):
    """Branch and remote subsections need an exact case match."""

    def make_repository(self, branch: str) -> Path:
        """Create a fixture repository on `branch` with origin and fork remotes."""
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        run_git(root, "init", "-q", "-b", branch)
        run_git(root, "remote", "add", "origin", "https://github.com/example/repo")
        run_git(root, "remote", "add", "fork", "https://github.com/example/fork")
        return root

    def setUp(self):
        patcher = unittest.mock.patch.dict(os.environ, isolated_environment(), clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    @staticmethod
    def verdict(root: Path, args: list) -> tuple:
        """Return the shared gate verdict for `args` in `root`."""
        return _gate_core.git_verdict(args, str(root), [])

    def test_other_branch_case_ignored(self):
        root = self.make_repository(LOWER_BRANCH)
        run_git(root, "config", "remote.origin.push", STABLE_REFSPEC)
        run_git(root, "config", "remote.fork.push", FEATURE_REFSPEC)
        run_git(root, "config", f"branch.{MIXED_BRANCH}.pushRemote", "fork")
        decision, reason = self.verdict(root, ["push"])
        self.assertEqual(decision, "deny")
        self.assertIn("remote.origin.push", reason)

    def test_exact_branch_case_selects_remote(self):
        root = self.make_repository(MIXED_BRANCH)
        run_git(root, "config", "remote.fork.push", STABLE_REFSPEC)
        run_git(root, "config", f"branch.{MIXED_BRANCH}.pushRemote", "fork")
        decision, reason = self.verdict(root, ["push"])
        self.assertEqual(decision, "deny")
        self.assertIn("remote.fork.push", reason)

    def test_remote_case_refspec_ignored(self):
        root = self.make_repository(LOWER_BRANCH)
        run_git(root, "config", "remote.Origin.push", STABLE_REFSPEC)
        self.assertEqual(self.verdict(root, ["push", "origin"]), ("", ""))

    def test_mixed_case_variable_still_matches(self):
        root = self.make_repository(LOWER_BRANCH)
        run_git(root, "config", "remote.fork.push", STABLE_REFSPEC)
        args = ["-c", f"Branch.{LOWER_BRANCH}.PushRemote=fork", "push"]
        decision, reason = self.verdict(root, args)
        self.assertEqual(decision, "deny")
        self.assertIn("remote.fork.push", reason)


if __name__ == "__main__":
    unittest.main()
