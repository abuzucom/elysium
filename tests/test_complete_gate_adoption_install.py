#!/usr/bin/env python3
"""The installer rewrites every target and names the failing tree."""
import importlib.util
import os
import shutil
import stat
import tempfile
import unittest
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPOSITORY_ROOT / "scripts" / "complete_gate_adoption.py"
CHECKER = "scripts/check_gate_adoption.py"
RELATIVE = "hooks/example.py"
READ_ONLY_MODE = stat.S_IREAD


def load_script():
    """Load the transaction installer from its checked-in path."""
    spec = importlib.util.spec_from_file_location("complete_gate_adoption", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def write_file(path: Path, content: str) -> None:
    """Write one text file and create its parent folders."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


class InstallChangedTargetsTest(unittest.TestCase):
    """Every target gets a new file from its candidate, even an identical one."""

    def setUp(self) -> None:
        self.script = load_script()
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.candidate = self.root / ".gate-staging" / "release"
        self.source = self.candidate / RELATIVE
        self.target = self.root / RELATIVE

    def test_identical_target_gets_rewritten(self) -> None:
        write_file(self.source, "same content")
        write_file(self.target, "same content")
        before = self.target.stat().st_ino
        self.script._install_paths(self.root, self.candidate, [RELATIVE])
        self.assertNotEqual(self.target.stat().st_ino, before)
        self.assertEqual(self.target.read_text(encoding="utf-8"), "same content")

    def test_changed_target_gets_candidate(self) -> None:
        write_file(self.source, "new content")
        write_file(self.target, "old content")
        self.script._install_paths(self.root, self.candidate, [RELATIVE])
        self.assertEqual(self.target.read_text(encoding="utf-8"), "new content")

    def test_mode_change_gets_candidate(self) -> None:
        write_file(self.source, "same content")
        write_file(self.target, "same content")
        os.chmod(self.source, READ_ONLY_MODE)
        self.addCleanup(os.chmod, self.source, stat.S_IREAD | stat.S_IWRITE)
        self.addCleanup(os.chmod, self.target, stat.S_IREAD | stat.S_IWRITE)
        self.script._install_paths(self.root, self.candidate, [RELATIVE])
        self.assertEqual(
            stat.S_IMODE(self.target.stat().st_mode), stat.S_IMODE(self.source.stat().st_mode))

    def test_missing_target_gets_candidate(self) -> None:
        write_file(self.source, "new content")
        self.script._install_paths(self.root, self.candidate, [RELATIVE])
        self.assertEqual(self.target.read_text(encoding="utf-8"), "new content")


class InstalledTreeMessageTest(unittest.TestCase):
    """A failed check of the installed tree names that tree."""

    def test_installed_failure_names_tree(self) -> None:
        script = load_script()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            (root / "scripts").mkdir()
            shutil.copy2(REPOSITORY_ROOT / CHECKER, root / CHECKER)
            with self.assertRaises(ValueError) as caught:
                script._validate_installed(root)
        self.assertIn("installed gate set fails check_gate_adoption.py", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
