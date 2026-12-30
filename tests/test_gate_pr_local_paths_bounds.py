#!/usr/bin/env python3
"""The adopter protected-path list is bounded before its content is read."""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import check_gate_pr_integrity as integrity

LOCAL_LIST = "hooks/protected-paths.local.txt"
OVERSIZE_BYTES = 9000


def run_git(repository: Path, *arguments: str) -> str:
    """Run one real git command in a throwaway repository."""
    result = subprocess.run(["git", *arguments], cwd=repository, check=True,
                            capture_output=True, text=True)
    return result.stdout.strip()


class BoundedReadTest(unittest.TestCase):
    """The checker inspects the base object before it reads the list."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.repository = Path(temporary.name).resolve()
        run_git(self.repository, "init", "-q", "-b", "main")
        run_git(self.repository, "config", "user.name", "Test User")
        run_git(self.repository, "config", "user.email", "test@example.com")
        (self.repository / "README.md").write_text("# Fixture\n", encoding="utf-8")

    def commit(self) -> str:
        """Commit every change and return the commit SHA."""
        run_git(self.repository, "add", "-A")
        run_git(self.repository, "commit", "-q", "--allow-empty", "-m", "test: add fixture")
        return run_git(self.repository, "rev-parse", "HEAD")

    def check(self, base: str, head: str) -> tuple:
        """Run the checker in process and return (code, stderr, git commands)."""
        commands = []
        real_run = integrity._run

        def record(command, root, timeout):
            commands.append(list(command))
            return real_run(command, root, timeout)

        stderr = io.StringIO()
        previous = Path.cwd()
        os.chdir(self.repository)
        self.addCleanup(os.chdir, previous)
        with mock.patch.object(integrity, "_run", side_effect=record), \
                contextlib.redirect_stderr(stderr):
            code = integrity.main(["--base", base, "--head", head, "--pr-number", "1",
                                   "--labels-json", json.dumps([])])
        return code, stderr.getvalue(), commands

    def test_oversized_list_never_read(self):
        list_path = self.repository / LOCAL_LIST
        list_path.parent.mkdir()
        list_path.write_text("a" * OVERSIZE_BYTES + "\n", encoding="utf-8")
        base = self.commit()
        (self.repository / "README.md").write_text("changed\n", encoding="utf-8")
        head = self.commit()
        code, stderr, commands = self.check(base, head)
        self.assertEqual(code, 1)
        self.assertIn("protected-paths.local.txt", stderr)
        self.assertFalse(any("show" in command for command in commands))

    def test_directory_entry_fails_closed(self):
        nested = self.repository / LOCAL_LIST / "inner.txt"
        nested.parent.mkdir(parents=True)
        nested.write_text("tools/\n", encoding="utf-8")
        base = self.commit()
        (self.repository / "README.md").write_text("changed\n", encoding="utf-8")
        head = self.commit()
        code, stderr, _commands = self.check(base, head)
        self.assertEqual(code, 1)
        self.assertIn("protected-paths.local.txt", stderr)


if __name__ == "__main__":
    unittest.main()
