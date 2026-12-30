"""A Git built-in name in other letter case keeps a covering verdict.

Git matches a built-in name with exact case and an alias name without
regard to case. On a case-insensitive file system Git can still run the
built-in through its exec path link. On a case-sensitive one Git runs the
alias. Each verdict for a case variant must cover both outcomes.
"""
import tempfile
import unittest

from tests.test_git_builtin_subcommands import make_repository
from tests.test_git_command_resolution import branch_reason, core

ALIASES = (
    ("alias.reset", "status"),
    ("alias.push", "push --force origin main"),
    ("alias.status", "commit -m case"),
    ("alias.ship", "status"),
)
ALLOW = ("", "")


class GitBuiltinCaseVariantTest(unittest.TestCase):
    """Cover both file system outcomes for a case variant."""

    @classmethod
    def setUpClass(cls):
        cls._repository = tempfile.TemporaryDirectory()
        cls.repository = cls._repository.name
        make_repository(cls.repository, *ALIASES)

    @classmethod
    def tearDownClass(cls):
        cls._repository.cleanup()

    def test_case_variant_status_alias_asks(self):
        expected = ("ask", core.BUILTIN_CASE_REASON.format("Reset"))
        self.assertEqual(core.git_verdict(["Reset", "--hard"], self.repository), expected)

    def test_branch_hook_denies_case_variant(self):
        expected = core.BUILTIN_CASE_REASON.format("Reset")
        self.assertEqual(branch_reason("git Reset --hard", self.repository), expected)

    def test_case_variant_alias_keeps_deny(self):
        self.assertEqual(core.git_verdict(["Push"], self.repository)[0], "deny")

    def test_case_variant_keeps_write_label(self):
        context = core.git_write_context(["Status"], self.repository, [])
        self.assertEqual(context.get("label"), "git commit")

    def test_lowercase_alias_name_unaffected(self):
        self.assertEqual(core.git_verdict(["ship"], self.repository), ALLOW)


if __name__ == "__main__":
    unittest.main()
