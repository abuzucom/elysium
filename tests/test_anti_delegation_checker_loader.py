#!/usr/bin/env python3
"""Test the fixed-path checker load in the anti-delegation hook."""
import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
HOOK_PATH = REPO_ROOT / "hooks" / "enforce_anti_delegation.py"
DELEGATING_TEXT = "Please run git merge --abort to clear the conflict."


def load_hook_module():
    """Load the hook module in process so the loader can run under test."""
    spec = importlib.util.spec_from_file_location("enforce_anti_delegation_loader", HOOK_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class CheckerLoaderTest(unittest.TestCase):
    """The hook reads the checker only from scripts/check_anti_delegation.py."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.hook = load_hook_module()

    def test_canonical_checker_finds_delegation(self) -> None:
        checker = self.hook._load_checker()
        self.assertIsNotNone(checker)
        self.assertTrue(checker.scan_text_for_delegation(DELEGATING_TEXT))

    def test_missing_checker_returns_none(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            missing = str(Path(directory) / "check_anti_delegation.py")
            with mock.patch.object(self.hook, "CHECKER_PATH", missing):
                self.assertIsNone(self.hook._load_checker())

    def test_unloadable_path_returns_none(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            # No import loader handles a .txt suffix, so no spec exists.
            unloadable = Path(directory) / "check_anti_delegation.txt"
            unloadable.write_text("", encoding="utf-8")
            with mock.patch.object(self.hook, "CHECKER_PATH", str(unloadable)):
                self.assertIsNone(self.hook._load_checker())


if __name__ == "__main__":
    unittest.main()
