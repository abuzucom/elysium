#!/usr/bin/env python3
"""Push records flow from the real workflow step into the gate checker.

The tests run the timeline step of `gate-integrity.yml` under Node.js with
recorded API replies. The checker then reads the file that the step wrote.
"""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import check_gate_pr_integrity as integrity

WORKFLOW = ROOT / ".github" / "workflows" / "gate-integrity.yml"
STEP_NAME = "Read approval timeline"
NODE_TIMEOUT_SECONDS = 60
SHA_HEX_LENGTH = 40
HEAD = "a" * SHA_HEX_LENGTH
OTHER = "b" * SHA_HEX_LENGTH
SUITE = "2026-09-30T08:00:00Z"
PUSHED = "2026-09-30T09:00:00Z"
APPROVED = "2026-09-30T10:00:00Z"
LATE_PUSH = "2026-09-30T11:00:00Z"
FORK = {"owner": {"login": "fork-owner"}, "name": "fork-repository"}
# `paginate` tells the two list calls apart by the endpoint it receives.
HARNESS = r"""
const input = JSON.parse(require("fs").readFileSync(0, "utf8"));
const report = { failures: [], warnings: [], requests: [] };
const core = {
  setFailed: (message) => report.failures.push(message),
  warning: (message) => report.warnings.push(message),
};
const github = {
  rest: {
    issues: { listEventsForTimeline: "events" },
    checks: { listSuitesForRef: "suites" },
  },
  paginate: async (endpoint) => input[endpoint],
  request: async (route, options) => {
    report.requests.push({ route, options });
    if (input.activityStatus !== 200) {
      throw Object.assign(new Error("refused"), { status: input.activityStatus });
    }
    return { data: input.activity };
  },
};
const context = {
  payload: { pull_request: { number: 1, head: input.head } },
  repo: { owner: "base-owner", repo: "base-repository" },
};
const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;
const step = new AsyncFunction("core", "context", "github", "require", "process", input.script);
step(core, context, github, require, process).then(
  () => process.stdout.write(JSON.stringify(report)),
  (error) => { console.error(error); process.exitCode = 1; },
);
"""


def read_step_script() -> str:
    """Return the script of the workflow step that writes the timeline."""
    document = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    steps = document["jobs"]["protected-gate-changes"]["steps"]
    return next(step["with"]["script"] for step in steps if step.get("name") == STEP_NAME)


def record_push(after: str, timestamp: str) -> dict:
    """Return one activity record with the extra fields that GitHub sends."""
    return {"id": 1, "before": "0" * SHA_HEX_LENGTH, "after": after, "timestamp": timestamp,
            "activity_type": "push", "actor": {"login": "example"}}


class PushRecordFlowTest(unittest.TestCase):
    """The step output decides whether the checker accepts an approval."""

    def setUp(self) -> None:
        self.node = shutil.which("node")
        self.assertIsNotNone(self.node, "Node.js runs the workflow step. Install Node.js")
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.timeline = self.directory / "gate-timeline.json"

    def run_step(self, activity: list, status: int = 200, repository: dict | None = FORK) -> dict:
        """Run the real step script and return what it called and reported."""
        payload = {
            "script": read_step_script(), "activity": activity, "activityStatus": status,
            "head": {"sha": HEAD, "ref": "fix/example", "repo": repository},
            "events": [{"event": "labeled", "created_at": APPROVED,
                        "label": {"name": integrity.APPROVAL_LABEL}, "actor": {"type": "User"}},
                       {"event": "commented", "created_at": APPROVED}],
            "suites": [{"created_at": SUITE}],
        }
        result = subprocess.run(
            [self.node, "-e", HARNESS], input=json.dumps(payload), capture_output=True,
            text=True, encoding="utf-8", timeout=NODE_TIMEOUT_SECONDS, check=False,
            env={**os.environ, "RUNNER_TEMP": str(self.directory)})
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["failures"], [])
        return report

    def check_change(self) -> tuple[int, str]:
        """Run the checker entry point for one protected change."""
        with patch.object(integrity, "_has_revision", return_value=True), \
                patch.object(integrity, "_changed_paths", return_value=["hooks/x.py"]), \
                patch.object(integrity, "read_local_protected_paths",
                             return_value=((), frozenset())), \
                contextlib.redirect_stderr(io.StringIO()) as stderr:
            code = integrity.main([
                "--base", OTHER, "--head", HEAD, "--pr-number", "1",
                "--labels-json", json.dumps([integrity.APPROVAL_LABEL]),
                "--timeline-json", str(self.timeline)])
        return code, stderr.getvalue()

    def test_reviewed_push_passes(self) -> None:
        report = self.run_step([record_push(HEAD, PUSHED)])
        document = json.loads(self.timeline.read_text(encoding="utf-8"))
        self.assertEqual(document["head_pushes"], [{"after": HEAD, "timestamp": PUSHED}])
        self.assertEqual(report["warnings"], [])
        self.assertEqual(self.check_change(), (0, ""))

    def test_request_names_head_branch(self) -> None:
        report = self.run_step([record_push(HEAD, PUSHED)])
        self.assertEqual(report["requests"], [{
            "route": "GET /repos/{owner}/{repo}/activity",
            "options": {"owner": "fork-owner", "repo": "fork-repository",
                        "ref": "refs/heads/fix/example", "per_page": 100}}])

    def test_later_push_rejects_approval(self) -> None:
        self.run_step([record_push(HEAD, LATE_PUSH), record_push(OTHER, PUSHED)])
        self.assertEqual(self.check_change(), (1, integrity.STALE_APPROVAL_MESSAGE + "\n"))

    def test_moved_branch_rejects_approval(self) -> None:
        self.run_step([record_push(OTHER, LATE_PUSH), record_push(HEAD, PUSHED)])
        self.assertEqual(self.check_change(), (1, integrity.STALE_APPROVAL_MESSAGE + "\n"))

    def test_failed_read_rejects_approval(self) -> None:
        report = self.run_step([], status=403)
        self.assertEqual(report["warnings"], ["head push records are unavailable (HTTP 403)"])
        self.assertEqual(self.check_change(), (1, integrity.STALE_APPROVAL_MESSAGE + "\n"))

    def test_deleted_fork_rejects_approval(self) -> None:
        report = self.run_step([], repository=None)
        self.assertEqual(report["requests"], [])
        self.assertEqual(self.check_change(), (1, integrity.STALE_APPROVAL_MESSAGE + "\n"))

    def test_malformed_record_fails_check(self) -> None:
        for record in ({"after": HEAD}, {"timestamp": PUSHED}, {"after": "x", "timestamp": PUSHED}):
            with self.subTest(record=record):
                self.run_step([record])
                code, message = self.check_change()
                self.assertEqual(code, 1)
                self.assertIn("gate integrity check failed", message)

    def test_missing_push_list_fails(self) -> None:
        self.run_step([record_push(HEAD, PUSHED)])
        document = json.loads(self.timeline.read_text(encoding="utf-8"))
        del document["head_pushes"]
        self.timeline.write_text(json.dumps(document), encoding="utf-8")
        code, message = self.check_change()
        self.assertEqual(code, 1)
        self.assertIn("lacks head pushes", message)

    def test_agreeing_second_passes(self) -> None:
        self.run_step([record_push(HEAD, PUSHED), record_push(HEAD, PUSHED)])
        self.assertEqual(self.check_change(), (0, ""))


if __name__ == "__main__":
    unittest.main()
