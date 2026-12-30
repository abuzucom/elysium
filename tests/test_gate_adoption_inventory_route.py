#!/usr/bin/env python3
"""Every gate inventory file has a working route through the adoption transaction."""
import ast
import hashlib
import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from scripts.check_hook_coverage import read_test_limits

try:
    from tests.test_complete_gate_adoption_main import link_tree
    from tests.test_pi_broker_snapshot import copy_gate_root
except ImportError:
    from test_complete_gate_adoption_main import link_tree
    from test_pi_broker_snapshot import copy_gate_root

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = "scripts/complete_gate_adoption.py"
STAGED_GATE_SOURCE = REPOSITORY_ROOT / "hooks" / "enforce_staged_gate_edits.py"
CANDIDATE = ".gate-staging/inventory"
BANNED_MODELS = "scripts/banned_models.txt"
ADDED_ENTRY = "example-banned-model-0.1\n"
SHARD_LIMIT_SHARE = 2
TIMEOUT_SECONDS = read_test_limits(os.environ)[1] / SHARD_LIMIT_SHARE
SAFE_OPEN = bool(getattr(os, "O_NOFOLLOW", 0)) and os.open in os.supports_dir_fd


def load_script():
    """Load the transaction installer from its checked-in path."""
    spec = importlib.util.spec_from_file_location(
        "complete_gate_adoption_inventory", REPOSITORY_ROOT / SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def inventory_files() -> list:
    """Return the file entries of the literal GATE_INVENTORY tuple."""
    tree = ast.parse(STAGED_GATE_SOURCE.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
                getattr(target, "id", "") == "GATE_INVENTORY" for target in node.targets):
            entries = ast.literal_eval(node.value)
            return [entry for entry in entries if not entry.endswith("/")]
    raise LookupError("GATE_INVENTORY is absent")


class InventoryInstallSetTest(unittest.TestCase):
    """The install set holds every inventory file that exists in the tree."""

    def test_install_set_covers_inventory(self):
        paths = set(load_script()._candidate_paths(REPOSITORY_ROOT))
        for entry in inventory_files():
            if (REPOSITORY_ROOT / entry).is_file():
                with self.subTest(entry=entry):
                    self.assertIn(entry, paths)


@unittest.skipUnless(SAFE_OPEN, "the transaction refuses candidates without no-follow opens")
class BannedModelsRouteTest(unittest.TestCase):
    """A staged banned-models edit reaches the live file."""

    def test_staged_edit_reaches_live(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            copy_gate_root(root)
            candidate = root / CANDIDATE
            link_tree(root, candidate)
            staged = candidate / BANNED_MODELS
            staged.write_text(staged.read_text(encoding="utf-8") + ADDED_ENTRY,
                              encoding="utf-8")
            result = subprocess.run(
                [sys.executable, SCRIPT, "--candidate", CANDIDATE], cwd=root,
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=TIMEOUT_SECONDS, check=False)
            self.assertEqual(result.returncode, 0, result.stderr)
            live = hashlib.sha256((root / BANNED_MODELS).read_bytes()).hexdigest()
            expected = hashlib.sha256(staged.read_bytes()).hexdigest()
        self.assertEqual(live, expected)


if __name__ == "__main__":
    unittest.main()
