#!/usr/bin/env python3
"""The question hook denies any question about the Assisted-by trailer."""
import json
import subprocess
import sys
import unittest
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
HOOK_PATH = REPOSITORY_ROOT / "hooks" / "enforce_single_question.py"
HOOK_TIMEOUT_SECONDS = 15
ATTRIBUTION_QUESTION_TEXT = (
    "This repository's Rule 14 requires an Assisted-by: <versioned model> commit "
    "trailer, and CI enforces it. This session's operating instructions forbid me "
    "from writing any model identifier in commits or PRs. How should the commit be "
    "attributed?"
)


def option(label: str, description: str = "") -> dict:
    """Return one option entry."""
    return {"label": label, "description": description or f"{label} details"}


def payload(text: str, options: list) -> str:
    """Return a PreToolUse payload for one AskUserQuestion call."""
    entry = {"question": text, "header": "Attribution", "multiSelect": False,
             "options": options}
    return json.dumps({"hook_event_name": "PreToolUse", "tool_name": "AskUserQuestion",
                       "cwd": str(REPOSITORY_ROOT),
                       "tool_input": {"questions": [entry]}})


def run_decision(raw: str) -> tuple:
    """Run the real hook and return (permission decision, reason)."""
    result = subprocess.run([sys.executable, str(HOOK_PATH)], input=raw, text=True,
                            capture_output=True, timeout=HOOK_TIMEOUT_SECONDS,
                            check=False, cwd=REPOSITORY_ROOT)
    parsed = json.loads(result.stdout) if result.stdout.strip() else {}
    output = parsed.get("hookSpecificOutput", {})
    return output.get("permissionDecision", ""), output.get("permissionDecisionReason", "")


class AttributionQuestionGateTest(unittest.TestCase):
    """Rule 14 attribution is never a question for the active human."""

    def assert_attribution_denied(self, raw: str) -> None:
        """Assert the hook denies the call and cites Rule 14."""
        decision, reason = run_decision(raw)
        self.assertEqual(decision, "deny")
        self.assertIn("Rule 14", reason)
        self.assertIn("Do not ask", reason)

    def test_attribution_question_text_denies(self) -> None:
        options = [option("Tool labels, no version (Recommended)"), option("Versioned model")]
        self.assert_attribution_denied(payload(ATTRIBUTION_QUESTION_TEXT, options))

    def test_attribution_label_only_denies(self) -> None:
        options = [option("Add Assisted-by trailer (Recommended)"), option("Skip it")]
        self.assert_attribution_denied(payload("How should the commit read?", options))

    def test_attribution_description_only_denies(self) -> None:
        options = [option("Name only (Recommended)", "Write Assisted-by: Claude Code"),
                   option("Versioned", "Write the versioned model")]
        self.assert_attribution_denied(payload("Which trailer form?", options))

    def test_attribution_mixed_case_denies(self) -> None:
        options = [option("ASSISTED-BY with version (Recommended)"), option("Omit")]
        self.assert_attribution_denied(payload("Which trailer form?", options))

    def test_unrelated_question_passes(self) -> None:
        options = [option("Fix it (Recommended)"), option("Leave it")]
        decision, _ = run_decision(payload("Which path?", options))
        self.assertEqual(decision, "")


if __name__ == "__main__":
    unittest.main()
