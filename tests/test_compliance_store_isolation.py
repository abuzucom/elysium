#!/usr/bin/env python3
"""Test that the base commit check reads only the listed object directory."""
import importlib.util
import tempfile
import unittest
from pathlib import Path

LAYOUT_PATH = Path(__file__).resolve().parent / "test_compliance_stale_base.py"


def load_layout_helpers():
    """Load the stale layout helpers from their sibling test module."""
    spec = importlib.util.spec_from_file_location("compliance_isolation_layout", LAYOUT_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load layout helpers: {LAYOUT_PATH}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


layout = load_layout_helpers()


class StoreIsolationTest(unittest.TestCase):
    """The candidate store never satisfies the base commit check."""

    def test_empty_store_rejected_despite_candidate(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            _head_repo, objects, base_id, _head_id = layout.build_stale_layout(workspace)
            candidate = objects.parent.parent
            empty_store = workspace / "empty-objects"
            empty_store.mkdir()
            result = layout.run_checker(candidate, base_id, base_id, str(empty_store))
            written = (candidate / ".git" / layout.ALTERNATES_RELATIVE_PATH).exists()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("must hold the --base commit", result.stderr)
        self.assertFalse(written)


if __name__ == "__main__":
    unittest.main()
