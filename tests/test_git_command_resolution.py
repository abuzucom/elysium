"""Git built-ins resolve as built-ins in every gate path (issue 307).

Git never lets an alias shadow a compiled-in built-in. The gates must not
report a built-in as an unresolved alias, and must ignore a configured
alias that carries a built-in name. Read-only built-ins get the read
verdict. Every other built-in the gates do not classify keeps a
fail-closed verdict with an accurate reason. A failed built-in query never
revives an alias verdict.
"""
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from tests.test_enforce_branch_name import REPO_ROOT, hook
from tests.test_git_builtin_subcommands import make_repository

core = hook.core
BRANCH_GATE = "enforce_branch_name.py"
NO_VIOLATION = (BRANCH_GATE, "")
ALLOW = ("", "")
GIT_TIMEOUT_SECONDS = 30
UNKNOWN_NAME = "frobnicate-xyz"
UPDATE_REF = ["update-ref", "refs/heads/feat/x", "HEAD"]
SEND_PACK = "git send-pack origin"
SHADOWING_ALIASES = (
    ("alias.update-ref", "status"),
    ("alias.send-pack", "status"),
    ("alias.status", "commit -m shadowed"),
)
WRAPPER_CASES = (
    ("send-pack", {}, ("send-pack", [], "Git alias is unresolved")),
    ("br", {"alias.br": "branch -m feat/example"},
     ("branch", ["-m", "feat/example"], "")),
    ("", {}, ("", [], "Git subcommand is unresolved")),
)


def branch_reason(command: str, directory: str) -> str:
    """Return the branch hook reason for one Bash command in `directory`."""
    return hook.command_execution_violation(command, directory, "Bash")[1]


class GitCommandResolutionTest(unittest.TestCase):
    """Resolve built-ins without alias lookup in both gates."""

    @classmethod
    def setUpClass(cls):
        cls._shadowed = tempfile.TemporaryDirectory()
        cls._plain = tempfile.TemporaryDirectory()
        cls.shadowed = cls._shadowed.name
        cls.plain = cls._plain.name
        make_repository(cls.shadowed, *SHADOWING_ALIASES)
        make_repository(cls.plain)

    @classmethod
    def tearDownClass(cls):
        cls._shadowed.cleanup()
        cls._plain.cleanup()

    def test_check_ignore_passes_branch_hook(self):
        violation = hook.command_execution_violation(
            "git check-ignore -v README.md", str(REPO_ROOT), "Bash")
        self.assertEqual(violation, NO_VIOLATION)

    def test_plan_mode_names_resolve(self):
        for name in sorted(core.PLAN_MODE_GIT_SUBCOMMANDS):
            with self.subTest(subcommand=name):
                self.assertEqual(branch_reason(f"git {name}", str(REPO_ROOT)), "")

    def test_read_builtins_allow(self):
        for name in sorted(core.GIT_READ_BUILTINS):
            with self.subTest(subcommand=name):
                self.assertEqual(core.git_verdict([name], self.plain), ALLOW)

    def test_shadowing_alias_still_asks(self):
        expected = ("ask", core.BUILTIN_UNCLASSIFIED_REASON.format("update-ref"))
        self.assertEqual(core.git_verdict(UPDATE_REF, self.shadowed), expected)

    def test_branch_hook_ignores_shadowing_alias(self):
        expected = core.BUILTIN_UNCLASSIFIED_REASON.format("send-pack")
        self.assertEqual(branch_reason(SEND_PACK, self.shadowed), expected)

    def test_write_context_ignores_shadowing_alias(self):
        self.assertEqual(core.git_write_context(["status"], self.shadowed, []), {})

    def test_failed_query_alias_asks(self):
        with patch.object(core, "git_builtin_names", return_value=None):
            verdict = core.git_verdict(UPDATE_REF, self.shadowed)
            reason = branch_reason(SEND_PACK, self.shadowed)
        self.assertEqual(verdict, ("ask", core.BUILTIN_UNKNOWN_REASON.format("update-ref")))
        self.assertEqual(reason, core.BUILTIN_UNKNOWN_REASON.format("send-pack"))

    def test_unclassified_builtin_reason(self):
        expected = core.BUILTIN_UNCLASSIFIED_REASON.format("send-pack")
        self.assertEqual(branch_reason(SEND_PACK, self.plain), expected)

    def test_unknown_reasons_match(self):
        expected = core.UNKNOWN_SUBCOMMAND_REASON.format(UNKNOWN_NAME)
        self.assertEqual(core.git_verdict([UNKNOWN_NAME], self.plain), ("ask", expected))
        self.assertEqual(branch_reason(f"git {UNKNOWN_NAME}", self.plain), expected)

    def test_queried_builtins_match_git(self):
        executable = core._trusted_config_executable(str(REPO_ROOT))
        result = subprocess.run([executable, "--list-cmds=builtins"], capture_output=True,
                                text=True, check=True, timeout=GIT_TIMEOUT_SECONDS)
        core.git_builtin_names.cache_clear()
        self.addCleanup(core.git_builtin_names.cache_clear)
        self.assertEqual(core.git_builtin_names(str(REPO_ROOT)),
                         frozenset(result.stdout.split()))

    def test_known_subcommand_skips_query(self):
        core.git_builtin_names.cache_clear()
        self.addCleanup(core.git_builtin_names.cache_clear)
        self.assertEqual(branch_reason("git status", self.plain), "")
        self.assertEqual(core.git_builtin_names.cache_info().currsize, 0)

    def test_unclassified_builtin_asks(self):
        for args in (UPDATE_REF, ["help", "log"]):
            with self.subTest(subcommand=args[0]):
                self.assertEqual(core.git_verdict(args, self.plain)[0], "ask")

    def test_wrapper_keeps_behavior(self):
        for subcommand, entries, expected in WRAPPER_CASES:
            with self.subTest(subcommand=subcommand):
                self.assertEqual(core.resolve_branch_alias(subcommand, [], entries), expected)


if __name__ == "__main__":
    unittest.main()
