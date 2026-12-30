#!/usr/bin/env python3
"""The trusted wrapper refuses outbound text that names the gate approval label.

Comments, issue writes, and pull request writes all read their body through
`read_comment_draft`. Titles pass through `_rest_call`. Each refuses text
that names the label or its check (Rule 23).
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPOSITORY_ROOT / "scripts"))

import trusted_gh

SAFE_DRAFT_OPEN = trusted_gh._safe_draft_open_supported()
NO_SAFE_DRAFT_OPEN = "this platform lacks dir_fd and O_NOFOLLOW, so posting refuses"
REPOSITORY = "example-owner/example-repo"
REMINDER_BODY = (b"## Risks\n\n`protected-gate-changes` fails until a person adds the "
                 b"`gate-change-approved` label after the latest push.\n")
CLEAN_BODY = b"## Summary\n\n- Add the hook.\n"
DRAFT_NAME = ".comment-drafts/body.md"


class DraftRepository:
    """A temporary checkout root holding a .comment-drafts directory."""

    def __init__(self, test_case: unittest.TestCase):
        temporary = tempfile.TemporaryDirectory()
        test_case.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        (self.root / ".git").mkdir()
        self.drafts = self.root / trusted_gh.COMMENT_DRAFT_DIRECTORY
        self.drafts.mkdir()

    def draft(self, content: bytes) -> None:
        """Write the draft body."""
        (self.drafts / "body.md").write_bytes(content)


@unittest.skipUnless(SAFE_DRAFT_OPEN, NO_SAFE_DRAFT_OPEN)
class DraftLabelReminderTest(unittest.TestCase):
    """A draft that names the label fails before any GitHub call."""

    def setUp(self):
        self.repository = DraftRepository(self)
        patcher = patch.object(trusted_gh, "repository_target", return_value=REPOSITORY)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_comment_draft_refuses_reminder(self) -> None:
        self.repository.draft(REMINDER_BODY)
        with self.assertRaises(ValueError) as caught:
            trusted_gh.read_comment_draft(self.repository.root, DRAFT_NAME)
        self.assertIn("Rule 23", str(caught.exception))

    def test_comment_post_refuses_reminder(self) -> None:
        self.repository.draft(REMINDER_BODY)
        with self.assertRaises(ValueError):
            trusted_gh.comment_arguments(self.repository.root, "comment",
                                         ["pr", "9", "--body-file", DRAFT_NAME])

    def test_pull_create_refuses_reminder(self) -> None:
        self.repository.draft(REMINDER_BODY)
        arguments = ["pr", "create", "--draft", "--title", "feat: add hook",
                     "--body-file", DRAFT_NAME, "--base", "main"]
        with patch.object(trusted_gh, "repository_branch", return_value="feat/x"):
            with self.assertRaises(trusted_gh.RestWriteError):
                trusted_gh.pull_rest_request(self.repository.root, arguments)

    def test_pull_title_refuses_reminder(self) -> None:
        self.repository.draft(CLEAN_BODY)
        arguments = ["pr", "edit", "4", "--body-file", DRAFT_NAME,
                     "--title", "needs gate-change-approved"]
        with self.assertRaises(trusted_gh.RestWriteError):
            trusted_gh.pull_rest_request(self.repository.root, arguments)

    def test_clean_draft_still_posts(self) -> None:
        self.repository.draft(CLEAN_BODY)
        arguments, stdin = trusted_gh.comment_arguments(
            self.repository.root, "comment", ["pr", "9", "--body-file", DRAFT_NAME])
        self.assertEqual(arguments[:3], ["api", "-X", "POST"])
        self.assertEqual(json.loads(stdin), {"body": CLEAN_BODY.decode("ascii")})


if __name__ == "__main__":
    unittest.main()
