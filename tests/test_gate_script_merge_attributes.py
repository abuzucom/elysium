#!/usr/bin/env python3
"""Test that merges never write conflict markers into gate-path scripts.

hooks/enforce_gate_adoption.py runs scripts/check_gate_adoption.py on every
tool call, and that checker loads scripts/check_conflict_markers.py. A
marker in either script breaks the gate path. The binary merge driver keeps
the current copy in place and records a conflict.
"""
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_protected_merge_attributes as merge_fixture

GATE_SCRIPTS = (
    "scripts/check_gate_adoption.py",
    "scripts/check_conflict_markers.py",
)


class GateScriptMergeTest(unittest.TestCase):
    """A conflicting merge of a gate script leaves the current copy intact."""

    def make_repository(self) -> Path:
        """Return a fresh scratch repository on branch main."""
        directory = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, directory, True)
        result = merge_fixture.run_git(directory, "init", "--quiet", "--initial-branch=main")
        self.assertEqual(result.returncode, 0, result.stderr)
        return directory

    def test_gate_script_conflict_keeps_current(self) -> None:
        for relative in GATE_SCRIPTS:
            with self.subTest(path=relative):
                repository = self.make_repository()
                result = merge_fixture.conflicting_merge(repository, relative)
                self.assertNotEqual(result.returncode, 0, result.stdout)
                content = (repository / relative).read_text(encoding="utf-8")
                self.assertNotIn(merge_fixture.MARKER_OPENER, content)
                self.assertTrue(content.startswith("current"))
                stages = merge_fixture.unmerged_stages(repository, relative)
                self.assertTrue({merge_fixture.OURS_STAGE, merge_fixture.THEIRS_STAGE} <= stages)


if __name__ == "__main__":
    unittest.main()
