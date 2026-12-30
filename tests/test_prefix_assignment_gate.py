"""A loader or lookup assignment before any program denies.

A dynamic loader variable such as `LD_PRELOAD` runs a chosen shared object
inside the named program. A `PATH` assignment picks which file runs under
an inspectable program name. The gate judges the program name only, so
either prefix turns an inspection into opaque execution.
"""
import unittest

from tests.test_command_execution_gate import GATE_NAME, _load_gate_module
from tests.test_enforce_branch_name import REPO_ROOT, hook

PROJECT_DIR = str(REPO_ROOT)
LOADING_REASON = "Command assignment changes program loading or lookup"
LOADER_COMMANDS = (
    "LD_PRELOAD=./planted.so cat README.md",
    "env LD_PRELOAD=./planted.so cat README.md",
    "LD_LIBRARY_PATH=. ls",
    "LD_AUDIT=./audit.so cat README.md",
    "LD_DEBUG_OUTPUT=out cat README.md",
    "DYLD_INSERT_LIBRARIES=./planted.dylib cat README.md",
    "PATH=. ls",
    "GIT_EXEC_PATH=. git status",
    "LD_AUDIT=./audit.so git status",
    "FOO=1 LD_PRELOAD=./planted.so echo hello",
)
PLAIN_COMMANDS = (
    "cat README.md",
    "FOO=1 cat README.md",
    "LANG=C ls",
    "env FOO=1 echo hello",
)


class SegmentAssignmentTest(unittest.TestCase):
    """The segment check names loader and lookup assignments."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.gate = _load_gate_module()

    def test_loader_segments_denied(self) -> None:
        for command in LOADER_COMMANDS:
            with self.subTest(command=command):
                reason = self.gate.segment_program_reason(command.split())
                self.assertEqual(reason, LOADING_REASON)

    def test_plain_segments_pass(self) -> None:
        for command in PLAIN_COMMANDS:
            with self.subTest(command=command):
                self.assertEqual(self.gate.segment_program_reason(command.split()), "")


class HookAssignmentTest(unittest.TestCase):
    """The branch hook attributes the denial to the command gate."""

    def test_loader_commands_denied(self) -> None:
        for command in LOADER_COMMANDS:
            with self.subTest(command=command):
                gate, reason = hook.command_execution_violation(command, PROJECT_DIR, "Bash")
                self.assertEqual(gate, "_command_execution_gate.py")
                self.assertIn(LOADING_REASON, reason)

    def test_plain_commands_pass(self) -> None:
        for command in PLAIN_COMMANDS:
            with self.subTest(command=command):
                self.assertEqual(hook.command_execution_violation(command, PROJECT_DIR, "Bash")[1], "")

    def test_gate_name_matches_module(self) -> None:
        self.assertEqual(GATE_NAME, "hooks/_command_execution_gate.py")
        self.assertEqual(hook.command_gate.GATE, "_command_execution_gate.py")


if __name__ == "__main__":
    unittest.main()
