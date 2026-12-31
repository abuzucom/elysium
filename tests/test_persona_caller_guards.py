#!/usr/bin/env python3
"""Verify the guards of every model review caller in this repository."""
import json
import re
import unittest
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
ENGINE_PREFIX = "abuzucom/agents-personas/.github/workflows/"
COMMIT = re.compile(r"\A[0-9a-f]{40}\Z")
LABEL_CONDITION = (
    "contains(github.event.pull_request.labels.*.name, '{name}-scan-requested') && "
    "(github.event.action != 'unlabeled' || github.event.label.name == 'stop-requested') && "
    "github.event.pull_request.head.repo.full_name == github.repository"
)
ALWAYS_CONDITION = (
    "github.event.workflow_run.event == 'pull_request_target' && "
    "github.event.workflow_run.conclusion == 'success' && "
    "github.event.workflow_run.head_repository.full_name == github.repository"
)
LABEL_EVENTS = {"pull_request_target": {"types": ["labeled", "synchronize", "unlabeled"]}}
EXPECTED_CHECKS = {
    "persona-review.yml": {"foucault", "euler", "freeman"},
    "persona-review-labels.yml": {"adorno", "generay", "havel"},
}


def review_callers() -> list[tuple[str, str, dict]]:
    """Return the file name, job name, and job of every engine call."""
    found = []
    for path in sorted(WORKFLOWS.glob("*.y*ml")):
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
        for name, job in document["jobs"].items():
            if str(job.get("uses", "")).startswith(ENGINE_PREFIX):
                found.append((path.name, name, job))
    return found


class PersonaCallerGuardTest(unittest.TestCase):
    """A fork must never reach the provider key through any caller."""

    def test_every_persona_has_caller(self):
        found = {}
        for file_name, job_name, _ in review_callers():
            found.setdefault(file_name, set()).add(job_name)
        self.assertEqual(found, EXPECTED_CHECKS)

    def test_callers_refuse_fork_heads(self):
        for file_name, job_name, job in review_callers():
            with self.subTest(file=file_name, job=job_name):
                self.assertIs(job["with"].get("same_repository_only"), True)

    def test_callers_fail_on_block(self):
        for file_name, job_name, job in review_callers():
            with self.subTest(file=file_name, job=job_name):
                self.assertIs(job["with"].get("fail_on_block"), True)

    def test_callers_share_one_pin(self):
        pins = set()
        for file_name, job_name, job in review_callers():
            with self.subTest(file=file_name, job=job_name):
                pin = job["uses"].rpartition("@")[2]
                self.assertRegex(pin, COMMIT)
                self.assertEqual(job["with"]["personas_ref"], pin)
                pins.add(pin)
        self.assertEqual(len(pins), 1)

    def test_label_callers_match_condition(self):
        for file_name, job_name, job in review_callers():
            if file_name != "persona-review-labels.yml":
                continue
            with self.subTest(job=job_name):
                condition = " ".join(job["if"].split())
                self.assertEqual(condition, LABEL_CONDITION.format(name=job_name))

    def test_always_callers_match_condition(self):
        for file_name, job_name, job in review_callers():
            if file_name != "persona-review.yml":
                continue
            with self.subTest(job=job_name):
                self.assertEqual(" ".join(job["if"].split()), ALWAYS_CONDITION)

    def test_label_workflow_events(self):
        document = yaml.safe_load(
            (WORKFLOWS / "persona-review-labels.yml").read_text(encoding="utf-8"))
        self.assertEqual(document["on"], LABEL_EVENTS)

    def test_stop_notice_condition(self):
        document = yaml.safe_load(
            (WORKFLOWS / "stop-requested-notice.yml").read_text(encoding="utf-8"))
        conditions = [job.get("if") for job in document["jobs"].values()]
        self.assertEqual(conditions, ["github.event.label.name == 'stop-requested'"])

    def test_manifest_pins_label_caller(self):
        manifest = json.loads(
            (REPO_ROOT / ".compliance-tree-exemptions.json").read_text(encoding="utf-8"))
        entry = manifest["pull_request_target"][".github/workflows/persona-review-labels.yml"]
        called = {job["uses"] for name, _, job in review_callers()
                  if name == "persona-review-labels.yml"}
        self.assertEqual(called, set(entry["reusable_workflows"]))


if __name__ == "__main__":
    unittest.main()
