#!/usr/bin/env python3
"""The pi broker asks Git whether a session directory is a work tree."""
import importlib.util
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
BROKER = ROOT / "broker" / "pi_broker.py"


def load_broker():
    """Return a fresh broker module loaded from the broker directory."""
    spec = importlib.util.spec_from_file_location("pi_broker_work_tree", BROKER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def make_repository(directory: Path) -> Path:
    """Create one real Git repository and return its path."""
    subprocess.run(["git", "init", "-q", str(directory)], check=True, capture_output=True)
    return directory


class WorkTreeTest(unittest.TestCase):
    """Only a directory Git itself reports as a work tree passes."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.broker = load_broker()

    def test_fake_git_file_rejected(self):
        session = self.base / "session"
        session.mkdir()
        (session / ".git").write_text("not a repository\n", encoding="utf-8")
        self.assertFalse(self.broker.inside_work_tree(session))

    def test_repository_and_child_accepted(self):
        repository = make_repository(self.base / "repository")
        child = repository / "nested"
        child.mkdir()
        self.assertTrue(self.broker.inside_work_tree(repository))
        self.assertTrue(self.broker.inside_work_tree(child))

    def test_plain_directory_rejected(self):
        session = self.base / "plain"
        session.mkdir()
        self.assertFalse(self.broker.inside_work_tree(session))

    def test_git_dir_variable_ignored(self):
        repository = make_repository(self.base / "repository")
        session = self.base / "plain"
        session.mkdir()
        with mock.patch.dict(os.environ, {"GIT_DIR": str(repository / ".git")}):
            self.assertFalse(self.broker.inside_work_tree(session))


if __name__ == "__main__":
    unittest.main()
