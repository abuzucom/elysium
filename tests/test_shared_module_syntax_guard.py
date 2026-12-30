#!/usr/bin/env python3
"""Test that a shared hook module with a syntax error fails closed.

A merge can write conflict markers into hooks/_gate_core.py. Importing it
then raises SyntaxError, not ImportError. Claude Code treats exit code 1 as a
non-blocking error, so an unguarded SyntaxError lets the tool call through.
"""
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
HOOKS_DIRECTORY = REPOSITORY_ROOT / "hooks"
BLOCKING_EXIT_CODE = 2
CONFLICT_BLOCK = "<<<<<<< HEAD\nVALUE = 1\n=======\nVALUE = 2\n>>>>>>> incoming\n"
GUARDED_HOOKS = (
    "block_destructive_bash.py",
    "block_destructive_cmd.py",
    "block_destructive_powershell.py",
    "block_infrastructure_access.py",
    "enforce_anti_delegation.py",
    "enforce_branch_name.py",
    "enforce_gate_adoption.py",
    "enforce_git_identity.py",
    "require_consent.py",
)
PAYLOAD = {"tool_name": "Bash", "tool_input": {"command": "git status"},
           "permission_mode": "default", "hook_event_name": "PreToolUse"}


class SharedModuleSyntaxGuardTest(unittest.TestCase):
    """Every guarded hook exits 2 when its shared core will not parse."""

    def make_broken_hooks(self) -> Path:
        """Return a scratch copy of hooks/ whose shared core holds markers."""
        scratch = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, scratch, True)
        copy = scratch / "hooks"
        shutil.copytree(HOOKS_DIRECTORY, copy)
        core = copy / "_gate_core.py"
        core.write_text(CONFLICT_BLOCK + core.read_text(encoding="utf-8"), encoding="utf-8")
        return copy

    def test_broken_core_fails_closed(self) -> None:
        hooks = self.make_broken_hooks()
        for name in GUARDED_HOOKS:
            with self.subTest(hook=name):
                result = subprocess.run(
                    [sys.executable, str(hooks / name), "--client", "claude"],
                    cwd=hooks.parent, input=json.dumps(PAYLOAD), text=True,
                    capture_output=True, check=False)
                self.assertEqual(result.returncode, BLOCKING_EXIT_CODE, result.stderr)
                self.assertNotIn("Traceback", result.stderr)


if __name__ == "__main__":
    unittest.main()
