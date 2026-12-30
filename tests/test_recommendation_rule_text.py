#!/usr/bin/env python3
"""The true-reason recommendation rule stays in every policy and skill copy.

No check observes the motive behind a recommendation. The rule text is the
only control. These cases fail when an edit drops a required sentence or a
sentence that carries a removed passage.
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Generated copies of AGENTS.md that hold the full policy text.
POLICY_COPIES = (
    "AGENTS.md",
    "CLAUDE.md",
    "GEMINI.md",
    "CONVENTIONS.md",
    ".cursorrules",
    ".clinerules",
    ".windsurfrules",
    ".copilot-instructions",
    ".github/copilot-instructions.md",
)

AUTHORIZATION_SENTENCES = (
    "For each open choice, give one recommendation with the true reason and "
    "ask once.",
    "Never present options without a recommendation.",
    "Name any gate or sign-off cost.",
    "Never recommend or omit an option to avoid a gate.",
    "No check observes motive.",
)

# Each sentence carries a passage removed under the size limit.
CARRIER_SENTENCES = (
    "Repository actions include reads, searches, edits, commands, web access, "
    "and subagent tool calls.",
    "Invalid branches block every ordinary repository action.",
    "Until recovery succeeds, block ordinary tools.",
    "A rule must not claim or imply absent CI or tooling enforcement.",
    "Never run a failing command more than twice unprompted for the same "
    "goal.",
)

SKILL_COPIES = (
    "skills/interactive-decisions/SKILL.md",
    ".agents/skills/interactive-decisions/SKILL.md",
    ".claude/skills/interactive-decisions/SKILL.md",
)

SKILL_STEP_SENTENCES = (
    "State the true reason in its description.",
    "Name any gate or sign-off cost.",
    "Never recommend or omit an option to avoid a gate.",
    "Step 4 governs sign-off requests on gated acts.",
    "For a sign-off request on a gated act, mark no option `(Recommended)`.",
)


def normalized(text: str) -> str:
    """Return `text` with each whitespace run collapsed to one space."""
    return " ".join(text.split())


def read_normalized(relative_path: str) -> str:
    """Return the normalized UTF-8 text of a repository file."""
    return normalized((ROOT / relative_path).read_text(encoding="utf-8"))


class RecommendationRuleTextTest(unittest.TestCase):
    """Required recommendation sentences stay in each copy."""

    def assert_sentences_in(self, copies: tuple, sentences: tuple) -> None:
        """Assert every sentence appears in every named copy."""
        for copy_path in copies:
            text = read_normalized(copy_path)
            for sentence in sentences:
                with self.subTest(copy=copy_path, sentence=sentence):
                    self.assertIn(normalized(sentence), text)

    def test_policy_copies_keep_authorization(self) -> None:
        self.assert_sentences_in(POLICY_COPIES, AUTHORIZATION_SENTENCES)

    def test_policy_copies_keep_carriers(self) -> None:
        self.assert_sentences_in(POLICY_COPIES, CARRIER_SENTENCES)

    def test_skill_copies_keep_step_text(self) -> None:
        self.assert_sentences_in(SKILL_COPIES, SKILL_STEP_SENTENCES)


if __name__ == "__main__":
    unittest.main()
