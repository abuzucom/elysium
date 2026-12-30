"""Check that every prose file list names files the repository holds."""
import importlib.util
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CHECKER_PATH = ROOT / "scripts" / "check_agent_prose_gate.py"
MAKEFILE_PATH = ROOT / "Makefile"
PROSE_FILES_PATTERN = re.compile(r"^PROSE_FILES = ((?:.*\\\n)*.*)$", re.MULTILINE)


def load_target_files() -> tuple:
    """Return the file list of the agent prose gate."""
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        spec = importlib.util.spec_from_file_location(
            "prose_target_checker", CHECKER_PATH)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        sys.path.pop(0)
    return module.TARGET_FILES


def read_makefile_targets() -> tuple:
    """Return the PROSE_FILES entries of the Makefile."""
    match = PROSE_FILES_PATTERN.search(MAKEFILE_PATH.read_text(encoding="utf-8"))
    if match is None:
        raise AssertionError("Makefile holds no PROSE_FILES assignment")
    return tuple(match.group(1).replace("\\\n", " ").split())


def find_missing_paths(names: tuple) -> list:
    """Return the names that match no regular file in the repository."""
    return [name for name in names if not (ROOT / name).is_file()]


class ProseTargetPathsTest(unittest.TestCase):
    """A stale entry points a prose check at a deleted file."""

    def test_gate_targets_exist(self):
        self.assertEqual(find_missing_paths(load_target_files()), [])

    def test_makefile_targets_exist(self):
        self.assertEqual(find_missing_paths(read_makefile_targets()), [])

    def test_makefile_matches_gate(self):
        self.assertEqual(read_makefile_targets(), load_target_files())


if __name__ == "__main__":
    unittest.main()
