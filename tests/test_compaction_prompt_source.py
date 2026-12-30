#!/usr/bin/env python3
"""Pin the disclosure source file a human prompt writes (issue 318).

A manual compaction starts no model turn. The summary reaches the transcript
before the next human prompt. The Claude `UserPromptSubmit` event therefore
writes the exact expected block to
`.scratch/<session id>/compaction-disclosure.txt`. The added context names
that file, so the first reply can copy it. A session with nothing to disclose
gets no output and no file. No outcome rejects the prompt.
"""
import json
import unittest

from scripts import check_gate_adoption
from tests.test_compaction_disclosure_divergence import (
    SOURCE_FILE_NAME, DivergenceCase, expected_block)
from tests.test_compaction_disclosure_mismatch import (
    SECRET_SUMMARY, SECRET_TOKEN, TOOLS_FIRST, disclosure_text, meta_reminder)
from tests.test_compaction_disclosure_stop import (
    BOUNDARY, FENCED_SUMMARY_TEXT, LONG_FENCE, REPO_ROOT, SUMMARY_TEXT, assistant, summary)

PROMPT_EVENT = "UserPromptSubmit"
HOOK_NAME = "reinject_agents_policy.py"
TOOL_LIST_TAG = "tools-used-before-summary"
SETTINGS_FILES = (".claude/settings.json", "hooks/claude-code-settings.example.json")
HUMAN_PROMPT = {"type": "user", "message": {"role": "user", "content": "continue"}}


class PromptCase(DivergenceCase):
    """Send Claude prompt events for one test session."""

    def prompt(self, entries: list) -> dict:
        """Run one prompt event over `entries` and return parsed stdout."""
        return self.prompt_path(self.transcript(entries))

    def prompt_path(self, transcript_path: str) -> dict:
        """Run one prompt event for one transcript path and return parsed stdout."""
        return self.run_claude({"hook_event_name": PROMPT_EVENT, "prompt": "continue",
                                "transcript_path": transcript_path})

    def prompt_context(self, entries: list) -> str:
        """Return the context one prompt event adds."""
        added = self.prompt(entries).get("hookSpecificOutput", {})
        self.assertEqual(added.get("hookEventName"), PROMPT_EVENT)
        return added["additionalContext"]

    def assertNoSourceFile(self):
        """Assert the session folder holds no disclosure source file."""
        self.assertFalse((self.session_path / SOURCE_FILE_NAME).exists())


class PromptSourceTest(PromptCase):
    """An undisclosed summary gives the first reply an exact source file."""

    def test_prompt_writes_exact_block(self):
        context = self.prompt_context([BOUNDARY, summary(FENCED_SUMMARY_TEXT),
                                       meta_reminder(TOOLS_FIRST)])
        self.assertIn(f".scratch/{self.session_id}/{SOURCE_FILE_NAME}", context)
        body = f"{FENCED_SUMMARY_TEXT}\n{TOOLS_FIRST}"
        self.assertEqual(self.source_text(), expected_block(body, LONG_FENCE))

    def test_first_reply_copy_passes(self):
        entries = [BOUNDARY, summary(FENCED_SUMMARY_TEXT), HUMAN_PROMPT]
        self.prompt_context(entries)
        copied = f"Disclosure follows.\n{self.source_text()}"
        self.assertPasses(self.stop([*entries, assistant(copied)]))

    def test_second_prompt_rewrites_block(self):
        entries = [BOUNDARY, summary(FENCED_SUMMARY_TEXT)]
        self.prompt_context(entries)
        first_text = self.source_text()
        (self.session_path / SOURCE_FILE_NAME).write_text("stale", encoding="utf-8")
        context = self.prompt_context([*entries, HUMAN_PROMPT, assistant("resumed")])
        self.assertIn(SOURCE_FILE_NAME, context)
        self.assertEqual(self.source_text(), first_text)

    def test_context_omits_compaction_text(self):
        context = self.prompt_context([BOUNDARY, summary(SECRET_SUMMARY),
                                       meta_reminder(TOOLS_FIRST)])
        self.assertNotIn(SECRET_TOKEN, context)
        self.assertNotIn(TOOL_LIST_TAG, context)


class PromptSilenceTest(PromptCase):
    """A prompt with nothing to write passes without a source file."""

    def test_nothing_to_disclose_stays_silent(self):
        cases = {
            "no boundary": [HUMAN_PROMPT, assistant("plain reply")],
            "no summary": [BOUNDARY],
            "disclosed": [BOUNDARY, summary(), assistant(disclosure_text(SUMMARY_TEXT))],
        }
        for name, entries in cases.items():
            with self.subTest(case=name):
                self.assertEqual(self.prompt(entries), {})
                self.assertNoSourceFile()

    def test_invalid_session_stays_silent(self):
        self.session_id = "../escape"
        self.assertEqual(self.prompt([BOUNDARY, summary()]), {})

    def test_unreadable_transcript_gives_notice(self):
        output = self.prompt_path(str(self.directory / "missing.jsonl"))
        self.assertIn("could not read the transcript", output["systemMessage"])
        self.assertNotIn("decision", output)
        self.assertNoSourceFile()

    def test_failed_write_keeps_prompt(self):
        blocked_target = self.session_path / SOURCE_FILE_NAME
        blocked_target.mkdir(parents=True)
        partial = self.session_path / f"{SOURCE_FILE_NAME}.partial"
        self.addCleanup(partial.unlink, missing_ok=True)
        self.addCleanup(blocked_target.rmdir)
        output = self.prompt([BOUNDARY, summary()])
        self.assertEqual(list(output), ["systemMessage"])
        self.assertIn("could not write the compaction disclosure source file",
                      output["systemMessage"])


class PromptRegistrationTest(unittest.TestCase):
    """Both settings files and the adoption check hold the prompt registration."""

    def test_settings_register_prompt_hook(self):
        for relative in SETTINGS_FILES:
            with self.subTest(settings=relative):
                settings = json.loads((REPO_ROOT / relative).read_text(encoding="utf-8"))
                commands = [hook["args"] for group in settings["hooks"][PROMPT_EVENT]
                            for hook in group["hooks"]]
                self.assertIn(["${CLAUDE_PROJECT_DIR}/hooks/" + HOOK_NAME,
                               "--client", "claude"], commands)

    def test_adoption_requires_prompt_hook(self):
        required = check_gate_adoption.REQUIRED_REGISTRATIONS[HOOK_NAME]
        self.assertEqual(required.get(PROMPT_EVENT), {""})


if __name__ == "__main__":
    unittest.main()
