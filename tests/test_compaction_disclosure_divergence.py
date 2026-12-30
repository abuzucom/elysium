#!/usr/bin/env python3
"""Pin the divergence report and disclosure source file from issue 277.

A rejected disclosure names one divergence class and a character offset in
the expected block body. The Claude Stop check writes the exact expected
block to `.scratch/<session id>/compaction-disclosure.txt` and names that
file. A compact `SessionStart` event writes the same file when the
transcript already holds the summary. `scripts/check_compaction_disclosure.py`
compares a draft with that file and prints the same class and offset as the
Stop reason. The Stop reason still quotes no compaction text.
"""
import json
import os
import subprocess
import sys
import unittest
import uuid

from tests.test_compaction_disclosure_mismatch import (
    ALTERED_SUMMARY, SECRET_SUMMARY, SECRET_TOKEN, TOOLS_FIRST, disclosure_text,
    meta_reminder)
from tests.test_compaction_disclosure_stop import (
    BOUNDARY, DISCLOSURE_MARKER, FENCE, FENCED_SUMMARY_TEXT, HOOK_PATH,
    HOOK_TIMEOUT_SECONDS, LONG_FENCE, REPO_ROOT, SUMMARY_TEXT, TranscriptCase,
    assistant, summary)

CHECKER_PATH = REPO_ROOT / "scripts" / "check_compaction_disclosure.py"
SOURCE_FILE_NAME = "compaction-disclosure.txt"
DRAFT_FILE_NAME = "disclosure-draft.txt"
FIRST_PARAGRAPH = "Summary:\nFirst paragraph."
FINAL_PARAGRAPH = ("The messages after this summary are the most recent messages "
                   "from before compaction.")
PARAGRAPH_SUMMARY = f"{FIRST_PARAGRAPH}\n\n{FINAL_PARAGRAPH}"
CHECKER_PASS_EXIT = 0
CHECKER_MISMATCH_EXIT = 1
CHECKER_USAGE_EXIT = 2
SUPPORTED = (hasattr(os, "O_NOFOLLOW") and hasattr(os, "O_DIRECTORY")
             and os.mkdir in os.supports_dir_fd and os.open in os.supports_dir_fd)


def divergence_note(kind: str, offset: int) -> str:
    """Return the divergence sentence the Stop reason and the checker share."""
    return f"Divergence: {kind} at character {offset} of the expected block body."


def expected_block(body: str, fence: str) -> str:
    """Return the exact expected disclosure block for one body and fence."""
    return f"{fence}\n{DISCLOSURE_MARKER}\n{body}\n{fence}\n"


@unittest.skipUnless(SUPPORTED, "dir_fd and O_NOFOLLOW are required for the source file")
class DivergenceCase(TranscriptCase):
    """Run the Claude hook and the checker against one test session zone."""

    def setUp(self):
        super().setUp()
        self.session_id = f"test-277-{uuid.uuid4().hex}"
        self.created_id = self.session_id
        self.session_path = REPO_ROOT / ".scratch" / self.session_id
        self.addCleanup(self.remove_session_folders)

    def remove_session_folders(self):
        """Remove only the files and empty folders this test created.

        Cleanup uses the generated id only, so a test that swaps in an
        invalid id reaches no path outside the zones.
        """
        for name in (SOURCE_FILE_NAME, DRAFT_FILE_NAME):
            created = self.session_path / name
            if created.is_file():
                created.unlink()
        for zone in (".scratch", ".worktrees"):
            folder = REPO_ROOT / zone / self.created_id
            if folder.is_dir():
                folder.rmdir()

    def run_claude(self, payload: dict) -> dict:
        """Send one Claude event for the test session and return parsed stdout."""
        environment = {**os.environ, "CLAUDE_PROJECT_DIR": str(REPO_ROOT)}
        full_payload = {"cwd": str(REPO_ROOT), "session_id": self.session_id, **payload}
        result = subprocess.run(
            [sys.executable, str(HOOK_PATH), "--client", "claude"],
            input=json.dumps(full_payload), capture_output=True, text=True,
            env=environment, check=False, timeout=HOOK_TIMEOUT_SECONDS)
        if result.returncode != 0:
            raise AssertionError(f"hook failed: {result.stderr}")
        return json.loads(result.stdout) if result.stdout.strip() else {}

    def stop(self, entries: list) -> dict:
        """Run one Stop event over `entries` and return parsed stdout."""
        return self.run_claude({"hook_event_name": "Stop", "stop_hook_active": False,
                                "transcript_path": self.transcript(entries)})

    def blocked_reason(self, entries: list) -> str:
        """Return the Stop block reason for `entries`."""
        output = self.stop(entries)
        self.assertBlocks(output)
        return output["reason"]

    def source_text(self) -> str:
        """Return the written disclosure source file."""
        return (self.session_path / SOURCE_FILE_NAME).read_text(encoding="utf-8")

    def run_checker(self, draft: str, expected_name: str = SOURCE_FILE_NAME):
        """Write `draft` to the session zone and run the checker against it."""
        (self.session_path / DRAFT_FILE_NAME).write_text(draft, encoding="utf-8")
        relative = f".scratch/{self.session_id}"
        return subprocess.run(
            [sys.executable, str(CHECKER_PATH),
             "--expected", f"{relative}/{expected_name}",
             "--disclosure", f"{relative}/{DRAFT_FILE_NAME}"],
            capture_output=True, text=True, cwd=str(REPO_ROOT), check=False,
            timeout=HOOK_TIMEOUT_SECONDS)


def fixture_cases() -> list:
    """Return (name, transcript entries, draft text, class, offset) per fixture."""
    changed_offset = len(os.path.commonprefix([SECRET_SUMMARY, ALTERED_SUMMARY]))
    dropped = disclosure_text(FIRST_PARAGRAPH)
    early = disclosure_text(FENCED_SUMMARY_TEXT, FENCE)
    added = disclosure_text(f"{SUMMARY_TEXT}\nextra commentary")
    missing_tools = disclosure_text(SUMMARY_TEXT)
    headless = SUMMARY_TEXT.split("\n", 1)[1]
    early_body = FENCED_SUMMARY_TEXT.rsplit("\n```", 1)[0]
    return [
        ("dropped final paragraph", [summary(PARAGRAPH_SUMMARY)], dropped,
         "missing tail", len(FIRST_PARAGRAPH)),
        ("early fence close", [summary(FENCED_SUMMARY_TEXT)], early,
         "early fence close", len(early_body)),
        ("added sentence", [summary()], added, "added text", len(SUMMARY_TEXT)),
        ("missing tool element", [summary(), meta_reminder(TOOLS_FIRST)], missing_tools,
         "missing tail", len(SUMMARY_TEXT)),
        ("missing head", [summary()], disclosure_text(headless),
         "missing head", len(SUMMARY_TEXT) - len(headless)),
        ("changed span", [summary(SECRET_SUMMARY)], disclosure_text(ALTERED_SUMMARY),
         "changed span", changed_offset),
        ("missing marker line", [summary()], "resumed without a block",
         "missing marker line", 0),
    ]


class DivergenceReasonTest(DivergenceCase):
    """The Stop reason names one class and offset for each fixture."""

    def test_stop_reason_names_divergence(self):
        for name, entries, draft, kind, offset in fixture_cases():
            with self.subTest(fixture=name):
                reason = self.blocked_reason([BOUNDARY, *entries, assistant(draft)])
                self.assertIn(divergence_note(kind, offset), reason)

    def test_stop_reason_omits_untrusted_text(self):
        reason = self.blocked_reason([BOUNDARY, summary(SECRET_SUMMARY),
                                      assistant(disclosure_text(ALTERED_SUMMARY))])
        self.assertNotIn(SECRET_TOKEN, reason)
        self.assertNotIn("changed line", reason)

    def test_unclosed_fence_divergence_named(self):
        unclosed = "\n".join([LONG_FENCE, DISCLOSURE_MARKER, SUMMARY_TEXT])
        reason = self.blocked_reason([BOUNDARY, summary(), assistant(unclosed)])
        self.assertIn(divergence_note("unclosed fence", 0), reason)

    def test_passing_copy_passes(self):
        self.assertPasses(self.stop([BOUNDARY, summary(),
                                     assistant(disclosure_text(SUMMARY_TEXT))]))


class SourceFileTest(DivergenceCase):
    """The hook writes the exact expected block and names its path."""

    def test_stop_block_writes_source_file(self):
        reason = self.blocked_reason([BOUNDARY, summary(FENCED_SUMMARY_TEXT),
                                      meta_reminder(TOOLS_FIRST), assistant("resumed")])
        self.assertIn(f".scratch/{self.session_id}/{SOURCE_FILE_NAME}", reason)
        body = f"{FENCED_SUMMARY_TEXT}\n{TOOLS_FIRST}"
        self.assertEqual(self.source_text(), expected_block(body, LONG_FENCE))

    def test_source_file_copy_passes(self):
        entries = [BOUNDARY, summary(PARAGRAPH_SUMMARY), assistant("resumed")]
        self.blocked_reason(entries)
        copied = f"Disclosure follows.\n{self.source_text()}"
        self.assertPasses(self.stop([*entries, assistant(copied)]))

    def test_compact_start_gives_pending_note(self):
        path = self.transcript([BOUNDARY, summary()])
        output = self.run_claude({"hook_event_name": "SessionStart", "source": "compact",
                                  "transcript_path": path})
        context = output["hookSpecificOutput"]["additionalContext"]
        self.assertTrue(context.startswith("COMPACTION EVENT DETECTED"))
        self.assertIn("The Stop check writes the disclosure source file on its first block.",
                      context)
        self.assertNotIn(SOURCE_FILE_NAME, context)
        self.assertFalse((self.session_path / SOURCE_FILE_NAME).exists())

    def test_compact_start_without_summary(self):
        path = self.transcript([BOUNDARY])
        output = self.run_claude({"hook_event_name": "SessionStart", "source": "compact",
                                  "transcript_path": path})
        context = output["hookSpecificOutput"]["additionalContext"]
        self.assertTrue(context.startswith("COMPACTION EVENT DETECTED"))
        self.assertNotIn(SOURCE_FILE_NAME, context)
        self.assertFalse((self.session_path / SOURCE_FILE_NAME).exists())

    def test_invalid_session_skips_source_file(self):
        self.session_id = "../escape"
        reason = self.blocked_reason([BOUNDARY, summary(), assistant("resumed")])
        self.assertNotIn(SOURCE_FILE_NAME, reason)


class CheckerScriptTest(DivergenceCase):
    """The checker prints the Stop class and offset for each fixture."""

    def test_checker_matches_stop_reason(self):
        for name, entries, draft, kind, offset in fixture_cases():
            with self.subTest(fixture=name):
                self.blocked_reason([BOUNDARY, *entries, assistant("resumed")])
                result = self.run_checker(draft)
                self.assertEqual(result.returncode, CHECKER_MISMATCH_EXIT, result.stderr)
                self.assertIn(divergence_note(kind, offset), result.stdout)

    def test_checker_prints_excerpts(self):
        self.blocked_reason([BOUNDARY, summary(SECRET_SUMMARY), assistant("resumed")])
        result = self.run_checker(disclosure_text(ALTERED_SUMMARY))
        self.assertIn("Expected: ", result.stdout)
        self.assertIn("Actual: ", result.stdout)
        self.assertIn("changed line", result.stdout)

    def test_checker_passes_exact_copy(self):
        self.blocked_reason([BOUNDARY, summary(PARAGRAPH_SUMMARY), assistant("resumed")])
        result = self.run_checker(f"Disclosure follows.\n{self.source_text()}")
        self.assertEqual(result.returncode, CHECKER_PASS_EXIT, result.stdout)

    def test_checker_rejects_outside_path(self):
        self.blocked_reason([BOUNDARY, summary(), assistant("resumed")])
        result = self.run_checker("draft", expected_name="../../AGENTS.md")
        self.assertEqual(result.returncode, CHECKER_USAGE_EXIT)

    def test_checker_rejects_malformed_source(self):
        self.session_path.mkdir(parents=True, exist_ok=True)
        (self.session_path / SOURCE_FILE_NAME).write_text("no block", encoding="utf-8")
        result = self.run_checker(disclosure_text(SUMMARY_TEXT))
        self.assertEqual(result.returncode, CHECKER_USAGE_EXIT)


if __name__ == "__main__":
    unittest.main()
