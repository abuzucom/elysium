"""Exact copy compaction disclosure checks for the Claude Stop hook."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.shard_guard_timeout import read_guard_timeout_seconds

REPO_ROOT = Path(__file__).resolve().parent.parent
HOOK_PATH = REPO_ROOT / "hooks" / "reinject_agents_policy.py"
HOOK_TIMEOUT_SECONDS = read_guard_timeout_seconds()
DISCLOSURE_MARKER = "COMPACTION TEXT DISCLOSURE"
FENCE = "```"
FIRST_LINE = "This session is being continued from a previous conversation."
REMINDER_BLOCK = (
    "<system-reminder>\n"
    "tools-used-before-summary: Read, Grep, Bash\n"
    "</system-reminder>"
)
SUMMARY_BODY = "Summary:\n1. Primary request.\n   Fix the gate."
SINGLE_TEXT = FIRST_LINE + "\n" + SUMMARY_BODY
TOOLS_ELEMENT = "<tools-used-before-summary>Bash, Read</tools-used-before-summary>"
WRAPPED_ELEMENT = f"<system-reminder>\n{TOOLS_ELEMENT}\n</system-reminder>"
BOUNDARY = {"type": "system", "subtype": "compact_boundary",
            "content": "Conversation compacted"}


def summary_entry(blocks: list) -> dict:
    """Return a compaction summary entry with one text block per item."""
    content = [{"type": "text", "text": text} for text in blocks]
    return {"type": "user", "isCompactSummary": True,
            "message": {"role": "user", "content": content}}


def meta_entry(text: str) -> dict:
    """Return a separate meta entry that carries one injected text block."""
    return {"type": "user", "isMeta": True,
            "message": {"role": "user", "content": [{"type": "text", "text": text}]}}


def assistant(text: str) -> dict:
    """Return one assistant transcript entry holding `text`."""
    return {"type": "assistant",
            "message": {"role": "assistant",
                        "content": [{"type": "text", "text": text}]}}


def disclosure(body: str) -> dict:
    """Return an assistant entry that carries one disclosure block."""
    return assistant("\n".join(["Disclosure follows.", FENCE,
                                DISCLOSURE_MARKER, body, FENCE]))


def run_stop(transcript_path: str, stop_hook_active: bool = False) -> dict:
    """Send one Claude Stop event and return the parsed stdout object."""
    environment = dict(os.environ)
    environment["CLAUDE_PROJECT_DIR"] = str(REPO_ROOT)
    payload = {"hook_event_name": "Stop", "cwd": str(REPO_ROOT),
               "transcript_path": transcript_path,
               "stop_hook_active": stop_hook_active}
    result = subprocess.run(
        [sys.executable, str(HOOK_PATH), "--client", "claude"],
        input=json.dumps(payload), capture_output=True, text=True,
        env=environment, check=False, timeout=HOOK_TIMEOUT_SECONDS)
    if result.returncode != 0:
        raise AssertionError(f"hook failed: {result.stderr}")
    return json.loads(result.stdout) if result.stdout.strip() else {}


class ExactCopyDisclosureTest(unittest.TestCase):
    """The Stop check accepts only an exact copy of the compaction text."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)

    def transcript(self, entries: list) -> str:
        """Write `entries` as JSONL and return the file path."""
        path = self.directory / "session.jsonl"
        lines = [json.dumps(entry) for entry in entries]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return str(path)

    def assertBlocks(self, output: dict):
        """Assert one Stop output blocks the turn end."""
        self.assertEqual(output.get("decision"), "block")

    def assertPasses(self, output: dict):
        """Assert one Stop output lets the turn end."""
        self.assertNotEqual(output.get("decision"), "block")

    def test_reflowed_disclosure_blocks(self):
        reflowed = " ".join(SINGLE_TEXT.split())
        path = self.transcript([BOUNDARY, summary_entry([SINGLE_TEXT]),
                                disclosure(reflowed)])
        self.assertBlocks(run_stop(path))

    def test_extra_text_inside_block_blocks(self):
        padded = SINGLE_TEXT + "\nAgent note: copied above."
        path = self.transcript([BOUNDARY, summary_entry([SINGLE_TEXT]),
                                disclosure(padded)])
        self.assertBlocks(run_stop(path))

    def test_omitted_reminder_block_blocks(self):
        blocks = [FIRST_LINE, REMINDER_BLOCK, SUMMARY_BODY]
        partial = FIRST_LINE + "\n" + SUMMARY_BODY
        path = self.transcript([BOUNDARY, summary_entry(blocks),
                                disclosure(partial)])
        self.assertBlocks(run_stop(path))

    def test_exact_multiblock_disclosure_passes(self):
        blocks = [FIRST_LINE, REMINDER_BLOCK, SUMMARY_BODY]
        path = self.transcript([BOUNDARY, summary_entry(blocks),
                                disclosure("\n".join(blocks))])
        self.assertPasses(run_stop(path))

    def test_wrapped_tools_element_passes(self):
        body = SINGLE_TEXT + "\n" + WRAPPED_ELEMENT
        path = self.transcript([BOUNDARY, summary_entry([SINGLE_TEXT]),
                                meta_entry(WRAPPED_ELEMENT), disclosure(body)])
        self.assertPasses(run_stop(path))

    def test_extra_text_with_element_blocks(self):
        body = SINGLE_TEXT + "\n" + WRAPPED_ELEMENT + "\nAgent note: done."
        path = self.transcript([BOUNDARY, summary_entry([SINGLE_TEXT]),
                                meta_entry(WRAPPED_ELEMENT), disclosure(body)])
        self.assertBlocks(run_stop(path))

    def test_active_stop_hook_reports_failure(self):
        path = self.transcript([BOUNDARY, summary_entry([SINGLE_TEXT]),
                                assistant("resumed")])
        output = run_stop(path, stop_hook_active=True)
        self.assertPasses(output)
        self.assertIn(DISCLOSURE_MARKER, output.get("systemMessage", ""))

    def test_block_reason_defines_exact_copy(self):
        path = self.transcript([BOUNDARY, summary_entry([SINGLE_TEXT]),
                                assistant("resumed")])
        reason = run_stop(path).get("reason", "")
        self.assertIn("every character", reason)
        self.assertIn("reminder", reason)


if __name__ == "__main__":
    unittest.main()
