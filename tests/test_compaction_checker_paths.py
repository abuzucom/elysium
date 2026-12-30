#!/usr/bin/env python3
"""Pin the path and size rejections of the disclosure checker.

`scripts/check_compaction_disclosure.py` reads two files below the
repository `.scratch/` folder. It exits 2 for an absolute path, a path
that resolves outside `.scratch/`, a path that is not a regular file, and
a file above its size cap. A rejection prints no content of the refused
file.
"""
import os
import subprocess
import sys
import unittest

from tests.test_compaction_disclosure_divergence import (
    CHECKER_PATH, CHECKER_USAGE_EXIT, HOOK_TIMEOUT_SECONDS, REPO_ROOT, SOURCE_FILE_NAME,
    DivergenceCase)
from tests.test_compaction_disclosure_stop import BOUNDARY, assistant, summary

# The checker refuses any file larger than 16 MiB.
CHECKER_SIZE_CAP_BYTES = 16 * 1024 * 1024
# A heading that `AGENTS.md` holds and no disclosure fixture holds.
OUTSIDE_FILE_TEXT = "Non-negotiable"


class CheckerPathRejectionTest(DivergenceCase):
    """The checker exits 2 for each refused path or file."""

    def run_checker_paths(self, expected: str, disclosure: str):
        """Run the checker on two raw path arguments and return the result."""
        return subprocess.run(
            [sys.executable, str(CHECKER_PATH), "--expected", expected,
             "--disclosure", disclosure],
            capture_output=True, text=True, cwd=str(REPO_ROOT), check=False,
            timeout=HOOK_TIMEOUT_SECONDS)

    def relative(self, name: str) -> str:
        """Return the repository-relative path of one name in the test session folder."""
        return f".scratch/{self.session_id}/{name}"

    def write_source_file(self):
        """Block one Stop event so the hook writes the expected file."""
        self.blocked_reason([BOUNDARY, summary(), assistant("resumed")])

    def assertRejected(self, result):
        """Assert one checker run exits 2 with a path or file message."""
        self.assertEqual(result.returncode, CHECKER_USAGE_EXIT, result.stdout)
        self.assertIn("Pass two files below .scratch/", result.stderr)

    def test_absolute_expected_path_rejected(self):
        self.write_source_file()
        absolute = str(self.session_path / SOURCE_FILE_NAME)
        result = self.run_checker_paths(absolute, self.relative(SOURCE_FILE_NAME))
        self.assertRejected(result)
        self.assertIn("must be a repository-relative path", result.stderr)

    def test_directory_disclosure_path_rejected(self):
        self.write_source_file()
        folder = self.session_path / "draft-folder"
        folder.mkdir()
        self.addCleanup(folder.rmdir)
        result = self.run_checker_paths(self.relative(SOURCE_FILE_NAME),
                                        self.relative(folder.name))
        self.assertRejected(result)
        self.assertIn("is not a regular file", result.stderr)

    def test_oversized_disclosure_rejected(self):
        self.write_source_file()
        oversized = self.session_path / "oversized-draft.txt"
        with oversized.open("wb") as handle:
            handle.truncate(CHECKER_SIZE_CAP_BYTES + 1)
        self.addCleanup(oversized.unlink)
        result = self.run_checker_paths(self.relative(SOURCE_FILE_NAME),
                                        self.relative(oversized.name))
        self.assertRejected(result)
        self.assertIn(f"exceeds {CHECKER_SIZE_CAP_BYTES} bytes", result.stderr)

    @unittest.skipUnless(hasattr(os, "symlink"), "symbolic links are required")
    def test_link_outside_scratch_rejected(self):
        self.write_source_file()
        link = self.session_path / "outside-link.txt"
        link.symlink_to(REPO_ROOT / "AGENTS.md")
        self.addCleanup(link.unlink)
        result = self.run_checker_paths(self.relative(link.name),
                                        self.relative(SOURCE_FILE_NAME))
        self.assertRejected(result)
        self.assertIn("resolves outside .scratch/", result.stderr)
        self.assertNotIn(OUTSIDE_FILE_TEXT, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
