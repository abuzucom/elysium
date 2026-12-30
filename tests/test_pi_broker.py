#!/usr/bin/env python3
"""Cover the policy broker that decides pi tool calls.

The broker pins a snapshot of the gate root and records every decision in an
append-only log. It grants no consent. An ask stays an ask. The tests run the
broker as a command and read its answer.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

try:
    from tests.test_pi_broker_snapshot import copy_gate_closure
except ImportError:
    from test_pi_broker_snapshot import copy_gate_closure

ROOT = Path(__file__).resolve().parent.parent
COMMIT_LENGTH = 40
BROKER = ROOT / "broker" / "pi_broker.py"
ADAPTER = ROOT / "hooks" / "pi_client_gate.py"
TIMEOUT_SECONDS = 120


def run_broker(state: Path, command: str, request: dict = None,
               broker: Path = BROKER) -> dict:
    """Run one broker command and return its answer."""
    environment = dict(os.environ)
    environment["PI_BROKER_STATE"] = str(state)
    payload = json.dumps(request) if request is not None else ""
    result = subprocess.run(
        [sys.executable, str(broker), command], input=payload,
        capture_output=True, text=True, encoding="utf-8", timeout=TIMEOUT_SECONDS,
        env=environment, cwd=str(broker.parents[1]), check=False)
    return json.loads(result.stdout)


class BrokerStateTest(unittest.TestCase):
    """The broker answers from the state directory it was given."""

    @classmethod
    def setUpClass(cls):
        # A committed copy of the gate root keeps pin independent of
        # uncommitted edits in this checkout.
        cls.gate_directory = tempfile.TemporaryDirectory()
        gate_root = Path(cls.gate_directory.name).resolve()
        copy_gate_closure(gate_root)
        cls.gate_broker = gate_root / "broker" / "pi_broker.py"

    @classmethod
    def tearDownClass(cls):
        cls.gate_directory.cleanup()

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.state = Path(temporary.name).resolve()
        # The fixture keeps its own Git context in a private temporary
        # directory, so the branch preflight reads the fixture branch and
        # concurrent shards never share a path inside the checkout.
        self.repository = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.repository, True)
        for arguments in (["init", "-q", "-b", "main"],
                          ["config", "user.name", "Test User"],
                          ["config", "user.email", "test@example.com"]):
            subprocess.run(["git", *arguments], cwd=str(self.repository),
                           check=True, capture_output=True)
        (self.repository / "README.md").write_text("# Fixture\n", encoding="utf-8")
        subprocess.run(["git", "add", "README.md"], cwd=str(self.repository),
                       check=True, capture_output=True)
        subprocess.run(["git", "commit", "-q", "-m", "feat: add fixture"],
                       cwd=str(self.repository), check=True, capture_output=True)
        subprocess.run(["git", "checkout", "-q", "-b", "feat/broker-test"],
                       cwd=str(self.repository), check=True, capture_output=True)
        tests = self.repository / "tests"
        tests.mkdir()
        (tests / "test_fixture.py").write_text("def test_one():\n    pass\n", encoding="utf-8")

    def pin(self) -> dict:
        """Record the current digests in the state directory."""
        return run_broker(self.state, "pin", broker=self.gate_broker)

    def decide(self, request: dict) -> dict:
        """Answer one request through the broker."""
        return run_broker(self.state, "decide", request, broker=self.gate_broker)

    def test_pin_records_the_decision_path(self):
        answer = self.pin()
        self.assertGreater(answer["pinned"], 0)
        self.assertEqual(len(answer["commit"]), COMMIT_LENGTH)
        status = run_broker(self.state, "status", broker=self.gate_broker)
        self.assertTrue(status["pinned"])
        self.assertEqual(status["pin_failure"], "")

    def test_decision_without_a_pin_denies(self):
        answer = self.decide({
            "tool": "bash", "arguments": {"command": "echo hello"},
            "cwd": str(self.repository)})
        self.assertEqual(answer["decision"], "deny")
        self.assertIn("pin", answer["reason"])

    def test_ordinary_command_allowed_and_recorded(self):
        self.pin()
        answer = self.decide({
            "tool": "bash", "arguments": {"command": "echo hello"},
            "cwd": str(self.repository)})
        self.assertEqual(answer["decision"], "allow")
        status = run_broker(self.state, "status", broker=self.gate_broker)
        self.assertEqual(status["records"], 1)

    def test_destructive_command_denied_and_recorded(self):
        self.pin()
        answer = self.decide({
            "tool": "bash", "arguments": {"command": "rm -rf /"},
            "cwd": str(self.repository)})
        self.assertEqual(answer["decision"], "deny")
        status = run_broker(self.state, "status", broker=self.gate_broker)
        self.assertEqual(status["records"], 1)

    def test_unknown_tool_is_denied(self):
        self.pin()
        answer = self.decide({
            "tool": "web_search", "arguments": {"query": "anything"},
            "cwd": str(self.repository)})
        self.assertEqual(answer["decision"], "deny")

    def test_malformed_request_is_denied(self):
        self.pin()
        answer = self.decide({"tool": "bash", "cwd": str(self.repository)})
        self.assertEqual(answer["decision"], "deny")

    def test_the_log_links_every_record(self):
        self.pin()
        self.decide({"tool": "bash", "arguments": {"command": "echo one"},
                     "cwd": str(self.repository)})
        self.decide({"tool": "bash", "arguments": {"command": "echo two"},
                     "cwd": str(self.repository)})
        lines = [json.loads(line) for line in
                 (self.state / "decisions.jsonl").read_text(encoding="utf-8").splitlines()
                 if line.strip()]
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[0]["previous"], "")
        self.assertEqual(lines[1]["previous"], lines[0]["digest"])

    def test_state_directory_outside_repository(self):
        # A private home keeps the broker away from the operator's real state.
        home_directory = tempfile.TemporaryDirectory()
        self.addCleanup(home_directory.cleanup)
        home = Path(home_directory.name).resolve()
        environment = dict(os.environ)
        for name in ("PI_BROKER_STATE", "XDG_STATE_HOME", "LOCALAPPDATA"):
            environment.pop(name, None)
        environment["HOME"] = str(home)
        environment["USERPROFILE"] = str(home)
        result = subprocess.run(
            [sys.executable, str(BROKER), "status"], capture_output=True,
            text=True, encoding="utf-8", timeout=TIMEOUT_SECONDS,
            env=environment, cwd=str(ROOT), check=False)
        state = Path(json.loads(result.stdout)["state"]).resolve()
        self.assertTrue(state.is_relative_to(home), state)
        self.assertFalse(state.is_relative_to(ROOT), state)

    def test_the_state_directory_is_private(self):
        if os.name == "nt":
            self.skipTest("the mode bits do not apply on this platform")
        self.pin()
        mode = (self.state).stat().st_mode & 0o777
        self.assertEqual(mode, 0o700)

    def test_truncated_log_breaks_chain(self):
        self.pin()
        self.decide({"tool": "bash", "arguments": {"command": "echo one"},
                     "cwd": str(self.repository)})
        self.decide({"tool": "bash", "arguments": {"command": "echo two"},
                     "cwd": str(self.repository)})
        log = self.state / "decisions.jsonl"
        lines = log.read_text(encoding="utf-8").splitlines()
        log.write_text(lines[1] + "\n", encoding="utf-8")
        answer = self.decide({"tool": "bash", "arguments": {"command": "echo three"},
                              "cwd": str(self.repository)})
        self.assertEqual(answer["decision"], "deny")
        self.assertIn("chain", answer["reason"])


class ChangedGateTest(unittest.TestCase):
    """A snapshot gate that changed after the pin loses the decision."""

    @classmethod
    def setUpClass(cls):
        # Each test edits only its own pinned snapshot in its own state
        # directory, so one copied gate root serves the whole class.
        cls.tree_directory = tempfile.TemporaryDirectory()
        cls.tree = Path(cls.tree_directory.name).resolve()
        copy_gate_closure(cls.tree)

    @classmethod
    def tearDownClass(cls):
        cls.tree_directory.cleanup()

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.state = Path(temporary.name).resolve()

    def snapshot_hooks(self, pinned: dict) -> Path:
        """Return the hooks directory of the pinned snapshot."""
        return self.state / "snapshot" / pinned["commit"] / "hooks"

    def run_broker(self, command: str, request: dict = None) -> dict:
        """Run the copied broker and return its answer."""
        environment = dict(os.environ)
        environment["PI_BROKER_STATE"] = str(self.state)
        payload = json.dumps(request) if request is not None else ""
        result = subprocess.run(
            [sys.executable, str(self.tree / "broker" / "pi_broker.py"), command],
            input=payload, capture_output=True, text=True, encoding="utf-8",
            timeout=TIMEOUT_SECONDS, env=environment, cwd=str(self.tree), check=False)
        return json.loads(result.stdout)

    def test_changed_gate_denies_call(self):
        pinned = self.run_broker("pin")
        gate = self.snapshot_hooks(pinned) / "_gate_core.py"
        gate.write_text(gate.read_text(encoding="utf-8") + "\n# changed\n", encoding="utf-8")
        answer = self.run_broker("decide", {
            "tool": "bash", "arguments": {"command": "echo hello"},
            "cwd": str(self.tree)})
        self.assertEqual(answer["decision"], "deny")
        self.assertIn("changed after the pin", answer["reason"])

    def test_new_gate_denies_call(self):
        pinned = self.run_broker("pin")
        (self.snapshot_hooks(pinned) / "extra_gate.py").write_text("print('x')\n",
                                                                  encoding="utf-8")
        answer = self.run_broker("decide", {
            "tool": "bash", "arguments": {"command": "echo hello"},
            "cwd": str(self.tree)})
        self.assertEqual(answer["decision"], "deny")
        self.assertIn("changed after the pin", answer["reason"])


if __name__ == "__main__":
    unittest.main()
