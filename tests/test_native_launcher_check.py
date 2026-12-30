#!/usr/bin/env python3
"""The configured native gate commands launch and deny a destructive call."""
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import check_native_hook_launchers as launchers

NATIVE_GATE = "native_client_gate.py"
GIT_TIMEOUT_SECONDS = 30


class NativeLauncherCheckTest(unittest.TestCase):
    """Each native client command must deny a destructive shell call."""

    def copy_repository(self) -> Path:
        """Copy the hooks, scripts, and client configurations into a new root."""
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name) / "repository"
        root.mkdir()
        for relative in ("hooks", "scripts", ".codex", ".gemini", ".agents"):
            shutil.copytree(ROOT / relative, root / relative)
        # The isolated launcher anchors at the nearest ancestor with `.git`.
        subprocess.run(["git", "init", "--quiet", str(root)], check=True,
                       capture_output=True, timeout=GIT_TIMEOUT_SECONDS)
        return root

    def test_repository_launchers_deny(self):
        launchers.check_native_launchers(ROOT)

    def test_missing_registration_fails(self):
        for client, relative, _cwd in launchers.CONFIGS:
            with self.subTest(client=client):
                root = self.copy_repository()
                path = root / relative
                content = path.read_text(encoding="utf-8")
                path.write_text(content.replace(f"{NATIVE_GATE} --client {client}",
                                                "omitted_gate.py"), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "registration is absent"):
                    launchers.check_native_launchers(root)

    def test_allowing_gate_fails(self):
        root = self.copy_repository()
        (root / "hooks" / NATIVE_GATE).write_text("import sys\nsys.exit(0)\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "did not deny"):
            launchers.check_native_launchers(root)

    def test_unreadable_configuration_fails(self):
        root = self.copy_repository()
        (root / ".codex" / "hooks.json").write_text("not json", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "unreadable"):
            launchers.check_native_launchers(root)

    def test_codex_payload_shape(self):
        payload = json.loads(launchers.destructive_payload("codex", ROOT))
        self.assertEqual(payload["tool_input"]["command"], launchers.DESTRUCTIVE_COMMAND)
        antigravity = json.loads(launchers.destructive_payload("antigravity", ROOT))
        self.assertEqual(antigravity["toolCall"]["args"]["CommandLine"],
                         launchers.DESTRUCTIVE_COMMAND)


if __name__ == "__main__":
    unittest.main()
