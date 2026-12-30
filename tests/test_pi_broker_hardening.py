#!/usr/bin/env python3
"""Cover broker audit locking and state protection."""
import concurrent.futures
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

try:
    from tests.test_pi_broker_snapshot import copy_gate_closure
except ImportError:
    from test_pi_broker_snapshot import copy_gate_closure

ROOT = Path(__file__).resolve().parent.parent
BROKER = ROOT / "broker" / "pi_broker.py"
TIMEOUT_SECONDS = 120
PARALLEL_DECISIONS = 8


def load_broker():
    """Return a fresh broker module loaded from its file."""
    spec = importlib.util.spec_from_file_location("pi_broker_under_test", BROKER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run_git(repository: Path, *arguments: str) -> None:
    """Run one real git command in a throwaway repository."""
    subprocess.run(["git", *arguments], cwd=repository, check=True, capture_output=True)


class BrokerFixture(unittest.TestCase):
    """Give each test a state directory and a repository with one test file."""

    @classmethod
    def setUpClass(cls):
        # A committed copy of the gate root keeps pin independent of
        # uncommitted edits in this checkout.
        cls.gate_directory = tempfile.TemporaryDirectory()
        cls.gate_root = Path(cls.gate_directory.name).resolve()
        copy_gate_closure(cls.gate_root)

    @classmethod
    def tearDownClass(cls):
        cls.gate_directory.cleanup()

    def setUp(self):
        state = tempfile.TemporaryDirectory()
        self.addCleanup(state.cleanup)
        self.state = Path(state.name).resolve()
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.repository = Path(workspace.name).resolve()
        run_git(self.repository, "init", "-q", "-b", "main")
        run_git(self.repository, "config", "user.name", "Test User")
        run_git(self.repository, "config", "user.email", "test@example.com")
        (self.repository / "tests").mkdir()
        (self.repository / "tests" / "test_fixture.py").write_text(
            "def test_one():\n    pass\n", encoding="utf-8")
        run_git(self.repository, "add", "-A")
        run_git(self.repository, "commit", "-q", "-m", "test: add fixture")
        run_git(self.repository, "checkout", "-q", "-b", "feat/broker-hardening")
        self.ask_request = {"tool": "write",
                            "arguments": {"path": "tests/test_fixture.py",
                                          "content": "changed\n"},
                            "cwd": str(self.repository)}

    def run_broker(self, command: str, request: dict = None) -> dict:
        """Run one broker command from the gate root copy and return its answer."""
        environment = dict(os.environ)
        environment["PI_BROKER_STATE"] = str(self.state)
        payload = json.dumps(request) if request is not None else ""
        result = subprocess.run(
            [sys.executable, str(self.gate_root / "broker" / "pi_broker.py"), command],
            input=payload, capture_output=True, text=True, encoding="utf-8",
            timeout=TIMEOUT_SECONDS, env=environment, cwd=str(self.gate_root), check=False)
        return json.loads(result.stdout)


class AuditLockTest(BrokerFixture):
    """Parallel decisions keep one linear audit chain."""

    def test_parallel_decisions_keep_chain(self):
        self.run_broker("pin")
        request = {"tool": "bash", "arguments": {"command": "echo hi"},
                   "cwd": str(self.repository)}
        with concurrent.futures.ThreadPoolExecutor(PARALLEL_DECISIONS) as pool:
            answers = list(pool.map(lambda _index: self.run_broker("decide", request),
                                    range(PARALLEL_DECISIONS)))
        self.assertEqual([answer["decision"] for answer in answers],
                         ["allow"] * PARALLEL_DECISIONS, answers)
        status = self.run_broker("status")
        self.assertEqual(status["chain_failure"], "")
        self.assertEqual(status["records"], PARALLEL_DECISIONS)


class StateProtectionTest(unittest.TestCase):
    """A state directory the broker cannot restrict stops the broker."""

    @unittest.skipIf(os.name == "nt", "the mode bits do not apply on this platform")
    def test_chmod_failure_fails_closed(self):
        broker = load_broker()
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary) / "state"
            with mock.patch.object(broker.os, "chmod", side_effect=OSError("refused")):
                with self.assertRaisesRegex(OSError, "restrict"):
                    broker.ensure_state_directory(target)


if __name__ == "__main__":
    unittest.main()
