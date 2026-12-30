#!/usr/bin/env python3
"""Cover safe advisory prose-check wiring in GitHub Actions."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SYNC_WORKFLOW = ROOT / ".github" / "workflows" / "sync-check.yml"
REUSABLE_WORKFLOW = ROOT / ".github" / "workflows" / "agents-compliance.yml"
INTEGRITY_WORKFLOW = ROOT / ".github" / "workflows" / "gate-integrity.yml"


class AdvisoryWorkflowTest(unittest.TestCase):
    """Workflow source keeps untrusted metadata outside shell text."""

    def test_sync_workflow_pr_checker(self):
        text = SYNC_WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("python scripts/check_pull_request_message.py", text)
        self.assertIn("if: github.event_name == 'pull_request'", text)
        self.assertNotIn("github.event.pull_request.title", text)
        self.assertNotIn("github.event.pull_request.body", text)

    def test_sync_workflow_runs_authorship_checkers(self):
        # The reusable pr-checks job runs the banned-agent, identity, and
        # attribution checkers on drafts too. This workflow keeps the
        # commit-range external reference check.
        text = SYNC_WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("python scripts/check_external_pr_refs.py", text)
        self.assertIn("fetch-depth: 0", text)
        self.assertIn("PR_BASE_SHA", text)
        self.assertIn("PR_HEAD_SHA", text)

    def test_reusable_workflow_avoids_ref_interpolation(self):
        text = REUSABLE_WORKFLOW.read_text(encoding="utf-8")
        # Match block lines that are blank or hold content indented ten or more spaces or tabs.
        # The two line forms share no input, which bounds backtracking on a failed match.
        run_blocks = re.findall(
            r"run:[ \t]*[|>-]?[ \t]*\n((?:[ \t]*\n|[ \t]{10,}[^ \t\n][^\n]*\n)+)", text)
        self.assertTrue(run_blocks)
        combined = "\n".join(run_blocks)
        self.assertNotIn("github.event.pull_request.base.ref", combined)
        self.assertNotIn("github.event.pull_request.head.sha", combined)
        self.assertIn("PR_BASE_SHA", text)
        self.assertIn("PR_HEAD_SHA", text)

    def test_every_checkout_disables_persisted_credentials(self):
        for workflow in (SYNC_WORKFLOW, REUSABLE_WORKFLOW):
            text = workflow.read_text(encoding="utf-8")
            checkout_count = text.count("actions/checkout@")
            self.assertGreater(checkout_count, 0)
            self.assertEqual(
                checkout_count,
                text.count("persist-credentials: false"),
            )

    def test_changelog_jobs_full_history(self):
        workflow_jobs = (
            (SYNC_WORKFLOW, "check-sync"),
            (REUSABLE_WORKFLOW, "static-checks"),
        )
        for workflow, job in workflow_jobs:
            text = workflow.read_text(encoding="utf-8")
            section = text.split(f"  {job}:", 1)[1]
            self.assertIn("fetch-depth: 0", section)
            self.assertIn("python scripts/check_changelog.py --base", section)

    def test_workflows_enforce_complete_gate_adoption(self):
        for workflow in (SYNC_WORKFLOW, REUSABLE_WORKFLOW):
            text = workflow.read_text(encoding="utf-8")
            self.assertIn("python scripts/check_gate_adoption.py", text)
            self.assertIn("python scripts/check_hook_launchers.py", text)

    def test_integrity_workflow_base_code(self):
        text = INTEGRITY_WORKFLOW.read_text(encoding="utf-8")
        # The default branch supplies the workflow file only under this trigger.
        self.assertIn("\n  pull_request_target:\n", text)
        self.assertNotIn("\n  pull_request:\n", text)
        self.assertIn("github.event.pull_request.base.sha", text)
        self.assertIn("python scripts/check_gate_pr_integrity.py", text)
        self.assertIn("persist-credentials: false", text)


if __name__ == "__main__":
    unittest.main()
