#!/usr/bin/env python3
"""The pi broker reads request bytes and checks its chain under the lock."""
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

from tests.shard_guard_timeout import read_guard_timeout_seconds

ROOT = Path(__file__).resolve().parent.parent
BROKER = ROOT / "broker" / "pi_broker.py"
TIMEOUT_SECONDS = read_guard_timeout_seconds()
DENY_EXIT_CODE = 2
INVALID_UTF8 = b'{"tool": "\xff\xfe"}'


def load_broker():
    """Return a fresh broker module loaded from the broker directory."""
    spec = importlib.util.spec_from_file_location("pi_broker_bytes", BROKER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class InvalidBytesTest(unittest.TestCase):
    """A request that is not UTF-8 still leaves one deny record."""

    def test_invalid_utf8_is_recorded(self):
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary).resolve() / "state"
            environment = dict(os.environ)
            environment["PI_BROKER_STATE"] = str(state)
            result = subprocess.run(
                [sys.executable, str(BROKER), "decide"], input=INVALID_UTF8,
                capture_output=True, timeout=TIMEOUT_SECONDS, env=environment,
                cwd=str(ROOT), check=False)
            answer = json.loads(result.stdout.decode("utf-8"))
            self.assertEqual(answer["decision"], "deny")
            self.assertEqual(result.returncode, DENY_EXIT_CODE)
            lines = (state / "decisions.jsonl").read_text(encoding="utf-8").splitlines()
            records = [json.loads(line) for line in lines if line.strip()]
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]["tool"], "request")
            self.assertEqual(records[0]["request"], hashlib.sha256(INVALID_UTF8).hexdigest())


class LockedChainCheckTest(unittest.TestCase):
    """The pin and chain checks run while the decision lock is held."""

    def test_chain_check_holds_lock(self):
        broker = load_broker()
        events = []

        @contextmanager
        def recording_lock(directory, name):
            events.append("enter")
            yield
            events.append("exit")

        def read_pin(directory):
            events.append("read")
            return {"commit": "a" * 40, "digests": {}}

        def check_document(pin):
            events.append("document")
            return ""

        def check_chain(directory):
            events.append("chain")
            return ""

        def check_snapshot(directory, pin):
            events.append("snapshot")
            return "the pinned snapshot changed after the pin, so the decision fails closed"

        with tempfile.TemporaryDirectory() as temporary, \
                mock.patch.dict(os.environ, {"PI_BROKER_STATE": temporary}), \
                mock.patch.object(broker, "state_lock", recording_lock), \
                mock.patch.object(broker, "read_pin", read_pin), \
                mock.patch.object(broker, "check_pin_document", check_document), \
                mock.patch.object(broker, "verify_audit_chain", check_chain), \
                mock.patch.object(broker, "verify_snapshot", check_snapshot), \
                mock.patch("builtins.print"):
            code = broker.decide_command({"tool": "bash", "arguments": {}})
        self.assertEqual(code, DENY_EXIT_CODE)
        self.assertEqual(events[:6], ["enter", "read", "document", "chain", "exit", "snapshot"])


if __name__ == "__main__":
    unittest.main()
