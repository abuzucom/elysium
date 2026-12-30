#!/usr/bin/env python3
"""Test that merges never write conflict markers into the shared manifest.

hooks/enforce_gate_adoption.py runs scripts/check_gate_adoption.py, which
parses shared-files.json. A marker there makes the parse fail, and the gate
then denies every tool except fixed recovery commands. A real merge of main
into a gate branch hit this state. The binary merge driver keeps the current
manifest in place and records a conflict.
"""
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_protected_merge_attributes as merge_fixture

GATE_MANIFEST = "shared-files.json"


class GateManifestMergeTest(unittest.TestCase):
    """A conflicting manifest merge leaves the current manifest parseable."""

    def make_repository(self) -> Path:
        """Return a fresh scratch repository on branch main."""
        directory = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, directory, True)
        result = merge_fixture.run_git(directory, "init", "--quiet", "--initial-branch=main")
        self.assertEqual(result.returncode, 0, result.stderr)
        return directory

    def test_manifest_conflict_writes_no_markers(self) -> None:
        repository = self.make_repository()
        result = merge_fixture.conflicting_merge(repository, GATE_MANIFEST)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        content = (repository / GATE_MANIFEST).read_text(encoding="utf-8")
        self.assertNotIn(merge_fixture.MARKER_OPENER, content)
        self.assertTrue(content.startswith("current"))
        stages = merge_fixture.unmerged_stages(repository, GATE_MANIFEST)
        self.assertTrue({merge_fixture.OURS_STAGE, merge_fixture.THEIRS_STAGE} <= stages)


if __name__ == "__main__":
    unittest.main()
