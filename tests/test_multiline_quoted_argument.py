"""Keep a newline inside a quoted argument in one Bash command."""
import unittest

from tests.test_block_destructive_bash import run_hook
from tests.test_enforce_branch_name import REPO_ROOT, hook

INCOMPLETE_REASON = "Command syntax is incomplete or exceeds the inspection limit"


def branch_reason(command: str) -> str:
    """Return the branch gate execution reason for one Bash command."""
    return hook.command_execution_violation(command, str(REPO_ROOT), "Bash")[1]


class MultilineQuotedArgumentTest(unittest.TestCase):
    """Read a quoted newline as argument data."""

    def test_wrapped_commit_body_passes(self) -> None:
        command = ('git commit -m "fix: wrap the body" -m "First body line\n'
                   'second body line" -m "Co-authored-by: Claude Code"')
        self.assertEqual(branch_reason(command), "")

    def test_single_quoted_newline_passes(self) -> None:
        self.assertEqual(branch_reason("git commit -m 'fix: one\ntwo'"), "")

    def test_unterminated_quote_stays_incomplete(self) -> None:
        self.assertEqual(branch_reason('git commit -m "open\nstill open'), INCOMPLETE_REASON)

    def test_quoted_newline_hides_no_command(self) -> None:
        self.assertEqual(run_hook('echo "a\nrm -rf /"'), (0, ""))

    def test_line_continuation_joins_lines(self) -> None:
        self.assertEqual(branch_reason("git commit \\\n  -m 'fix: x'"), "")

    def test_escaped_space_stays_word(self) -> None:
        self.assertEqual(branch_reason("echo a\\ b"), "")

    def test_comment_text_runs_nothing(self) -> None:
        self.assertEqual(run_hook("echo a # rm -rf /"), (0, ""))

    def test_midword_hash_blocks_workflow(self) -> None:
        self.assertEqual(branch_reason("echo a#b"), "")
        verdict = hook.command_gate.workflow_decision(
            "grep -n a#b CHANGELOG.md", str(REPO_ROOT), tool_name="Bash")
        self.assertEqual(verdict, ("", ""))

    def test_unquoted_newline_splits_commands(self) -> None:
        self.assertEqual(run_hook("echo a\nrm -rf /")[0], 2)


if __name__ == "__main__":
    unittest.main()
