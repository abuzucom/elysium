#!/usr/bin/env python3
"""The Pi broker pins a gate root in a SHA-1 or a SHA-256 repository.

The pin records the HEAD commit of the gate root. A SHA-256 repository names
that commit with 64 hexadecimal characters. The tests run the broker as a
command against a committed copy of the gate closure in each object format.
"""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

try:
    from tests.test_pi_broker import run_broker
    from tests.test_pi_broker_snapshot import copy_gate_closure
except ImportError:
    from test_pi_broker import run_broker
    from test_pi_broker_snapshot import copy_gate_closure

SHA1_HEX_LENGTH = 40
SHA256_HEX_LENGTH = 64
DEFAULT_HASH_VARIABLE = "GIT_DEFAULT_HASH"


class GateRootFixture(unittest.TestCase):
    """Share one copied gate root in one object format across a class."""

    object_format = "sha1"
    id_length = SHA1_HEX_LENGTH

    @classmethod
    def setUpClass(cls):
        cls.gate_directory = tempfile.TemporaryDirectory()
        cls.gate_root = Path(cls.gate_directory.name).resolve()
        # The copy helper runs a plain init. An earlier init fixes the object
        # format, and the later init keeps it.
        cls._git("init", "-q", "-b", "main", f"--object-format={cls.object_format}")
        copy_gate_closure(cls.gate_root)
        cls.gate_broker = cls.gate_root / "broker" / "pi_broker.py"

    @classmethod
    def tearDownClass(cls):
        cls.gate_directory.cleanup()

    @classmethod
    def _git(cls, *arguments: str) -> str:
        """Return the output of one Git command in the gate root."""
        environment = {name: value for name, value in os.environ.items()
                       if name != DEFAULT_HASH_VARIABLE}
        result = subprocess.run(
            ["git", *arguments], cwd=cls.gate_root, env=environment,
            capture_output=True, text=True, check=True,
        )
        return result.stdout.strip()

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.state = Path(temporary.name).resolve()


class GateRootPinChecks:
    """Pin checks that run once for each object format."""

    def test_gate_root_has_requested_format(self):
        self.assertEqual(self._git("rev-parse", "--show-object-format"), self.object_format)
        self.assertEqual(len(self._git("rev-parse", "HEAD")), self.id_length)

    def test_pin_records_head_commit(self):
        answer = run_broker(self.state, "pin", broker=self.gate_broker)
        self.assertEqual(answer.get("commit"), self._git("rev-parse", "HEAD"), answer)
        self.assertGreater(answer["pinned"], 0)
        status = run_broker(self.state, "status", broker=self.gate_broker)
        self.assertTrue(status["pinned"])
        self.assertEqual(status["pin_failure"], "")


class Sha256GateRootTest(GateRootPinChecks, GateRootFixture):
    """The broker pins a gate root named by a 64-character commit ID."""

    object_format = "sha256"
    id_length = SHA256_HEX_LENGTH


class Sha1GateRootTest(GateRootPinChecks, GateRootFixture):
    """The broker still pins a gate root named by a 40-character commit ID."""

    object_format = "sha1"
    id_length = SHA1_HEX_LENGTH


if __name__ == "__main__":
    unittest.main()
