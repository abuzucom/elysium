#!/usr/bin/env python3
"""The Pi broker pin refuses unsafe, oversized, or dangling manifest entries."""
import json
import unittest

from tests.test_pi_broker_manifest_scope import DIGEST_PLACEHOLDER, ManifestFixture, load_module
from tests.test_pi_broker_snapshot_scope import EXPECTED_CLOSURE
from tests.test_pi_broker_snapshot import run_git

UNSAFE_ENTRIES = ("~/x", "hooks/x.py ", "docs/a|b", "hooks/CON", "docs/nul.txt")
ABSENT_ENTRY = "docs/absent-gate-file.md"
# A directory entry would pin every tracked file below it.
DIRECTORY_ENTRY = "docs"
OPTIONAL_GATE_PATH = ".gemini"
PADDING_ENTRY_PREFIX = "docs/padding-"
# 400 keys of 700 characters give about 280 KB while the entry count stays
# far below MAX_SHARED_ENTRIES. Only the byte bound can refuse this manifest.
PADDING_ENTRY_COUNT = 400
PADDING_KEY_LENGTH = 700


class EntryRuleTest(ManifestFixture):
    """Each unsafe or dangling manifest entry stops the pin by name."""

    def test_unsafe_entries_named(self):
        original = self.read_manifest()
        for entry in UNSAFE_ENTRIES:
            with self.subTest(entry=entry):
                self.commit_with_entry(original, entry)
                self.assert_refused_naming(entry, reason="unsafe path")

    def test_absent_entry_named(self):
        self.commit_with_entry(self.read_manifest(), ABSENT_ENTRY)
        self.assert_refused_naming(ABSENT_ENTRY, reason="does not hold")

    def test_directory_entry_named(self):
        self.commit_with_entry(self.read_manifest(), DIRECTORY_ENTRY)
        self.assert_refused_naming(DIRECTORY_ENTRY, reason="names a directory")


class ManifestSizeTest(ManifestFixture):
    """A manifest over the byte bound stops the pin before parsing."""

    def test_oversized_bytes_refused(self):
        broker = load_module(self.gate_root / "broker" / "pi_broker.py", "broker_bytes")
        document = self.read_manifest()
        for index in range(PADDING_ENTRY_COUNT):
            name = f"{PADDING_ENTRY_PREFIX}{index}-".ljust(PADDING_KEY_LENGTH, "x")
            document["shared"][name] = DIGEST_PLACEHOLDER
        self.assertLess(len(document["shared"]), broker.MAX_SHARED_ENTRIES)
        self.assertGreater(len(json.dumps(document).encode("utf-8")), broker.MAX_MANIFEST_BYTES)
        self.commit_manifest(document)
        self.assert_refused_naming(reason=f"exceeds {broker.MAX_MANIFEST_BYTES} bytes")


class OptionalGatePathTest(ManifestFixture):
    """An absent optional gate directory leaves the pin working."""

    def test_absent_gate_path_pins(self):
        run_git(self.gate_root, "rm", "-r", "-q", OPTIONAL_GATE_PATH)
        run_git(self.gate_root, "commit", "-q", "-m", "test: remove optional gate path")
        code, answer = self.pin()
        self.assertEqual(code, 0, answer)
        self.assertIn("commit", answer)
        self.assertGreaterEqual(answer.get("pinned", 0), len(EXPECTED_CLOSURE))


if __name__ == "__main__":
    unittest.main()
