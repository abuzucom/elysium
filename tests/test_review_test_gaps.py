#!/usr/bin/env python3
"""Cases the tests review found missing from the staging route suite.

Each case runs the checked-in gate code. Scratch trees hold the program,
module, and marker fixtures.
"""
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.test_review_round_two import load_module
from tests.test_staged_gate_edits import (
    GATE_PATH, INCIDENT_EDIT, POLICY_DENIAL_EXIT_CODE, REPOSITORY_ROOT, load_core,
    run_gate, run_shell_gate)

GATE_FILE = "hooks/_gate_core.py"
VERIFIER_PATH = REPOSITORY_ROOT / "scripts" / "verify_gate_modules.py"
REINJECT_PATH = REPOSITORY_ROOT / "hooks" / "reinject_agents_policy.py"
FETCH_ROUTE = "python scripts/trusted_git.py fetch"
MERGE_ROUTE = "python scripts/merge_checked.py"
SESSION_ID = "0f6c2d9e-test-gaps"
EXECUTABLE_MODE = stat.S_IRWXU


class PullRouteTest(unittest.TestCase):
    """Each pull form denies and names the route that replaces it."""

    def test_pull_forms_name_route(self) -> None:
        core = load_core()
        cases = ((["--ff-only"], FETCH_ROUTE), (["origin", "main"], MERGE_ROUTE))
        for rest, route in cases:
            with self.subTest(rest=rest):
                decision, reason = core._pull_preview(rest, None)
                self.assertEqual(decision, "deny")
                self.assertIn(route, reason)


class PlumbingShellTest(unittest.TestCase):
    """Plumbing writers that reach a gate file deny through the shell gate."""

    def test_plumbing_gate_writes_deny(self) -> None:
        for command in (f"git checkout-index {GATE_FILE}", "git read-tree -u HEAD"):
            with self.subTest(command=command):
                decision, reason = run_shell_gate(command, REPOSITORY_ROOT)
                self.assertEqual(decision, "deny")
                self.assertIn("The only allowed way:", reason)


class IndexWriteTest(unittest.TestCase):
    """Index updates of gate files pass the operand check.

    `git add` and `git commit` copy the live working tree, which only the
    staging transaction changes.
    """

    def test_index_writes_pass(self) -> None:
        core = load_core()
        for args in (["add", GATE_FILE], ["commit", "-m", "message", GATE_FILE]):
            with self.subTest(args=args):
                self.assertEqual(core.protected_write_verdict("git", args, [],
                                                              str(REPOSITORY_ROOT)), ("", ""))


class NotebookAliasTest(unittest.TestCase):
    """The staged gate reads every destination alias a write carries."""

    def test_notebook_alias_denies(self) -> None:
        gate_notebook = str(REPOSITORY_ROOT / "hooks" / "x.ipynb")
        cases = (("Edit", dict(INCIDENT_EDIT, file_path=str(REPOSITORY_ROOT / "docs" / "x.md"),
                               notebook_path=gate_notebook)),
                 ("Write", {"notebook_path": gate_notebook, "content": ""}))
        for tool, tool_input in cases:
            with self.subTest(tool=tool):
                returncode, decision, reason = run_gate(GATE_PATH, tool, tool_input,
                                                        REPOSITORY_ROOT)
                self.assertEqual((returncode, decision), (POLICY_DENIAL_EXIT_CODE, "deny"))
                self.assertIn("Direct changes to live gate path hooks/ are denied.", reason)


class VerifierLimitTest(unittest.TestCase):
    """The verifier pins its documented name-resolution scope."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.verifier = load_module("verify_test_gaps", VERIFIER_PATH)

    def findings(self, source: str) -> list:
        """Return the findings for one hook module."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "hooks").mkdir()
            (root / "hooks" / "_user.py").write_text(source, encoding="utf-8")
            return self.verifier.verify_tree(root)

    def test_conditional_binding_counts(self) -> None:
        source = "import sys\n\nif sys.argv:\n    VALUE = 1\nREAD = VALUE\n"
        self.assertEqual(self.findings(source), [])

    def test_unbound_conditional_read_reported(self) -> None:
        source = "def read_value():\n    if True:\n        return MISSING\n"
        self.assertEqual(self.findings(source),
                         ["hooks/_user.py: line 1: read_value reads unbound global MISSING"])

    def test_import_time_raise_passes(self) -> None:
        # The verifier never runs a module, so a raise at import is out of scope.
        self.assertEqual(self.findings("raise RuntimeError('stop')\n"), [])


class RelativePathReaderTest(unittest.TestCase):
    """A reader found through a relative PATH entry counts as a writer."""

    def test_relative_entry_not_trusted(self) -> None:
        core = load_core()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            tools = root / "bin"
            tools.mkdir()
            shadow = tools / ("cat.exe" if os.name == "nt" else "cat")
            shadow.write_text("#!/bin/sh\n", encoding="utf-8")
            shadow.chmod(EXECUTABLE_MODE)
            previous = os.getcwd()
            os.chdir(root)
            try:
                with patch.dict(os.environ, {"PATH": "bin"}):
                    trusted = core.trusted_reader_program("cat", str(root))
            finally:
                os.chdir(previous)
        self.assertIs(trusted, False)


@unittest.skipUnless(hasattr(os, "O_NOFOLLOW"), "the marker needs O_NOFOLLOW")
class EmptyMarkerTest(unittest.TestCase):
    """An empty Gemini marker reads back as no state."""

    def test_empty_marker_reads_empty(self) -> None:
        policy = load_module("reinject_test_gaps", REINJECT_PATH)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            with patch.object(sys, "path", [str(REPOSITORY_ROOT / "hooks"), *sys.path]):
                policy.write_gemini_marker(root, SESSION_ID, "")
                state = policy.read_gemini_marker(root, SESSION_ID)
        self.assertEqual(state, "")


if __name__ == "__main__":
    unittest.main()
