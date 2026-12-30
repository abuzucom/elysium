#!/usr/bin/env python3
"""The committed file probe returns None without a trusted Git."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPOSITORY_ROOT / "hooks"))
import _git_probe


class CommittedFileProbeTest(unittest.TestCase):
    """A probe without a trusted Git reports the file as unknown."""

    def test_probe_without_git_unknown(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(_git_probe, "_trusted_git", return_value=""):
                self.assertIsNone(_git_probe.read_committed_file(directory, "AGENTS.md"))


if __name__ == "__main__":
    unittest.main()
