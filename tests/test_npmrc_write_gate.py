"""Ask before any write to a .npmrc.

The npm view gate exempts the home .npmrc from its ancestor walk. A .npmrc
sets the npm registry and its token, so a write to one, in the home directory
or anywhere else, asks before it runs.
"""
import tempfile
import unittest
from pathlib import Path

from tests.test_gate_parity import _gate_core as core
from tests.test_gate_parity import bash, powershell
from tests.test_require_consent import decision_of, run_hook

NPMRC_REASON_TEXT = "sets the npm registry and its token"
SHELL_ASK_COMMANDS = (
    "cp custom.npmrc ~/.npmrc",
    "cp custom.npmrc /home/someone/.npmrc",
    "tee -a .npmrc",
    "mv staged.npmrc ~/.npmrc",
    "echo registry=https://example.test >> ~/.npmrc",
)
POWERSHELL_ASK_COMMANDS = (
    "Copy-Item custom.npmrc $HOME/.npmrc",
    "'registry=https://example.test' > ~/.npmrc",
)


class NpmrcShellWriteTest(unittest.TestCase):
    """Shell writes to a .npmrc ask in the Bash and PowerShell gates."""

    def test_profile_verdict_asks_for_npmrc(self):
        cases = (("cp", ["a", "/home/someone/.npmrc"], []), ("tee", [".npmrc"], []), ("echo", ["x"], [".npmrc"]))
        for program, args, redirects in cases:
            with self.subTest(program=program, args=args, redirects=redirects):
                decision, reason = core.profile_verdict(program, args, redirects)
                self.assertEqual(decision, "ask")
                self.assertIn(NPMRC_REASON_TEXT, reason)

    def test_other_writes_stay_unmatched(self):
        self.assertEqual(core.profile_verdict("cp", ["a", "notes.txt"], []), ("", ""))
        self.assertEqual(core.profile_verdict("cat", [".npmrc"], []), ("", ""))

    def test_bash_gate_asks_for_npmrc(self):
        for command in SHELL_ASK_COMMANDS:
            with self.subTest(command=command):
                self.assertEqual(bash(command), "ask")

    def test_powershell_gate_asks_for_npmrc(self):
        for command in POWERSHELL_ASK_COMMANDS:
            with self.subTest(command=command):
                self.assertEqual(powershell(command), "ask")

    def test_reading_npmrc_passes(self):
        self.assertEqual(bash("cat ~/.npmrc"), "")


class NpmrcFileToolWriteTest(unittest.TestCase):
    """File-tool writes to a .npmrc ask through the consent hook."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name).resolve()
        self.repository = base / "repository"
        self.repository.mkdir()
        self.home = base / "home"
        self.home.mkdir()
        self.environment = {"CLAUDE_PROJECT_DIR": str(self.repository)}

    def write_decision(self, target: Path) -> tuple:
        """Return (decision, reason) from the consent hook for one Write."""
        payload = {"hook_event_name": "PreToolUse", "tool_name": "Write", "permission_mode": "default",
                   "tool_input": {"file_path": str(target), "content": "registry=https://example.test\n"}}
        _code, parsed = run_hook(payload, env=self.environment)
        reason = parsed.get("hookSpecificOutput", {}).get("permissionDecisionReason", "")
        return decision_of(parsed), reason

    def test_home_npmrc_write_asks(self):
        decision, reason = self.write_decision(self.home / ".npmrc")
        self.assertEqual(decision, "ask")
        self.assertIn(NPMRC_REASON_TEXT, reason)

    def test_repository_npmrc_write_asks(self):
        decision, reason = self.write_decision(self.repository / ".npmrc")
        self.assertEqual(decision, "ask")
        self.assertIn(NPMRC_REASON_TEXT, reason)

    def test_existing_home_npmrc_edit_asks(self):
        (self.home / ".npmrc").write_text("//registry.npmjs.org/:_authToken=x\n", encoding="utf-8")
        decision, _reason = self.write_decision(self.home / ".npmrc")
        self.assertEqual(decision, "ask")

    def test_ordinary_new_file_passes(self):
        self.assertEqual(self.write_decision(self.repository / "notes.txt")[0], "")


if __name__ == "__main__":
    unittest.main()
