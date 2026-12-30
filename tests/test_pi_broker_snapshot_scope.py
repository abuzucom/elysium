#!/usr/bin/env python3
"""The Pi broker pin holds only the gate closure, not every tracked file."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.test_pi_broker_snapshot import copy_gate_root, make_session, run_git

TIMEOUT_SECONDS = 120
# Tracked files outside the gate closure and outside the shared manifest.
# The fixture copy holds each one. The pin leaves each one out.
TRACKED_OUTSIDE = ("README.md", "CHANGELOG.md", "docs/agent-policy/adoption.md",
                   "tests/test_pi_broker_snapshot_scope.py")
OUTSIDE_PATH = Path("cases") / "large" / "data.bin"
OUTSIDE_BYTES = 4096
OUTSIDE_BYTE = b"x"
NESTED_GATE_FILE = Path("integrations") / "pi" / "extension.ts"
# Literal closure roots. Every pinned file sits below one or is a manifest entry.
CLOSURE_ROOTS = (
    ".agents", ".claude", ".codex", ".gemini", ".local-path-allowlist", "AGENTS.md",
    "broker", "hooks", "integrations/pi", "scripts", "shared-files.json", "skills",
)
# Literal roots of the manifest entries outside CLOSURE_ROOTS.
MANIFEST_ONLY_ROOTS = ("docs", "tests")


def under_roots(name: str, roots: tuple) -> bool:
    """Return whether one path equals a root or sits below one."""
    return any(name == root or name.startswith(root + "/") for root in roots)
# Literal closure paths. A manifest parse defect cannot move this list.
EXPECTED_CLOSURE = (
    ".local-path-allowlist",
    "AGENTS.md",
    "docs/gate-internals.md",
    "hooks/_command_execution_gate.py",
    "hooks/_gate_core.py",
    "hooks/pi_client_gate.py",
    "scripts/check_gate_adoption.py",
    "shared-files.json",
)


class SnapshotScopeTest(unittest.TestCase):
    """A tracked file outside the gate closure stays out of the pin."""

    @classmethod
    def setUpClass(cls):
        cls.gate_directory = tempfile.TemporaryDirectory()
        cls.gate_root = Path(cls.gate_directory.name).resolve()
        # The full tracked tree proves exclusion for every file outside the closure.
        copy_gate_root(cls.gate_root)
        outside = cls.gate_root / OUTSIDE_PATH
        outside.parent.mkdir(parents=True)
        outside.write_bytes(OUTSIDE_BYTE * OUTSIDE_BYTES)
        # A gate path two levels deep exercises the nested directory listing.
        nested = cls.gate_root / NESTED_GATE_FILE
        nested.parent.mkdir(parents=True, exist_ok=True)
        nested.write_text("export {};\n", encoding="utf-8")
        run_git(cls.gate_root, "add", "-A")
        run_git(cls.gate_root, "commit", "-q", "-m", "test: add outside file")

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

    def pinned_digests(self) -> dict:
        """Run pin and return the recorded digest mapping."""
        pinned = self.answer("pin")
        self.assertIn("commit", pinned, pinned)
        document = json.loads((self.state / "pin.json").read_text(encoding="utf-8"))
        return document["digests"]

    def test_outside_file_excluded(self):
        digests = self.pinned_digests()
        beyond_roots = {name for name in digests if not under_roots(name, CLOSURE_ROOTS)}
        # Literal check first. A manifest parse defect cannot widen these roots.
        stray = sorted(name for name in beyond_roots if not under_roots(name, MANIFEST_ONLY_ROOTS))
        self.assertEqual(stray, [])
        self.assertNotIn(OUTSIDE_PATH.as_posix(), digests)
        for name in TRACKED_OUTSIDE:
            with self.subTest(name=name):
                self.assertTrue((self.gate_root / name).is_file())
                self.assertNotIn(name, digests)
        manifest = json.loads((self.gate_root / "shared-files.json").read_text(encoding="utf-8"))
        declared = {name for name in manifest["shared"] if not under_roots(name, CLOSURE_ROOTS)}
        self.assertEqual(beyond_roots, declared)

    def test_gate_closure_pinned(self):
        digests = self.pinned_digests()
        missing = [name for name in EXPECTED_CLOSURE if name not in digests]
        self.assertEqual(missing, [])

    def test_every_gate_file_pinned(self):
        digests = self.pinned_digests()
        self.assertIn(NESTED_GATE_FILE.as_posix(), digests)
        listing = run_git(self.gate_root, "ls-tree", "-r", "--name-only", "HEAD", "--", "hooks")
        missing = [name for name in listing.splitlines() if name and name not in digests]
        self.assertEqual(missing, [])

    def test_narrow_pin_decides(self):
        self.pinned_digests()
        decision = self.answer("decide", {"tool": "bash", "arguments": {"command": "echo hi"},
                                          "cwd": str(self.session)})
        self.assertEqual(decision["decision"], "allow", decision)


if __name__ == "__main__":
    unittest.main()
