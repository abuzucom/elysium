"""Pin the npm view contract with literal values and through every entry point.

The field allowlist and program file names are stated here as literals. A
change to either gate constant fails until this contract changes with it. The
command tables run through each registered hook client and the pi adapter, so
an entry point cannot drift from the in-process gate.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.test_npm_view_gate import (ALLOWED_COMMANDS, INVALID_FIELD_COMMANDS, INVALID_OPTION_COMMANDS,
                                      INVALID_SPEC_COMMANDS)
from tests.test_npm_workflow_gate import CAN_SYMLINK, NpmFixture, _write_fake_npm

ROOT = Path(__file__).resolve().parent.parent
BRANCH_HOOK = ROOT / "hooks" / "enforce_branch_name.py"
PI_ADAPTER = ROOT / "hooks" / "pi_client_gate.py"
TIMEOUT_SECONDS = 60
BLOCKING_EXIT = 2
VIEW_COMMAND = "npm view left-pad version"
EXPECTED_FIELDS = frozenset({
    "name", "version", "versions", "dist-tags", "repository", "repository.url", "license",
    "dependencies", "peerDependencies", "engines", "bin", "main", "exports", "type",
    "dist.tarball", "dist.integrity",
})
EXPECTED_PROGRAM_FILES = ("npm", "npm.cmd", "npm.bat", "npm.exe", "npm.ps1")
SHAPE_TAIL = (
    "npm view <package>[@<version>] <field>... [--json] accepts these fields: bin, dependencies, "
    "dist-tags, dist.integrity, dist.tarball, engines, exports, license, main, name, peerDependencies, "
    "repository, repository.url, type, version, versions. Pass one registry package name and listed fields."
)
# Each mixed command denies on its first unlisted field.
MIXED_FIELD_REASONS = {
    "npm view left-pad version readme": "`readme` is not an allowed field. " + SHAPE_TAIL,
    "npm view left-pad --json version description": "`description` is not an allowed field. " + SHAPE_TAIL,
    "npm view left-pad version --json readme": "`readme` is not an allowed field. " + SHAPE_TAIL,
}
MIXED_FIELD_COMMANDS = tuple(MIXED_FIELD_REASONS)
DENIED_COMMANDS = INVALID_SPEC_COMMANDS + INVALID_OPTION_COMMANDS + INVALID_FIELD_COMMANDS + MIXED_FIELD_COMMANDS
# Each client sends its own event and shell tool name to the registered command gate hook.
HOOK_CLIENTS = (("claude", "PreToolUse", "Bash"), ("codex", "PreToolUse", "Bash"),
                ("gemini", "BeforeTool", "run_shell_command"))


class NpmViewLiteralContractTest(NpmFixture):
    """State the allowlists and the denial reason as literals."""

    def test_field_allowlist_matches_contract(self) -> None:
        self.assertEqual(self.gate.NPM_VIEW_FIELDS, EXPECTED_FIELDS)

    def test_program_files_match_contract(self) -> None:
        self.assertEqual(self.gate.NPM_PROGRAM_FILES, EXPECTED_PROGRAM_FILES)

    def test_mixed_fields_deny_literal_reason(self) -> None:
        for command, reason in MIXED_FIELD_REASONS.items():
            with self.subTest(command=command):
                self.assertEqual(self.decide(command), ("deny", reason))

    def test_root_program_files_deny(self) -> None:
        for name in EXPECTED_PROGRAM_FILES:
            planted = self.root / name
            planted.write_text("exit 0\n", encoding="utf-8")
            with self.subTest(name=name):
                decision, reason = self.gate.workflow_decision(VIEW_COMMAND, str(self.root), cwd=str(self.root))
                self.assertEqual(decision, "deny", reason)
                self.assertIn(f"`{name}` in the shell directory", reason)
            planted.unlink()

    @unittest.skipUnless(CAN_SYMLINK, "symlinks are unavailable")
    def test_symlinked_program_file_denies(self) -> None:
        (self.root / "npm").symlink_to(self.base / "absent")
        decision, reason = self.gate.workflow_decision(VIEW_COMMAND, str(self.root), cwd=str(self.root))
        self.assertEqual(decision, "deny", reason)
        self.assertIn("`npm` in the shell directory", reason)

    def test_root_program_file_nested_asks(self) -> None:
        (self.root / "npm.cmd").write_text("exit 0\n", encoding="utf-8")
        nested = self.root / "app"
        nested.mkdir()
        self.assertEqual(self.gate.workflow_decision(VIEW_COMMAND, str(self.root), cwd=str(nested)),
                         ("ask", self.gate.NESTED_CWD_REASON))


TABLE_CASES = [(command, "allow") for command in ALLOWED_COMMANDS] + [
    (command, "deny") for command in DENIED_COMMANDS]


class NpmViewEntryPointBase(unittest.TestCase):
    """Build one repository fixture and run commands through the real entry points.

    The test runner gives each class one shard with a time limit. Each entry
    point gets its own class so one slow entry point cannot exhaust the limit.
    """

    @classmethod
    def setUpClass(cls) -> None:
        temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        base = Path(temporary.name).resolve()
        cls.repository = base / "repository"
        subprocess.run(["git", "init", "-q", "-b", "feat/npm-view-fixture", str(cls.repository)],
                       check=True, capture_output=True)
        cls.outside = base / "outside"
        cls.outside.mkdir()
        tools = base / "tools"
        _write_fake_npm(tools)
        cls.environment = dict(os.environ, CLAUDE_PROJECT_DIR=str(cls.repository))
        cls.environment["PATH"] = os.pathsep.join((str(tools), os.environ.get("PATH", "")))

    def hook_decision(self, client: str, event: str, tool: str, command: str, cwd: Path = None) -> str:
        """Return "allow", "ask", or "deny" from the registered command gate hook."""
        payload = {"hook_event_name": event, "permission_mode": "default",
                   "cwd": str(cwd or self.repository), "tool_name": tool, "tool_input": {"command": command}}
        result = subprocess.run([sys.executable, str(BRANCH_HOOK), "--client", client],
                                input=json.dumps(payload), capture_output=True, text=True,
                                encoding="utf-8", env=self.environment,
                                timeout=TIMEOUT_SECONDS, check=False)
        if result.returncode == BLOCKING_EXIT:
            return "deny"
        self.assertEqual(result.returncode, 0, result.stderr)
        output = result.stdout.strip()
        # The hook allows by exiting zero with no output. Any output carries a decision.
        if not output:
            return "allow"
        body = json.loads(output)
        return body["hookSpecificOutput"]["permissionDecision"] if "hookSpecificOutput" in body else body["decision"]

    def pi_decision(self, command: str) -> str:
        """Return the decision the pi adapter reaches for one shell command."""
        payload = {"tool": "bash", "arguments": {"command": command}, "cwd": str(self.repository)}
        result = subprocess.run([sys.executable, str(PI_ADAPTER), "--event", "tool"],
                                input=json.dumps(payload), capture_output=True, text=True,
                                encoding="utf-8", cwd=self.repository, env=self.environment,
                                timeout=TIMEOUT_SECONDS, check=False)
        return json.loads(result.stdout)["decision"]

    def assert_hook_client(self, client: str, event: str, tool: str) -> None:
        """Assert one hook client reaches the table verdict for every command."""
        for command, expected in TABLE_CASES:
            with self.subTest(client=client, command=command):
                self.assertEqual(self.hook_decision(client, event, tool, command), expected)

    def assert_pi_cases(self, cases: list) -> None:
        """Assert the pi adapter reaches the table verdict for every listed command."""
        for command, expected in cases:
            with self.subTest(command=command):
                self.assertEqual(self.pi_decision(command), expected)


class NpmViewClaudeHookTest(NpmViewEntryPointBase):
    """Run every command table through the Claude Code hook."""

    def test_claude_hook_matches_tables(self) -> None:
        self.assert_hook_client(*HOOK_CLIENTS[0])

    def test_unjudged_forms_deny_through_hook(self) -> None:
        cases = (("npm view left-pad version > out.txt", self.repository),
                 ("npm view left-pad version ; npm install", self.repository),
                 (VIEW_COMMAND, self.outside))
        for command, cwd in cases:
            with self.subTest(command=command, cwd=str(cwd)):
                self.assertEqual(self.hook_decision("claude", "PreToolUse", "Bash", command, cwd), "deny")


class NpmViewCodexHookTest(NpmViewEntryPointBase):
    """Run every command table through the Codex hook."""

    def test_codex_hook_matches_tables(self) -> None:
        self.assert_hook_client(*HOOK_CLIENTS[1])


class NpmViewGeminiHookTest(NpmViewEntryPointBase):
    """Run every command table through the Gemini hook."""

    def test_gemini_hook_matches_tables(self) -> None:
        self.assert_hook_client(*HOOK_CLIENTS[2])


class NpmViewPiAllowTest(NpmViewEntryPointBase):
    """Run the allowed commands through the pi adapter."""

    def test_pi_allows_table(self) -> None:
        self.assert_pi_cases([case for case in TABLE_CASES if case[1] == "allow"])


class NpmViewPiSpecDenyTest(NpmViewEntryPointBase):
    """Run the denied package specs through the pi adapter."""

    def test_pi_denies_specs(self) -> None:
        self.assert_pi_cases([(command, "deny") for command in INVALID_SPEC_COMMANDS])


class NpmViewPiOptionDenyTest(NpmViewEntryPointBase):
    """Run the denied options and mixed fields through the pi adapter."""

    def test_pi_denies_options(self) -> None:
        self.assert_pi_cases([(command, "deny") for command in INVALID_OPTION_COMMANDS + MIXED_FIELD_COMMANDS])


class NpmViewPiFieldDenyTest(NpmViewEntryPointBase):
    """Run the denied field lists through the pi adapter."""

    def test_pi_denies_fields(self) -> None:
        self.assert_pi_cases([(command, "deny") for command in INVALID_FIELD_COMMANDS])


if __name__ == "__main__":
    unittest.main()
