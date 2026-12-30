"""The push gate reads `remote.<name>.mirror` with Git's own boolean result.

Git reads a bare key as true and an empty value as false. Git also decides
which integer and unit forms count as booleans. The gate asks Git for the
value with `git config --type=bool`, so each case here matches Git.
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
MIRROR_KEY = "remote.origin.mirror"
MIRROR_REASON_KEY = "`remote.<name>.mirror`"
NO_VERDICT = ("", "")
MIRROR_DENY = ("deny", _gate_core.FORCED_EVERY_BRANCH_REASON)
TRUE_VALUES = ("true", "yes", "on", "1", "1k")
FALSE_VALUES = ("false", "no", "off", "0", "0k", "")
# Git's integer reading of a `0b` prefix follows the C library, so no
# binary form appears here.
REJECTED_VALUES = ("maybe", "1_000")
BARE_KEY_CONFIG = ('[remote "origin"]\n\turl = https://github.com/example/repo\n'
                   "\tmirror\n")
PUSH_SHAPES = (["push"], ["push", "--all", "origin"])


class MirrorGitBooleanTest(unittest.TestCase):
    """Each config source and value shape reaches Git's boolean result."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        run_git(self.root, "init", "-q", "-b", FEATURE_BRANCH)
        run_git(self.root, "remote", "add", "origin", "https://github.com/example/repo")
        patcher = unittest.mock.patch.dict(os.environ, isolated_environment(), clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def verdict(self, args: list, environment: list = None) -> tuple:
        """Return the shared gate verdict for `args` in the fixture."""
        return _gate_core.git_verdict(args, str(self.root), environment or [])

    def assert_each_push(self, expected: tuple, prefix: list = None,
                         environment: list = None) -> None:
        """Assert one verdict for a plain push and an every-branch push."""
        for shape in PUSH_SHAPES:
            with self.subTest(shape=shape):
                self.assertEqual(self.verdict((prefix or []) + shape, environment), expected)

    def test_file_true_values_deny(self):
        for value in TRUE_VALUES:
            with self.subTest(value=value):
                run_git(self.root, "config", MIRROR_KEY, value)
                self.assert_each_push(MIRROR_DENY)

    def test_file_false_values_pass(self):
        for value in FALSE_VALUES:
            with self.subTest(value=value):
                run_git(self.root, "config", MIRROR_KEY, value)
                self.assert_each_push(NO_VERDICT)

    def test_bare_key_denies(self):
        (self.root / ".git" / "config").write_text(
            (self.root / ".git" / "config").read_text(encoding="utf-8")
            .replace('[remote "origin"]\n\turl = https://github.com/example/repo\n',
                     BARE_KEY_CONFIG),
            encoding="utf-8")
        self.assert_each_push(MIRROR_DENY)

    def test_rejected_values_deny_unreadable(self):
        for value in REJECTED_VALUES:
            with self.subTest(value=value):
                run_git(self.root, "config", MIRROR_KEY, value)
                decision, reason = self.verdict(["push"])
                self.assertEqual(decision, "deny")
                self.assertIn(MIRROR_REASON_KEY, reason)

    def test_command_setting_matches_file(self):
        self.assert_each_push(NO_VERDICT, ["-c", MIRROR_KEY + "="])
        self.assert_each_push(MIRROR_DENY, ["-c", MIRROR_KEY + "=on"])

    def test_config_count_matches_file(self):
        for value, expected in (("", NO_VERDICT), ("yes", MIRROR_DENY)):
            with self.subTest(value=value):
                self.assert_each_push(expected, environment=[
                    ("GIT_CONFIG_COUNT", "1"), ("GIT_CONFIG_KEY_0", MIRROR_KEY),
                    ("GIT_CONFIG_VALUE_0", value)])

    def test_config_parameters_match_file(self):
        for value, expected in (("", NO_VERDICT), ("true", MIRROR_DENY)):
            with self.subTest(value=value):
                self.assert_each_push(expected, environment=[
                    ("GIT_CONFIG_PARAMETERS", f"'{MIRROR_KEY}'='{value}'")])


if __name__ == "__main__":
    unittest.main()
