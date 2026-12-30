#!/usr/bin/env python3
"""Gate approval covers only the commit that the head branch last received."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import check_gate_pr_integrity as integrity

WORKFLOW = ROOT / ".github" / "workflows" / "gate-integrity.yml"
SHA_HEX_LENGTH = 40
REVIEWED = "a" * SHA_HEX_LENGTH
UNREVIEWED = "b" * SHA_HEX_LENGTH
DELETED = "0" * SHA_HEX_LENGTH
EARLY = "2026-09-30T08:00:00Z"
FIRST_PUSH = "2026-09-30T09:00:00Z"
APPROVED = "2026-09-30T10:00:00Z"
SECOND_PUSH = "2026-09-30T11:00:00Z"


def push(after: str, timestamp: str) -> dict:
    """Return one reduced push record of the head branch."""
    return {"after": after, "timestamp": timestamp}


def timeline(pushes: list, approved_at: str = APPROVED) -> dict:
    """Return a timeline with one approval and an early check suite."""
    return {
        "events": [{"event": "labeled", "created_at": approved_at,
                    "label": integrity.APPROVAL_LABEL, "actor_type": "User"}],
        "head_suite_times": [EARLY],
        "head_pushes": pushes,
    }


class PushApprovalTest(unittest.TestCase):
    """An approval older than the last push to the head branch is stale."""

    def test_fast_forward_after_approval_stale(self):
        # The second commit gained its check suite earlier on another branch.
        pushes = [push(UNREVIEWED, SECOND_PUSH), push(REVIEWED, FIRST_PUSH)]
        self.assertFalse(integrity.approval_is_current(timeline(pushes), UNREVIEWED))

    def test_approval_after_push_passes(self):
        pushes = [push(REVIEWED, FIRST_PUSH), push(UNREVIEWED, EARLY)]
        self.assertTrue(integrity.approval_is_current(timeline(pushes), REVIEWED))

    def test_record_order_is_ignored(self):
        pushes = [push(REVIEWED, FIRST_PUSH), push(UNREVIEWED, SECOND_PUSH)]
        self.assertFalse(integrity.approval_is_current(timeline(pushes), UNREVIEWED))

    def test_lagging_push_record_stale(self):
        self.assertFalse(integrity.approval_is_current(
            timeline([push(REVIEWED, FIRST_PUSH)]), UNREVIEWED))

    def test_missing_push_record_stale(self):
        self.assertFalse(integrity.approval_is_current(timeline([]), REVIEWED))

    def test_deleted_branch_stale(self):
        pushes = [push(DELETED, SECOND_PUSH), push(REVIEWED, FIRST_PUSH)]
        self.assertFalse(integrity.approval_is_current(timeline(pushes), REVIEWED))

    def test_shared_second_must_agree(self):
        pushes = [push(REVIEWED, FIRST_PUSH), push(UNREVIEWED, FIRST_PUSH)]
        self.assertFalse(integrity.approval_is_current(timeline(pushes), REVIEWED))

    def test_approval_in_push_second_stale(self):
        document = timeline([push(REVIEWED, APPROVED)])
        self.assertFalse(integrity.approval_is_current(document, REVIEWED))


class PushRecordParsingTest(unittest.TestCase):
    """Absent or malformed push records fail closed."""

    def load(self, document: dict) -> dict:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "timeline.json"
            path.write_text(json.dumps(document), encoding="utf-8")
            return integrity.load_timeline(path)

    def test_valid_records_load(self):
        document = timeline([push(REVIEWED, FIRST_PUSH)])
        self.assertEqual(self.load(document), document)

    def test_malformed_records_are_rejected(self):
        for pushes in (None, {}, ["x"], [push("short", FIRST_PUSH)],
                       [push(REVIEWED, "soon")], [{"timestamp": FIRST_PUSH}]):
            with self.subTest(pushes=pushes), self.assertRaises(ValueError):
                self.load(timeline(pushes))


class PushRecordWorkflowTest(unittest.TestCase):
    """The workflow reads push records from the head repository and branch."""

    def test_workflow_reads_head_activity(self):
        text = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("GET /repos/{owner}/{repo}/activity", text)
        self.assertIn("ref: `refs/heads/${pullRequest.head.ref}`", text)
        self.assertIn("head_pushes:", text)


if __name__ == "__main__":
    unittest.main()
