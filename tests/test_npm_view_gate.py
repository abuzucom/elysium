"""Allow a fixed read-only npm registry query and deny every unsafe variant.

`npm view` reads public package metadata. The gate allows it without a prompt
only when nothing in the repository can redirect npm or replace the program,
and only for fields that carry structured metadata instead of free text.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.test_npm_workflow_gate import NpmFixture, _write_fake_npm

ROOT = Path(__file__).resolve().parent.parent
BRANCH_HOOK = ROOT / "hooks" / "enforce_branch_name.py"
PI_ADAPTER = ROOT / "hooks" / "pi_client_gate.py"
TIMEOUT_SECONDS = 60
BLOCKING_EXIT = 2
NPM_NAME_LIMIT = 214
SHELL_TOOLS = ("Bash", "PowerShell", "Cmd")
# Each client sends its own event and shell tool name to the registered command gate hook.
HOOK_CLIENTS = (("claude", "PreToolUse", "Bash"), ("codex", "PreToolUse", "Bash"),
                ("gemini", "BeforeTool", "run_shell_command"))
UNCHANGED_VERDICT = ("", "")
ALLOWED_COMMANDS = (
    "npm view left-pad version --json",
    "npm info left-pad version",
    "npm show left-pad version",
    "npm view @scope/left-pad@1.2.3 version",
    "npm view @scope/left-pad version",
    "npm view left-pad@1.2.3+build version",
    "npm view left-pad@latest dist-tags",
    "npm view pi-mcp-adapter name version repository.url --json",
    "npm view --json left-pad version",
    "npm view left-pad version --json --json",
    "npm view " + "a" * NPM_NAME_LIMIT + " version",
)
INVALID_SPEC_COMMANDS = (
    "npm view . version",
    "npm view _left-pad version",
    "npm view ./pkg version",
    "npm show ./pkg version",
    "npm view https://example.test/pkg version",
    "npm view left-pad@git+https://example.test/r version",
    "npm view left-pad@file:pkg version",
    "npm view left-pad@npm:other version",
    "npm view left-pad@.. version",
    "npm view left-pad@.hidden version",
    "npm view Left-Pad version",
    "npm view @/left-pad version",
    "npm view " + "a" * (NPM_NAME_LIMIT + 1) + " version",
)
INVALID_OPTION_COMMANDS = (
    "npm view left-pad version --registry https://example.test",
    "npm view left-pad version --userconfig config",
    "npm view left-pad version --prefix other",
    "npm view -C other left-pad version",
    "npm view left-pad version --json=false",
)
INVALID_FIELD_COMMANDS = (
    "npm view",
    "npm view --json",
    "npm view left-pad",
    "npm view left-pad --json",
    "npm view left-pad readme",
    "npm view left-pad description",
    "npm info left-pad readme",
    "npm show left-pad readme",
)
SPEC_PROBLEM = "`{}` is not a registry package name with an optional version or tag."
OPTION_PROBLEM = "`{}` is not an allowed option. Only --json passes."
FIELD_PROBLEM = "`{}` is not an allowed field."
NO_PACKAGE = "The command names no package."
NO_FIELD = "The command names no field."
# The first rejected operand each invalid command names, stated as literals.
OPERAND_PROBLEMS = {
    "npm view . version": SPEC_PROBLEM.format("."),
    "npm view _left-pad version": SPEC_PROBLEM.format("_left-pad"),
    "npm view ./pkg version": SPEC_PROBLEM.format("./pkg"),
    "npm show ./pkg version": SPEC_PROBLEM.format("./pkg"),
    "npm view https://example.test/pkg version": SPEC_PROBLEM.format("https://example.test/pkg"),
    "npm view left-pad@git+https://example.test/r version": SPEC_PROBLEM.format("left-pad@git+https://example.test/r"),
    "npm view left-pad@file:pkg version": SPEC_PROBLEM.format("left-pad@file:pkg"),
    "npm view left-pad@npm:other version": SPEC_PROBLEM.format("left-pad@npm:other"),
    "npm view left-pad@.. version": SPEC_PROBLEM.format("left-pad@.."),
    "npm view left-pad@.hidden version": SPEC_PROBLEM.format("left-pad@.hidden"),
    "npm view Left-Pad version": SPEC_PROBLEM.format("Left-Pad"),
    "npm view @/left-pad version": SPEC_PROBLEM.format("@/left-pad"),
    "npm view " + "a" * (NPM_NAME_LIMIT + 1) + " version": "The package name is longer than 214 characters.",
    "npm view left-pad version --registry https://example.test": OPTION_PROBLEM.format("--registry"),
    "npm view left-pad version --userconfig config": OPTION_PROBLEM.format("--userconfig"),
    "npm view left-pad version --prefix other": OPTION_PROBLEM.format("--prefix"),
    "npm view -C other left-pad version": OPTION_PROBLEM.format("-C"),
    "npm view left-pad version --json=false": OPTION_PROBLEM.format("--json=false"),
    "npm view": NO_PACKAGE,
    "npm view --json": NO_PACKAGE,
    "npm view left-pad": NO_FIELD,
    "npm view left-pad --json": NO_FIELD,
    "npm view left-pad readme": FIELD_PROBLEM.format("readme"),
    "npm view left-pad description": FIELD_PROBLEM.format("description"),
    "npm info left-pad readme": FIELD_PROBLEM.format("readme"),
    "npm show left-pad readme": FIELD_PROBLEM.format("readme"),
}
UNCHANGED_COMMANDS = (
    "npm view 'left^&calc' version",
    "cp source .npmrc && npm view left-pad version",
    "npm view left-pad version | head -1",
    "npm install",
)
VIEW_COMMAND = "npm view left-pad version"
README_COMMAND = "npm view left-pad readme"


class NpmViewGateTest(NpmFixture):
    """Decide npm view forms through the command execution gate."""

    def decide_in(self, command: str, cwd: Path, tool_name: str = "") -> tuple:
        """Return the gate decision for one command run from `cwd`."""
        return self.gate.workflow_decision(command, str(self.root), tool_name=tool_name, cwd=str(cwd))

    def make_nested(self, relative: str = "app") -> Path:
        """Create one directory below the repository root and return it."""
        nested = self.root / relative
        nested.mkdir(parents=True)
        return nested

    def assert_shape_denials(self, commands: tuple) -> None:
        """Assert each command denies with its rejected operand, the shape, and the field list."""
        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(self.decide(command), ("deny", self.shape_reason(OPERAND_PROBLEMS[command])))

    def shape_reason(self, problem: str) -> str:
        """Return the operand denial reason the gate names for one problem sentence."""
        return f"{problem} {self.gate.NPM_VIEW_SHAPE}. Pass one registry package name and listed fields."

    def test_view_forms_allow_at_root(self) -> None:
        for command in ALLOWED_COMMANDS:
            with self.subTest(command=command):
                self.assertEqual(self.decide(command), ("allow", ""))

    def test_every_listed_field_allows(self) -> None:
        for field in sorted(self.gate.NPM_VIEW_FIELDS):
            with self.subTest(field=field):
                self.assertEqual(self.decide(f"npm view left-pad {field}"), ("allow", ""))

    def test_invalid_specs_deny(self) -> None:
        self.assert_shape_denials(INVALID_SPEC_COMMANDS)

    def test_invalid_options_deny(self) -> None:
        self.assert_shape_denials(INVALID_OPTION_COMMANDS)

    def test_invalid_fields_deny(self) -> None:
        self.assert_shape_denials(INVALID_FIELD_COMMANDS)

    def test_npmrc_up_to_root_denies(self) -> None:
        nested = self.make_nested("packages/app")
        for location in (self.root, self.root / "packages", nested):
            with self.subTest(location=str(location)):
                npmrc = location / ".npmrc"
                npmrc.write_text("registry=https://example.test\n", encoding="utf-8")
                decision, reason = self.decide_in(VIEW_COMMAND, nested)
                npmrc.unlink()
                self.assertEqual(decision, "deny", reason)
                self.assertIn("Remove .npmrc", reason)

    def test_ancestor_npmrc_denies(self) -> None:
        nested = self.make_nested("packages/app")
        (self.root / "packages" / ".npmrc").write_text("registry=https://example.test\n", encoding="utf-8")
        decision, reason = self.decide_in(VIEW_COMMAND, nested)
        self.assertEqual(decision, "deny", reason)
        self.assertIn("Remove .npmrc", reason)

    def test_cwd_program_files_deny(self) -> None:
        nested = self.make_nested()
        for name in self.gate.NPM_PROGRAM_FILES:
            planted = nested / name
            planted.write_text("exit 0\n", encoding="utf-8")
            for tool in SHELL_TOOLS:
                with self.subTest(name=name, tool=tool):
                    decision, reason = self.decide_in(VIEW_COMMAND, nested, tool)
                    self.assertEqual(decision, "deny", reason)
                    self.assertIn(f"`{name}` in the shell directory", reason)
            planted.unlink()

    def test_repository_npm_denies(self) -> None:
        planted = self.root / "bin"
        _write_fake_npm(planted)
        nested = self.make_nested()
        with patch.dict(os.environ, {"PATH": str(planted)}):
            # Windows resolves npm through PATHEXT and names it with its own separator.
            resolved = os.path.relpath(shutil.which("npm"), self.root)
            for cwd in (self.root, nested):
                with self.subTest(cwd=str(cwd)):
                    decision, reason = self.decide_in(VIEW_COMMAND, cwd)
                    self.assertEqual(decision, "deny", reason)
                    self.assertIn(f"PATH resolves npm to `{resolved}` inside the repository", reason)

    def test_nested_cwd_asks(self) -> None:
        nested = self.make_nested("packages/app")
        self.assertEqual(self.decide_in(VIEW_COMMAND, nested), ("ask", self.gate.NESTED_CWD_REASON))

    def test_chains_keep_current_verdict(self) -> None:
        for command in UNCHANGED_COMMANDS:
            with self.subTest(command=command):
                self.assertEqual(self.decide(command), UNCHANGED_VERDICT)

    def test_shell_tools_agree(self) -> None:
        expected = [(command, ("allow", "")) for command in ALLOWED_COMMANDS]
        expected += [(command, ("deny", self.shape_reason(OPERAND_PROBLEMS[command])))
                     for command in INVALID_FIELD_COMMANDS]
        for command, verdict in expected:
            for tool in SHELL_TOOLS:
                with self.subTest(command=command, tool=tool):
                    self.assertEqual(self.decide_in(command, self.root, tool), verdict)


class NpmViewClientTest(unittest.TestCase):
    """Run the registered command gate hook and the pi adapter through the real gates."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name).resolve()
        self.repository = base / "repository"
        subprocess.run(["git", "init", "-q", "-b", "feat/npm-view-fixture", str(self.repository)],
                       check=True, capture_output=True)
        tools = base / "tools"
        _write_fake_npm(tools)
        self.environment = dict(os.environ)
        self.environment["PATH"] = os.pathsep.join((str(tools), os.environ.get("PATH", "")))

    def hook_decision(self, client: str, event: str, tool: str, command: str) -> str:
        """Return "allow" or "deny" from the registered command gate hook for one command."""
        payload = {"hook_event_name": event, "permission_mode": "default", "cwd": str(self.repository),
                   "tool_name": tool, "tool_input": {"command": command}}
        environment = dict(self.environment, CLAUDE_PROJECT_DIR=str(self.repository))
        result = subprocess.run([sys.executable, str(BRANCH_HOOK), "--client", client],
                                input=json.dumps(payload), capture_output=True, text=True,
                                encoding="utf-8", env=environment,
                                timeout=TIMEOUT_SECONDS, check=False)
        if result.returncode == BLOCKING_EXIT:
            return "deny"
        self.assertEqual(result.returncode, 0, result.stderr)
        output = result.stdout.strip()
        return json.loads(output)["decision"] if output else "allow"

    def pi_decision(self, command: str) -> str:
        """Return the decision the pi adapter reaches for one shell command."""
        payload = {"tool": "bash", "arguments": {"command": command}, "cwd": str(self.repository)}
        result = subprocess.run([sys.executable, str(PI_ADAPTER), "--event", "tool"],
                                input=json.dumps(payload), capture_output=True, text=True,
                                encoding="utf-8", cwd=self.repository, env=self.environment,
                                timeout=TIMEOUT_SECONDS, check=False)
        return json.loads(result.stdout)["decision"]

    def test_hook_clients_agree(self) -> None:
        for client, event, tool in HOOK_CLIENTS:
            with self.subTest(client=client):
                self.assertEqual(self.hook_decision(client, event, tool, ALLOWED_COMMANDS[0]), "allow")
                self.assertEqual(self.hook_decision(client, event, tool, README_COMMAND), "deny")

    def test_pi_adapter_agrees(self) -> None:
        self.assertEqual(self.pi_decision(ALLOWED_COMMANDS[0]), "allow")
        self.assertEqual(self.pi_decision(README_COMMAND), "deny")


if __name__ == "__main__":
    unittest.main()
