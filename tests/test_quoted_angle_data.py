"""Read quoted angle brackets as data in POSIX shell commands."""
import unittest

from tests.test_enforce_branch_name import REPO_ROOT, hook

QUOTED_OPERATOR_REASON = "Quoted shell operators require additional inspection"


def branch_reason(command: str, tool_name: str = "Bash") -> str:
    """Return the branch gate execution reason for one command."""
    return hook.command_execution_violation(command, str(REPO_ROOT), tool_name)[1]


class QuotedAngleDataTest(unittest.TestCase):
    """Keep quoted angle data apart from redirection."""

    def test_log_format_passes(self) -> None:
        self.assertEqual(branch_reason("git log -1 --format='%an <%ae>'"), "")

    def test_escaped_angle_passes(self) -> None:
        self.assertEqual(branch_reason(r"echo a \> b"), "")

    def test_quoted_redirect_names_no_target(self) -> None:
        for command in ("printf '%s' '>' .git/HEAD refs/heads/claude/x",
                        "printf '%s' \\> .git/HEAD refs/heads/claude/x"):
            with self.subTest(command=command):
                self.assertEqual(branch_reason(command), "")

    def test_unquoted_metadata_redirect_denies(self) -> None:
        reason = branch_reason("printf 'ref: refs/heads/claude/x' > .git/HEAD")
        self.assertIn("claude/", reason)

    def test_other_shells_keep_check(self) -> None:
        command = "git log --format='<%ae>'"
        self.assertEqual(branch_reason(command, "PowerShell"), QUOTED_OPERATOR_REASON)
        self.assertTrue(branch_reason(command, "CMD"))
        self.assertEqual(branch_reason(r"echo a \> b", "PowerShell"), QUOTED_OPERATOR_REASON)

    def test_parser_marks_quoted_angles(self) -> None:
        segments, complete = hook.bash_parser.command_segments(
            "echo '>' x", posix=True)
        self.assertTrue(complete)
        self.assertFalse(hook.bash_parser.redirect_targets(segments[0]))


if __name__ == "__main__":
    unittest.main()
