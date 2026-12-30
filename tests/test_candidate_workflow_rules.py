#!/usr/bin/env python3
"""A gate candidate cannot add unprompted workflows or change the route text.

The transaction script runs from its checked-in path against scratch trees.
"""
import tempfile
import unittest
from pathlib import Path

from tests.test_review_round_two import load_module
from tests.test_staged_gate_edits import REPOSITORY_ROOT

TRANSACTION_PATH = REPOSITORY_ROOT / "scripts" / "complete_gate_adoption.py"
WORKFLOW_LIST = "hooks/workflow-scripts.txt"
LOCAL_WORKFLOW_LIST = "hooks/workflow-scripts.local.txt"
STAGED_GATE_NAME = "enforce_staged_gate_edits.py"
LIVE_WORKFLOWS = ("# comment\n"
                  "allow scripts/check_ascii.py <paths>\n"
                  "consent-write scripts/sync.py\n")
ADDED_ALLOW = "allow scripts/evil.py\n"
INVALID_UTF8 = bytes((255, 254, 0))


def write_tree_file(root: Path, relative: str, content) -> None:
    """Write one text or byte file below a scratch tree root."""
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8")


class WorkflowListTest(unittest.TestCase):
    """A candidate adds only workflow lines that prompt a person."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.transaction = load_module("transaction_workflow_rules", TRANSACTION_PATH)

    def problem(self, candidate_files: dict, live_files: dict = None) -> str:
        """Return the workflow list problem for one candidate."""
        if live_files is None:
            live_files = {WORKFLOW_LIST: LIVE_WORKFLOWS}
        with tempfile.TemporaryDirectory() as directory:
            live = Path(directory) / "live"
            candidate = Path(directory) / "candidate"
            live.mkdir()
            candidate.mkdir()
            for relative, content in live_files.items():
                write_tree_file(live, relative, content)
            for relative, content in candidate_files.items():
                write_tree_file(candidate, relative, content)
            return self.transaction._workflow_list_problem(live, candidate)

    def test_added_allow_refused(self) -> None:
        self.assertIn("person", self.problem({WORKFLOW_LIST: LIVE_WORKFLOWS + ADDED_ALLOW}))

    def test_added_trusted_read_refused(self) -> None:
        added = LIVE_WORKFLOWS + "trusted-read scripts/evil.py\n"
        self.assertNotEqual(self.problem({WORKFLOW_LIST: added}), "")

    def test_changed_allow_refused(self) -> None:
        changed = LIVE_WORKFLOWS.replace("<paths>", "--fix <paths>")
        self.assertNotEqual(self.problem({WORKFLOW_LIST: changed}), "")

    def test_new_local_allow_refused(self) -> None:
        candidate = {WORKFLOW_LIST: LIVE_WORKFLOWS, LOCAL_WORKFLOW_LIST: ADDED_ALLOW}
        self.assertNotEqual(self.problem(candidate), "")

    def test_added_consent_lines_pass(self) -> None:
        added = (LIVE_WORKFLOWS + "consent-write scripts/new_tool.py\n"
                 "consent-read scripts/new_check.py\n")
        self.assertEqual(self.problem({WORKFLOW_LIST: added}), "")

    def test_removed_line_passes(self) -> None:
        removed = LIVE_WORKFLOWS.replace("allow scripts/check_ascii.py <paths>\n", "")
        self.assertEqual(self.problem({WORKFLOW_LIST: removed}), "")

    def test_unreadable_list_refused(self) -> None:
        self.assertNotEqual(self.problem({WORKFLOW_LIST: INVALID_UTF8}), "")

    def test_first_adoption_passes(self) -> None:
        added = LIVE_WORKFLOWS + ADDED_ALLOW
        self.assertEqual(self.problem({WORKFLOW_LIST: added}, live_files={}), "")

    def test_validation_refuses_added_allow(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            live = Path(directory) / "live"
            candidate = Path(directory) / "candidate"
            write_tree_file(live, WORKFLOW_LIST, LIVE_WORKFLOWS)
            write_tree_file(candidate, WORKFLOW_LIST, LIVE_WORKFLOWS + ADDED_ALLOW)
            with self.assertRaisesRegex(ValueError, "person"):
                self.transaction._validate_candidate(live, candidate)


def write_staged_gate(root: Path, inventory: tuple, route: tuple) -> None:
    """Write a minimal stdlib gate file holding one inventory and route."""
    write_tree_file(root, f"hooks/{STAGED_GATE_NAME}",
                    f"GATE_INVENTORY = {inventory!r}\nROUTE_STEPS = {route!r}\n")


class RouteTextTest(unittest.TestCase):
    """The candidate route text equals the live route text exactly."""

    LIVE_INVENTORY = ("hooks/", "scripts/complete_gate_adoption.py")
    LIVE_ROUTE = ("The only allowed way:", "No other route exists.")

    @classmethod
    def setUpClass(cls) -> None:
        cls.transaction = load_module("transaction_route_text", TRANSACTION_PATH)

    def problem(self, inventory: tuple, route: tuple) -> str:
        """Return the shrink problem for one candidate against the fixed live tree."""
        with tempfile.TemporaryDirectory() as directory:
            live = Path(directory) / "live"
            candidate = Path(directory) / "candidate"
            write_staged_gate(live, self.LIVE_INVENTORY, self.LIVE_ROUTE)
            write_staged_gate(candidate, inventory, route)
            return self.transaction._inventory_shrink_problem(live, candidate)

    def test_appended_step_refused(self) -> None:
        route = self.LIVE_ROUTE + ("Weaker steps follow.",)
        self.assertIn("ROUTE_STEPS", self.problem(self.LIVE_INVENTORY, route))

    def test_changed_step_refused(self) -> None:
        route = (self.LIVE_ROUTE[0], "Another route exists.")
        self.assertIn("ROUTE_STEPS", self.problem(self.LIVE_INVENTORY, route))

    def test_reordered_steps_refused(self) -> None:
        route = tuple(reversed(self.LIVE_ROUTE))
        self.assertIn("ROUTE_STEPS", self.problem(self.LIVE_INVENTORY, route))

    def test_inventory_addition_passes(self) -> None:
        inventory = self.LIVE_INVENTORY + ("broker/",)
        self.assertEqual(self.problem(inventory, self.LIVE_ROUTE), "")


if __name__ == "__main__":
    unittest.main()
