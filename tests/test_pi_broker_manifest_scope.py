#!/usr/bin/env python3
"""The Pi broker pin fails closed on a bad manifest and keeps a bounded closure."""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.test_pi_broker_snapshot import ROOT, copy_gate_closure, run_git

TIMEOUT_SECONDS = 120
MANIFEST = "shared-files.json"
DIGEST_PLACEHOLDER = "0" * 64
UNSAFE_ENTRIES = ("../outside.txt", "/etc/passwd", "C:/Windows/win.ini", "hooks\\x.py")
NESTED_FILE = Path("integrations") / "pi" / "extension.ts"


def load_module(path: Path, name: str):
    """Load one Python module from a file path."""
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ManifestFixture(unittest.TestCase):
    """Share one copied gate closure per class and reset it before each test.

    A copy per test exceeds the Windows shard timeout. A hard reset to the
    first commit gives each test the same starting tree. The closure holds
    every file the pin reads, and each reset touches only those files.
    """

    @classmethod
    def setUpClass(cls):
        cls.gate_directory = tempfile.TemporaryDirectory()
        cls.gate_root = Path(cls.gate_directory.name).resolve()
        copy_gate_closure(cls.gate_root)
        cls.baseline = run_git(cls.gate_root, "rev-parse", "HEAD")

    @classmethod
    def tearDownClass(cls):
        cls.gate_directory.cleanup()

    def setUp(self):
        run_git(self.gate_root, "reset", "-q", "--hard", self.baseline)
        run_git(self.gate_root, "clean", "-q", "-f", "-d")
        state = tempfile.TemporaryDirectory()
        self.addCleanup(state.cleanup)
        self.state = Path(state.name).resolve()

    def read_manifest(self) -> dict:
        """Return the copied manifest document."""
        return json.loads((self.gate_root / MANIFEST).read_text(encoding="utf-8"))

    def commit_manifest_text(self, text: str) -> None:
        """Replace the copied manifest with raw text and commit it."""
        (self.gate_root / MANIFEST).write_text(text, encoding="utf-8")
        run_git(self.gate_root, "add", "-A")
        run_git(self.gate_root, "commit", "-q", "-m", "test: change manifest")

    def commit_manifest(self, document: dict) -> None:
        """Replace the copied manifest with one document and commit it."""
        self.commit_manifest_text(json.dumps(document, indent=2) + "\n")

    def pin(self) -> tuple:
        """Run pin in the copied gate root and return its exit code and answer."""
        environment = dict(os.environ)
        environment["PI_BROKER_STATE"] = str(self.state)
        result = subprocess.run(
            [sys.executable, str(self.gate_root / "broker" / "pi_broker.py"), "pin"],
            capture_output=True, text=True, encoding="utf-8", timeout=TIMEOUT_SECONDS,
            env=environment, cwd=str(self.gate_root), check=False)
        return result.returncode, json.loads(result.stdout)

    def assert_pin_refused(self) -> None:
        """Assert that pin denies and records no pin document."""
        code, answer = self.pin()
        self.assertNotEqual(code, 0, answer)
        self.assertEqual(answer.get("decision"), "deny", answer)
        self.assertFalse((self.state / "pin.json").exists())

    def assert_refused_naming(self, entry=None, reason: str = "") -> None:
        """Assert that pin denies with a reason naming the entry and the given text.

        The broker quotes an entry with `repr`, so the check looks for that form.
        """
        code, answer = self.pin()
        self.assertNotEqual(code, 0, answer)
        self.assertEqual(answer.get("decision"), "deny", answer)
        if entry is not None:
            self.assertIn(repr(entry), answer.get("reason", ""))
        self.assertIn(reason, answer.get("reason", ""))
        self.assertFalse((self.state / "pin.json").exists())

    def commit_with_entry(self, original: dict, entry: str) -> None:
        """Commit the original manifest with one added entry."""
        self.commit_manifest({**original, "shared": {**original["shared"], entry: DIGEST_PLACEHOLDER}})


class ManifestFailureTest(ManifestFixture):
    """Every unreadable or unsafe manifest stops the pin."""

    def test_unsafe_entries_refused(self):
        original = self.read_manifest()
        for entry in UNSAFE_ENTRIES:
            with self.subTest(entry=entry):
                self.commit_with_entry(original, entry)
                self.assert_refused_naming(entry)

    def test_malformed_manifest_refused(self):
        self.commit_manifest_text("{not json\n")
        self.assert_pin_refused()

    def test_missing_manifest_refused(self):
        run_git(self.gate_root, "rm", "-q", MANIFEST)
        run_git(self.gate_root, "commit", "-q", "-m", "test: remove manifest")
        self.assert_pin_refused()

    def test_manifest_without_shared_refused(self):
        document = self.read_manifest()
        del document["shared"]
        self.commit_manifest(document)
        self.assert_pin_refused()

    def test_oversized_manifest_refused(self):
        broker = load_module(self.gate_root / "broker" / "pi_broker.py", "broker_limit")
        document = self.read_manifest()
        for index in range(broker.MAX_SHARED_ENTRIES + 1):
            document["shared"][f"docs/extra-{index}.md"] = DIGEST_PLACEHOLDER
        self.commit_manifest(document)
        self.assert_refused_naming(reason=f"more than {broker.MAX_SHARED_ENTRIES} shared files")


class PathspecTest(ManifestFixture):
    """The pathspec list collapses nested entries and keeps nested gate paths."""

    def test_nested_entries_collapse(self):
        nested = self.gate_root / NESTED_FILE
        nested.parent.mkdir(parents=True, exist_ok=True)
        nested.write_text("export {};\n", encoding="utf-8")
        run_git(self.gate_root, "add", "-A")
        run_git(self.gate_root, "commit", "-q", "-m", "test: add nested gate file")
        commit = run_git(self.gate_root, "rev-parse", "HEAD")
        broker = load_module(self.gate_root / "broker" / "pi_broker.py", "broker_paths")
        pathspecs = broker.snapshot_pathspecs(commit)
        self.assertIn("hooks", pathspecs)
        self.assertIn("integrations/pi", pathspecs)
        self.assertNotIn("hooks/_gate_core.py", pathspecs)
        self.assertIn("docs/gate-internals.md", pathspecs)


class CheckerDriftTest(unittest.TestCase):
    """The broker closure covers every root path the adoption checker reads."""

    def test_checker_paths_covered(self):
        broker = load_module(ROOT / "broker" / "pi_broker.py", "broker_drift")
        checker = load_module(ROOT / "scripts" / "check_gate_adoption.py", "checker_drift")
        closure = set(broker.GATE_PATHS) | set(broker.CHECKER_READ_PATHS)
        required = set(checker.REQUIRED_POLICY) | set(checker.SKILL_ROOTS)
        uncovered = [path for path in sorted(required)
                     if not any(path == entry or path.startswith(entry + "/") for entry in closure)]
        self.assertEqual(uncovered, [])


if __name__ == "__main__":
    unittest.main()
