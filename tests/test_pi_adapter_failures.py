#!/usr/bin/env python3
"""Cover the fail-closed paths of the pi adapter.

The canonical gates never print these responses, so the tests point the
adapter at a temporary gate directory. Each stand-in gate prints one response
shape. The adapter code under test runs unchanged.
"""
import importlib.util
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
ADAPTER = ROOT / "hooks" / "pi_client_gate.py"
GATE_NAME = "stand_in_gate.py"
OVERSIZE_CHARACTERS = 1048577
DENY_EXIT = 2


def load_adapter():
    """Return a fresh adapter module loaded from the hooks directory."""
    spec = importlib.util.spec_from_file_location("pi_client_gate_failures", ADAPTER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def gate_source(stdout: str, exit_code: int = 0, stderr: str = "") -> str:
    """Return the source of a stand-in gate that prints fixed output."""
    return textwrap.dedent(f"""\
        import sys
        sys.stdin.read()
        sys.stdout.write({stdout!r})
        sys.stderr.write({stderr!r})
        sys.exit({exit_code})
        """)


ALLOW_OUTPUT = '{"hookSpecificOutput": {"permissionDecision": "allow"}}'
DENY_OUTPUT = ('{"hookSpecificOutput": {"permissionDecision": "deny", '
               '"permissionDecisionReason": "stand-in deny"}}')
CONTEXT_OUTPUT = '{"hookSpecificOutput": {"additionalContext": "stand-in context"}}'


class StandInGateTest(unittest.TestCase):
    """Run the adapter against stand-in gates in a temporary directory."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.hooks = Path(temporary.name).resolve()
        self.adapter = load_adapter()
        patcher = mock.patch.object(self.adapter, "HOOKS", self.hooks)
        patcher.start()
        self.addCleanup(patcher.stop)

    def install(self, name: str, source: str) -> None:
        """Write one stand-in gate under the given name."""
        (self.hooks / name).write_text(source, encoding="utf-8")

    def run_stand_in(self, source: str) -> tuple:
        """Install one stand-in gate and return the adapter verdict."""
        self.install(GATE_NAME, source)
        return self.adapter.run_gate(GATE_NAME, "Bash", {}, str(self.hooks))


class RunGateFailureTest(StandInGateTest):
    """A gate response the adapter cannot read fails closed."""

    def test_absent_gate_raises(self):
        with self.assertRaisesRegex(ValueError, "is absent"):
            self.adapter.run_gate("absent_gate.py", "Bash", {}, str(self.hooks))

    def test_oversized_output_raises(self):
        with self.assertRaisesRegex(ValueError, "inspection bound"):
            self.run_stand_in(gate_source("x" * OVERSIZE_CHARACTERS))

    def test_unreadable_output_raises(self):
        with self.assertRaisesRegex(ValueError, "cannot be read"):
            self.run_stand_in(gate_source("not json"))

    def test_non_object_output_raises(self):
        with self.assertRaisesRegex(ValueError, "not an object"):
            self.run_stand_in(gate_source("[1, 2]"))

    def test_silent_failure_denies(self):
        verdict = self.run_stand_in(gate_source("", DENY_EXIT, "stand-in error"))
        self.assertEqual(verdict, ("deny", "stand-in error", ""))


class ReadDecisionFailureTest(StandInGateTest):
    """A gate decision outside the Claude shape fails closed."""

    def test_missing_details_raise(self):
        with self.assertRaisesRegex(ValueError, "cannot be inspected"):
            self.run_stand_in(gate_source('{"decision": "allow"}'))

    def test_explicit_allow_passes(self):
        self.assertEqual(self.run_stand_in(gate_source(ALLOW_OUTPUT)), ("allow", "", ""))

    def test_allow_with_error_exit_raises(self):
        with self.assertRaisesRegex(ValueError, "stand-in error"):
            self.run_stand_in(gate_source(ALLOW_OUTPUT, DENY_EXIT, "stand-in error"))

    def test_unsupported_decision_raises(self):
        with self.assertRaisesRegex(ValueError, "unsupported decision"):
            self.run_stand_in(gate_source('{"hookSpecificOutput": {}}'))


class SessionFailureTest(StandInGateTest):
    """Each session gate can end the session check with a deny."""

    def install_session(self, adoption: str, branch: str, identity: str) -> tuple:
        """Install the three session gates and return the session verdict."""
        self.install(self.adapter.ADOPTION_GATE, adoption)
        self.install(self.adapter.BRANCH_GATE, branch)
        self.install(self.adapter.IDENTITY_GATE, identity)
        return self.adapter.inspect_session(str(self.hooks))

    def test_adoption_deny_ends_session(self):
        verdict = self.install_session(gate_source(DENY_OUTPUT), gate_source(""),
                                       gate_source(""))
        self.assertEqual(verdict, ("deny", "stand-in deny", "", ""))

    def test_branch_deny_ends_session(self):
        verdict = self.install_session(gate_source(""), gate_source(DENY_OUTPUT),
                                       gate_source(""))
        self.assertEqual(verdict, ("deny", "stand-in deny", "", ""))

    def test_branch_context_denies_session(self):
        verdict = self.install_session(gate_source(""), gate_source(CONTEXT_OUTPUT),
                                       gate_source(""))
        self.assertEqual(verdict[0], "deny")
        self.assertIn("branch preflight failed", verdict[1])
        self.assertEqual(verdict[2], "stand-in context")

    def test_identity_deny_ends_session(self):
        verdict = self.install_session(gate_source(""), gate_source(""),
                                       gate_source(DENY_OUTPUT))
        self.assertEqual(verdict, ("deny", "stand-in deny", "", ""))


if __name__ == "__main__":
    unittest.main()
