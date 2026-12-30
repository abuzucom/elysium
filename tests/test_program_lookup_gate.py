#!/usr/bin/env python3
"""A PATH or PATHEXT change voids the gate-file reader exemption.

The shell gates run as subprocesses from their checked-in paths.
"""
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

from tests import gate_corpus
from tests.test_staged_gate_edits import (GATE_TIMEOUT_SECONDS, INHERITED_GIT_CONFIG_PREFIX,
                                          REPOSITORY_ROOT, load_core)

HOOKS = REPOSITORY_ROOT / "hooks"
BASH_GATE = HOOKS / "block_destructive_bash.py"
CMD_GATE = HOOKS / "block_destructive_cmd.py"
POWERSHELL_GATE = HOOKS / "block_destructive_powershell.py"
GATE_FILE = "hooks/_gate_core.py"
SYSTEM_CAT = Path("/usr/bin/cat")


def run_hook(gate: Path, tool: str, command: str, mode: str = "default") -> tuple:
    """Return one shell gate's (decision, reason) for a command at the root."""
    payload = {"hook_event_name": "PreToolUse", "tool_name": tool,
               "permission_mode": mode, "cwd": str(REPOSITORY_ROOT),
               "tool_input": {"command": command}}
    environment = {key: value for key, value in os.environ.items()
                   if not key.startswith(INHERITED_GIT_CONFIG_PREFIX)}
    result = subprocess.run([sys.executable, str(gate)], input=json.dumps(payload),
                            capture_output=True, text=True, cwd=REPOSITORY_ROOT,
                            env=environment, timeout=GATE_TIMEOUT_SECONDS, check=False)
    details = gate_corpus.read_process_output(gate, result)
    if details is None:
        return "", ""
    return details["permissionDecision"], details["permissionDecisionReason"]


class LookupAssignmentTest(unittest.TestCase):
    """A leading PATH or PATHEXT assignment voids the reader exemption."""

    def test_path_prefix_reader_denies(self) -> None:
        for command in (f"PATH=/tmp/x cat {GATE_FILE}",
                        f"PATHEXT=.X cat {GATE_FILE}",
                        f"path=/tmp/x cat {GATE_FILE}"):
            with self.subTest(command=command):
                self.assertEqual(run_hook(BASH_GATE, "Bash", command)[0], "deny")

    @unittest.skipUnless(SYSTEM_CAT.is_file(), "the host has no /usr/bin/cat")
    def test_plain_reader_still_passes(self) -> None:
        self.assertEqual(run_hook(BASH_GATE, "Bash", f"cat {GATE_FILE}"), ("", ""))

    def test_core_assignment_voids_reader(self) -> None:
        core = load_core()
        for name in ("PATH", "Path", "PATHEXT"):
            with self.subTest(name=name):
                decision, _reason = core.protected_write_verdict(
                    "cat", [GATE_FILE], [], str(REPOSITORY_ROOT),
                    assignments=[(name, "/tmp/x")])
                self.assertEqual(decision, "deny")

    def test_lookup_names_matched(self) -> None:
        core = load_core()
        for name in ("PATH", "path", "PATHEXT", "PathExt"):
            with self.subTest(name=name):
                self.assertTrue(core.alters_program_lookup(name))
        self.assertFalse(core.alters_program_lookup("PAGER_PATH"))


class LookupExportTest(unittest.TestCase):
    """A persistent PATH or PATHEXT change never passes a shell gate."""

    def test_bash_exports_ask(self) -> None:
        for command in ("export PATH=/tmp/x", "declare -x PATHEXT=.X"):
            with self.subTest(command=command):
                self.assertEqual(run_hook(BASH_GATE, "Bash", command)[0], "ask")

    def test_bash_plan_mode_denies(self) -> None:
        self.assertEqual(run_hook(BASH_GATE, "Bash", "export PATH=/tmp/x", "plan")[0],
                         "deny")

    def test_cmd_set_asks(self) -> None:
        for command in ("set PATH=C:\\x", "set PATHEXT=.X"):
            with self.subTest(command=command):
                self.assertEqual(run_hook(CMD_GATE, "Cmd", command)[0], "ask")

    def test_env_drive_set_asks(self) -> None:
        for command in ("Set-Item Env:PATH C:\\x", "Set-Item Env:PATHEXT .X"):
            with self.subTest(command=command):
                decision, reason = run_hook(POWERSHELL_GATE, "PowerShell", command)
                self.assertEqual(decision, "ask", reason)

    def test_env_variable_assignment_denies(self) -> None:
        decision, _reason = run_hook(POWERSHELL_GATE, "PowerShell", "$env:PATH = 'C:\\x'")
        self.assertEqual(decision, "deny")


if __name__ == "__main__":
    unittest.main()
