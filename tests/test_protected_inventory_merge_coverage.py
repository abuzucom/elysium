#!/usr/bin/env python3
"""Test that .gitattributes covers the whole protected inventory.

docs/agent-policy/enforcement.md lists the protected inventory. Every listed
path must resolve to the built-in binary merge driver. A merge then never
writes conflict markers into a gate file. The test reads the inventory from
the policy text, so a path added there without a matching attribute fails.
"""
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
ENFORCEMENT_POLICY = REPOSITORY_ROOT / "docs" / "agent-policy" / "enforcement.md"
INVENTORY_HEADING = "The protected inventory covers:"
CODE_SPAN = re.compile(r"`([^`]+)`")
BINARY_DRIVER = "binary"
# A directory entry stands for every file below it.
DIRECTORY_SAMPLE = "sample.txt"
# Git keeps .git/ outside the attribute system.
GIT_ADMIN_PREFIX = ".git/"
# The Pi entry names pi/ relative to integrations/. The broker sits at the
# top-level broker/ directory.
NESTED_PARENT = "integrations/"
NESTED_DIRECTORIES = frozenset({"pi/"})
LEGACY_BROKER_SAMPLE = NESTED_PARENT + "broker/" + DIRECTORY_SAMPLE
# The gate-adoption hook reads these files on every tool call.
GATE_PATH_FILES = (
    "shared-files.json",
    "scripts/check_gate_adoption.py",
    "scripts/check_conflict_markers.py",
)
# The inventory lists 31 hook files and more entries. A count this low means
# the parser lost the list.
MIN_INVENTORY_PATHS = 30
CHECK_ATTR_FIELDS = 3


def read_inventory_entries(policy_text: str) -> list:
    """Return the code-span entries of the protected inventory list."""
    lines = policy_text.splitlines()
    start = lines.index(INVENTORY_HEADING) + 1
    entries = []
    for line in lines[start:]:
        if line.strip() and not line.startswith(("- ", "  ")):
            break
        entries.extend(CODE_SPAN.findall(line))
    return entries


def resolve_attribute_paths(entries: list) -> list:
    """Return one repository path per inventory entry for check-attr."""
    paths = []
    for entry in entries:
        if entry.startswith(GIT_ADMIN_PREFIX) or entry == NESTED_PARENT:
            continue
        if entry in NESTED_DIRECTORIES:
            entry = NESTED_PARENT + entry
        paths.append(entry + DIRECTORY_SAMPLE if entry.endswith("/") else entry)
    return paths


def missing_binary_paths(repository: Path, paths: list) -> list:
    """Return the paths whose merge attribute is not the binary driver."""
    result = subprocess.run(
        ["git", "check-attr", "-z", "merge", "--", *paths],
        cwd=repository, capture_output=True, check=False)
    if result.returncode != 0:
        raise AssertionError(result.stderr.decode("utf-8", errors="replace"))
    fields = result.stdout.decode("utf-8").split("\0")
    values = {}
    for index in range(0, len(fields) - CHECK_ATTR_FIELDS + 1, CHECK_ATTR_FIELDS):
        path, _attribute, value = fields[index:index + CHECK_ATTR_FIELDS]
        values[path] = value
    return [path for path in paths if values.get(path) != BINARY_DRIVER]


class ProtectedInventoryCoverageTest(unittest.TestCase):
    """Every protected path and gate-path file uses the binary driver."""

    def inventory_paths(self) -> list:
        """Return the check-attr paths for the policy's protected inventory."""
        entries = read_inventory_entries(ENFORCEMENT_POLICY.read_text(encoding="utf-8"))
        return resolve_attribute_paths(entries)

    def test_inventory_parse_finds_entries(self) -> None:
        paths = self.inventory_paths()
        self.assertGreaterEqual(len(paths), MIN_INVENTORY_PATHS, paths)
        self.assertIn("scripts/banned_models.txt", paths)
        self.assertIn("integrations/pi/" + DIRECTORY_SAMPLE, paths)
        self.assertIn("broker/" + DIRECTORY_SAMPLE, paths)

    def test_inventory_uses_binary_driver(self) -> None:
        self.assertEqual(missing_binary_paths(REPOSITORY_ROOT, self.inventory_paths()), [])

    def test_gate_files_use_binary_driver(self) -> None:
        self.assertEqual(missing_binary_paths(REPOSITORY_ROOT, list(GATE_PATH_FILES)), [])

    def test_legacy_broker_path_stays_binary(self) -> None:
        # Rule 18 keeps the integrations/broker/ rule beside the root broker/ rule.
        self.assertEqual(missing_binary_paths(REPOSITORY_ROOT, [LEGACY_BROKER_SAMPLE]), [])

    def test_missing_rule_is_reported(self) -> None:
        scratch = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, scratch, True)
        result = subprocess.run(["git", "init", "--quiet", str(scratch)],
                                capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        (scratch / ".gitattributes").write_text("hooks/** merge=binary\n", encoding="utf-8")
        missing = missing_binary_paths(scratch, ["hooks/gate.py", "scripts/banned_models.txt"])
        self.assertEqual(missing, ["scripts/banned_models.txt"])


if __name__ == "__main__":
    unittest.main()
