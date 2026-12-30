#!/usr/bin/env python3
"""The native gate keeps every call inside one shared deadline."""
import importlib.util
import io
import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
HOOKS = ROOT / "hooks"
sys.path.insert(0, str(HOOKS))
SLOW_GATE = "import time\ntime.sleep(5)\n"
NEAR_BUDGET_SECONDS = 0.3


def load_gate():
    """Return a fresh native gate module loaded from the hooks directory."""
    spec = importlib.util.spec_from_file_location("native_gate_deadline", HOOKS / "native_client_gate.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class DeadlineTest(unittest.TestCase):
    """A spent or short budget stops the child gates."""

    def setUp(self):
        self.gate = load_gate()
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.hooks = Path(temporary.name).resolve()
        patcher = mock.patch.object(self.gate, "HOOKS", self.hooks)
        patcher.start()
        self.addCleanup(patcher.stop)
        (self.hooks / "slow.py").write_text(SLOW_GATE, encoding="utf-8")

    def test_spent_deadline_starts_nothing(self):
        with mock.patch.object(self.gate.subprocess, "run") as started:
            with self.assertRaisesRegex(ValueError, "ran out of time"):
                self.gate.run_gate("slow.py", "Bash", {}, str(self.hooks),
                                   deadline=time.monotonic() - 1)
        started.assert_not_called()

    def test_near_deadline_shortens_timeout(self):
        begin = time.monotonic()
        with self.assertRaises(subprocess.TimeoutExpired):
            self.gate.run_gate("slow.py", "Bash", {}, str(self.hooks),
                               deadline=begin + NEAR_BUDGET_SECONDS)
        self.assertLess(time.monotonic() - begin, self.gate.CHECK_TIMEOUT_SECONDS)

    def test_main_uses_shared_budget(self):
        payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": "echo one"},
                              "cwd": str(ROOT)}).encode("utf-8")
        stdin = io.TextIOWrapper(io.BytesIO(payload), encoding="utf-8")
        output = io.StringIO()
        with mock.patch.object(self.gate, "CALL_DEADLINE_SECONDS", 0), \
                mock.patch.object(sys, "argv", ["native_client_gate.py", "--client", "gemini"]), \
                mock.patch.object(sys, "stdin", stdin), \
                mock.patch("sys.stdout", output):
            code = self.gate.main()
        self.assertEqual(code, 0)
        verdict = json.loads(output.getvalue())
        self.assertEqual(verdict["decision"], "deny")
        self.assertIn("ran out of time", verdict["reason"])


if __name__ == "__main__":
    unittest.main()
