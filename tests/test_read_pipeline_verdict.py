"""Judge pipelines between read-only programs in POSIX shells."""
import unittest

from tests.test_enforce_branch_name import REPO_ROOT, hook

gate = hook.command_gate


def workflow(command: str, tool_name: str = "Bash") -> tuple:
    """Return the workflow decision for one command in the real repository."""
    return gate.workflow_decision(command, str(REPO_ROOT), tool_name=tool_name)


def read_only(command: str) -> bool:
    """Return whether the gate classifies one Bash command as a read-only workflow."""
    return gate.read_only_workflow(command, str(REPO_ROOT), tool_name="Bash")


def branch_reason(command: str) -> str:
    """Return the branch gate execution reason for one Bash command."""
    return hook.command_execution_violation(command, str(REPO_ROOT), "Bash")[1]


class ReadPipelineTest(unittest.TestCase):
    """Allow read pipelines and keep other pipes under the existing checks."""

    def test_grep_into_head_allows(self) -> None:
        command = "grep -n -E '^(<<<<<<<|=======|>>>>>>>)|^## ' CHANGELOG.md | head -30"
        self.assertEqual(workflow(command), (gate.ALLOW, ""))
        self.assertTrue(read_only(command))

    def test_glob_pattern_pipeline_asks(self) -> None:
        """A `[` in an unquoted token can expand as a glob."""
        command = r"grep -n -E '^(<<<<<<<|=======|>>>>>>>)|^## \[' CHANGELOG.md | head -30"
        self.assertEqual(workflow(command)[0], gate.ASK)

    def test_filter_chain_allows(self) -> None:
        for command in ("grep -n fix CHANGELOG.md | grep -i hook | wc -l",
                        "grep -n fix CHANGELOG.md | tail -n 5",
                        "grep -l fix CHANGELOG.md | head -c 10"):
            with self.subTest(command=command):
                self.assertEqual(workflow(command), (gate.ALLOW, ""))
                self.assertTrue(read_only(command))

    def test_recursive_grep_pipe_unmatched(self) -> None:
        self.assertEqual(workflow("grep -r x . | head"), ("", ""))

    def test_pipe_into_interpreter_unmatched(self) -> None:
        for command in ("grep -n x CHANGELOG.md | sh", "grep -n x CHANGELOG.md | python3",
                        "grep -n x CHANGELOG.md | node report.js",
                        "grep -n x CHANGELOG.md | head -n many"):
            with self.subTest(command=command):
                self.assertEqual(workflow(command), ("", ""))

    def test_runner_pipeline_unmatched(self) -> None:
        for command in ("pytest -q tests/test_x.py | tail -5", "ruff check scripts | head -5",
                        "python -m unittest -q tests.test_x | tail -5"):
            with self.subTest(command=command):
                self.assertEqual(workflow(command), ("", ""))
                self.assertFalse(read_only(command))

    def test_other_shells_get_no_pipeline(self) -> None:
        self.assertEqual(workflow("grep -n x CHANGELOG.md | head -5", "PowerShell"), ("", ""))

    def test_listing_into_grep_passes(self) -> None:
        self.assertEqual(branch_reason("ls tests | grep identity"), "")

    def test_stdin_grep_flags_checked(self) -> None:
        reason = branch_reason("ls tests | grep -f patterns.txt")
        self.assertIn("rejected: grep", reason)

    def test_bare_grep_keeps_no_verdict(self) -> None:
        self.assertEqual(workflow("grep todo"), ("", ""))


if __name__ == "__main__":
    unittest.main()
