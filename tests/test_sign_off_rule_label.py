#!/usr/bin/env python3
"""A sign-off option label names the rule behind its gated act.

The client question schemas carry no metadata about the act. The gate
checklist requires the gated option to name its rule. The question gates
accept a sign-off label only when it names Rule 2, 3, 6, 9, or 22.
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
GATED_RULES = (2, 3, 6, 9, 22)
REFUSED_LABELS = (
    ("no rule", (f"Edit the test {SIGN_OFF}", "Keep the test")),
    ("ungated rule", (f"Edit under Rule 4 {SIGN_OFF}", "Keep it")),
    ("Rule 23 prefix", (f"Edit under Rule 23 {SIGN_OFF}", "Keep it")),
    ("Rule 30 prefix", (f"Edit under Rule 30 {SIGN_OFF}", "Keep it")),
    ("rule in other option", (f"Edit the test {SIGN_OFF}", "Keep it under Rule 3")),
)


def options(labels: tuple) -> list:
    """Return option entries with descriptions for the given labels."""
    return [{"label": label, "description": f"{label} details"} for label in labels]


def decision_from(stdout: str) -> str:
    """Return the permission decision in hook output, or an empty string."""
    parsed = json.loads(stdout) if stdout.strip() else {}
    return parsed.get("hookSpecificOutput", {}).get("permissionDecision", "")


def run_claude_question(labels: tuple) -> str:
    """Return the Claude question gate decision for one question."""
    entry = {"question": "Approve the gated act?", "header": "Sign-off",
             "multiSelect": False, "options": options(labels)}
    payload = {"hook_event_name": "PreToolUse", "tool_name": "AskUserQuestion",
               "cwd": str(ROOT), "tool_input": {"questions": [entry]}}
    result = subprocess.run([sys.executable, str(QUESTION_HOOK)], input=json.dumps(payload),
                            capture_output=True, text=True, timeout=TIMEOUT_SECONDS,
                            check=False, cwd=ROOT)
    return decision_from(result.stdout)


def run_codex_question(labels: tuple) -> str:
    """Return the Codex native gate decision for one question."""
    entry = {"id": "gated_act", "header": "Sign-off", "question": "Approve the gated act?",
             "options": options(labels)}
    payload = {"cwd": str(ROOT), "tool_name": "request_user_input",
               "tool_input": {"questions": [entry]}}
    result = subprocess.run([sys.executable, str(NATIVE_GATE), "--client", "codex"],
                            input=json.dumps(payload), capture_output=True, text=True,
                            encoding="utf-8", timeout=TIMEOUT_SECONDS, check=False)
    return decision_from(result.stdout)


GATES = (("claude", run_claude_question), ("codex", run_codex_question))


class SignOffRuleLabelTest(unittest.TestCase):
    """Accept a sign-off label only when it names a gated rule."""

    def test_gated_rules_pass(self) -> None:
        for gate_name, run_gate in GATES:
            for rule in GATED_RULES:
                labels = (f"Proceed under Rule {rule} {SIGN_OFF}", "Stop")
                with self.subTest(gate=gate_name, rule=rule):
                    self.assertEqual(run_gate(labels), "")

    def test_unnamed_rules_denied(self) -> None:
        for gate_name, run_gate in GATES:
            for case, labels in REFUSED_LABELS:
                with self.subTest(gate=gate_name, case=case):
                    self.assertEqual(run_gate(labels), "deny")

    def test_open_choice_needs_no_rule(self) -> None:
        for gate_name, run_gate in GATES:
            with self.subTest(gate=gate_name):
                self.assertEqual(run_gate((f"Merge {RECOMMENDED}", "Wait")), "")

    def test_checklist_names_rule_check(self) -> None:
        payload = {"hook_event_name": "SessionStart", "cwd": str(ROOT)}
        result = subprocess.run([sys.executable, str(CONSENT_HOOK)], input=json.dumps(payload),
                                capture_output=True, text=True, timeout=TIMEOUT_SECONDS,
                                check=False, cwd=ROOT)
        context = json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("Rule 2, 3, 6, 9, or 22", context)


if __name__ == "__main__":
    unittest.main()
