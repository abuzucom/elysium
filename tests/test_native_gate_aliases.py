#!/usr/bin/env python3
"""The native gate inspects every path and command alias a call carries."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_native_client_gate as cases

ROOT = cases.ROOT
README = str(ROOT / "README.md")
CREDENTIAL = cases.CREDENTIAL


class PathAliasTest(cases.NativeGateCase):
    """A second path alias cannot hide a protected destination."""

    def test_second_path_alias_denies(self):
        for arguments in ({"file_path": README, "path": CREDENTIAL},
                          {"path": CREDENTIAL, "file_path": README}):
            with self.subTest(arguments=arguments):
                self.assert_denied("gemini", "read_file", arguments)

    def test_absolute_path_alias_denies(self):
        self.assert_denied("antigravity", "view_file",
                           {"file_path": README, "AbsolutePath": CREDENTIAL})

    def test_non_string_alias_denies(self):
        self.assert_denied("gemini", "read_file", {"file_path": README, "path": ["x"]})

    def test_matching_aliases_pass(self):
        self.assert_passed("gemini", "read_file", {"file_path": README, "path": README})


class CommandAliasTest(cases.NativeGateCase):
    """A second command or working directory alias cannot hide an act."""

    def test_second_command_alias_denies(self):
        for arguments in ({"command": "echo one", "CommandLine": "rm -rf /"},
                          {"CommandLine": "echo one", "command": "rm -rf /"}):
            with self.subTest(arguments=arguments):
                self.assert_denied("antigravity", "run_command", arguments)

    def test_missing_command_alias_denies(self):
        self.assert_denied("codex", "Bash", {"workdir": str(ROOT)})

    def test_absent_workdir_alias_denies(self):
        self.assert_denied("codex", "Bash", {"command": "echo one", "workdir": str(ROOT),
                                             "Cwd": str(ROOT / "absent-directory")})


class SpawnAgentTest(cases.NativeGateCase):
    """Codex subagent starts pass to the subagent hooks."""

    def test_spawn_agent_passes(self):
        self.assert_passed("codex", "spawn_agent", {"message": "review the tests"})


if __name__ == "__main__":
    unittest.main()
