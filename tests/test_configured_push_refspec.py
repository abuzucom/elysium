"""A forced refspec from push config gets the destination check.

Git applies `remote.<name>.push` when a push names no refspec on the command
line. A `+` refspec there forces the update with no force flag in the command.
The shared gate in `hooks/_gate_core.py` reads that config and applies the
forced destination check to it. A stable or wildcard destination denies. A
feature destination asks. A config the gate cannot read denies.
"""
import os
import subprocess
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
from test_block_destructive_bash import BLOCKING_EXIT_CODE, run_hook_in

FEATURE_BRANCH = "feat/x"
STABLE_REFSPECS = (
    "+refs/heads/main:refs/heads/main",
    "+refs/heads/*:refs/heads/*",
    "+HEAD:develop",
    "+refs/heads/feat/x:refs/heads/master",
)
FEATURE_REFSPEC = "+refs/heads/feat/x:refs/heads/feat/x"
UNFORCED_STABLE_REFSPEC = "refs/heads/main:refs/heads/main"
PLAIN_PUSHES = (["push"], ["push", "origin"])
CONFIG_KEY = "remote.origin.push"
MALFORMED_CONFIG = '[remote "origin"\n\tpush = +refs/heads/main:refs/heads/main\n'
INHERITED_GIT_CONFIG_PREFIX = "GIT_CONFIG_"


def run_git(root: Path, *args: str) -> None:
    """Run one fixed git command against the fixture repository."""
    subprocess.run(["git", "-C", str(root), *args], check=True,
                   capture_output=True, env=isolated_environment())


def isolated_environment() -> dict:
    """Return the process environment without inherited config vectors."""
    return {key: value for key, value in os.environ.items()
            if not key.startswith(INHERITED_GIT_CONFIG_PREFIX)}


class ConfiguredPushRefspecTest(unittest.TestCase):
    """The push config decides deny or ask for a plain push."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        run_git(self.root, "init", "-q", "-b", FEATURE_BRANCH)
        run_git(self.root, "remote", "add", "origin", "https://github.com/example/repo")
        patcher = unittest.mock.patch.dict(os.environ, isolated_environment(), clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def configure_push(self, refspec: str) -> None:
        """Replace the origin push refspecs with `refspec`."""
        run_git(self.root, "config", "--replace-all", CONFIG_KEY, refspec)

    def verdict(self, args: list, environment: list = ()) -> tuple:
        """Return the shared gate verdict for `args` in the fixture."""
        return _gate_core.git_verdict(args, str(self.root), list(environment))

    def test_configured_stable_refspec_denies(self):
        for refspec in STABLE_REFSPECS:
            self.configure_push(refspec)
            for args in PLAIN_PUSHES:
                with self.subTest(refspec=refspec, args=args):
                    decision, reason = self.verdict(args)
                    self.assertEqual(decision, "deny")
                    self.assertIn(CONFIG_KEY, reason)

    def test_override_stable_refspec_denies(self):
        """A -c setting and a GIT_CONFIG_COUNT vector reach the same check."""
        refspec = STABLE_REFSPECS[0]
        decision, _reason = self.verdict(["-c", f"{CONFIG_KEY}={refspec}", "push"])
        self.assertEqual(decision, "deny")
        vector = [("GIT_CONFIG_COUNT", "1"), ("GIT_CONFIG_KEY_0", CONFIG_KEY),
                  ("GIT_CONFIG_VALUE_0", refspec)]
        self.assertEqual(self.verdict(["push"], vector)[0], "deny")

    def test_configured_feature_refspec_asks(self):
        self.configure_push(FEATURE_REFSPEC)
        for args in PLAIN_PUSHES:
            with self.subTest(args=args):
                decision, reason = self.verdict(args)
                self.assertEqual(decision, "ask")
                self.assertIn(CONFIG_KEY, reason)

    def test_unforced_configured_refspec_unchanged(self):
        """Dropping the `+` from a denied refspec clears the deny."""
        self.configure_push(STABLE_REFSPECS[0])
        for args in PLAIN_PUSHES:
            with self.subTest(args=args, refspec=STABLE_REFSPECS[0]):
                decision, reason = self.verdict(args)
                self.assertEqual(decision, "deny")
                self.assertIn(CONFIG_KEY, reason)
        self.configure_push(UNFORCED_STABLE_REFSPEC)
        for args in PLAIN_PUSHES:
            with self.subTest(args=args, refspec=UNFORCED_STABLE_REFSPEC):
                self.assertEqual(self.verdict(args), ("", ""))

    def test_unreadable_push_config_denies(self):
        (self.root / ".git" / "config").write_text(MALFORMED_CONFIG, encoding="utf-8")
        for args in PLAIN_PUSHES:
            with self.subTest(args=args):
                self.assertEqual(self.verdict(args)[0], "deny")

    def test_config_parameters_feature_refspec_asks(self):
        """Git parses GIT_CONFIG_PARAMETERS, and its push refspec gets the check."""
        parameters = [("GIT_CONFIG_PARAMETERS", f"'{CONFIG_KEY}={FEATURE_REFSPEC}'")]
        decision, reason = self.verdict(["push"], parameters)
        self.assertEqual(decision, "ask")
        self.assertIn(CONFIG_KEY, reason)

    def test_command_line_refspec_ignores_config(self):
        """Git ignores push config when the command line names a refspec."""
        self.configure_push(STABLE_REFSPECS[0])
        self.assertEqual(self.verdict(["push", "origin", FEATURE_BRANCH]), ("", ""))

    def test_push_remote_config_selects_remote(self):
        """pushRemote and pushDefault pick the remote whose refspecs apply."""
        run_git(self.root, "remote", "add", "fork", "https://github.com/example/fork")
        self.configure_push(FEATURE_REFSPEC)
        run_git(self.root, "config", "remote.fork.push", STABLE_REFSPECS[0])
        self.assert_origin_asks()
        for key in ("remote.pushDefault", f"branch.{FEATURE_BRANCH}.pushRemote"):
            with self.subTest(key=key):
                run_git(self.root, "config", key, "fork")
                decision, reason = self.verdict(["push"])
                self.assertEqual(decision, "deny")
                self.assertIn("remote.fork.push", reason)
                run_git(self.root, "config", key, "origin")
                self.assert_origin_asks()
                run_git(self.root, "config", "--unset", key)

    def assert_origin_asks(self) -> None:
        """Assert a plain push asks and the reason names the origin refspecs."""
        decision, reason = self.verdict(["push"])
        self.assertEqual(decision, "ask")
        self.assertIn(CONFIG_KEY, reason)

    def test_repo_option_selects_remote(self):
        self.configure_push(STABLE_REFSPECS[0])
        for args in (["push", "--repo=origin"], ["push", "--repo", "origin"]):
            with self.subTest(args=args):
                self.assertEqual(self.verdict(args)[0], "deny")

    def test_malformed_config_vector_denies(self):
        self.assertEqual(self.verdict(["push"], [("GIT_CONFIG_COUNT", "x")])[0], "deny")

    def test_unresolved_repository_location_denies(self):
        self.assertEqual(self.verdict(["push"], [("GIT_DIR", "")])[0], "deny")

    def test_configured_stable_hook_denies(self):
        """The Bash hook reaches the same verdict as the shared gate."""
        self.configure_push(STABLE_REFSPECS[0])
        code, decision = run_hook_in("git push origin", str(self.root))
        self.assertEqual(decision, "deny")
        self.assertEqual(code, BLOCKING_EXIT_CODE)


if __name__ == "__main__":
    unittest.main()
