#!/usr/bin/env python3
"""Directory entries of GATE_INVENTORY expand to the files below them."""
import importlib.util
import os
import tempfile
import unittest
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPOSITORY_ROOT / "scripts" / "complete_gate_adoption.py"
STAGED_GATE_SOURCE = Path("hooks") / "enforce_staged_gate_edits.py"
INVENTORY_SOURCE = ('GATE_INVENTORY = ("broker/", ".git/hooks/", '
                    '"scripts/banned_models.txt", "scripts/absent.txt")\n'
                    'ROUTE_STEPS = ("route",)\n')
TREE_FILES = (
    "broker/pi_broker.py",
    "broker/nested/state.json",
    "broker/__pycache__/pi_broker.cpython.pyc",
    ".git/hooks/pre-commit",
    "scripts/banned_models.txt",
    "scripts/other.py",
)
EXPECTED_PATHS = {"broker/pi_broker.py", "broker/nested/state.json",
                  "scripts/banned_models.txt"}


def load_script():
    """Load the transaction installer from its checked-in path."""
    spec = importlib.util.spec_from_file_location(
        "complete_gate_adoption_directories", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class InventoryDirectoryTest(unittest.TestCase):
    """A tree's inventory paths cover directory entries and skip .git."""

    def setUp(self):
        self.script = load_script()
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tree = Path(temporary.name)
        source = self.tree / STAGED_GATE_SOURCE
        source.parent.mkdir(parents=True)
        source.write_text(INVENTORY_SOURCE, encoding="utf-8")
        for relative in TREE_FILES:
            path = self.tree / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("data\n", encoding="utf-8")

    def test_directory_entry_expands(self):
        self.assertEqual(self.script._inventory_paths(self.tree), EXPECTED_PATHS)

    @unittest.skipUnless(hasattr(os, "symlink"), "the platform creates no links")
    def test_linked_file_excluded(self):
        link = self.tree / "broker" / "linked.py"
        try:
            os.symlink(self.tree / "scripts" / "other.py", link)
        except OSError as error:
            self.skipTest(f"the platform refused a link: {error}")
        self.assertNotIn("broker/linked.py", self.script._inventory_paths(self.tree))

    def test_missing_gate_file_empty(self):
        (self.tree / STAGED_GATE_SOURCE).unlink()
        self.assertEqual(self.script._inventory_entries(self.tree), ())
        self.assertEqual(self.script._inventory_paths(self.tree), set())


if __name__ == "__main__":
    unittest.main()
