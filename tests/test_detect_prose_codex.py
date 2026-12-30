#!/usr/bin/env python3
"""The prose Stop hook reads the Codex final message and blocks prose approval questions.

Codex passes the final assistant text in `last_assistant_message`. A turn
that ends on a prose question never showed the user option buttons.
"""
import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOOK_PATH = ROOT / "hooks" / "detect_prose_options.py"
TIMEOUT_SECONDS = 15
APPROVAL_PROSE = ("main is still at eac8a21. Approve committing the fix with version 0.99.3, "
                  "pushing it, and dispatching one packaging run?")
PLAIN_PROSE = "The fix is in place. All tests pass."


def run_stop(message, active: bool = False) -> tuple:
    """Run the hook in Codex mode on one Stop payload."""
    payload = {"session_id": "s1", "turn_id": "t1", "transcript_path": None,
               "cwd": str(ROOT), "hook_event_name": "Stop", "model": "codex-model",
               "permission_mode": "default", "stop_hook_active": active,
               "last_assistant_message": message}
    result = subprocess.run([sys.executable, str(HOOK_PATH), "--client", "codex"],
                            input=json.dumps(payload), text=True, capture_output=True,
                            timeout=TIMEOUT_SECONDS, check=False, cwd=ROOT)
    parsed = json.loads(result.stdout) if result.stdout.strip() else {}
    return result.returncode, parsed


class CodexProseStopTest(unittest.TestCase):
    """A Codex turn that ends on a prose choice blocks one stop."""

    def test_codex_approval_prose_blocks(self) -> None:
        code, parsed = run_stop(APPROVAL_PROSE)
        self.assertEqual(code, 0)
        self.assertEqual(parsed.get("decision"), "block")
        self.assertIn("request_user_input", parsed["reason"])

    def test_codex_plain_prose_passes(self) -> None:
        self.assertEqual(run_stop(PLAIN_PROSE), (0, {}))

    def test_codex_active_stop_passes(self) -> None:
        self.assertEqual(run_stop(APPROVAL_PROSE, active=True), (0, {}))

    def test_codex_null_message_passes(self) -> None:
        self.assertEqual(run_stop(None), (0, {}))


if __name__ == "__main__":
    unittest.main()
