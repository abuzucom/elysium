"""`type` reads a file only in CMD and PowerShell.

The Bash `type` builtin reports PATH lookups and prints function bodies.
CMD `type` and the PowerShell `type` alias for Get-Content read a file.
"""
import unittest

from tests.test_command_execution_gate import _load_gate_module
from tests.test_enforce_branch_name import REPO_ROOT, hook

PROJECT_DIR = str(REPO_ROOT)
POSIX_TOOLS = ("Bash", "run_shell_command", "")
WINDOWS_TOOLS = ("CMD", "Cmd", "CommandPrompt", "PowerShell")


class SegmentTypeTest(unittest.TestCase):
    """The segment check accepts `type` only for a Windows reader tool."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.gate = _load_gate_module()

    def test_posix_type_denied(self) -> None:
        for tool_name in POSIX_TOOLS:
            with self.subTest(tool_name=tool_name):
                reason = self.gate.segment_program_reason(["type", "ls"], tool_name=tool_name)
                self.assertIn("rejected: type", reason)

    def test_windows_type_accepted(self) -> None:
        for tool_name in WINDOWS_TOOLS:
            with self.subTest(tool_name=tool_name):
                reason = self.gate.segment_program_reason(["type", "README.md"], tool_name=tool_name)
                self.assertEqual(reason, "")

    def test_default_tool_denies_type(self) -> None:
        self.assertIn("rejected: type", self.gate.segment_program_reason(["type", "ls"]))


class HookTypeTest(unittest.TestCase):
    """The branch hook passes the tool name to the segment check."""

    def test_bash_type_denied(self) -> None:
        reason = hook.command_execution_violation("type ls", PROJECT_DIR, "Bash")[1]
        self.assertIn("rejected: type", reason)

    def test_windows_type_allowed(self) -> None:
        for tool_name in WINDOWS_TOOLS:
            with self.subTest(tool_name=tool_name):
                reason = hook.command_execution_violation("type README.md", PROJECT_DIR, tool_name)[1]
                self.assertEqual(reason, "")

    def test_cmd_read_only_type(self) -> None:
        self.assertEqual(hook.read_only_command_reason("type README.md", PROJECT_DIR, "CMD"), "")


if __name__ == "__main__":
    unittest.main()
