#!/usr/bin/env python3
"""Every script that a trusted base job or gate helper loads needs approval."""
import ast
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))
import check_compliance_tree
import check_gate_pr_integrity as integrity

# CI runs the first four from the base or default branch. The rest change
# gate files, merge branches, or delete files with a person's consent.
ENTRY_POINTS = (
    "check_compliance_tree", "check_gate_pr_integrity", "check_pr_base", "check_policy_size",
    "complete_gate_adoption", "delete_zone_path", "merge_checked", "verify_gate_modules",
)
# check_compliance_tree loads its checkers by name, and check_gate_adoption
# loads _skill_sync by path. No import statement shows either.
LOADED_BY_NAME = (*check_compliance_tree.CHECKER_NAMES, check_compliance_tree.BOT_REGISTRY_NAME,
                  check_compliance_tree.PIN_MODULE_NAME, "_skill_sync")
DATA_FILES = ("scripts/banned_models.txt", "scripts/branch_name_bans.txt",
              "scripts/prose_bans.txt")


def read_imports(name: str) -> set:
    """Return the sibling script names that one script imports."""
    tree = ast.parse((SCRIPTS / f"{name}.py").read_text(encoding="utf-8"))
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module)
            found.update(f"{node.module}.{alias.name}" for alias in node.names)
    local = {module.removeprefix("scripts.") for module in found}
    return {module for module in local if (SCRIPTS / f"{module}.py").is_file()}


def collect_loaded_scripts() -> set:
    """Return every script reachable from the trusted entry points."""
    pending = [*ENTRY_POINTS, *LOADED_BY_NAME]
    loaded = set()
    while pending:
        name = pending.pop()
        if name in loaded:
            continue
        loaded.add(name)
        pending.extend(read_imports(name))
    return loaded


class TrustedScriptProtectionTest(unittest.TestCase):
    """The protected list covers the complete trusted import closure."""

    def test_loaded_scripts_need_approval(self):
        for name in sorted(collect_loaded_scripts()):
            with self.subTest(script=name):
                self.assertTrue(integrity.requires_approval([f"scripts/{name}.py"]))

    def test_loaded_data_needs_approval(self):
        for path in DATA_FILES:
            with self.subTest(path=path):
                self.assertTrue(integrity.requires_approval([path]))

    def test_closure_follows_imports(self):
        self.assertIn("_commit_trailers", collect_loaded_scripts())
        self.assertIn("_yaml_lines", collect_loaded_scripts())


if __name__ == "__main__":
    unittest.main()
