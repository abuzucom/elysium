#!/usr/bin/env python3
"""Trace the fail-closed boundaries of the native gate in process."""
import importlib.util
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
HOOKS = ROOT / "hooks"
sys.path.insert(0, str(HOOKS))
ALLOW = '{"hookSpecificOutput": {"permissionDecision": "allow"}}'
ASK = '{"hookSpecificOutput": {"permissionDecision": "ask"}}'
DENY = '{"hookSpecificOutput": {"permissionDecision": "deny"}}'
DENY_EXIT = 2


def load_gate():
    """Return a fresh native gate module loaded from the hooks directory."""
    spec = importlib.util.spec_from_file_location("native_gate_boundaries", HOOKS / "native_client_gate.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class VerdictBoundaryTest(unittest.TestCase):
    """Child gate responses outside the canonical contract fail."""

    def setUp(self):
        self.gate = load_gate()

    def test_supported_verdicts_read(self):
        self.assertEqual(self.gate.read_verdict(b"", 0), ("allow", ""))
        self.assertEqual(self.gate.read_verdict(ALLOW.encode(), 0), ("allow", ""))
        self.assertEqual(self.gate.read_verdict(ASK.encode(), 0)[0], "ask")
        self.assertEqual(self.gate.read_verdict(DENY.encode(), DENY_EXIT)[0], "deny")

    def test_unsupported_verdicts_raise(self):
        cases = ((b"", DENY_EXIT), (b"[]", 0), (b"{}", 0),
                 (b'{"hookSpecificOutput": {"permissionDecision": "unknown"}}', 0),
                 (ALLOW.encode(), DENY_EXIT), (ASK.encode(), DENY_EXIT))
        for raw, returncode in cases:
            with self.subTest(raw=raw, returncode=returncode):
                with self.assertRaises(ValueError):
                    self.gate.read_verdict(raw, returncode)

    def test_unreadable_json_raises(self):
        with self.assertRaises(ValueError):
            self.gate.read_verdict(b"not json", 0)


class ChildGateTest(unittest.TestCase):
    """A child gate that is absent, too large, or too slow fails."""

    def setUp(self):
        self.gate = load_gate()
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.hooks = Path(temporary.name).resolve()
        patcher = mock.patch.object(self.gate, "HOOKS", self.hooks)
        patcher.start()
        self.addCleanup(patcher.stop)

    def install(self, source: str) -> str:
        """Write one stand-in gate and return its name."""
        (self.hooks / "stand_in.py").write_text(source, encoding="utf-8")
        return "stand_in.py"

    def test_absent_gate_raises(self):
        with self.assertRaisesRegex(ValueError, "absent"):
            self.gate.run_gate("absent.py", "Bash", {}, str(self.hooks))

    def test_oversized_response_raises(self):
        name = self.install("print('x' * 1048577)")
        with self.assertRaisesRegex(ValueError, "inspection bound"):
            self.gate.run_gate(name, "Bash", {}, str(self.hooks))

    def test_slow_gate_times_out(self):
        name = self.install("import time\ntime.sleep(5)\n")
        with mock.patch.object(self.gate, "CHECK_TIMEOUT_SECONDS", 0.2):
            with self.assertRaises(subprocess.TimeoutExpired):
                self.gate.run_gate(name, "Bash", {}, str(self.hooks))

    def test_ask_is_recorded(self):
        name = self.install(f"print({ASK!r})")
        asks = []
        self.gate.require_gate(name, "Bash", {}, str(self.hooks), asks)
        self.assertEqual(len(asks), 1)


class ShapeBoundaryTest(unittest.TestCase):
    """Shapes the gate cannot inspect raise before any child gate runs."""

    def setUp(self):
        self.gate = load_gate()

    def test_file_without_destination_raises(self):
        with self.assertRaisesRegex(ValueError, "destination"):
            self.gate.inspect_file("Write", {}, str(ROOT), [])

    def test_native_content_fields_map(self):
        asks = []
        self.gate.inspect_file("Edit", {"TargetFile": str(ROOT / "native-fixture.txt"),
                                        "Content": "text", "ReplacementContent": "text"},
                               str(ROOT), asks)
        self.assertEqual(asks, [])

    def test_search_defaults_to_directory(self):
        asks = []
        self.gate.inspect_file("Grep", {"pattern": "x"}, str(ROOT), asks)
        self.assertEqual(asks, [])

    def test_mcp_names_skip_native_gate(self):
        for name in ("mcp__github__x", "mcp_github_x", "call_mcp_tool"):
            with self.subTest(name=name):
                self.assertTrue(self.gate.is_mcp_tool(name))
        self.assertFalse(self.gate.is_mcp_tool("Bash"))

    def test_reason_is_printable_and_bounded(self):
        reason = self.gate.bounded_reason("line one\nline\x07two" + "x" * 600)
        self.assertNotIn("\n", reason)
        self.assertNotIn("\x07", reason)
        self.assertEqual(len(reason), self.gate.MAX_REASON_CHARACTERS)


if __name__ == "__main__":
    unittest.main()
