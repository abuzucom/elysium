#!/usr/bin/env python3
"""The core reads the gate inventory from the stdlib gate or denies.

Each case runs the checked-in core. A patched file name or size bound
points the reader at a state that cannot yield a trusted inventory.
"""
import ast
import unittest
from unittest.mock import patch

from tests.test_staged_gate_edits import load_core


def first_statement(source: str) -> ast.stmt:
    """Return the first statement of one source snippet."""
    return ast.parse(source).body[0]


class LiteralAssignmentTest(unittest.TestCase):
    """Only a plain tuple of strings bound to a shared name counts."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.core = load_core()

    def test_shared_tuple_read(self) -> None:
        node = first_statement('GATE_INVENTORY = ("hooks/",)\n')
        self.assertEqual(self.core._literal_assignment(node), ("GATE_INVENTORY", ("hooks/",)))

    def test_other_shapes_ignored(self) -> None:
        sources = ("value = 1\n", "A = B = ()\n", "OTHER = ('x',)\n",
                   "GATE_INVENTORY = build()\n", "GATE_INVENTORY = ('x', 1)\n",
                   "GATE_INVENTORY = 'hooks/'\n")
        for source in sources:
            with self.subTest(source=source):
                self.assertEqual(self.core._literal_assignment(first_statement(source)),
                                 ("", None))


class StagedGateSourceTest(unittest.TestCase):
    """An unreadable or oversized gate source yields no inventory."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.core = load_core()

    def test_missing_source_reads_empty(self) -> None:
        with patch.object(self.core, "STAGED_GATE_FILE", "absent_gate_source.py"):
            self.assertEqual(self.core._staged_gate_literals(), {})

    def test_oversized_source_reads_empty(self) -> None:
        with patch.object(self.core, "MAX_STAGED_GATE_BYTES", 1):
            self.assertEqual(self.core._staged_gate_literals(), {})

    def test_empty_inventory_raises(self) -> None:
        with patch.object(self.core, "GATE_INVENTORY", ()):
            with self.assertRaisesRegex(ValueError, "gate inventory cannot be read"):
                self.core.gate_inventory()


if __name__ == "__main__":
    unittest.main()
