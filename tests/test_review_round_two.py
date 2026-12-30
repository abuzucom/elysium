#!/usr/bin/env python3
"""Behavior the second review round of the staging route requires.

Each class covers one change through the real gate code. Scratch trees
hold copies of the checked-in modules where a case needs another root.
"""
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.test_staged_gate_edits import (
    CORE_PATH, GATE_PATH, GIT_IDENTITY, REPOSITORY_ROOT, load_core, load_gate)

HOOKS_DIRECTORY = str(REPOSITORY_ROOT / "hooks")
VERIFIER_PATH = REPOSITORY_ROOT / "scripts" / "verify_gate_modules.py"
TRANSACTION_PATH = REPOSITORY_ROOT / "scripts" / "complete_gate_adoption.py"
LOCAL_INVENTORY = "hooks/protected-paths.local.txt"
COMBINE_REASON = "combine commits that change live gate files"
NO_ROUTE_TEXT = "Stop and report to the active human"
NO_FOLLOW_STEP = ("A platform without a no-follow file open, such as Windows, has no route. "
                  "Stop and report to the active human.")
GIT_TIMEOUT_SECONDS = 60


def load_module(name: str, path: Path):
    """Load one module from a path with hooks/ importable."""
    with patch.object(sys, "path", [HOOKS_DIRECTORY, str(path.parent), *sys.path]):
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)
    return module


def git(repository: Path, *arguments: str) -> str:
    """Run one Git command in a scratch repository and return its output."""
    result = subprocess.run(["git", "-C", str(repository), *GIT_IDENTITY, *arguments],
                            capture_output=True, text=True, check=True,
                            timeout=GIT_TIMEOUT_SECONDS)
    return result.stdout.strip()


class SharedInventoryTest(unittest.TestCase):
    """The core reads the inventory and route text from the stdlib gate."""

    def test_local_inventory_listed_explicitly(self) -> None:
        self.assertIn(LOCAL_INVENTORY, load_gate().GATE_INVENTORY)
        self.assertIn(LOCAL_INVENTORY, load_core().GATE_INVENTORY)

    def test_route_text_shared(self) -> None:
        self.assertEqual(tuple(load_core().STAGING_ROUTE_STEPS),
                         tuple(load_gate().ROUTE_STEPS))

    def test_missing_gate_source_denies(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            hooks = Path(directory) / "hooks"
            hooks.mkdir()
            copy = hooks / CORE_PATH.name
            shutil.copyfile(CORE_PATH, copy)
            core = load_module("gate_core_without_source", copy)
            self.assertEqual(core.GATE_INVENTORY, ())
            decision, reason = core.protected_write_verdict(
                "tee", ["docs/note.md"], [], directory)
        self.assertEqual(decision, "deny")
        self.assertIn("gate inventory", reason)


class ReaderResolutionTest(unittest.TestCase):
    """A reader that PATH cannot find is not trusted unless it is a builtin."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.core = load_core()

    def test_missing_reader_not_trusted(self) -> None:
        with patch.dict(os.environ, {"PATH": ""}):
            self.assertFalse(self.core.trusted_reader_program("cat", str(REPOSITORY_ROOT)))

    def test_builtins_trusted_without_path(self) -> None:
        cases = (("echo", True), ("cd", True), ("get-content", True), ("gc", True),
                 ("type", True), ("dir", True), ("cat", False), ("grep", False))
        with patch.dict(os.environ, {"PATH": ""}):
            for program, expected in cases:
                with self.subTest(program=program):
                    self.assertIs(self.core.trusted_reader_program(
                        program, str(REPOSITORY_ROOT)), expected)


class PatchTargetBoundTest(unittest.TestCase):
    """A patch that names more targets than the gate inspects denies."""

    def test_oversized_patch_denies(self) -> None:
        core = load_core()
        count = core.MAX_PATCH_TARGETS + 1
        text = "".join(f"--- a/docs/f{index}.md\n+++ b/docs/f{index}.md\n"
                       for index in range(count))
        with tempfile.TemporaryDirectory() as directory:
            patch_file = Path(directory) / "many.patch"
            patch_file.write_text(text, encoding="utf-8")
            decision, reason = core.gate_revision_verdict(
                "apply", [str(patch_file)], ["apply", str(patch_file)], directory)
        self.assertEqual(decision, "deny")
        self.assertIn("more patch targets", reason)


class GateReasonPrecedenceTest(unittest.TestCase):
    """A gate file change names its own reason before a conflict preview."""

    def test_gate_reason_precedes_preview(self) -> None:
        core = load_core()
        with tempfile.TemporaryDirectory() as directory:
            repository = Path(directory).resolve()
            git(repository, "init", "-q", "-b", "main")
            module = repository / "hooks" / "_sample.py"
            module.parent.mkdir()
            module.write_text("VALUE = 1\n", encoding="utf-8")
            git(repository, "add", "-A")
            git(repository, "commit", "-q", "-m", "feat: add base")
            git(repository, "switch", "-q", "-c", "feat/other")
            module.write_text("VALUE = 2\n", encoding="utf-8")
            git(repository, "commit", "-q", "-am", "feat: change other")
            other = git(repository, "rev-parse", "HEAD")
            git(repository, "switch", "-q", "main")
            module.write_text("VALUE = 3\n", encoding="utf-8")
            git(repository, "commit", "-q", "-am", "feat: change main")
            decision, reason = core.git_verdict(["cherry-pick", other], str(repository))
        self.assertEqual(decision, "deny")
        self.assertIn(COMBINE_REASON, reason)


class VerifierGroupTest(unittest.TestCase):
    """The verifier checks names across groups and refuses rebound aliases."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.verifier = load_module("verify_round_two", VERIFIER_PATH)

    def findings(self, hook_source: str) -> list:
        """Return verifier findings for one hook module beside a transaction script."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "hooks").mkdir()
            (root / "scripts").mkdir()
            (root / "hooks" / "_user.py").write_text(hook_source, encoding="utf-8")
            (root / "scripts" / "check_gate_adoption.py").write_text("VALUE = 1\n",
                                                                       encoding="utf-8")
            return self.verifier.verify_tree(root)

    def test_cross_group_name_reported(self) -> None:
        source = "import check_gate_adoption\n\nREAD = check_gate_adoption.MISSING\n"
        self.assertEqual(self.findings(source),
                         ["hooks/_user.py: line 3: check_gate_adoption.MISSING is not "
                          "defined in scripts/check_gate_adoption.py"])

    def test_rebound_alias_reported(self) -> None:
        source = "import check_gate_adoption\n\ncheck_gate_adoption = None\n"
        self.assertEqual(self.findings(source),
                         ["hooks/_user.py: line 3: rebinds sibling alias "
                          "check_gate_adoption"])


class UnsafeOpenRouteTest(unittest.TestCase):
    """A platform without a no-follow open learns it has no route."""

    def test_refusal_names_escalation(self) -> None:
        transaction = load_module("transaction_round_two", TRANSACTION_PATH)
        with patch.object(transaction.os, "O_NOFOLLOW", 0, create=True):
            with self.assertRaisesRegex(ValueError, NO_ROUTE_TEXT):
                transaction._require_safe_open()

    def test_route_text_names_platform(self) -> None:
        gate = load_gate()
        self.assertIn(NO_FOLLOW_STEP, gate.ROUTE_STEPS)
        self.assertIn(NO_FOLLOW_STEP, gate.denial_message("hooks/"))
        self.assertIn(NO_FOLLOW_STEP, load_core().staging_route_reason("hooks/"))


class GateParityTest(unittest.TestCase):
    """The two gates agree on bounds and on which tools reach the staged gate."""

    def test_local_bounds_match(self) -> None:
        core, gate = load_core(), load_gate()
        self.assertEqual(core.LOCAL_GATE_INVENTORY, gate.LOCAL_INVENTORY)
        self.assertEqual(core.MAX_LOCAL_GATE_ENTRIES, gate.MAX_LOCAL_ENTRIES)
        self.assertEqual(core.MAX_LOCAL_GATE_INVENTORY_BYTES, gate.MAX_LOCAL_INVENTORY_BYTES)

    def test_native_write_tools_reach_gate(self) -> None:
        native = load_module("native_round_two", REPOSITORY_ROOT / "hooks" /
                             "native_client_gate.py")
        mapped = set(native.FILE_TOOLS.values())
        writes = mapped - {"Read", "Glob", "Grep"}
        self.assertTrue(writes)
        self.assertLessEqual(writes, set(native.WRITE_TOOLS))
        self.assertEqual(set(native.WRITE_TOOLS), set(load_gate().WRITE_TOOLS))

    def test_pi_write_tools_reach_gate(self) -> None:
        pi = load_module("pi_round_two", REPOSITORY_ROOT / "hooks" / "pi_client_gate.py")
        gate = load_gate()
        for tool, (canonical, gates) in pi.TOOL_GATES.items():
            with self.subTest(tool=tool):
                if canonical in gate.WRITE_TOOLS:
                    self.assertIn(pi.STAGED_EDIT_GATE, gates)


class StagedGateEntryTest(unittest.TestCase):
    """The staged gate passes a tool that writes nothing."""

    def test_read_tool_passes(self) -> None:
        payload = ('{"hook_event_name": "PreToolUse", "tool_name": "Read", '
                   '"tool_input": {"file_path": "hooks/_gate_core.py"}}')
        result = subprocess.run([sys.executable, str(GATE_PATH)], input=payload,
                                capture_output=True, text=True, cwd=REPOSITORY_ROOT,
                                timeout=GIT_TIMEOUT_SECONDS, check=False)
        self.assertEqual((result.returncode, result.stdout), (0, ""))


class VerifierScriptGroupTest(unittest.TestCase):
    """The verifier reports a stale name in a transaction script."""

    def test_script_group_stale_global(self) -> None:
        verifier = load_module("verify_script_group", VERIFIER_PATH)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "hooks").mkdir()
            (root / "scripts").mkdir()
            source = "def check_value():\n    return MISSING_VALUE\n"
            (root / "scripts" / "check_gate_adoption.py").write_text(source, encoding="utf-8")
            findings = verifier.verify_tree(root)
        self.assertEqual(findings, ["scripts/check_gate_adoption.py: line 1: check_value "
                                    "reads unbound global MISSING_VALUE"])


if __name__ == "__main__":
    unittest.main()
