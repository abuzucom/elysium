#!/usr/bin/env python3
"""The closure fixture copies only the tracked files a Pi broker pin reads.

The Pi broker pin archives only the gate closure. A fixture that copies
every tracked file spends most of its time on files no pin or decision
reads. On a Windows runner that copy dominates the slowest test classes.
"""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.test_pi_broker_snapshot import ROOT, copy_gate_closure, gate_closure_paths, run_git

TIMEOUT_SECONDS = 120
COMMIT_LENGTH = 40
# Tracked files outside every closure path and outside the shared manifest.
OUTSIDE_CLOSURE = ("README.md", "CHANGELOG.md")
BROKER = ROOT / "broker" / "pi_broker.py"
# A tracked gate file inside the closure and a path that no commit holds.
INSIDE_CLOSURE = "hooks/_gate_core.py"
UNTRACKED_PATH = "cases/absent-extra.txt"


def tracked_files(repository: Path, pathspecs=()) -> set:
    """Return the tracked file paths below the pathspecs in one repository."""
    listing = subprocess.run(["git", "ls-files", "-z", "--", *pathspecs], cwd=repository,
                             check=True, capture_output=True).stdout.decode("utf-8")
    return set(filter(None, listing.split("\0")))


def load_broker_paths() -> tuple:
    """Return the gate and checker paths straight from the broker module.

    The test reads the constants itself, so a defect in gate_closure_paths
    cannot change both sides of the comparison.
    """
    spec = importlib.util.spec_from_file_location("pi_broker_closure_check", BROKER)
    broker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(broker)
    return tuple(broker.GATE_PATHS) + tuple(broker.CHECKER_READ_PATHS)


class GateClosureFixtureTest(unittest.TestCase):
    """One closure copy holds the closure and nothing else, committed."""

    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        cls.copy = Path(cls.directory.name).resolve()
        copy_gate_closure(cls.copy)

    @classmethod
    def tearDownClass(cls):
        cls.directory.cleanup()

    def test_copy_matches_tracked_closure(self):
        manifest = json.loads((ROOT / "shared-files.json").read_text(encoding="utf-8"))
        pathspecs = load_broker_paths() + tuple(manifest["shared"])
        expected = tracked_files(ROOT, pathspecs)
        self.assertTrue(expected)
        self.assertEqual(tracked_files(self.copy), expected)
        self.assertEqual(set(gate_closure_paths()), set(pathspecs))

    def test_copy_holds_manifest_files(self):
        manifest = json.loads((ROOT / "shared-files.json").read_text(encoding="utf-8"))
        for entry in manifest["shared"]:
            with self.subTest(entry=entry):
                self.assertTrue((self.copy / entry).is_file())
                self.assertEqual((self.copy / entry).read_bytes(), (ROOT / entry).read_bytes())

    def test_copy_holds_broker_paths(self):
        for path in load_broker_paths():
            source_files = tracked_files(ROOT, (path,))
            with self.subTest(path=path):
                self.assertEqual(tracked_files(self.copy, (path,)), source_files)
            for name in sorted(source_files):
                with self.subTest(path=path, name=name):
                    self.assertEqual((self.copy / name).read_bytes(), (ROOT / name).read_bytes())

    def test_copy_skips_other_files(self):
        for name in OUTSIDE_CLOSURE:
            with self.subTest(name=name):
                self.assertIn(name, tracked_files(ROOT, (name,)))
                self.assertFalse((self.copy / name).exists())

    def test_copy_is_committed(self):
        self.assertEqual(run_git(self.copy, "status", "--porcelain"), "")
        self.assertEqual(len(run_git(self.copy, "rev-parse", "HEAD")), COMMIT_LENGTH)

    def test_copy_supports_a_pin(self):
        state = tempfile.TemporaryDirectory()
        self.addCleanup(state.cleanup)
        environment = dict(os.environ)
        environment["PI_BROKER_STATE"] = str(Path(state.name).resolve())
        result = subprocess.run(
            [sys.executable, str(self.copy / "broker" / "pi_broker.py"), "pin"],
            capture_output=True, text=True, encoding="utf-8", timeout=TIMEOUT_SECONDS,
            env=environment, cwd=str(self.copy), check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        answer = json.loads(result.stdout)
        self.assertEqual(answer.get("commit"), run_git(self.copy, "rev-parse", "HEAD"), answer)
        self.assertGreater(answer["pinned"], 0)


class ExtraPathGuardTest(unittest.TestCase):
    """An extra path must name one tracked file outside the closure."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.target = Path(directory.name).resolve()

    def test_closure_extra_path_refused(self):
        with self.assertRaisesRegex(ValueError, "hooks/_gate_core.py"):
            copy_gate_closure(self.target, (INSIDE_CLOSURE,))
        self.assertEqual(list(self.target.iterdir()), [])

    def test_untracked_extra_path_refused(self):
        with self.assertRaisesRegex(ValueError, UNTRACKED_PATH):
            copy_gate_closure(self.target, (UNTRACKED_PATH,))
        self.assertEqual(list(self.target.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
