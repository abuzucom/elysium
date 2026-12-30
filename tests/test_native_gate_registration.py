#!/usr/bin/env python3
"""Codex, Gemini, and Antigravity each register the native gate."""
import contextlib
import io
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import check_gate_adoption

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
NATIVE_GATE = "native_client_gate.py"
NATIVE_CLIENTS = ("codex", "gemini", "antigravity")


def run_check(root: Path) -> tuple:
    """Return the gate adoption exit code and diagnostics for one root."""
    stderr = io.StringIO()
    with contextlib.redirect_stderr(stderr):
        code = check_gate_adoption.main(["--root", str(root)])
    return code, stderr.getvalue()


class NativeGateRegistrationTest(unittest.TestCase):
    """Adoption fails when any native client lacks the native gate."""

    def copy_repository(self) -> Path:
        """Copy the files the adoption check reads into a new root."""
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name) / "repository"
        root.mkdir()
        for relative in ("docs", "hooks", "scripts", "skills", "tests", ".claude", ".codex",
                         ".agents", ".gemini"):
            shutil.copytree(REPOSITORY_ROOT / relative, root / relative)
        for relative in check_gate_adoption.REQUIRED_POLICY:
            shutil.copy(REPOSITORY_ROOT / relative, root / relative)
        return root

    def test_every_native_client_configured(self):
        self.assertEqual(sorted(check_gate_adoption.NATIVE_GATE_CONFIGS), sorted(NATIVE_CLIENTS))

    def test_full_copy_passes(self):
        code, output = run_check(self.copy_repository())
        self.assertEqual(code, 0, output)

    def test_missing_registration_reported(self):
        for client, (relative, event, matcher) in check_gate_adoption.NATIVE_GATE_CONFIGS.items():
            with self.subTest(client=client):
                root = self.copy_repository()
                path = root / relative
                content = path.read_text(encoding="utf-8")
                expected = f"{NATIVE_GATE} --client {client}"
                self.assertIn(expected, content)
                path.write_text(content.replace(expected, "omitted_gate.py"), encoding="utf-8")
                code, output = run_check(root)
                self.assertEqual(code, 1)
                self.assertIn(f"{client} does not register {NATIVE_GATE}", output)
                self.assertIn(event, output)
                self.assertIn(repr(matcher), output)

    def test_hook_is_required(self):
        self.assertIn(f"hooks/{NATIVE_GATE}", check_gate_adoption.CLIENT_HOOKS)


if __name__ == "__main__":
    unittest.main()
