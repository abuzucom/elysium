#!/usr/bin/env python3
"""Test that the base object link leaves no new info directory behind."""
import importlib.util
import shutil
import tempfile
import unittest
from pathlib import Path

LAYOUT_PATH = Path(__file__).resolve().parent / "test_compliance_stale_base.py"


def load_layout_helpers():
    """Load the stale layout helpers from their sibling test module."""
    spec = importlib.util.spec_from_file_location("compliance_info_layout", LAYOUT_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load layout helpers: {LAYOUT_PATH}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


layout = load_layout_helpers()


class InfoDirectoryRestoreTest(unittest.TestCase):
    """The checker removes an objects/info directory that it created."""

    def test_created_info_directory_removed(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            head_repo, objects, base_id, head_id = layout.build_stale_layout(Path(temporary))
            info = head_repo / ".git" / "objects" / "info"
            shutil.rmtree(info)
            result = layout.run_checker(head_repo, base_id, head_id, str(objects))
            info_left = info.exists()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(info_left)

    def test_existing_info_directory_kept(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            head_repo, objects, base_id, head_id = layout.build_stale_layout(Path(temporary))
            info = head_repo / ".git" / "objects" / "info"
            info.mkdir(exist_ok=True)
            result = layout.run_checker(head_repo, base_id, head_id, str(objects))
            info_kept = info.is_dir()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(info_kept)


if __name__ == "__main__":
    unittest.main()
