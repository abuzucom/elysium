#!/usr/bin/env python3
"""Behavior the NEEDS-HUMAN security verdict on the staging route requires.

The core, the transaction script, and the client adapters run from their
checked-in paths. Scratch trees hold the program and inventory fixtures.
"""
import inspect
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.test_review_round_two import load_module
from tests.test_staged_gate_edits import REPOSITORY_ROOT, load_core

TRANSACTION_PATH = REPOSITORY_ROOT / "scripts" / "complete_gate_adoption.py"
STAGED_GATE_NAME = "enforce_staged_gate_edits.py"
CONSENT_GATE_NAME = "require_consent.py"
SETTINGS_FILES = (REPOSITORY_ROOT / ".claude" / "settings.json",
                  REPOSITORY_ROOT / "hooks" / "claude-code-settings.example.json")
EDIT_MATCHER = "Edit|Write|MultiEdit|NotebookEdit"
SHRINK_REFUSAL = "drops"
EXECUTABLE_MODE = stat.S_IRWXU
SYSTEM_CAT = Path("/usr/bin/cat")


def write_shadow(directory: Path, name: str) -> Path:
    """Write one executable file named like a reader and return it."""
    directory.mkdir(parents=True, exist_ok=True)
    shadow = directory / (name + ".exe" if os.name == "nt" else name)
    shadow.write_text("#!/bin/sh\n", encoding="utf-8")
    shadow.chmod(EXECUTABLE_MODE)
    return shadow


class SystemReaderTest(unittest.TestCase):
    """Only a builtin or a program in a system directory reads gate files."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.core = load_core()

    def test_user_directory_reader_untrusted(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            tools = Path(directory) / "bin"
            write_shadow(tools, "cat")
            with patch.dict(os.environ, {"PATH": str(tools)}):
                self.assertFalse(self.core.trusted_reader_program(
                    "cat", str(REPOSITORY_ROOT)))

    @unittest.skipUnless(SYSTEM_CAT.is_file(), "the host has no /usr/bin/cat")
    def test_system_reader_trusted(self) -> None:
        with patch.dict(os.environ, {"PATH": str(SYSTEM_CAT.parent)}):
            self.assertTrue(self.core.trusted_reader_program("cat", str(REPOSITORY_ROOT)))

    def test_builtins_stay_trusted(self) -> None:
        with patch.dict(os.environ, {"PATH": ""}):
            for program in ("echo", "test", "get-content"):
                with self.subTest(program=program):
                    self.assertTrue(self.core.trusted_reader_program(
                        program, str(REPOSITORY_ROOT)))

    def test_user_reader_naming_gate_denies(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            tools = Path(directory) / "bin"
            write_shadow(tools, "head")
            with patch.dict(os.environ, {"PATH": str(tools)}):
                decision, _reason = self.core.protected_write_verdict(
                    "head", ["hooks/_gate_core.py"], [], str(REPOSITORY_ROOT))
        self.assertEqual(decision, "deny")


def write_staged_gate(root: Path, inventory: tuple, route: tuple) -> None:
    """Write a minimal stdlib gate file holding one inventory and route."""
    hooks = root / "hooks"
    hooks.mkdir(parents=True, exist_ok=True)
    (hooks / STAGED_GATE_NAME).write_text(
        f"GATE_INVENTORY = {inventory!r}\nROUTE_STEPS = {route!r}\n", encoding="utf-8")


class InventoryShrinkTest(unittest.TestCase):
    """A candidate cannot drop an inventory entry or a route step."""

    LIVE_INVENTORY = ("hooks/", "scripts/complete_gate_adoption.py")
    LIVE_ROUTE = ("The only allowed way:", "No other route exists.")

    @classmethod
    def setUpClass(cls) -> None:
        cls.transaction = load_module("transaction_verdict", TRANSACTION_PATH)

    def outcome(self, inventory: tuple, route: tuple, write_candidate: bool = True) -> str:
        """Return the shrink problem for one candidate against the fixed live tree."""
        with tempfile.TemporaryDirectory() as directory:
            live = Path(directory) / "live"
            candidate = Path(directory) / "candidate"
            write_staged_gate(live, self.LIVE_INVENTORY, self.LIVE_ROUTE)
            if write_candidate:
                write_staged_gate(candidate, inventory, route)
            return self.transaction._inventory_shrink_problem(live, candidate)

    def test_dropped_entry_refused(self) -> None:
        problem = self.outcome(("hooks/",), self.LIVE_ROUTE)
        self.assertIn(SHRINK_REFUSAL, problem)

    def test_dropped_route_step_refused(self) -> None:
        problem = self.outcome(self.LIVE_INVENTORY, self.LIVE_ROUTE[:1])
        self.assertIn(SHRINK_REFUSAL, problem)

    def test_missing_candidate_refused(self) -> None:
        self.assertNotEqual(self.outcome((), (), write_candidate=False), "")

    def test_additions_pass(self) -> None:
        inventory = self.LIVE_INVENTORY + ("broker/",)
        self.assertEqual(self.outcome(inventory, self.LIVE_ROUTE), "")

    def test_validation_refuses_before_checks(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            live = Path(directory) / "live"
            candidate = Path(directory) / "candidate"
            write_staged_gate(live, self.LIVE_INVENTORY, self.LIVE_ROUTE)
            write_staged_gate(candidate, ("hooks/",), self.LIVE_ROUTE)
            with self.assertRaisesRegex(ValueError, SHRINK_REFUSAL):
                self.transaction._validate_candidate(live, candidate)


class GateOrderTest(unittest.TestCase):
    """The staged-edit gate runs before the consent gate in every client."""

    def test_claude_settings_order(self) -> None:
        for path in SETTINGS_FILES:
            with self.subTest(path=path.name):
                document = json.loads(path.read_text(encoding="utf-8"))
                groups = [group for group in document["hooks"]["PreToolUse"]
                          if group.get("matcher") == EDIT_MATCHER]
                self.assertEqual(len(groups), 1)
                scripts = [" ".join(hook.get("args", [])) for hook in groups[0]["hooks"]]
                staged = next(index for index, text in enumerate(scripts)
                              if STAGED_GATE_NAME in text)
                consent = next(index for index, text in enumerate(scripts)
                               if CONSENT_GATE_NAME in text)
                self.assertLess(staged, consent)

    def test_pi_chain_order(self) -> None:
        pi = load_module("pi_verdict", REPOSITORY_ROOT / "hooks" / "pi_client_gate.py")
        for tool in ("write", "edit"):
            with self.subTest(tool=tool):
                gates = list(pi.TOOL_GATES[tool][1])
                self.assertLess(gates.index(STAGED_GATE_NAME), gates.index(CONSENT_GATE_NAME))

    def test_native_chain_order(self) -> None:
        native = load_module("native_verdict",
                             REPOSITORY_ROOT / "hooks" / "native_client_gate.py")
        source = inspect.getsource(native.inspect_path)
        self.assertLess(source.index("require_gate(STAGED_EDIT_GATE"),
                        source.index("require_gate(CONSENT_GATE"))


class ConflictMarkerTest(unittest.TestCase):
    """Only a previewed conflict carries the marker the gate order reads."""

    def test_marker_only_on_conflicts(self) -> None:
        core = load_core()
        _decision, conflict = core._conflict_reason("git merge", ["docs/a.md"])
        _decision, refused = core._unpreviewable("git rebase", "with an exec option")
        self.assertIn(core.CONFLICT_REASON_MARKER, conflict)
        self.assertNotIn(core.CONFLICT_REASON_MARKER, refused)


if __name__ == "__main__":
    unittest.main()
