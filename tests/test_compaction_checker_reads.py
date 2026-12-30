#!/usr/bin/env python3
"""Pin the check order and the read bound of the disclosure checker.

The checker walks each path component for a parent step or a link before
it resolves the path. A link that leads outside `.scratch/` therefore fails
in the component walk, not in the later containment check.

The size check runs on the opened file. A file can grow after that check.
The read takes at most one byte past the cap, and a read past the cap
fails the same way as an oversized file.
"""
import importlib.util
import os
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.test_compaction_disclosure_divergence import (
    CHECKER_PATH, CHECKER_USAGE_EXIT, HOOK_TIMEOUT_SECONDS, REPO_ROOT, SOURCE_FILE_NAME,
    DivergenceCase)
from tests.test_compaction_disclosure_stop import BOUNDARY, assistant, summary


def load_checker():
    """Load the checker script by path under a private module name."""
    spec = importlib.util.spec_from_file_location("disclosure_checker_reads", CHECKER_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class CheckOrderTest(DivergenceCase):
    """The component walk rejects a link before the containment check runs."""

    @unittest.skipUnless(hasattr(os, "symlink"), "symbolic links are required")
    def test_outside_link_fails_component_walk(self):
        self.blocked_reason([BOUNDARY, summary(), assistant("resumed")])
        link = self.session_path / "outside-link.txt"
        link.symlink_to(REPO_ROOT / "AGENTS.md")
        self.addCleanup(link.unlink)
        result = subprocess.run(
            [sys.executable, str(CHECKER_PATH),
             "--expected", f".scratch/{self.session_id}/{link.name}",
             "--disclosure", f".scratch/{self.session_id}/{SOURCE_FILE_NAME}"],
            capture_output=True, text=True, cwd=str(REPO_ROOT), check=False,
            timeout=HOOK_TIMEOUT_SECONDS)
        self.assertEqual(result.returncode, CHECKER_USAGE_EXIT, result.stdout)
        self.assertIn("resolves outside .scratch/ through a link", result.stderr)


class ReadBoundTest(unittest.TestCase):
    """A read past the cap fails even when the size check saw a small file."""

    def test_growth_past_cap_rejected(self):
        checker = load_checker()
        with tempfile.TemporaryDirectory() as folder:
            grown = Path(folder) / "grown.txt"
            with grown.open("wb") as handle:
                handle.truncate(checker.MAX_INPUT_BYTES + 1)
            # The size check sees the file before it grows past the cap.
            small_stat = types.SimpleNamespace(st_size=0)
            with patch.object(checker.os, "fstat", return_value=small_stat):
                with self.assertRaisesRegex(ValueError, "exceeds"):
                    checker.read_bounded_text(grown)


if __name__ == "__main__":
    unittest.main()
