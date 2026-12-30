"""One status helper answers every built-in question for the gates.

The helper separates a skipped query, a failed query, an exact built-in, a
case variant, and a name that is no built-in. The read set stays inside the
list that the trusted Git binary reports.
"""
import unittest
from unittest.mock import patch

from tests.test_git_command_resolution import REPO_ROOT, core

UNKNOWN_NAME = "frobnicate-xyz"
NOT_BUILTIN = ""


class GitBuiltinStatusTest(unittest.TestCase):
    """Return one status for each built-in outcome."""

    def setUp(self):
        core.git_builtin_names.cache_clear()
        self.addCleanup(core.git_builtin_names.cache_clear)

    def test_read_builtins_listed_by_git(self):
        names = core.git_builtin_names(str(REPO_ROOT))
        self.assertIsNotNone(names)
        for name in sorted(core.GIT_READ_BUILTINS):
            with self.subTest(subcommand=name):
                self.assertIn(name, names)

    def test_status_covers_each_outcome(self):
        root = str(REPO_ROOT)
        cases = (
            ("update-ref", "", NOT_BUILTIN),
            ("update-ref", root, core.BUILTIN_EXACT),
            ("Update-Ref", root, core.BUILTIN_CASE),
            (UNKNOWN_NAME, root, NOT_BUILTIN),
        )
        for name, cwd, expected in cases:
            with self.subTest(subcommand=name, cwd=cwd):
                self.assertEqual(core._builtin_status(name, cwd), expected)
        with patch.object(core, "git_builtin_names", return_value=None):
            self.assertEqual(core._builtin_status("update-ref", root), core.BUILTIN_UNCONFIRMED)


if __name__ == "__main__":
    unittest.main()
