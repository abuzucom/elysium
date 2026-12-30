#!/usr/bin/env python3
"""Deep nesting denies in the native gate and stays bounded in the launcher check."""
import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(ROOT / "scripts"))
import check_native_hook_launchers as launchers
import test_native_client_gate as cases

PAYLOAD_DEPTH = 60000
CONFIG_DEPTH = 5000
DENY_EXIT = 2


def run_raw(client: str, raw: str) -> subprocess.CompletedProcess:
    """Run the native gate on raw standard input."""
    return subprocess.run([sys.executable, str(cases.ADAPTER), "--client", client], input=raw,
                          capture_output=True, text=True, encoding="utf-8",
                          timeout=cases.TIMEOUT_SECONDS, check=False)


class NestedPayloadTest(unittest.TestCase):
    """A payload too deep to parse denies in the client format."""

    def test_deep_payload_denies(self):
        raw = "[" * PAYLOAD_DEPTH
        codex = run_raw("codex", raw)
        self.assertEqual(codex.returncode, DENY_EXIT)
        self.assertEqual(json.loads(codex.stdout)["hookSpecificOutput"]["permissionDecision"],
                         "deny")
        gemini = run_raw("gemini", raw)
        self.assertEqual(gemini.returncode, 0)
        self.assertEqual(json.loads(gemini.stdout)["decision"], "deny")


class NestedConfigTest(unittest.TestCase):
    """The launcher check walks a deep configuration without recursion."""

    def test_deep_config_collects_commands(self):
        document = {"command": "first"}
        cursor = document
        for _level in range(CONFIG_DEPTH):
            child = {}
            cursor["hooks"] = [child]
            cursor = child
        cursor["command"] = "last"
        self.assertEqual(launchers.collect_commands(document), ["first", "last"])


if __name__ == "__main__":
    unittest.main()
