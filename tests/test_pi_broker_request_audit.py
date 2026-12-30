#!/usr/bin/env python3
"""The pi broker records a denial for every request it cannot decide."""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_pi_broker_snapshot as snapshot_tests

from tests.shard_guard_timeout import read_guard_timeout_seconds

BROKER = ROOT / "broker" / "pi_broker.py"
TIMEOUT_SECONDS = read_guard_timeout_seconds()
MAX_REQUEST_BYTES = 65536
DENY_EXIT_CODE = 2
UNRECORDED_TEXT = "could not record"


def run_raw(state: Path, payload: str, broker: Path = BROKER) -> subprocess.CompletedProcess:
    """Run the decide command with one raw payload on standard input."""
    environment = dict(os.environ)
    environment["PI_BROKER_STATE"] = str(state)
    return subprocess.run(
        [sys.executable, str(broker), "decide"], input=payload,
        capture_output=True, text=True, encoding="utf-8", timeout=TIMEOUT_SECONDS,
        env=environment, cwd=str(broker.parents[1]), check=False)


def raw_digest(payload: str) -> str:
    """Return the digest the broker records for one raw payload."""
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def read_records(state: Path) -> list:
    """Return every audit record in one state directory."""
    log = state / "decisions.jsonl"
    if not log.is_file():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()
            if line.strip()]


class RequestFailureAuditTest(unittest.TestCase):
    """A request that fails to parse still leaves one audit record."""

    def setUp(self):
        state = tempfile.TemporaryDirectory()
        self.addCleanup(state.cleanup)
        self.state = Path(state.name).resolve() / "state"

    def assert_recorded_denial(self, payload: str) -> None:
        result = run_raw(self.state, payload)
        answer = json.loads(result.stdout)
        self.assertEqual(answer["decision"], "deny")
        self.assertEqual(result.returncode, DENY_EXIT_CODE)
        records = read_records(self.state)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["tool"], "request")
        self.assertEqual(records[0]["decision"], "deny")
        self.assertEqual(records[0]["request"], raw_digest(payload[:MAX_REQUEST_BYTES + 1]))

    def test_invalid_json_is_recorded(self):
        self.assert_recorded_denial("{not json")

    def test_array_request_is_recorded(self):
        self.assert_recorded_denial("[1, 2]")

    def test_oversized_request_is_recorded(self):
        self.assert_recorded_denial(" " * (MAX_REQUEST_BYTES + 10))

    def test_failure_records_keep_chain(self):
        run_raw(self.state, "{not json")
        run_raw(self.state, "[]")
        environment = dict(os.environ)
        environment["PI_BROKER_STATE"] = str(self.state)
        result = subprocess.run(
            [sys.executable, str(BROKER), "status"], capture_output=True, text=True,
            encoding="utf-8", timeout=TIMEOUT_SECONDS, env=environment,
            cwd=str(ROOT), check=False)
        status = json.loads(result.stdout)
        self.assertEqual(status["records"], 2)
        self.assertEqual(status["chain_failure"], "")

    def test_unwritable_state_denies_unrecorded(self):
        self.state.parent.mkdir(parents=True, exist_ok=True)
        self.state.write_text("not a directory\n", encoding="utf-8")
        result = run_raw(self.state, "{not json")
        answer = json.loads(result.stdout)
        self.assertEqual(answer["decision"], "deny")
        self.assertEqual(result.returncode, DENY_EXIT_CODE)
        self.assertIn(UNRECORDED_TEXT, answer["reason"])


class ValidationFailureAuditTest(snapshot_tests.SnapshotFixture):
    """A pinned broker records a request that fails validation."""

    def test_validation_failure_is_recorded(self):
        pinned = self.answer("pin")
        self.assertIn("commit", pinned, pinned)
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        answer = self.answer("decide", {"tool": "bash", "arguments": {"command": "echo one"},
                                        "cwd": outside.name})
        self.assertEqual(answer["decision"], "deny")
        self.assertIn("work tree", answer["reason"])
        records = read_records(self.state)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["decision"], "deny")


if __name__ == "__main__":
    unittest.main()
