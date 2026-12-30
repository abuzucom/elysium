#!/usr/bin/env python3
"""The gate-adoption hook applies its check to skill-injected shell commands.

Claude Code sends a skill's injected command to PreSkillShellCommand hooks
and never to PreToolUse. enforce_gate_adoption.py reads only tool_name and
tool_input, never the event name. An incomplete gate set must therefore
block a skill command exactly as it blocks a tool call.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

try:
    from tests import test_enforce_gate_adoption as adoption_tests
    from tests import test_skill_shell_gate as skill_tests
except ImportError:
    import test_enforce_gate_adoption as adoption_tests
    import test_skill_shell_gate as skill_tests

REJECTING_CHECKER = "import sys\nsys.exit(1)\n"
REJECTION_REASON = "gate-adoption checker rejected"


def run_adoption_gate(payload: dict, root: Path) -> subprocess.CompletedProcess:
    """Run the checked-in gate-adoption hook against `root` as a fresh process."""
    environment = dict(os.environ)
    environment["TEST_HOOKS_DIR"] = str(adoption_tests.HOOK_PATH.parent)
    environment["TEST_POLICY_ROOT"] = str(root)
    return subprocess.run(
        [sys.executable, "-c", adoption_tests.PROCESS_RUNNER, "--client", "claude"],
        cwd=adoption_tests.REPOSITORY_ROOT,
        env=environment,
        input=json.dumps(payload),
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        check=False,
    )


class SkillGateAdoptionTest(unittest.TestCase):
    """An incomplete gate set blocks skill commands like tool calls."""

    def test_skill_command_incomplete_set_denies(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            checker = root / "scripts" / "check_gate_adoption.py"
            checker.parent.mkdir()
            checker.write_text(REJECTING_CHECKER, encoding="utf-8")
            result = run_adoption_gate(skill_tests.skill_payload("git status"), root)
        self.assertEqual(result.returncode, skill_tests.BLOCKING_EXIT_CODE, result.stderr)
        self.assertIn(REJECTION_REASON, result.stderr)

    def test_skill_command_complete_set_allows(self) -> None:
        result = run_adoption_gate(skill_tests.skill_payload("git status"),
                                   adoption_tests.REPOSITORY_ROOT)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
