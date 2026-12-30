"""Fail every verdict helper when its gate exits 1 and prints nothing.

Each case points one helper from another test module at a gate file that
exits 1 in silence. A helper that reads the reply as a pass hides a crashed
gate from every test in that module.
"""
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from tests import gate_corpus
from tests import test_block_destructive_bash as bash_gate
from tests import test_block_destructive_cmd as cmd_gate
from tests import test_block_destructive_powershell as powershell_gate
from tests import test_conflict_preview_parity as conflict_parity
from tests import test_gate_bypass_regressions as bypass
from tests import test_hook_logic as hook_logic
from tests import test_hook_preempted_paths as preempted
from tests import test_identity_alias_scope as alias_scope
from tests import test_identity_config_edges as config_edges
from tests import test_identity_include_sources as include_sources
from tests import test_identity_key_case as key_case
from tests import test_identity_override_edges as override_edges
from tests import test_identity_override_sources as override_sources
from tests import test_identity_rewrite_gate as rewrite_gate
from tests import test_pi_gate_path_protection as pi_gate
from tests import test_pi_settings_path_protection as pi_settings
from tests import test_pipe_gate_list_operators as pipe_gate
from tests import test_plan_mode_git_parity as plan_mode
from tests import test_program_lookup_gate as program_lookup
from tests import test_staged_gate_edits as staged

COMMAND = "ls"
FAILURE_TEXT = "exit code 1"
# test_hook_preempted_paths.py fixes this file name below its HOOKS directory.
GATE_FILE_NAME = "block_destructive_cmd.py"
SILENT_CRASH = """import sys


def main():
    return 1


if __name__ == "__main__":
    sys.exit(main())
"""
IDENTITY_MODULES = (alias_scope, config_edges, key_case, override_edges, rewrite_gate)
IDENTITY_MODULES_WITH_CWD = (include_sources, override_sources)


class VerdictHelperFailureTest(unittest.TestCase):
    """A silent gate crash fails each helper that reads a verdict."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.gate = self.root / GATE_FILE_NAME
        self.gate.write_text(SILENT_CRASH, encoding="utf-8")

    def assert_crash_fails(self, label: str, helper, *arguments) -> None:
        """Require `helper` to fail with the exit code of the crashed gate."""
        with self.subTest(helper=label):
            with self.assertRaisesRegex(AssertionError, FAILURE_TEXT):
                helper(*arguments)

    def start_worker(self):
        """Return a worker for the crashed gate and close it after the test."""
        worker = gate_corpus.HookWorker(self.gate)
        self.addCleanup(worker.close)
        return worker

    def test_identity_helpers_fail(self):
        worker = self.start_worker()
        for module in IDENTITY_MODULES + IDENTITY_MODULES_WITH_CWD:
            arguments = [self.gate, "Bash", COMMAND]
            if module in IDENTITY_MODULES_WITH_CWD:
                arguments.append(str(self.root))
            with mock.patch.dict(module._HOOK_WORKERS, {self.gate: worker}):
                self.assert_crash_fails(module.__name__, module.decide_command, *arguments)

    def test_shell_suite_helpers_fail(self):
        worker = self.start_worker()
        for module in (bash_gate, powershell_gate):
            with mock.patch.object(module, "_HOOK_WORKER", worker):
                self.assert_crash_fails(module.__name__, module.run_hook, COMMAND)
        with mock.patch.dict(pipe_gate._WORKERS, {"block_destructive_bash.py": worker}):
            self.assert_crash_fails(pipe_gate.__name__, pipe_gate.run_bash, COMMAND)
        with mock.patch.dict(bypass._WORKERS, {self.gate: worker}):
            self.assert_crash_fails(
                bypass.__name__, bypass.shell_verdict, self.gate, "Bash", COMMAND)

    def test_gate_argument_helpers_fail(self):
        fixture = SimpleNamespace(repository=self.root)
        self.assert_crash_fails("conflict parity",
                                conflict_parity.ConflictPreviewParityTest.decision,
                                fixture, "Bash", self.gate, COMMAND)
        self.assert_crash_fails("hook logic", hook_logic.run_gate,
                                str(self.gate), "Bash", COMMAND)
        self.assert_crash_fails("plan mode", plan_mode.run_with_environment, self.gate,
                                "Bash", COMMAND, "default", str(self.root), dict(os.environ))
        self.assert_crash_fails("program lookup", program_lookup.run_hook,
                                self.gate, "Bash", COMMAND)

    def test_fixed_gate_helpers_fail(self):
        fixture = SimpleNamespace(root=self.root)
        cases = (
            (bash_gate, "HOOK_PATH", bash_gate.run_hook_in, (COMMAND, str(self.root))),
            (cmd_gate, "HOOK_PATH", cmd_gate.permission_decision, (COMMAND,)),
            (pi_gate, "BASH_HOOK", pi_gate.bash_verdict, (COMMAND,)),
            (pi_gate, "CONSENT_HOOK", pi_gate.FileToolGateTest.decision,
             (fixture, "example.py")),
            (pi_settings, "BASH_HOOK", pi_settings.bash_verdict, (COMMAND,)),
            (bypass, "CONSENT_HOOK", bypass.PolicyEditConsentTest.decision,
             (fixture, "example.py")),
            (staged, "BASH_GATE", staged.run_shell_gate, (COMMAND, self.root)),
        )
        for module, constant, helper, arguments in cases:
            with mock.patch.object(module, constant, self.gate):
                self.assert_crash_fails(
                    f"{module.__name__}.{helper.__name__}", helper, *arguments)
        with mock.patch.object(preempted, "HOOKS", self.root):
            self.assert_crash_fails(preempted.__name__, preempted.cmd_decision, COMMAND)


if __name__ == "__main__":
    unittest.main()
