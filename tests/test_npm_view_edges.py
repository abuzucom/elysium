"""Pin the npm view gate boundaries that the main npm view tests leave open.

Each case names one boundary of the operand grammar, the .npmrc walk, or the
standalone form condition. A regression on any single boundary fails one case.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.test_npm_workflow_gate import CAN_SYMLINK, NpmFixture, _write_fake_npm

ROOT = Path(__file__).resolve().parent.parent
BRANCH_HOOK = ROOT / "hooks" / "enforce_branch_name.py"
TIMEOUT_SECONDS = 60
BLOCKING_EXIT = 2
NPM_NAME_LIMIT = 214
SCOPE_PREFIX = "@s/"
VIEW_COMMAND = "npm view left-pad version"
REGISTRY_LINE = "registry=https://example.test\n"
UNCHANGED_VERDICT = ("", "")


class NpmViewOperandEdgeTest(NpmFixture):
    """Pin each boundary of the package spec and field grammar."""

    def shape_reason(self, problem: str) -> str:
        """Return the operand denial reason the gate names for one problem sentence."""
        return f"{problem} {self.gate.NPM_VIEW_SHAPE}. Pass one registry package name and listed fields."

    def spec_reason(self, spec: str) -> str:
        """Return the denial reason for one rejected package spec."""
        return self.shape_reason(f"`{spec}` is not a registry package name with an optional version or tag.")

    def assert_each(self, commands: tuple, verdict: tuple) -> None:
        """Assert every command reaches one exact verdict."""
        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(self.decide(command), verdict)

    def assert_spec_denials(self, specs: tuple) -> None:
        """Assert each package spec denies and names itself in the reason."""
        for spec in specs:
            with self.subTest(spec=spec):
                self.assertEqual(self.decide(f"npm view {spec} version"), ("deny", self.spec_reason(spec)))

    def test_scoped_dot_version_denies(self) -> None:
        self.assert_spec_denials(("@scope/left-pad@.hidden", "@scope/left-pad@.."))

    def test_version_class_boundary_denies(self) -> None:
        self.assert_spec_denials(("left-pad@1.2.3:4", "left-pad@1.2.3/4", "left-pad@+1.0.0"))

    def test_flag_and_field_positions_allow(self) -> None:
        self.assert_each(("npm view left-pad --json version",
                          "npm view left-pad version version"), ("allow", ""))

    def test_scoped_length_limit(self) -> None:
        name_length = NPM_NAME_LIMIT - len(SCOPE_PREFIX)
        at_limit = f"npm view {SCOPE_PREFIX}{'a' * name_length} version"
        past_limit = f"npm view {SCOPE_PREFIX}{'a' * (name_length + 1)} version"
        self.assertEqual(self.decide(at_limit), ("allow", ""))
        self.assertEqual(self.decide(past_limit),
                         ("deny", self.shape_reason("The package name is longer than 214 characters.")))

    def test_environment_prefix_keeps_verdict(self) -> None:
        self.assertEqual(self.decide("npm_config_registry=https://example.test npm view left-pad version"),
                         UNCHANGED_VERDICT)


class NpmViewDirectoryEdgeTest(NpmFixture):
    """Pin the program file check, symlinked directories, and odd .npmrc shapes."""

    def decide_in(self, cwd) -> tuple:
        """Return the gate decision for the view command run from `cwd`."""
        return self.gate.workflow_decision(VIEW_COMMAND, str(self.root), cwd=str(cwd))

    def test_root_program_file_denies(self) -> None:
        (self.root / "npm.cmd").write_text("exit 0\n", encoding="utf-8")
        decision, reason = self.decide_in(self.root)
        self.assertEqual(decision, "deny", reason)
        self.assertIn("`npm.cmd` in the shell directory", reason)

    def test_npmrc_directory_denies(self) -> None:
        (self.root / ".npmrc").mkdir()
        decision, reason = self.decide_in(self.root)
        self.assertEqual(decision, "deny", reason)
        self.assertIn(f"`{self.root / '.npmrc'}`", reason)

    @unittest.skipUnless(CAN_SYMLINK, "symlinks are unavailable")
    def test_dangling_npmrc_denies(self) -> None:
        (self.root / ".npmrc").symlink_to(self.base / "absent")
        decision, reason = self.decide_in(self.root)
        self.assertEqual(decision, "deny", reason)
        self.assertIn(f"`{self.root / '.npmrc'}`", reason)

    @unittest.skipUnless(CAN_SYMLINK, "symlinks are unavailable")
    def test_symlinked_directories_resolve(self) -> None:
        nested = self.root / "app"
        nested.mkdir()
        root_link = self.base / "root-link"
        root_link.symlink_to(self.root, target_is_directory=True)
        nested_link = self.base / "nested-link"
        nested_link.symlink_to(nested, target_is_directory=True)
        self.assertEqual(self.decide_in(root_link), ("allow", ""))
        self.assertEqual(self.decide_in(nested_link), ("ask", self.gate.NESTED_CWD_REASON))


class NpmViewHomeEdgeTest(NpmFixture):
    """Pin the home exemption to the home directory alone."""

    def place_repository_under(self, relative: str) -> Path:
        """Move the fixture repository below a directory inside the fixture base."""
        self.root = self.base / relative / "repository"
        self.root.mkdir(parents=True)
        return self.root

    def decide_with_home(self, home: Path) -> tuple:
        """Return the view decision at the root with HOME pointed at `home`."""
        with patch.dict(os.environ, {"HOME": str(home), "USERPROFILE": str(home)}):
            return self.gate.workflow_decision(VIEW_COMMAND, str(self.root), cwd=str(self.root))

    def test_npmrc_above_home_denies(self) -> None:
        home = self.base / "home"
        self.place_repository_under("home")
        npmrc = self.base / ".npmrc"
        npmrc.write_text(REGISTRY_LINE, encoding="utf-8")
        decision, reason = self.decide_with_home(home)
        self.assertEqual(decision, "deny", reason)
        self.assertIn(f"`{npmrc}`", reason)

    def test_npmrc_below_home_denies(self) -> None:
        self.place_repository_under("work")
        npmrc = self.base / "work" / ".npmrc"
        npmrc.write_text(REGISTRY_LINE, encoding="utf-8")
        decision, reason = self.decide_with_home(self.base)
        self.assertEqual(decision, "deny", reason)
        self.assertIn(f"`{npmrc}`", reason)


class NpmViewChainHookTest(unittest.TestCase):
    """Run chained and piped npm view forms through the registered hook."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name).resolve()
        self.repository = base / "repository"
        subprocess.run(["git", "init", "-q", "-b", "feat/npm-view-fixture", str(self.repository)],
                       check=True, capture_output=True)
        tools = base / "tools"
        _write_fake_npm(tools)
        self.environment = dict(os.environ, CLAUDE_PROJECT_DIR=str(self.repository))
        self.environment["PATH"] = os.pathsep.join((str(tools), os.environ.get("PATH", "")))

    def run_hook(self, command: str) -> subprocess.CompletedProcess:
        """Send one command from the repository root to the hook as Claude Code."""
        payload = {"hook_event_name": "PreToolUse", "permission_mode": "default", "cwd": str(self.repository),
                   "tool_name": "Bash", "tool_input": {"command": command}}
        return subprocess.run([sys.executable, str(BRANCH_HOOK), "--client", "claude"],
                              input=json.dumps(payload), capture_output=True, text=True,
                              encoding="utf-8", env=self.environment,
                              timeout=TIMEOUT_SECONDS, check=False)

    def test_chained_forms_deny_opaque(self) -> None:
        for command in ("cp source .npmrc && npm view left-pad version",
                        "npm view left-pad version | head -1"):
            with self.subTest(command=command):
                result = self.run_hook(command)
                self.assertEqual(result.returncode, BLOCKING_EXIT, result.stdout)
                self.assertIn("rejected: npm", result.stderr)


if __name__ == "__main__":
    unittest.main()
