#!/usr/bin/env python3
"""Edge inputs for the attribution question deny and the tool list disclosure check."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.shard_guard_timeout import read_guard_timeout_seconds

REPO_ROOT = Path(__file__).resolve().parent.parent
QUESTION_HOOK = REPO_ROOT / "hooks" / "enforce_single_question.py"
REINJECT_HOOK = REPO_ROOT / "hooks" / "reinject_agents_policy.py"
HOOK_TIMEOUT_SECONDS = read_guard_timeout_seconds()
DISCLOSURE_MARKER = "COMPACTION TEXT DISCLOSURE"
FENCE = "```"
SUMMARY_TEXT = "Summary:\n1. Primary request.\n   Fix the gate."
TOOLS_USED_BLOCK = "<tools-used-before-summary>Bash, Read</tools-used-before-summary>"
UNCLOSED_BLOCK = "<tools-used-before-summary>Bash, Read"
BOUNDARY = {"type": "system", "subtype": "compact_boundary",
            "content": "Conversation compacted"}
# Ten levels of nesting place the block deep inside one entry. The entry
# walk must still find it.
DEEP_NESTING_LEVELS = 10
SECOND_TOOLS_USED_BLOCK = "<tools-used-before-summary>Edit, Write</tools-used-before-summary>"
ATTRIBUTION_REASON_TEXT = "Rule 14"


def question_decision(questions) -> tuple:
    """Run the real question hook and return (decision, reason)."""
    payload = json.dumps({"hook_event_name": "PreToolUse", "tool_name": "AskUserQuestion",
                          "cwd": str(REPO_ROOT), "tool_input": {"questions": questions}})
    result = subprocess.run([sys.executable, str(QUESTION_HOOK)], input=payload, text=True,
                            capture_output=True, timeout=HOOK_TIMEOUT_SECONDS, check=False,
                            cwd=REPO_ROOT)
    parsed = json.loads(result.stdout) if result.stdout.strip() else {}
    output = parsed.get("hookSpecificOutput", {})
    return output.get("permissionDecision", ""), output.get("permissionDecisionReason", "")


def meta_entry(content) -> dict:
    """Return a meta transcript entry with the given message content."""
    return {"type": "user", "isMeta": True, "message": {"role": "user", "content": content}}


def summary_entry() -> dict:
    """Return the compaction summary entry Claude writes after a boundary."""
    return {"type": "user", "isCompactSummary": True,
            "message": {"role": "user", "content": SUMMARY_TEXT}}


def disclosure_entry() -> dict:
    """Return an assistant entry whose disclosure holds only the summary."""
    text = "\n".join(["Disclosure follows.", FENCE, DISCLOSURE_MARKER, SUMMARY_TEXT, FENCE])
    return {"type": "assistant",
            "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}}


def nested_block(levels: int):
    """Return the tool list block wrapped in `levels` nested lists."""
    value = TOOLS_USED_BLOCK
    for _ in range(levels):
        value = [value]
    return value


class QuestionTextEdgeTest(unittest.TestCase):
    """Malformed question fields reach the shape deny, not the attribution deny."""

    def test_non_dict_question_denies_malformed(self) -> None:
        decision, reason = question_decision(["Which trailer?"])
        self.assertEqual(decision, "deny")
        self.assertNotIn(ATTRIBUTION_REASON_TEXT, reason)

    def test_non_list_options_deny_malformed(self) -> None:
        entry = {"question": "Which path?", "header": "Path", "multiSelect": False,
                 "options": "Fix it"}
        decision, reason = question_decision([entry])
        self.assertEqual(decision, "deny")
        self.assertNotIn(ATTRIBUTION_REASON_TEXT, reason)

    def test_non_dict_option_denies_malformed(self) -> None:
        entry = {"question": "Which path?", "header": "Path", "multiSelect": False,
                 "options": ["Fix it (Recommended)", "Leave it"]}
        decision, reason = question_decision([entry])
        self.assertEqual(decision, "deny")
        self.assertNotIn(ATTRIBUTION_REASON_TEXT, reason)


class ToolsUsedEdgeTest(unittest.TestCase):
    """Unclosed and deeply nested tool list text adds no requirement."""

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "session.jsonl"

    def stop_decision(self, entries: list) -> str:
        """Write entries as JSONL, run the real Stop hook, and return its decision."""
        self.path.write_text("\n".join(json.dumps(entry) for entry in entries) + "\n",
                             encoding="utf-8")
        environment = dict(os.environ)
        environment["CLAUDE_PROJECT_DIR"] = str(REPO_ROOT)
        payload = {"hook_event_name": "Stop", "cwd": str(REPO_ROOT),
                   "transcript_path": str(self.path), "stop_hook_active": False}
        result = subprocess.run([sys.executable, str(REINJECT_HOOK), "--client", "claude"],
                                input=json.dumps(payload), capture_output=True, text=True,
                                env=environment, check=False, timeout=HOOK_TIMEOUT_SECONDS)
        if result.returncode != 0:
            raise AssertionError(f"hook failed: {result.stderr}")
        parsed = json.loads(result.stdout) if result.stdout.strip() else {}
        return parsed.get("decision", "")

    def test_unclosed_block_adds_nothing(self) -> None:
        entries = [BOUNDARY, summary_entry(), meta_entry(UNCLOSED_BLOCK), disclosure_entry()]
        self.assertNotEqual(self.stop_decision(entries), "block")

    def test_deeply_nested_block_required(self) -> None:
        entries = [BOUNDARY, summary_entry(), meta_entry(nested_block(DEEP_NESTING_LEVELS)),
                   disclosure_entry()]
        self.assertEqual(self.stop_decision(entries), "block")

    def test_every_distinct_block_required(self) -> None:
        body = "\n".join([SUMMARY_TEXT, TOOLS_USED_BLOCK])
        text = "\n".join(["Disclosure follows.", FENCE, DISCLOSURE_MARKER, body, FENCE])
        partial = {"type": "assistant",
                   "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}}
        entries = [BOUNDARY, summary_entry(), meta_entry(TOOLS_USED_BLOCK),
                   meta_entry(SECOND_TOOLS_USED_BLOCK), partial]
        self.assertEqual(self.stop_decision(entries), "block")

    def test_block_within_depth_required(self) -> None:
        entries = [BOUNDARY, summary_entry(), meta_entry(nested_block(1)), disclosure_entry()]
        self.assertEqual(self.stop_decision(entries), "block")


if __name__ == "__main__":
    unittest.main()
