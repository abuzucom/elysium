#!/usr/bin/env python3
"""A sign-off question carries one sign-off option and no recommendation.

A confirmation of a gated act is not an open choice. The gate checklist
forbids marking the gated option as recommended. The question gates accept
that confirmation when one option ends with the sign-off marker.
"""
import json
import subprocess
import sys
import unittest
from pathlib import Path

from tests.shard_guard_timeout import read_guard_timeout_seconds

ROOT = Path(__file__).resolve().parent.parent
QUESTION_HOOK = ROOT / "hooks" / "enforce_single_question.py"
CONSENT_HOOK = ROOT / "hooks" / "require_consent.py"
NATIVE_GATE = ROOT / "hooks" / "native_client_gate.py"
TIMEOUT_SECONDS = read_guard_timeout_seconds()
SIGN_OFF = "(Requires sign-off)"
RECOMMENDED = "(Recommended)"
SIGN_OFF_LABELS = (f"Edit the test under Rule 3 {SIGN_OFF}", "Keep the test")


def options(labels: tuple) -> list:
    """Return option entries with descriptions for the given labels."""
    return [{"label": label, "description": f"{label} details"} for label in labels]


def run_claude_question(labels: tuple) -> str:
    """Return the Claude question gate decision for one question."""
    entry = {"question": "Edit the existing test?", "header": "Rule 3",
             "multiSelect": False, "options": options(labels)}
    payload = {"hook_event_name": "PreToolUse", "tool_name": "AskUserQuestion",
               "cwd": str(ROOT), "tool_input": {"questions": [entry]}}
    result = subprocess.run([sys.executable, str(QUESTION_HOOK)], input=json.dumps(payload),
                            capture_output=True, text=True, timeout=TIMEOUT_SECONDS,
                            check=False, cwd=ROOT)
    parsed = json.loads(result.stdout) if result.stdout.strip() else {}
    return parsed.get("hookSpecificOutput", {}).get("permissionDecision", "")


def run_codex_question(labels: tuple) -> str:
    """Return the Codex native gate decision for one question."""
    entry = {"id": "edit_test", "header": "Rule 3", "question": "Edit the existing test?",
             "options": options(labels)}
    payload = {"cwd": str(ROOT), "tool_name": "request_user_input",
               "tool_input": {"questions": [entry]}}
    result = subprocess.run([sys.executable, str(NATIVE_GATE), "--client", "codex"],
                            input=json.dumps(payload), capture_output=True, text=True,
                            encoding="utf-8", timeout=TIMEOUT_SECONDS, check=False)
    parsed = json.loads(result.stdout) if result.stdout.strip() else {}
    return parsed.get("hookSpecificOutput", {}).get("permissionDecision", "")


SHAPES = (
    ("sign-off alone passes", SIGN_OFF_LABELS, ""),
    ("both markers deny", (f"Edit {SIGN_OFF}", f"Keep {RECOMMENDED}"), "deny"),
    ("sign-off then recommended deny", (f"Keep {RECOMMENDED}", f"Edit {SIGN_OFF}"), "deny"),
    ("two sign-offs deny", (f"Edit {SIGN_OFF}", f"Delete {SIGN_OFF}"), "deny"),
    ("no marker denies", ("Edit the test", "Keep the test"), "deny"),
    ("recommended alone passes", (f"Keep {RECOMMENDED}", "Edit the test"), ""),
)


class SignOffQuestionTest(unittest.TestCase):
    """Both question gates accept the sign-off shape and refuse mixed markers."""

    def test_claude_sign_off_shapes(self) -> None:
        for name, labels, expected in SHAPES:
            with self.subTest(shape=name):
                self.assertEqual(run_claude_question(labels), expected)

    def test_codex_sign_off_shapes(self) -> None:
        for name, labels, expected in SHAPES:
            with self.subTest(shape=name):
                self.assertEqual(run_codex_question(labels), expected)

    def test_checklist_names_sign_off(self) -> None:
        payload = {"hook_event_name": "SessionStart", "cwd": str(ROOT)}
        result = subprocess.run([sys.executable, str(CONSENT_HOOK)], input=json.dumps(payload),
                                capture_output=True, text=True, timeout=TIMEOUT_SECONDS,
                                check=False, cwd=ROOT)
        context = json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("Do not label it Recommended", context)
        self.assertIn(SIGN_OFF, context)


if __name__ == "__main__":
    unittest.main()
