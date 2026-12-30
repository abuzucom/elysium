#!/usr/bin/env python3
"""A tracked .py fixture that cannot compile leaves the Pi broker pin working."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.test_pi_broker_snapshot import copy_gate_closure, make_session, run_git

TIMEOUT_SECONDS = 120
FIXTURE_PATH = Path("cases") / "piece" / "input.py"
# The first line is indented, so Python rejects the module.
FRAGMENT = "    ratio = completed / count\n    return round(ratio * 100)\n"


class FixtureModuleTest(unittest.TestCase):
    """Pin and decide succeed beside a tracked fragment outside the gate paths."""

    @classmethod
    def setUpClass(cls):
        cls.gate_directory = tempfile.TemporaryDirectory()
        cls.gate_root = Path(cls.gate_directory.name).resolve()
        copy_gate_closure(cls.gate_root)
        fixture = cls.gate_root / FIXTURE_PATH
        fixture.parent.mkdir(parents=True)
        fixture.write_text(FRAGMENT, encoding="utf-8")
        run_git(cls.gate_root, "add", "-A")
        run_git(cls.gate_root, "commit", "-q", "-m", "test: add fragment fixture")

    @classmethod
    def tearDownClass(cls):
        cls.gate_directory.cleanup()

    def setUp(self):
        state = tempfile.TemporaryDirectory()
        self.addCleanup(state.cleanup)
        self.state = Path(state.name).resolve()
        session = tempfile.TemporaryDirectory()
        self.addCleanup(session.cleanup)
        self.session = make_session(Path(session.name).resolve())

    def answer(self, command: str, request: dict = None) -> dict:
        """Return the JSON answer of one broker command run from the gate root."""
        environment = dict(os.environ)
        environment["PI_BROKER_STATE"] = str(self.state)
        result = subprocess.run(
            [sys.executable, str(self.gate_root / "broker" / "pi_broker.py"), command],
            input=json.dumps(request) if request is not None else "",
            capture_output=True, text=True, encoding="utf-8", timeout=TIMEOUT_SECONDS,
            env=environment, cwd=str(self.gate_root), check=False)
        return json.loads(result.stdout)

    def test_fragment_fixture_pins(self):
        pinned = self.answer("pin")
        self.assertIn("commit", pinned, pinned)
        snapshot = self.state / "snapshot" / pinned["commit"]
        self.assertFalse((snapshot / FIXTURE_PATH).exists())

    def test_fragment_fixture_decides(self):
        self.answer("pin")
        decision = self.answer("decide", {"tool": "bash", "arguments": {"command": "echo hi"},
                                          "cwd": str(self.session)})
        self.assertEqual(decision["decision"], "allow", decision)


if __name__ == "__main__":
    unittest.main()
