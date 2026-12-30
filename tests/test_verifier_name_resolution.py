#!/usr/bin/env python3
"""The static verifier reports self-reference and missing modules.

The verifier runs from its checked-in path against scratch trees.
"""
import tempfile
import unittest
from pathlib import Path

from tests.test_candidate_workflow_rules import write_tree_file
from tests.test_review_round_two import load_module
from tests.test_staged_gate_edits import REPOSITORY_ROOT

VERIFIER_PATH = REPOSITORY_ROOT / "scripts" / "verify_gate_modules.py"
MISSING_MODULE = "imports missing module"
UNBOUND_NAME = "unbound name"


class VerifierGapTest(unittest.TestCase):
    """The verifier reports self-reference and missing modules."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.verifier = load_module("verifier_name_resolution", VERIFIER_PATH)

    def findings(self, files: dict) -> list:
        """Return verifier findings for a scratch tree holding `files`."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "hooks").mkdir()
            for relative, content in files.items():
                write_tree_file(root, relative, content)
            return self.verifier.verify_tree(root)

    def assert_reported(self, source: str, text: str) -> None:
        """Assert that a hook module holding `source` yields a finding with `text`."""
        findings = self.findings({"hooks/_probe.py": source})
        self.assertTrue(any(text in finding for finding in findings), findings)

    def test_self_reference_reported(self) -> None:
        for source in ("x = x + 1\n", "x += 1\n", "x: int = x\n"):
            with self.subTest(source=source):
                self.assert_reported(source, UNBOUND_NAME)

    def test_missing_imports_reported(self) -> None:
        for source in ("import _gone\n", "from _gone import value\n",
                       "from hooks import _gone\n"):
            with self.subTest(source=source):
                self.assert_reported(source, MISSING_MODULE)

    def test_valid_forms_pass(self) -> None:
        sources = ("for x in range(2):\n    z = x\n",
                   "import json\n",
                   "import os.path\n",
                   "values = [item for item in range(3)]\n",
                   "total = (first := 1) + first\n",
                   "import _probe_sibling\n")
        for source in sources:
            with self.subTest(source=source):
                findings = self.findings({"hooks/_probe.py": source,
                                          "hooks/_probe_sibling.py": "VALUE = 1\n"})
                self.assertEqual(findings, [])

    def test_script_directory_import_passes(self) -> None:
        source = ("try:\n    import trusted_git\n"
                  "except ImportError:\n    from scripts import trusted_git\n")
        files = {"scripts/complete_gate_adoption.py": source,
                 "scripts/trusted_git.py": "VALUE = 1\n"}
        self.assertEqual(self.findings(files), [])

    def test_script_missing_import_reported(self) -> None:
        files = {"scripts/complete_gate_adoption.py": "import trusted_git\n"}
        findings = self.findings(files)
        self.assertTrue(any(MISSING_MODULE in finding for finding in findings), findings)

    def test_live_tree_passes(self) -> None:
        self.assertEqual(self.verifier.verify_tree(REPOSITORY_ROOT), [])


if __name__ == "__main__":
    unittest.main()
