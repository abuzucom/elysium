"""A plain push reads the refspecs of the remote Git would push to.

Git picks the push remote from `branch.<name>.pushRemote`, then
`remote.pushDefault`, then `branch.<name>.remote`, then `origin`. Each test
sets two competing keys at once. `origin` carries a forced feature refspec
that asks. `fork` carries a forced stable refspec that denies. The verdict and
the config key in the reason show which remote the gate in
`hooks/_gate_core.py` picked.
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

FEATURE_BRANCH = "feat/x"
STABLE_REFSPEC = "+refs/heads/main:refs/heads/main"
FEATURE_REFSPEC = "+refs/heads/feat/x:refs/heads/feat/x"
PUSH_REMOTE_KEY = f"branch.{FEATURE_BRANCH}.pushRemote"
PUSH_DEFAULT_KEY = "remote.pushDefault"
BRANCH_REMOTE_KEY = f"branch.{FEATURE_BRANCH}.remote"
FORK_VERDICT = ("deny", "remote.fork.push")
ORIGIN_VERDICT = ("ask", "remote.origin.push")


class PushRemotePrecedenceTest(unittest.TestCase):
    """Competing remote keys resolve in Git's order."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        run_git(self.root, "init", "-q", "-b", FEATURE_BRANCH)
        run_git(self.root, "remote", "add", "origin", "https://github.com/example/repo")
        run_git(self.root, "remote", "add", "fork", "https://github.com/example/fork")
        run_git(self.root, "config", "remote.origin.push", FEATURE_REFSPEC)
        run_git(self.root, "config", "remote.fork.push", STABLE_REFSPEC)
        patcher = unittest.mock.patch.dict(os.environ, isolated_environment(), clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def assert_selected(self, settings: dict, expected: tuple) -> None:
        """Apply `settings` and assert the decision and the named push key."""
        for key, remote in settings.items():
            run_git(self.root, "config", key, remote)
        decision, reason = _gate_core.git_verdict(["push"], str(self.root), [])
        expected_decision, expected_key = expected
        self.assertEqual(decision, expected_decision)
        self.assertIn(expected_key, reason)
        for key in settings:
            run_git(self.root, "config", "--unset", key)

    def test_push_remote_beats_push_default(self):
        self.assert_selected({PUSH_REMOTE_KEY: "fork", PUSH_DEFAULT_KEY: "origin"},
                             FORK_VERDICT)
        self.assert_selected({PUSH_REMOTE_KEY: "origin", PUSH_DEFAULT_KEY: "fork"},
                             ORIGIN_VERDICT)

    def test_push_default_beats_branch_remote(self):
        self.assert_selected({PUSH_DEFAULT_KEY: "fork", BRANCH_REMOTE_KEY: "origin"},
                             FORK_VERDICT)
        self.assert_selected({PUSH_DEFAULT_KEY: "origin", BRANCH_REMOTE_KEY: "fork"},
                             ORIGIN_VERDICT)

    def test_branch_remote_beats_origin_default(self):
        self.assert_selected({BRANCH_REMOTE_KEY: "fork"}, FORK_VERDICT)
        self.assert_selected({}, ORIGIN_VERDICT)


if __name__ == "__main__":
    unittest.main()
