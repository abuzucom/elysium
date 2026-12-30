#!/usr/bin/env python3
"""Test the trust checks on the temporary base object link."""
import importlib.util
import os
import tempfile
import unittest
from pathlib import Path

LAYOUT_PATH = Path(__file__).resolve().parent / "test_compliance_stale_base.py"
INVALID_TREE_ID = "not-a-hexadecimal-id"


def load_layout_helpers():
    """Load the stale layout helpers from their sibling test module."""
    spec = importlib.util.spec_from_file_location("compliance_stale_layout", LAYOUT_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load layout helpers: {LAYOUT_PATH}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


layout = load_layout_helpers()
ALTERNATES_RELATIVE_PATH = layout.ALTERNATES_RELATIVE_PATH
build_stale_layout = layout.build_stale_layout
run_checker = layout.run_checker


class BaseLinkTrustTest(unittest.TestCase):
    """The checker links only the trusted base store and restores the file."""

    def test_existing_alternates_restored_exactly(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            head_repo, objects, base_id, head_id = build_stale_layout(workspace)
            extra_store = workspace / "extra-objects"
            extra_store.mkdir()
            alternates = head_repo / ".git" / ALTERNATES_RELATIVE_PATH
            original = f"{extra_store}\n".encode("utf-8")
            alternates.write_bytes(original)
            result = run_checker(head_repo, base_id, head_id, str(objects))
            restored = alternates.read_bytes()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(restored, original)

    def test_store_without_base_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            head_repo, _objects, base_id, head_id = build_stale_layout(workspace)
            empty_store = workspace / "empty-objects"
            empty_store.mkdir()
            result = run_checker(head_repo, base_id, head_id, str(empty_store))
            written = (head_repo / ".git" / ALTERNATES_RELATIVE_PATH).exists()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("must hold the --base commit", result.stderr)
        self.assertFalse(written)

    def test_candidate_store_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            head_repo, _objects, base_id, head_id = build_stale_layout(Path(temporary))
            own_store = head_repo / ".git" / "objects"
            result = run_checker(head_repo, base_id, head_id, str(own_store))
            written = (head_repo / ".git" / ALTERNATES_RELATIVE_PATH).exists()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("outside the candidate repository", result.stderr)
        self.assertFalse(written)

    def test_symlinked_store_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            head_repo, objects, base_id, head_id = build_stale_layout(workspace)
            link = workspace / "linked-objects"
            try:
                os.symlink(objects, link, target_is_directory=True)
            except OSError as error:
                self.skipTest(f"symbolic links are unavailable here: {error}")
            result = run_checker(head_repo, base_id, head_id, str(link))
            written = (head_repo / ".git" / ALTERNATES_RELATIVE_PATH).exists()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("must not be a symbolic link", result.stderr)
        self.assertFalse(written)

    def test_invalid_tree_writes_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            head_repo, objects, base_id, _head_id = build_stale_layout(Path(temporary))
            result = run_checker(head_repo, base_id, INVALID_TREE_ID, str(objects))
            written = (head_repo / ".git" / ALTERNATES_RELATIVE_PATH).exists()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("hexadecimal object id", result.stderr)
        self.assertFalse(written)


if __name__ == "__main__":
    unittest.main()
