#!/usr/bin/env python3
"""The pi adapter refuses malformed tool arguments before any gate runs."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_pi_adapter_failures as failures

SHAPE_ERROR = "arguments carry no valid"
WELL_FORMED_EDIT = {"path": "notes.txt", "edits": [{"oldText": "a", "newText": "b"}]}
WELL_FORMED_WRITE = {"path": "notes.txt", "content": "notes\n"}
MALFORMED_CALLS = (
    ("bash", {}),
    ("bash", {"command": ["rm", "-rf", "/"]}),
    ("bash", {"command": ""}),
    ("powershell", {"command": 7}),
    ("read", {}),
    ("read", {"path": ["notes.txt"]}),
    ("write", {"content": "x"}),
    ("write", {"path": "", "content": "x"}),
    ("edit", {"edits": [{"oldText": "a", "newText": "b"}]}),
    ("edit", {"path": "notes.txt"}),
    ("edit", {"path": "notes.txt", "edits": []}),
    ("edit", {"path": "notes.txt", "edits": "not a list"}),
    ("edit", {"path": "notes.txt", "edits": ["not an object"]}),
    ("edit", {"path": "notes.txt", "edits": [{"oldText": 1, "newText": "b"}]}),
    ("edit", {"path": "notes.txt", "edits": [{"oldText": "a"}]}),
)


class ArgumentShapeTest(failures.StandInGateTest):
    """Malformed arguments deny before a gate runs. Valid ones reach the gates."""

    def install_allowing_gates(self) -> None:
        """Install an allowing stand-in for every gate an inspection can run."""
        allow = failures.gate_source(failures.ALLOW_OUTPUT)
        names = set(self.adapter.SESSION_GATES)
        for _tool, gates in self.adapter.TOOL_GATES.values():
            names.update(gates)
        for name in names:
            self.install(name, allow)

    def test_malformed_arguments_raise(self):
        for tool, arguments in MALFORMED_CALLS:
            with self.subTest(tool=tool, arguments=arguments):
                with self.assertRaisesRegex(ValueError, SHAPE_ERROR):
                    self.adapter.inspect_tool(tool, arguments, str(self.hooks))

    def test_malformed_arguments_run_nothing(self):
        # No stand-in gate exists, so any gate run would raise an absent
        # gate error instead of the shape error.
        with self.assertRaisesRegex(ValueError, SHAPE_ERROR):
            self.adapter.inspect_tool("edit", {"path": "notes.txt"}, str(self.hooks))

    def test_well_formed_calls_reach_gates(self):
        self.install_allowing_gates()
        for tool, arguments in (("edit", WELL_FORMED_EDIT), ("write", WELL_FORMED_WRITE),
                                ("bash", {"command": "echo one"})):
            with self.subTest(tool=tool):
                verdict = self.adapter.inspect_tool(tool, arguments, str(self.hooks))
                self.assertEqual(verdict, ("allow", ""))


if __name__ == "__main__":
    unittest.main()
