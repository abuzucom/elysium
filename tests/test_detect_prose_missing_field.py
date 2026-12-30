#!/usr/bin/env python3
"""A Codex Stop payload without `last_assistant_message` passes with a note.

Codex declares the field required and nullable. A null value means the turn
ended without text and passes quietly. An absent field means the payload
contract changed, so the hook names the field on stderr.
"""
import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOOK_PATH = ROOT / "hooks" / "detect_prose_options.py"
TIMEOUT_SECONDS = 15
MESSAGE_FIELD = "last_assistant_message"


def run_codex_stop(payload: dict) -> tuple:
    """Return (exit code, stdout, stderr) for one Codex Stop payload."""
    result = subprocess.run([sys.executable, str(HOOK_PATH), "--client", "codex"],
                            input=json.dumps(payload), text=True, capture_output=True,
                            timeout=TIMEOUT_SECONDS, check=False, cwd=ROOT)
    return result.returncode, result.stdout.strip(), result.stderr


class MissingFieldTest(unittest.TestCase):
    """An absent message field is visible. A null message field is quiet."""

    def base_payload(self) -> dict:
        return {"hook_event_name": "Stop", "stop_hook_active": False, "cwd": str(ROOT),
                "transcript_path": None}

    def test_missing_field_notes(self) -> None:
        code, stdout, stderr = run_codex_stop(self.base_payload())
        self.assertEqual((code, stdout), (0, ""))
        self.assertIn(MESSAGE_FIELD, stderr)

    def test_null_field_stays_quiet(self) -> None:
        payload = {**self.base_payload(), MESSAGE_FIELD: None}
        self.assertEqual(run_codex_stop(payload), (0, "", ""))


if __name__ == "__main__":
    unittest.main()
