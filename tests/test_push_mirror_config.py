"""A mirror remote from config denies a plain push.

Git treats a plain `git push` as `git push --mirror` when
`remote.<name>.mirror` is true for the remote the push resolves. The push
then force-updates every remote branch and deletes remote branches with no
local counterpart. The shared gate in `hooks/_gate_core.py` reads that key
for the resolved remote and denies a true value with the `--mirror` reason.
A value Git rejects as a boolean denies as unreadable config.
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
from test_block_destructive_bash import BLOCKING_EXIT_CODE, run_hook_in
from test_configured_push_refspec import isolated_environment, run_git

FEATURE_BRANCH = "feat/x"
MIRROR_KEY = "remote.origin.mirror"
FORK_MIRROR_KEY = "remote.fork.mirror"
TRUE_VALUES = ("true", "yes", "on", "1", "TRUE")
FALSE_VALUES = ("false", "no", "off", "0")
INVALID_BOOLEAN = "maybe"
BARE_MIRROR_SECTION = '[remote "origin"]\n\tmirror\n'
PLAIN_PUSHES = (["push"], ["push", "origin"])
NO_VERDICT = ("", "")


class PushMirrorConfigTest(unittest.TestCase):
    """The mirror setting of the resolved remote decides the verdict."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        run_git(self.root, "init", "-q", "-b", FEATURE_BRANCH)
        run_git(self.root, "remote", "add", "origin", "https://github.com/example/repo")
        patcher = unittest.mock.patch.dict(os.environ, isolated_environment(), clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def verdict(self, args: list, environment: list = ()) -> tuple:
        """Return the shared gate verdict for `args` in the fixture."""
        return _gate_core.git_verdict(args, str(self.root), list(environment))

    def assert_mirror_denies(self, args: list, environment: list = ()) -> None:
        """Assert `args` denies with the reason the gate gives for --mirror."""
        self.assertEqual(self.verdict(args, environment),
                         ("deny", _gate_core.FORCED_EVERY_BRANCH_REASON))

    def test_repository_mirror_denies(self):
        for value in TRUE_VALUES:
            run_git(self.root, "config", MIRROR_KEY, value)
            for args in PLAIN_PUSHES:
                with self.subTest(value=value, args=args):
                    self.assert_mirror_denies(args)

    def test_command_setting_denies(self):
        self.assert_mirror_denies(["-c", f"{MIRROR_KEY}=true", "push"])

    def test_bare_key_denies(self):
        """Git reads a key with no value as true."""
        with open(self.root / ".git" / "config", "a", encoding="utf-8") as handle:
            handle.write(BARE_MIRROR_SECTION)
        for args in PLAIN_PUSHES:
            with self.subTest(args=args):
                self.assert_mirror_denies(args)

    def test_count_vector_denies(self):
        vector = [("GIT_CONFIG_COUNT", "1"), ("GIT_CONFIG_KEY_0", MIRROR_KEY),
                  ("GIT_CONFIG_VALUE_0", "true")]
        self.assert_mirror_denies(["push"], vector)

    def test_config_parameters_denies(self):
        self.assert_mirror_denies(["push"], [("GIT_CONFIG_PARAMETERS", f"'{MIRROR_KEY}=true'")])

    def test_false_value_passes(self):
        for value in FALSE_VALUES:
            run_git(self.root, "config", MIRROR_KEY, value)
            for args in PLAIN_PUSHES:
                with self.subTest(value=value, args=args):
                    self.assertEqual(self.verdict(args), NO_VERDICT)

    def test_unused_remote_passes(self):
        """A mirror remote the push does not write leaves the push alone."""
        run_git(self.root, "remote", "add", "fork", "https://github.com/example/fork")
        run_git(self.root, "config", FORK_MIRROR_KEY, "true")
        for args in PLAIN_PUSHES:
            with self.subTest(args=args):
                self.assertEqual(self.verdict(args), NO_VERDICT)
        self.assert_mirror_denies(["push", "fork"])

    def test_refspec_overrides_mirror(self):
        run_git(self.root, "config", MIRROR_KEY, "true")
        self.assertEqual(self.verdict(["push", "origin", FEATURE_BRANCH]), NO_VERDICT)

    def test_every_branch_mirror_denies(self):
        """Git applies the mirror setting to an --all or --branches push."""
        run_git(self.root, "config", MIRROR_KEY, "true")
        for option in ("--all", "--branches"):
            with self.subTest(option=option):
                self.assert_mirror_denies(["push", option, "origin"])

    def test_invalid_boolean_denies(self):
        """A value Git rejects as a boolean denies as unreadable config."""
        run_git(self.root, "config", MIRROR_KEY, INVALID_BOOLEAN)
        decision, reason = self.verdict(["push"])
        self.assertEqual(decision, "deny")
        self.assertIn(MIRROR_KEY, reason)
        self.assertNotEqual(reason, _gate_core.FORCED_EVERY_BRANCH_REASON)

    def test_mirror_hook_denies(self):
        """The Bash hook reaches the same verdict as the shared gate."""
        run_git(self.root, "config", MIRROR_KEY, "true")
        code, decision = run_hook_in("git push origin", str(self.root))
        self.assertEqual(decision, "deny")
        self.assertEqual(code, BLOCKING_EXIT_CODE)


if __name__ == "__main__":
    unittest.main()
