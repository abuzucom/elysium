"""Ask before CMD, PowerShell cmdlet, and file-tool writes to startup files.

A shell startup file runs at the start of every later shell session. A
.npmrc sets the npm registry and its token. The Bash gate asks for writes
to both. The CMD gate, PowerShell write cmdlets, and the file-tool consent
hook reach the same files and ask the same way.
"""
import tempfile
import unittest
from pathlib import Path

from tests.test_gate_parity import _gate_core as core
from tests.test_gate_parity import cmd, powershell
from tests.test_require_consent import decision_of, run_hook

PROFILE_REASON_TEXT = "every future shell session"
CMD_ASK_COMMANDS = (
    r"copy x C:\Users\someone\.bashrc",
    r"echo a >> C:\Users\someone\.npmrc",
    r"xcopy x C:\Users\someone\.npmrc",
    r"move x C:\Users\someone\.profile",
)
POWERSHELL_ASK_COMMANDS = (
    "Set-Content -Path ~/.bashrc -Value x",
    "Add-Content ~/.npmrc x",
)


class StartupFileShellWriteTest(unittest.TestCase):
    """CMD and PowerShell cmdlet writes to startup files ask."""

    def test_cmd_startup_writes_ask(self):
        for command in CMD_ASK_COMMANDS:
            with self.subTest(command=command):
                self.assertEqual(cmd(command), "ask")

    def test_powershell_startup_writes_ask(self):
        for command in POWERSHELL_ASK_COMMANDS:
            with self.subTest(command=command):
                self.assertEqual(powershell(command), "ask")

    def test_profile_verdict_reads_cmdlet_path(self):
        decision, reason = core.profile_verdict("set-content", ["-Path", "~/.zshrc"], [])
        self.assertEqual(decision, "ask")
        self.assertIn(PROFILE_REASON_TEXT, reason)

    def test_unrelated_shell_commands_pass(self):
        self.assertEqual(cmd("type notes.txt"), "")
        self.assertEqual(powershell("Get-Content ~/.bashrc"), "")


class StartupFileToolWriteTest(unittest.TestCase):
    """File-tool writes to shell startup files ask through the consent hook."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name).resolve()
        self.repository = base / "repository"
        self.repository.mkdir()
        self.home = base / "home"
        self.home.mkdir()
        self.environment = {"CLAUDE_PROJECT_DIR": str(self.repository)}

    def write_decision(self, target: Path, tool_name: str = "Write") -> tuple:
        """Return (decision, reason) from the consent hook for one file-tool call."""
        tool_input = {"file_path": str(target), "content": "export EXAMPLE=1\n"}
        if tool_name == "Edit":
            tool_input = {"file_path": str(target), "old_string": "a", "new_string": "b"}
        payload = {"hook_event_name": "PreToolUse", "tool_name": tool_name,
                   "permission_mode": "default", "tool_input": tool_input}
        _code, parsed = run_hook(payload, env=self.environment)
        reason = parsed.get("hookSpecificOutput", {}).get("permissionDecisionReason", "")
        return decision_of(parsed), reason

    def test_home_bashrc_write_asks(self):
        decision, reason = self.write_decision(self.home / ".bashrc")
        self.assertEqual(decision, "ask")
        self.assertIn(PROFILE_REASON_TEXT, reason)

    def test_existing_zshrc_edit_asks(self):
        (self.home / ".zshrc").write_text("a\n", encoding="utf-8")
        decision, _reason = self.write_decision(self.home / ".zshrc", "Edit")
        self.assertEqual(decision, "ask")

    def test_fish_config_write_asks(self):
        target = self.home / ".config" / "fish" / "config.fish"
        target.parent.mkdir(parents=True)
        decision, _reason = self.write_decision(target)
        self.assertEqual(decision, "ask")

    def test_ordinary_repository_file_passes(self):
        self.assertEqual(self.write_decision(self.repository / "notes.txt")[0], "")


if __name__ == "__main__":
    unittest.main()
