#!/usr/bin/env python3
"""The gate-file operand check names no entry for an empty program name.

An empty name runs no program, so it has no operands to judge. The core
runs from its checked-in path.
"""
import unittest

from tests.test_staged_gate_edits import REPOSITORY_ROOT, load_core

GATE_FILE = "hooks/_gate_core.py"


class EmptyProgramTest(unittest.TestCase):
    """An empty program name yields no gate inventory entry."""

    def test_empty_name_yields_nothing(self) -> None:
        core = load_core()
        inventory = core.gate_inventory()
        for lookup_changed in (False, True):
            with self.subTest(lookup_changed=lookup_changed):
                entry = core._unknown_program_gate_entry(
                    "", [GATE_FILE], str(REPOSITORY_ROOT), inventory, lookup_changed)
                self.assertEqual(entry, "")


if __name__ == "__main__":
    unittest.main()
