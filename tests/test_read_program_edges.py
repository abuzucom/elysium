#!/usr/bin/env python3
"""The command gate holds the read program form bounds and shell edges."""
import json
import os
import subprocess
import sys
import unittest
from unittest.mock import patch

import tests.test_checksum_commands_allowed as checksum_tests
from tests.test_command_execution_gate import _load_gate_module
from tests.test_enforce_branch_name import REPO_ROOT

PROJECT_DIR = str(REPO_ROOT)
FORMAT_LIMIT = 64
EXCLUDE_LIMIT = 128
GENERIC_TOOLS = ("run_command", "run_shell_command")
POSIX_OS_NAME = "posix"
WINDOWS_OS_NAME = "nt"
READ_LIST = "date -u; stat README.md"
LIST_PART = "sha256sum README.md"
FILE_PROGRAMS = ("file", "od", "hexdump", "strings", "readlink", "realpath")
BLOCKING_EXIT_CODE = checksum_tests.BLOCKING_EXIT_CODE
OPAQUE_REASON = checksum_tests.OPAQUE_REASON

ALLOWED_COMMANDS = (
    "date +" + "a" * FORMAT_LIMIT,
    "diff -r --exclude=" + "a" * EXCLUDE_LIMIT + " hooks scripts",
    "date --utc +%F",
    "stat -L -c %n README.md",
)
UNMATCHED_COMMANDS = (
    "date +" + "a" * (FORMAT_LIMIT + 1),
    "diff -r --exclude=" + "a" * (EXCLUDE_LIMIT + 1) + " hooks scripts",
    "date +%F!x",
    "stat -c %n! README.md",
    "diff -r --exclude=a! hooks scripts",
    "diff -r -x a! hooks scripts",
    "diff -r --exclude= hooks scripts",
) + FILE_PROGRAMS


class ReadProgramEdgeTest(unittest.TestCase):
    """Check value bounds, forbidden characters, and list edges per shell tool."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.gate = _load_gate_module()

    def decide(self, command: str, tool_name: str = "Bash") -> tuple:
        """Return the untrusted gate decision for one command."""
        with patch.object(self.gate, "_trusted_project", return_value=False):
            return self.gate.workflow_decision(command, PROJECT_DIR, tool_name=tool_name)

    def test_bounded_values_allowed(self) -> None:
        for command in ALLOWED_COMMANDS:
            with self.subTest(command=command):
                self.assertEqual(self.decide(command), ("allow", ""))

    def test_overlong_or_forbidden_values_unmatched(self) -> None:
        for command in UNMATCHED_COMMANDS:
            with self.subTest(command=command):
                self.assertEqual(self.decide(command), ("", ""))

    def test_generic_tool_posix_list(self) -> None:
        with patch.object(self.gate.os, "name", POSIX_OS_NAME):
            for tool_name in GENERIC_TOOLS:
                with self.subTest(tool_name=tool_name):
                    self.assertEqual(self.decide(READ_LIST, tool_name), ("allow", ""))

    def test_generic_tool_windows_list(self) -> None:
        with patch.object(self.gate.os, "name", WINDOWS_OS_NAME):
            for tool_name in GENERIC_TOOLS:
                with self.subTest(tool_name=tool_name):
                    self.assertEqual(self.decide(READ_LIST, tool_name), ("", ""))

    def test_powershell_list_limit_holds(self) -> None:
        limit = self.gate.MAX_CHAIN_PARTS
        at_limit = "; ".join([LIST_PART] * limit)
        past_limit = "; ".join([LIST_PART] * (limit + 1))
        self.assertEqual(self.decide(at_limit, "PowerShell"), ("allow", ""))
        self.assertEqual(self.decide(past_limit, "PowerShell"), ("", ""))


class ReadProgramGenericHookTest(unittest.TestCase):
    """Run the branch hook with a generic shell tool name."""

    # The checksum hook fixture builds the temporary repository. A module import
    # keeps ChecksumHookTest out of this namespace, so discovery runs it once.
    setUp = checksum_tests.ChecksumHookTest.setUp

    def run_tool(self, command: str, tool_name: str) -> subprocess.CompletedProcess:
        """Send one shell payload under a given tool name without executing it."""
        payload = {"hook_event_name": "PreToolUse", "tool_name": tool_name,
                   "tool_input": {"command": command}, "permission_mode": "default"}
        return subprocess.run(
            [sys.executable, str(checksum_tests.HOOK_PATH), "--client", "claude"],
            input=json.dumps(payload), env=self.environment, capture_output=True,
            text=True, timeout=checksum_tests.TIMEOUT_SECONDS, check=False,
        )

    def test_generic_tool_hook_verdict(self) -> None:
        # Windows gives generic shell tools no read forms, so the hook denies there.
        expected = BLOCKING_EXIT_CODE if os.name == WINDOWS_OS_NAME else 0
        for tool_name in GENERIC_TOOLS:
            with self.subTest(tool_name=tool_name):
                result = self.run_tool("date -u +%F", tool_name)
                self.assertEqual(result.returncode, expected, result.stderr)

    def test_generic_tool_hook_denies(self) -> None:
        for tool_name in GENERIC_TOOLS:
            with self.subTest(tool_name=tool_name):
                result = self.run_tool("date -s 2020-01-01", tool_name)
                self.assertEqual(result.returncode, BLOCKING_EXIT_CODE, result.stdout)
                self.assertIn(OPAQUE_REASON, result.stderr)


if __name__ == "__main__":
    unittest.main()
