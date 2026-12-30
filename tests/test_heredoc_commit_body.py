"""Read heredoc bodies as data in the Bash gates."""
import unittest

from tests.test_block_destructive_bash import run_hook
from tests.test_enforce_branch_name import REPO_ROOT, hook

QUOTED_COMMIT = (
    "git commit -F - <<'EOF'\n"
    "chore: take main shared-files.json before merge\n"
    "\n"
    "Take the shared-files.json digest manifest from origin/main.\n"
    "\n"
    "Co-authored-by: Claude Code\n"
    "EOF"
)
INCOMPLETE_REASON = "Command syntax is incomplete or exceeds the inspection limit"


def branch_reason(command: str) -> str:
    """Return the branch gate execution reason for one Bash command."""
    return hook.command_execution_violation(command, str(REPO_ROOT), "Bash")[1]


class HeredocBodyTest(unittest.TestCase):
    """Keep heredoc text out of the command segments."""

    def test_quoted_heredoc_commit_passes(self) -> None:
        self.assertEqual(branch_reason(QUOTED_COMMIT), "")

    def test_body_apostrophe_stays_data(self) -> None:
        command = "git commit -F - <<'EOF'\nfix: keep the gate's verdict\nEOF"
        self.assertEqual(branch_reason(command), "")

    def test_tab_stripped_terminator_ends_body(self) -> None:
        command = "git commit -F - <<-EOF\nfix: strip tabs\n\tEOF"
        self.assertEqual(branch_reason(command), "")

    def test_unquoted_expansion_body_denies(self) -> None:
        command = "git commit -F - <<EOF\nfix: $(rm -rf /tmp/x)\nEOF"
        self.assertEqual(branch_reason(command), INCOMPLETE_REASON)

    def test_command_after_terminator_judged(self) -> None:
        command = "git commit -F - <<'EOF'\nfix: body\nEOF\nnode build.js"
        self.assertIn("rejected: node", branch_reason(command))

    def test_destructive_body_text_allowed(self) -> None:
        command = "git commit -F - <<'EOF'\nrm -rf /\nEOF"
        self.assertEqual(run_hook(command), (0, ""))

    def test_here_string_passes(self) -> None:
        self.assertEqual(branch_reason("git commit -F - <<< 'fix: one line'"), "")

    def test_missing_delimiter_word_incomplete(self) -> None:
        self.assertEqual(branch_reason("git commit -F - <<\nfix: body"), INCOMPLETE_REASON)

    def test_escaped_delimiter_quotes_body(self) -> None:
        self.assertEqual(branch_reason("git commit -F - <<\\EOF\nfix: keep $HOME\nEOF"), "")

    def test_hidden_commands_still_deny(self) -> None:
        for command in ("bash <<'EOF'\nrm -rf /\nEOF",
                        "(( x = 1 << 2 ))\nrm -rf /\n2",
                        "echo ${a/<<b/c}\nrm -rf /\nb",
                        "cat <<'EOF' \r; rm -rf /\nEOF",
                        "echo $'x\\'y'\nrm -rf /\necho '"):
            with self.subTest(command=command):
                self.assertEqual(run_hook(command)[0], 2)

    def test_redirected_heredoc_still_asks(self) -> None:
        command = "cat <<'EOF' > tests/test_auth.py\nx = 1\nEOF"
        self.assertEqual(run_hook(command)[1], "ask")


if __name__ == "__main__":
    unittest.main()
