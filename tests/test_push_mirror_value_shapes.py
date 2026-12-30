"""Value shapes and precedence of the `remote.<name>.mirror` push check.

The push gate in `hooks/_gate_core.py` reads `remote.<name>.mirror` for a
push with no refspec, `--all` and `--branches` included. These cases cover
the shapes the other mirror modules leave out:
- the boolean reading of each value shape, checked directly
- an empty value, which Git and the gate read as false
- the deny reason for a value or a config the gate cannot read
- remote resolution through `remote.pushDefault`
- a repeated key, where the last value wins
- precedence over a forced `remote.<name>.push` refspec and a force flag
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
PUSH_REASON_KEY = "remote.<name>.push"
FORCED_FEATURE_REFSPEC = "+refs/heads/feat/x:refs/heads/feat/x"
MALFORMED_CONFIG = '[remote "origin"\n\tmirror = true\n'
INVALID_VALUE = "maybe"
NO_VERDICT = ("", "")
MIRROR_DENY = ("deny", _gate_core.FORCED_EVERY_BRANCH_REASON)
BOOLEAN_READINGS = (
    ("", True),
    ("true", True),
    ("FALSE", False),
    ("Off", False),
    ("1", True),
    ("0", False),
    ("-1", True),
    ("1k", True),
    ("0m", False),
    ("xk", None),
    ("maybe", None),
)


class ParseGitBooleanTest(unittest.TestCase):
    """The boolean reading of each config value shape."""

    def test_parse_git_boolean_table(self):
        for value, expected in BOOLEAN_READINGS:
            with self.subTest(value=value):
                self.assertIs(_gate_core._parse_git_boolean(value), expected)


class PushMirrorValueShapeTest(unittest.TestCase):
    """Value shapes, deny reasons, and precedence for a mirror remote."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        run_git(self.root, "init", "-q", "-b", FEATURE_BRANCH)
        run_git(self.root, "remote", "add", "origin", "https://github.com/example/repo")
        patcher = unittest.mock.patch.dict(os.environ, isolated_environment(), clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def verdict(self, args: list) -> tuple:
        """Return the shared gate verdict for `args` in the fixture."""
        return _gate_core.git_verdict(args, str(self.root), [])

    def assert_mirror_unreadable(self, args: list) -> None:
        """Assert a deny whose reason names the mirror key, not the push key."""
        decision, reason = self.verdict(args)
        self.assertEqual(decision, "deny")
        self.assertIn(MIRROR_REASON_KEY, reason)
        self.assertNotIn(PUSH_REASON_KEY, reason)

    def test_empty_value_passes(self):
        """The gate reads an empty value as false, as Git does."""
        run_git(self.root, "config", MIRROR_KEY, "")
        self.assertEqual(self.verdict(["push"]), NO_VERDICT)

    def test_invalid_value_names_mirror(self):
        run_git(self.root, "config", MIRROR_KEY, INVALID_VALUE)
        self.assert_mirror_unreadable(["push"])
        decision, reason = self.verdict(["push"])
        self.assertIn(MIRROR_KEY, reason)

    def test_every_branch_unreadable_names_mirror(self):
        (self.root / ".git" / "config").write_text(MALFORMED_CONFIG, encoding="utf-8")
        self.assert_mirror_unreadable(["push", "--all", "origin"])

    def test_push_default_mirror_denies(self):
        run_git(self.root, "remote", "add", "fork", "https://github.com/example/fork")
        run_git(self.root, "config", "remote.fork.mirror", "true")
        self.assertEqual(self.verdict(["push"]), NO_VERDICT)
        run_git(self.root, "config", "remote.pushDefault", "fork")
        self.assertEqual(self.verdict(["push"]), MIRROR_DENY)

    def test_last_mirror_value_wins(self):
        for first, last, expected in (("true", "false", NO_VERDICT),
                                      ("false", "true", MIRROR_DENY)):
            with self.subTest(first=first, last=last):
                run_git(self.root, "config", "--replace-all", MIRROR_KEY, first)
                run_git(self.root, "config", "--add", MIRROR_KEY, last)
                self.assertEqual(self.verdict(["push"]), expected)

    def test_mirror_beats_forced_refspec(self):
        """A forced feature refspec asks alone and denies on a mirror remote."""
        run_git(self.root, "config", "remote.origin.push", FORCED_FEATURE_REFSPEC)
        self.assertEqual(self.verdict(["push"])[0], "ask")
        run_git(self.root, "config", MIRROR_KEY, "true")
        self.assertEqual(self.verdict(["push"]), MIRROR_DENY)

    def test_forced_every_branch_denies(self):
        run_git(self.root, "config", MIRROR_KEY, "true")
        self.assertEqual(self.verdict(["push", "--force", "--all", "origin"]), MIRROR_DENY)

    def test_every_branch_refspec_passes(self):
        """Git exits on --all with a refspec, so the gate gives no verdict."""
        run_git(self.root, "config", MIRROR_KEY, "true")
        self.assertEqual(self.verdict(["push", "--all", "origin", FEATURE_BRANCH]),
                         NO_VERDICT)


if __name__ == "__main__":
    unittest.main()
