"""A mirror remote from config denies an --all or --branches push.

Git sets mirror mode and force from `remote.<name>.mirror` before it checks
the command line for conflicting options. That check compares only the typed
options. A `git push --all` to a mirror remote therefore forces every ref and
deletes remote refs with no local counterpart. The shared gate in
`hooks/_gate_core.py` reads the key for the resolved remote of an every-branch
push and denies a true value.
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

MIRROR_KEY = "remote.origin.mirror"
EVERY_BRANCH_OPTIONS = ("--all", "--branches")
MALFORMED_CONFIG = '[remote "origin"\n\tmirror = true\n'
NO_VERDICT = ("", "")


class PushMirrorEveryBranchTest(unittest.TestCase):
    """The mirror setting of the resolved remote decides an every-branch push."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        run_git(self.root, "init", "-q", "-b", "feat/x")
        run_git(self.root, "remote", "add", "origin", "https://github.com/example/repo")
        run_git(self.root, "remote", "add", "fork", "https://github.com/example/fork")
        patcher = unittest.mock.patch.dict(os.environ, isolated_environment(), clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def verdict(self, args: list) -> tuple:
        """Return the shared gate verdict for `args` in the fixture."""
        return _gate_core.git_verdict(args, str(self.root), [])

    def test_false_mirror_every_branch_passes(self):
        run_git(self.root, "config", MIRROR_KEY, "false")
        for option in EVERY_BRANCH_OPTIONS:
            with self.subTest(option=option):
                self.assertEqual(self.verdict(["push", option, "origin"]), NO_VERDICT)

    def test_unused_remote_every_branch_passes(self):
        run_git(self.root, "config", "remote.fork.mirror", "true")
        self.assertEqual(self.verdict(["push", "--all", "origin"]), NO_VERDICT)

    def test_every_branch_resolved_remote_denies(self):
        """An every-branch push with no remote operand resolves the remote from config."""
        run_git(self.root, "config", "remote.fork.mirror", "true")
        run_git(self.root, "config", "remote.pushDefault", "fork")
        self.assertEqual(self.verdict(["push", "--all"]),
                         ("deny", _gate_core.FORCED_EVERY_BRANCH_REASON))

    def test_unreadable_every_branch_config_denies(self):
        (self.root / ".git" / "config").write_text(MALFORMED_CONFIG, encoding="utf-8")
        self.assertEqual(self.verdict(["push", "--all", "origin"])[0], "deny")

    def test_every_branch_hook_denies(self):
        """The Bash hook reaches the same verdict as the shared gate."""
        run_git(self.root, "config", MIRROR_KEY, "true")
        code, decision = run_hook_in("git push --all origin", str(self.root))
        self.assertEqual(decision, "deny")
        self.assertEqual(code, BLOCKING_EXIT_CODE)


if __name__ == "__main__":
    unittest.main()
