#!/usr/bin/env python3
"""Test that the Bash, PowerShell, and CMD gates agree on conflict previews.

All three gates take their Git verdict from hooks/_gate_core.py. A merge that
conflicts denies in each shell and names the conflicting file. A clean merge
denies in each shell and names the checked merge helper.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gate_corpus
import test_conflict_preview_gate as fixture

HOOKS = fixture.REPOSITORY_ROOT / "hooks"
SHELL_GATES = (
    ("Bash", HOOKS / "block_destructive_bash.py"),
    ("PowerShell", HOOKS / "block_destructive_powershell.py"),
    ("Cmd", HOOKS / "block_destructive_cmd.py"),
)
CLEAN_BRANCH = "tidy"


class ConflictPreviewParityTest(unittest.TestCase):
    """Every shell gate gives the same conflict verdict for one command."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.repository = Path(tempfile.mkdtemp()).resolve()
        fixture.build_fixture(cls.repository)
        # The CMD gate asks on the bare word "clean" for a reason unrelated to
        # merging, so the clean case uses its own branch name.
        fixture.run_git(cls.repository, "branch", CLEAN_BRANCH, "clean")

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.repository, True)

    def decision(self, tool: str, gate: Path, command: str) -> tuple:
        """Return one shell gate's (decision, reason) for a command in the fixture."""
        environment = dict(os.environ)
        environment["CLAUDE_PROJECT_DIR"] = str(self.repository)
        payload = {"hook_event_name": "PreToolUse", "tool_name": tool,
                   "permission_mode": "default", "cwd": str(self.repository),
                   "tool_input": {"command": command}}
        result = subprocess.run([sys.executable, str(gate)], cwd=self.repository,
                                env=environment, input=json.dumps(payload),
                                capture_output=True, text=True, check=False)
        output = gate_corpus.read_process_output(gate, result)
        if output is None:
            return "", ""
        return output["permissionDecision"], output["permissionDecisionReason"]

    def test_shells_agree_on_conflicts(self) -> None:
        # A merge that passes the preview still denies and names the helper.
        for command, named in (("git merge other", fixture.CONFLICT_FILE),
                               ("git merge " + CLEAN_BRANCH, fixture.MERGE_HELPER)):
            for tool, gate in SHELL_GATES:
                with self.subTest(command=command, shell=tool):
                    decision, reason = self.decision(tool, gate, command)
                    self.assertEqual(decision, "deny", reason)
                    self.assertIn(named, reason)


if __name__ == "__main__":
    unittest.main()
