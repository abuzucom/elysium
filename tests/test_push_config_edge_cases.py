"""Edge cases of the configured push refspec check.

The push gate in `hooks/_gate_core.py` reads every `remote.<name>.push` value
for the remote Git would push to. These cases cover shapes the other push
config modules leave out:
- a multi-valued `remote.<name>.push` key
- a remote operand that competes with config
- a detached HEAD, which skips the `branch.<name>.*` keys
- a repeated single-valued key, where the last value wins

`origin` carries a forced feature refspec that asks. `fork` carries a forced
stable refspec that denies. The verdict and the config key in the reason show
which remote the gate judged.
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
UNFORCED_FEATURE_REFSPEC = "refs/heads/feat/x:refs/heads/feat/x"
PUSH_DEFAULT_KEY = "remote.pushDefault"
PUSH_REMOTE_KEY = f"branch.{FEATURE_BRANCH}.pushRemote"
FORK_VERDICT = ("deny", "remote.fork.push")
ORIGIN_VERDICT = ("ask", "remote.origin.push")
# A fixed placeholder identity lets the fixture commit without host config.
FIXTURE_IDENTITY = ("-c", "user.name=Fixture", "-c", "user.email=fixture@example.com")


class PushConfigEdgeCaseTest(unittest.TestCase):
    """Uncommon config shapes still reach the forced destination check."""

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

    def assert_verdict(self, args: list, expected: tuple) -> None:
        """Assert the decision for `args` and the push key its reason names."""
        decision, reason = _gate_core.git_verdict(args, str(self.root), [])
        expected_decision, expected_key = expected
        self.assertEqual(decision, expected_decision)
        self.assertIn(expected_key, reason)

    def test_forced_value_among_several_denies(self):
        """A forced stable value denies wherever it sits among the values."""
        for values in ((UNFORCED_FEATURE_REFSPEC, STABLE_REFSPEC),
                       (STABLE_REFSPEC, UNFORCED_FEATURE_REFSPEC)):
            with self.subTest(values=values):
                run_git(self.root, "config", "--unset-all", "remote.origin.push")
                for value in values:
                    run_git(self.root, "config", "--add", "remote.origin.push", value)
                self.assert_verdict(["push"], ("deny", "remote.origin.push"))

    def test_remote_operand_beats_config(self):
        run_git(self.root, "config", PUSH_DEFAULT_KEY, "fork")
        self.assert_verdict(["push", "origin"], ORIGIN_VERDICT)
        run_git(self.root, "config", PUSH_DEFAULT_KEY, "origin")
        self.assert_verdict(["push", "fork"], FORK_VERDICT)

    def test_detached_head_skips_branch_keys(self):
        run_git(self.root, *FIXTURE_IDENTITY, "commit", "-q", "--allow-empty", "-m", "fixture")
        run_git(self.root, "checkout", "-q", "--detach")
        run_git(self.root, "config", PUSH_REMOTE_KEY, "fork")
        self.assert_verdict(["push"], ORIGIN_VERDICT)
        run_git(self.root, "config", PUSH_DEFAULT_KEY, "fork")
        self.assert_verdict(["push"], FORK_VERDICT)

    def test_last_push_default_wins(self):
        for (first, last), expected in ((("origin", "fork"), FORK_VERDICT),
                                        (("fork", "origin"), ORIGIN_VERDICT)):
            with self.subTest(first=first, last=last):
                run_git(self.root, "config", "--replace-all", PUSH_DEFAULT_KEY, first)
                run_git(self.root, "config", "--add", PUSH_DEFAULT_KEY, last)
                self.assert_verdict(["push"], expected)


if __name__ == "__main__":
    unittest.main()
