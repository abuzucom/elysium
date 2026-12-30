"""Git merge-base and merge-tree resolve as built-in subcommands.

Git never lets an alias shadow a built-in command. The gates must not
report either subcommand as an unresolved alias, and must ignore a
configured alias with either name. merge-base only reads. merge-tree
writes unreachable objects only. Plan mode still refuses it, and an
exec-capable merge driver in config still asks.
"""
import subprocess
import tempfile
import unittest

from tests.test_enforce_branch_name import REPO_ROOT, hook

core = hook.core
MERGE_BASE = ["merge-base", "HEAD", "HEAD"]
MERGE_TREE = ["merge-tree", "--write-tree", "HEAD", "HEAD"]
DRIVER_KEY = "merge.custom.driver"
DRIVER_VALUE = "program %O %A %B"
DRIVER_SETTING = ["-c", f"{DRIVER_KEY}={DRIVER_VALUE}"]
SHELL_ALIAS = "!printf shadowed"
GIT_TIMEOUT_SECONDS = 30
BRANCH_GATE = "enforce_branch_name.py"
NO_VIOLATION = (BRANCH_GATE, "")
ALLOW = ("", "")
DRIVER_ASK = ("ask", "a git read sets merge.custom.driver, which names a program git runs")
PLAN_MERGE_TREE_DENY = ("deny", "git merge-tree writes repository state. Plan mode "
                                "permits inspection only")
PLAN_CONFIG_OPTION_DENY = ("deny", "git option -c writes files or runs a program. Plan mode "
                                   "permits inspection only")


def run_git(directory: str, *arguments: str) -> None:
    """Run one fixed git command in `directory` and fail on a nonzero exit."""
    subprocess.run(["git", "-C", directory, *arguments], check=True,
                   capture_output=True, timeout=GIT_TIMEOUT_SECONDS)


def make_repository(directory: str, *settings: tuple) -> None:
    """Initialize a repository in `directory` and write each (key, value) setting."""
    run_git(directory, "init", "--quiet")
    for key, value in settings:
        run_git(directory, "config", key, value)


class GitBuiltinSubcommandTest(unittest.TestCase):
    """Resolve merge-base and merge-tree without alias lookup."""

    def test_merge_base_resolves_builtin(self):
        violation = hook.command_execution_violation(
            "git merge-base HEAD origin/main", str(REPO_ROOT), "Bash")
        self.assertEqual(violation, NO_VIOLATION)

    def test_merge_tree_resolves_builtin(self):
        violation = hook.command_execution_violation(
            "git merge-tree --write-tree HEAD origin/main", str(REPO_ROOT), "Bash")
        self.assertEqual(violation, NO_VIOLATION)

    def test_merge_subcommands_skip_alias_lookup(self):
        for subcommand in ("merge-base", "merge-tree"):
            with self.subTest(subcommand=subcommand):
                name, arguments, reason = core.resolve_branch_alias(subcommand, ["HEAD"], {})
                self.assertEqual((name, arguments, reason), (subcommand, ["HEAD"], ""))

    def test_shadowing_alias_is_ignored(self):
        for subcommand in ("merge-base", "merge-tree"):
            with self.subTest(subcommand=subcommand):
                entries = {f"alias.{subcommand}": SHELL_ALIAS}
                resolved = core.resolve_branch_alias(subcommand, ["HEAD"], entries)
                self.assertEqual(resolved, (subcommand, ["HEAD"], ""))

    def test_shadowing_alias_keeps_read_verdict(self):
        for args in (MERGE_BASE, MERGE_TREE):
            with self.subTest(subcommand=args[0]), tempfile.TemporaryDirectory() as directory:
                make_repository(directory, (f"alias.{args[0]}", SHELL_ALIAS))
                self.assertEqual(core.git_verdict(args, directory), ALLOW)

    def test_merge_base_reads_without_prompt(self):
        self.assertEqual(core.git_verdict(MERGE_BASE, str(REPO_ROOT)), ALLOW)

    def test_merge_tree_reads_without_prompt(self):
        self.assertEqual(core.git_verdict(MERGE_TREE, str(REPO_ROOT)), ALLOW)

    def test_merge_tree_driver_option_asks(self):
        verdict = core.git_verdict(DRIVER_SETTING + MERGE_TREE, str(REPO_ROOT))
        self.assertEqual(verdict, DRIVER_ASK)

    def test_merge_tree_repository_driver_asks(self):
        with tempfile.TemporaryDirectory() as directory:
            make_repository(directory, (DRIVER_KEY, DRIVER_VALUE))
            verdict = core.git_verdict(MERGE_TREE, directory)
        self.assertEqual(verdict, DRIVER_ASK)

    def test_merge_base_outside_repository(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(core.git_verdict(MERGE_BASE, directory), ALLOW)

    def test_plan_mode_allows_merge_base(self):
        base = core.git_verdict(MERGE_BASE, str(REPO_ROOT))
        verdict = core.plan_mode_git_verdict(core.PLAN_MODE, MERGE_BASE, str(REPO_ROOT), [], base)
        self.assertEqual(verdict, ALLOW)

    def test_plan_mode_denies_merge_tree(self):
        base = core.git_verdict(MERGE_TREE, str(REPO_ROOT))
        verdict = core.plan_mode_git_verdict(core.PLAN_MODE, MERGE_TREE, str(REPO_ROOT), [], base)
        self.assertEqual(verdict, PLAN_MERGE_TREE_DENY)

    def test_plan_mode_repository_driver_denies(self):
        with tempfile.TemporaryDirectory() as directory:
            make_repository(directory, (DRIVER_KEY, DRIVER_VALUE))
            base = core.git_verdict(MERGE_TREE, directory)
            verdict = core.plan_mode_git_verdict(core.PLAN_MODE, MERGE_TREE, directory, [], base)
        self.assertEqual(base, DRIVER_ASK)
        self.assertEqual(verdict, PLAN_MERGE_TREE_DENY)

    def test_plan_mode_driver_option_denies(self):
        args = DRIVER_SETTING + MERGE_TREE
        base = core.git_verdict(args, str(REPO_ROOT))
        verdict = core.plan_mode_git_verdict(core.PLAN_MODE, args, str(REPO_ROOT), [], base)
        self.assertEqual(verdict, PLAN_CONFIG_OPTION_DENY)

    def test_merge_base_classified_as_read(self):
        self.assertIn("merge-base", core.READ_SUBCOMMANDS)
        self.assertIn("merge-base", core.PLAN_MODE_GIT_SUBCOMMANDS)

    def test_merge_tree_classified_apart(self):
        self.assertIn("merge-tree", core.DRIVER_CHECKED_INSPECTIONS)
        self.assertNotIn("merge-tree", core.READ_SUBCOMMANDS)
        self.assertNotIn("merge-tree", core.PLAN_MODE_GIT_SUBCOMMANDS)
        self.assertFalse(core.READ_SUBCOMMANDS & core.DRIVER_CHECKED_INSPECTIONS)


if __name__ == "__main__":
    unittest.main()
