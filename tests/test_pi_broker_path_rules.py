#!/usr/bin/env python3
"""Pi broker manifest path rules, bounds, and the checker on a real snapshot."""
import subprocess
import sys
import unittest

from tests.test_pi_broker_manifest_scope import DIGEST_PLACEHOLDER, ManifestFixture, load_module
from tests.test_pi_broker_snapshot import ROOT, run_git

TIMEOUT_SECONDS = 120
REFUSED_SEGMENTS = ("CON", "con.txt", "nul", "COM1", "LPT9.log", "~x", "a b", "a|b", ".", "..", "")
ALLOWED_SEGMENTS = ("console.md", "auxiliary", "com10", "x.py")
REFUSED_PATHS = ("hooks//x.py", "./hooks/x.py", "/x", "hooks/", "", 7, None)
ALLOWED_PATHS = ("hooks/x.py", "docs/gate-internals.md", "AGENTS.md")
CAP_ENTRY_PREFIX = "docs/cap-"
LONG_ENTRY_COUNT = 200
LONG_ENTRY_LENGTH = 100


class SegmentRuleTest(unittest.TestCase):
    """The segment and path helpers apply each rule on literal cases."""

    @classmethod
    def setUpClass(cls):
        cls.broker = load_module(ROOT / "broker" / "pi_broker.py", "broker_rules")

    def test_segment_rules_hold(self):
        for segment in REFUSED_SEGMENTS:
            with self.subTest(segment=segment):
                self.assertFalse(self.broker.is_safe_segment(segment))
        for segment in ALLOWED_SEGMENTS:
            with self.subTest(segment=segment):
                self.assertTrue(self.broker.is_safe_segment(segment))

    def test_path_rules_hold(self):
        for path in REFUSED_PATHS:
            with self.subTest(path=path):
                self.assertFalse(self.broker.is_safe_relative(path))
        for path in ALLOWED_PATHS:
            with self.subTest(path=path):
                self.assertTrue(self.broker.is_safe_relative(path))


class EntryCapTest(ManifestFixture):
    """The entry cap admits exactly the limit and refuses one more."""

    def fill_manifest(self, total: int) -> str:
        """Commit a manifest with the given entry count and return the commit."""
        document = self.read_manifest()
        index = 0
        while len(document["shared"]) < total:
            document["shared"][f"{CAP_ENTRY_PREFIX}{index}.md"] = DIGEST_PLACEHOLDER
            index += 1
        self.commit_manifest(document)
        return run_git(self.gate_root, "rev-parse", "HEAD")

    def test_cap_boundary_holds(self):
        broker = load_module(self.gate_root / "broker" / "pi_broker.py", "broker_cap")
        commit = self.fill_manifest(broker.MAX_SHARED_ENTRIES)
        self.assertEqual(len(broker.shared_manifest_paths(commit)), broker.MAX_SHARED_ENTRIES)
        commit = self.fill_manifest(broker.MAX_SHARED_ENTRIES + 1)
        with self.assertRaisesRegex(OSError, f"more than {broker.MAX_SHARED_ENTRIES}"):
            broker.shared_manifest_paths(commit)


class PathspecCapTest(ManifestFixture):
    """A closure path list over the character cap stops the pin."""

    def test_character_cap_refused(self):
        broker = load_module(self.gate_root / "broker" / "pi_broker.py", "broker_chars")
        document = self.read_manifest()
        for index in range(LONG_ENTRY_COUNT):
            name = f"docs/long-{index}-".ljust(LONG_ENTRY_LENGTH, "x") + ".md"
            document["shared"][name] = DIGEST_PLACEHOLDER
        self.assertLess(len(document["shared"]), broker.MAX_SHARED_ENTRIES)
        self.commit_manifest(document)
        self.assert_refused_naming(reason=str(broker.MAX_PATHSPEC_CHARACTERS))


class SnapshotCheckerTest(ManifestFixture):
    """The adoption checker finds every required path in a pinned snapshot."""

    def test_checker_passes_on_snapshot(self):
        code, answer = self.pin()
        self.assertEqual(code, 0, answer)
        snapshot = self.state / "snapshot" / answer["commit"]
        result = subprocess.run(
            [sys.executable, "-E", "-s", str(snapshot / "scripts" / "check_gate_adoption.py"),
             "--root", str(snapshot), "--fast"],
            capture_output=True, text=True, encoding="utf-8", timeout=TIMEOUT_SECONDS,
            cwd=str(snapshot), check=False)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
