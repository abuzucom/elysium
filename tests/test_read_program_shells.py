#!/usr/bin/env python3
"""The command gate selects read program forms and lists by shell tool."""
import unittest
from unittest.mock import patch

from tests.test_command_execution_gate import _load_gate_module
from tests.test_enforce_branch_name import REPO_ROOT

PROJECT_DIR = str(REPO_ROOT)
GENERIC_TOOLS = ("run_command", "run_shell_command")
READ_FORM = "date -u"
OUTSIDE_FORM = "stat /etc/hosts"
POSIX_OS_NAME = "posix"
WINDOWS_OS_NAME = "nt"


class ReadProgramShellTest(unittest.TestCase):
    """Check tool selection, list limits, and keyword paths for the read forms."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.gate = _load_gate_module()

    def decide(self, command: str, tool_name: str = "Bash") -> tuple:
        """Return the untrusted gate decision for one command."""
        with patch.object(self.gate, "_trusted_project", return_value=False):
            return self.gate.workflow_decision(command, PROJECT_DIR, tool_name=tool_name)

    def test_generic_tool_posix_allowed(self) -> None:
        with patch.object(self.gate.os, "name", POSIX_OS_NAME):
            for tool_name in GENERIC_TOOLS:
                with self.subTest(tool_name=tool_name):
                    self.assertEqual(self.decide(READ_FORM, tool_name), ("allow", ""))

    def test_generic_tool_windows_unmatched(self) -> None:
        with patch.object(self.gate.os, "name", WINDOWS_OS_NAME):
            for tool_name in GENERIC_TOOLS:
                with self.subTest(tool_name=tool_name):
                    self.assertEqual(self.decide(READ_FORM, tool_name), ("", ""))

    def test_list_part_limit_holds(self) -> None:
        limit = self.gate.MAX_CHAIN_PARTS
        self.assertEqual(self.decide("; ".join([READ_FORM] * limit)), ("allow", ""))
        self.assertEqual(self.decide("; ".join([READ_FORM] * (limit + 1))), ("", ""))

    def test_mixed_list_takes_consent(self) -> None:
        decision = self.decide(f"{READ_FORM}; {OUTSIDE_FORM}")
        self.assertEqual(decision, ("ask", self.gate.WORKFLOW_CONSENT))

    def test_needs_consent_reads_tool(self) -> None:
        self.assertIs(self.gate.workflow_needs_consent(OUTSIDE_FORM, PROJECT_DIR, tool_name="Bash"), True)
        self.assertIs(self.gate.workflow_needs_consent(OUTSIDE_FORM, PROJECT_DIR), False)

    def test_read_only_rejects_writes(self) -> None:
        for command in ("date -s 2020-01-01", "npm test; date -u"):
            with self.subTest(command=command):
                self.assertIs(self.gate.read_only_workflow(command, PROJECT_DIR, tool_name="Bash"), False)

    def test_value_option_without_value(self) -> None:
        for command in ("stat --format", "stat --format README.md", "dirname"):
            with self.subTest(command=command):
                self.assertEqual(self.decide(command), ("", ""))


if __name__ == "__main__":
    unittest.main()
