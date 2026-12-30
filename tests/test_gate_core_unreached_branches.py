#!/usr/bin/env python3
"""Cover gate branches that hook-coverage-baseline.json records as unreached.

The tests reach each branch through a public verdict function:
- prohibited_command_verdict for account and group deletion tools
- git_write_context for Git shell aliases that start with "!"
- github_cli_verdict for gh global options before a subcommand
"""
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from hooks import _gate_core as core
from tests.shard_guard_timeout import read_guard_timeout_seconds

ACCOUNT_DENY_REASON = "account and group deletion is prohibited for agents"
SHELL_ALIAS_HIDES_WRITE = "git shell alias may hide a Git write"
SHELL_ALIAS_UNINSPECTABLE = "git shell alias may execute an uninspectable command"
SHELL_ALIAS_UNPARSABLE = "git shell alias could not be inspected"
TIMEOUT_SECONDS = read_guard_timeout_seconds()


class AccountDeletionVerdictTest(unittest.TestCase):
    """Multipurpose account tools deny only their deletion forms."""

    DENIED = (
        ("pw", ["userdel", "operator"]),
        ("pw", ["GROUPDEL", "staff"]),
        ("net", ["user", "operator", "/delete"]),
        ("net", ["localgroup", "staff", "/DELETE"]),
        ("sysadminctl", ["-deleteUser", "operator"]),
        ("dscl", [".", "-delete", "/Users/example"]),
        ("dscl", [".", "-delete", "\\Groups\\staff"]),
        ("wmic", ["useraccount", "where", "name='operator'", "delete"]),
        ("wmic", ["group", "where", "name='staff'", "delete"]),
    )
    ALLOWED = (
        ("pw", []),
        ("pw", ["usershow", "operator"]),
        ("net", ["user", "operator"]),
        ("net", ["share", "/delete"]),
        ("sysadminctl", ["-addUser", "operator"]),
        ("dscl", [".", "-read", "/Users/example"]),
        ("dscl", [".", "-delete", "/Computers/host"]),
        ("wmic", ["useraccount", "list"]),
        ("wmic", ["process", "where", "name='x'", "delete"]),
    )

    def test_account_deletion_forms_denied(self) -> None:
        for program, args in self.DENIED:
            with self.subTest(program=program, args=args):
                self.assertEqual(core.prohibited_command_verdict(program, args),
                                 ("deny", ACCOUNT_DENY_REASON))

    def test_account_inspection_forms_allowed(self) -> None:
        for program, args in self.ALLOWED:
            with self.subTest(program=program, args=args):
                self.assertEqual(core.prohibited_command_verdict(program, args), ("", ""))


class ShellAliasWriteTest(unittest.TestCase):
    """A "!" Git alias that runs a Git write reports that write."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.repository = os.path.realpath(temporary.name)
        self.run_git(["init", "-q"])

    def run_git(self, arguments: list) -> None:
        """Run one git command inside the fixture repository."""
        subprocess.run(["git", *arguments], cwd=self.repository, check=True,
                       capture_output=True, timeout=TIMEOUT_SECONDS)

    def resolve_alias(self, name: str, expansion: str) -> dict:
        """Define one alias and return the Git write context of running it."""
        self.run_git(["config", f"alias.{name}", expansion])
        return core.git_write_context([name], self.repository, [])

    def test_shell_alias_commit_labeled(self) -> None:
        context = self.resolve_alias("gatesave", "!git commit -m snapshot")
        self.assertEqual(context["label"], "git commit")
        self.assertEqual(context["error"], "")

    def test_shell_alias_git_path_labeled(self) -> None:
        context = self.resolve_alias("gatepublish", "!/usr/bin/git push origin")
        self.assertEqual(context["label"], "git push")

    def test_shell_alias_nested_alias_labeled(self) -> None:
        self.run_git(["config", "alias.gateinner", "push"])
        context = self.resolve_alias("gateouter", "!git gateinner")
        self.assertEqual(context["label"], "git push")

    def test_shell_alias_git_read_flagged(self) -> None:
        context = self.resolve_alias("gatelook", "!git status --short")
        self.assertEqual(context["label"], "git gatelook")
        self.assertEqual(context["error"], SHELL_ALIAS_HIDES_WRITE)

    def test_shell_alias_other_program_flagged(self) -> None:
        context = self.resolve_alias("gatelist", "!ls -la")
        self.assertEqual(context["label"], "git gatelist")
        self.assertEqual(context["error"], SHELL_ALIAS_UNINSPECTABLE)

    def test_shell_alias_unbalanced_quote_flagged(self) -> None:
        context = self.resolve_alias("gatebroken", "!git commit -m 'unterminated")
        self.assertEqual(context["label"], "git gatebroken")
        self.assertEqual(context["error"], SHELL_ALIAS_UNPARSABLE)


class GithubGlobalOptionTest(unittest.TestCase):
    """gh global options before a subcommand never hide that subcommand."""

    def test_global_options_keep_release_denial(self) -> None:
        forms = (
            ["--repo=owner/name", "release", "list"],
            ["--REPO=owner/name", "release", "list"],
            ["--hostname=github.example", "release", "list"],
            ["-Rowner/name", "release", "list"],
            ["-R", "owner/name", "release", "list"],
            ["--verbose", "release", "list"],
        )
        for args in forms:
            with self.subTest(args=args):
                decision, _reason = core.github_cli_verdict(args)
                self.assertEqual(decision, "deny")

    def test_global_options_alone_allowed(self) -> None:
        self.assertEqual(core.github_cli_verdict(["--repo=owner/name"]), ("", ""))


if __name__ == "__main__":
    unittest.main()
