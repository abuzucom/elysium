"""Deny npm view when any .npmrc above the shell directory can redirect npm.

npm reads a project .npmrc from an ancestor that can sit above the repository
root. Only the user's own home .npmrc stays allowed, since the user configures
it and npm reads it on every run.
"""
import os
from unittest.mock import patch

from tests.test_npm_workflow_gate import NpmFixture

VIEW_COMMAND = "npm view left-pad version"
REGISTRY_LINE = "registry=https://example.test\n"


class NpmViewNpmrcWalkTest(NpmFixture):
    """Walk every ancestor of the shell directory for a .npmrc."""

    def decide_in(self, cwd) -> tuple:
        """Return the gate decision for the view command run from `cwd`."""
        return self.gate.workflow_decision(VIEW_COMMAND, str(self.root), cwd=str(cwd))

    def write_npmrc(self, directory) -> str:
        """Write one registry .npmrc in `directory` and return its path."""
        npmrc = directory / ".npmrc"
        npmrc.write_text(REGISTRY_LINE, encoding="utf-8")
        return str(npmrc)

    def assert_names_npmrc(self, cwd, path: str) -> None:
        """Assert a deny that names the found .npmrc and its recovery step."""
        decision, reason = self.decide_in(cwd)
        self.assertEqual(decision, "deny", reason)
        self.assertIn(f"`{path}`", reason)
        self.assertIn("Remove .npmrc", reason)

    def test_parent_npmrc_denies(self) -> None:
        path = self.write_npmrc(self.base)
        nested = self.root / "app"
        nested.mkdir()
        for cwd in (self.root, nested):
            with self.subTest(cwd=str(cwd)):
                self.assert_names_npmrc(cwd, path)

    def test_grandparent_npmrc_denies(self) -> None:
        self.root = self.base / "outer" / "repository"
        self.root.mkdir(parents=True)
        path = self.write_npmrc(self.base)
        self.assert_names_npmrc(self.root, path)

    def test_home_npmrc_allows(self) -> None:
        self.write_npmrc(self.base)
        home = str(self.base)
        with patch.dict(os.environ, {"HOME": home, "USERPROFILE": home}):
            self.assertEqual(self.decide_in(self.root), ("allow", ""))
