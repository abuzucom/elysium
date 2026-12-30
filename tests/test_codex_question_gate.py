#!/usr/bin/env python3
"""The native gate passes a well-shaped Codex question call and denies a malformed one.

Codex renders option buttons only for a `request_user_input` call. The
native gate must not deny that call as an unmapped tool. It applies the same
shape rules as the Claude question gate.
"""
import json
import subprocess
import sys
import unittest
from pathlib import Path

from tests.shard_guard_timeout import read_guard_timeout_seconds

ROOT = Path(__file__).resolve().parent.parent
ADAPTER = ROOT / "hooks" / "native_client_gate.py"
TIMEOUT_SECONDS = read_guard_timeout_seconds()
DENY_EXIT = 2
QUESTION_TOOL = "request_user_input"


def option(label: str) -> dict:
    """Return one option with a label and a description."""
    return {"label": label, "description": "One short sentence on the impact."}


def question(options: list) -> dict:
    """Return one Codex question entry with the given options."""
    return {"id": "commit_fix", "header": "Commit", "question": "Commit the fix?",
            "options": options}


VALID_OPTIONS = [option("Commit and push (Recommended)"), option("Keep local")]


def invoke(arguments: dict) -> subprocess.CompletedProcess:
    """Run the adapter on one Codex question payload."""
    payload = {"cwd": str(ROOT), "tool_name": QUESTION_TOOL, "tool_input": arguments}
    return subprocess.run([sys.executable, str(ADAPTER), "--client", "codex"],
                          input=json.dumps(payload), capture_output=True, text=True,
                          encoding="utf-8", timeout=TIMEOUT_SECONDS, check=False)


class CodexQuestionGateTest(unittest.TestCase):
    """A question call reaches the user only in the required shape."""

    def assert_denied(self, arguments: dict) -> None:
        result = invoke(arguments)
        self.assertEqual(result.returncode, DENY_EXIT, result.stderr)
        decision = json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"]
        self.assertEqual(decision, "deny")

    def test_question_valid_shape_passes(self) -> None:
        result = invoke({"questions": [question(VALID_OPTIONS)]})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "")

    def test_question_two_questions_denied(self) -> None:
        self.assert_denied({"questions": [question(VALID_OPTIONS), question(VALID_OPTIONS)]})

    def test_question_one_option_denied(self) -> None:
        self.assert_denied({"questions": [question([option("Commit (Recommended)")])]})

    def test_question_no_recommendation_denied(self) -> None:
        self.assert_denied({"questions": [question([option("Commit"), option("Keep local")])]})

    def test_question_missing_questions_denied(self) -> None:
        self.assert_denied({})


if __name__ == "__main__":
    unittest.main()
