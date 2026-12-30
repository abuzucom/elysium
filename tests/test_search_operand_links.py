"""rg operands resolve through links, and glob characters ask.

A link inside the repository can name a file outside it, so the text of an
operand does not show what rg reads. The parsed tokens have lost their
quotes, so Bash can expand `*`, `?`, or `[` into names the gate never judged.
"""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.test_command_execution_gate import _load_gate_module
from tests.test_enforce_branch_name import REPO_ROOT
from tests.test_gate_hardening import CAN_SYMLINK

PROJECT_DIR = str(REPO_ROOT)
GLOB_SEARCHES = (
    "rg x *.md",
    "rg x README.m?",
    "rg x [R]EADME.md",
    "rg -g *.py x",
    "rg -n x docs/*",
)
PLAIN_SEARCHES = (
    "rg -n branch README.md",
    "rg 'a{2}' README.md",
    "rg -n missing-name-pattern",
    "rg -n '\\bbranch' README.md",
    "rg -n key:value README.md",
)


class GateTestBase(unittest.TestCase):
    """Load the gate once and classify commands in a temporary project."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.gate = _load_gate_module()

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name).resolve()
        self.root = base / "project"
        self.outside = base / "outside"
        self.root.mkdir()
        self.outside.mkdir()
        (self.outside / "secret.txt").write_text("secret\n", encoding="utf-8")
        (self.root / "inside.txt").write_text("inside\n", encoding="utf-8")

    def decide(self, command: str, project_dir: str = "") -> tuple:
        """Return the untrusted gate decision for one command."""
        with patch.object(self.gate, "_trusted_project", return_value=False):
            return self.gate.workflow_decision(command, project_dir or str(self.root))


@unittest.skipUnless(CAN_SYMLINK, "symlinks need privileges on this platform")
class SearchLinkTest(GateTestBase):
    """A linked operand that leaves the repository asks."""

    def test_outside_file_link_asks(self) -> None:
        (self.root / "link.txt").symlink_to(self.outside / "secret.txt")
        self.assertEqual(self.decide("rg -n secret link.txt")[0], "ask")

    def test_linked_folder_asks(self) -> None:
        (self.root / "linked").symlink_to(self.outside, target_is_directory=True)
        self.assertEqual(self.decide("rg secret linked")[0], "ask")

    def test_inside_file_link_allowed(self) -> None:
        (self.root / "alias.txt").symlink_to(self.root / "inside.txt")
        self.assertEqual(self.decide("rg -n inside alias.txt"), ("allow", ""))


class SearchGlobTest(GateTestBase):
    """An rg token that Bash can expand as a glob asks."""

    def test_glob_searches_ask(self) -> None:
        for command in GLOB_SEARCHES:
            with self.subTest(command=command):
                self.assertEqual(self.decide(command, PROJECT_DIR)[0], "ask")

    def test_plain_searches_allowed(self) -> None:
        for command in PLAIN_SEARCHES:
            with self.subTest(command=command):
                self.assertEqual(self.decide(command, PROJECT_DIR), ("allow", ""))

    def test_inside_file_allowed(self) -> None:
        self.assertEqual(self.decide("rg -n inside inside.txt"), ("allow", ""))


if __name__ == "__main__":
    unittest.main()
