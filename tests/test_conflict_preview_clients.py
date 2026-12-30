#!/usr/bin/env python3
"""Test that every agent client reaches the conflict preview.

Codex, Gemini, and Antigravity run the shell gates through
hooks/native_client_gate.py. Pi runs them through hooks/pi_client_gate.py.
A conflicting merge must deny through each adapter, and the reason must name
the conflicting path. That proves the preview fired and not another gate.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_conflict_preview_gate as fixture

HOOKS = fixture.REPOSITORY_ROOT / "hooks"
NATIVE_GATE = HOOKS / "native_client_gate.py"
PI_GATE = HOOKS / "pi_client_gate.py"
CONFLICTING_MERGE = "git merge other"
# The Pi adapter runs the branch gate, which reads only from a feature branch.
FIXTURE_BRANCH = "feat/conflict-preview-fixture"
BLOCKING_EXIT_CODE = 2


class ConflictPreviewClientTest(unittest.TestCase):
    """Each client adapter carries the conflict deny to its client."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.repository = Path(tempfile.mkdtemp()).resolve()
        fixture.build_fixture(cls.repository)
        fixture.run_git(cls.repository, "switch", "--quiet", "-c", FIXTURE_BRANCH)

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.repository, True)

    def run_adapter(self, arguments: list, payload: dict) -> subprocess.CompletedProcess:
        """Run one client adapter on one payload from the fixture directory."""
        environment = dict(os.environ)
        environment.pop("CLAUDE_PROJECT_DIR", None)
        return subprocess.run([sys.executable, *arguments], cwd=self.repository,
                              env=environment, input=json.dumps(payload),
                              capture_output=True, text=True, check=False)

    def assert_conflict_denied(self, result: subprocess.CompletedProcess) -> None:
        """Assert the adapter denied and named the conflicting path.

        Codex reports a deny with exit code 2. Gemini, Antigravity, and Pi
        print a JSON object whose decision field reads deny.
        """
        output = result.stdout + result.stderr
        denied = result.returncode == BLOCKING_EXIT_CODE or \
            json.loads(result.stdout).get("decision") == "deny"
        self.assertTrue(denied, output)
        self.assertIn(fixture.CONFLICT_FILE, output)
        self.assertIn("conflict", output)

    def test_native_clients_deny_conflicts(self) -> None:
        payloads = {
            "codex": {"tool_name": "Bash", "cwd": str(self.repository),
                      "tool_input": {"command": CONFLICTING_MERGE}},
            "gemini": {"tool_name": "Bash", "cwd": str(self.repository),
                       "tool_input": {"command": CONFLICTING_MERGE}},
            "antigravity": {"toolCall": {"name": "Bash",
                                         "args": {"command": CONFLICTING_MERGE}},
                            "workspacePaths": [str(self.repository)]},
        }
        for client, payload in payloads.items():
            with self.subTest(client=client):
                result = self.run_adapter([str(NATIVE_GATE), "--client", client], payload)
                self.assert_conflict_denied(result)

    def test_pi_denies_conflicts(self) -> None:
        payload = {"tool": "bash", "arguments": {"command": CONFLICTING_MERGE},
                   "cwd": str(self.repository)}
        result = self.run_adapter([str(PI_GATE)], payload)
        self.assertEqual(result.returncode, BLOCKING_EXIT_CODE, result.stdout + result.stderr)
        self.assert_conflict_denied(result)


if __name__ == "__main__":
    unittest.main()
