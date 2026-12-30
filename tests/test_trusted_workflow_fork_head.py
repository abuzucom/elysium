#!/usr/bin/env python3
"""The workflows that judge a pull request work for a fork without its checkout.

`actions/checkout` refuses a fork head under `pull_request_target`. Each
workflow checks out the base and reads the head as Git objects.
"""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import check_compliance_tree
import check_gate_pr_integrity as integrity

WORKFLOWS = ROOT / ".github" / "workflows"
GATE = "gate-integrity.yml"
COMPLIANCE = "immutable-conflict-check.yml"
FETCH_STEP = "Fetch the exact pull request head objects"
PULL_NUMBER = 7
STEP_TIMEOUT_SECONDS = 60
GIT_STATE = {
    "GIT_AUTHOR_NAME": "Fixture", "GIT_AUTHOR_EMAIL": "1234567+fixture@users.noreply.github.com",
    "GIT_COMMITTER_NAME": "Fixture",
    "GIT_COMMITTER_EMAIL": "1234567+fixture@users.noreply.github.com",
    "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
}


def load_workflow(name: str) -> dict:
    """Return one parsed workflow. PyYAML reads a bare `on` key as True."""
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


def list_steps(name: str) -> list[dict]:
    """Return the steps of the only job in one workflow."""
    (job,) = load_workflow(name)["jobs"].values()
    return job["steps"]


def run_git(repository: Path, *arguments: str) -> str:
    """Run one isolated Git command and return its stripped output."""
    return subprocess.run(
        ["git", "-C", str(repository), *arguments], capture_output=True, text=True, check=True,
        env={**os.environ, **GIT_STATE}).stdout.strip()


def commit_file(repository: Path, name: str) -> str:
    """Commit one file and return the commit ID."""
    (repository / name).write_text(f"{name}\n", encoding="utf-8")
    run_git(repository, "add", name)
    run_git(repository, "commit", "-q", "-m", f"docs: add {name}")
    return run_git(repository, "rev-parse", "HEAD")


class WorkflowShapeTest(unittest.TestCase):
    """Both workflows run from the base and never check out the head."""

    def test_base_supplies_workflow(self) -> None:
        for name in (GATE, COMPLIANCE):
            with self.subTest(workflow=name):
                self.assertEqual(set(load_workflow(name)[True]), {"pull_request_target"})

    def test_only_base_checked_out(self) -> None:
        for name in (GATE, COMPLIANCE):
            checkouts = [step["with"] for step in list_steps(name)
                         if step.get("uses", "").startswith("actions/checkout@")]
            with self.subTest(workflow=name):
                self.assertEqual(len(checkouts), 1)
                self.assertEqual(checkouts[0]["path"], "trusted-base")
                self.assertNotIn("head", str(checkouts[0]).lower())
                # Every branch of this repository arrives with the base.
                self.assertEqual(checkouts[0]["fetch-depth"], 0)
                self.assertIs(checkouts[0]["persist-credentials"], False)


class TemplateFormTest(unittest.TestCase):
    """Without a pin, the template accepts each complete form and no mixture."""

    checkers = check_compliance_tree._load_checkers()

    def check(self, environment: dict, checks_out_head: bool) -> list[str]:
        """Return the violations of the workflow with replaced inputs and steps."""
        document = load_workflow(COMPLIANCE)
        document["on"] = document.pop(True)
        document["env"] = environment
        job = document["jobs"]["immutable-compliance"]
        job["steps"] = check_compliance_tree._trusted_steps(checks_out_head=checks_out_head)
        return check_compliance_tree._workflow_violations(
            yaml.safe_dump(document), ".github/workflows/other.yml",
            self.checkers["check_persist_credentials"])

    def test_complete_forms_pass(self) -> None:
        for environment, checks_out_head in (
                (check_compliance_tree.TRUSTED_ENVIRONMENT, False),
                (check_compliance_tree.HEAD_CHECKOUT_ENVIRONMENT, True)):
            with self.subTest(checks_out_head=checks_out_head):
                self.assertEqual(self.check(environment, checks_out_head), [])

    def test_mixed_forms_fail(self) -> None:
        for environment, checks_out_head in (
                (check_compliance_tree.TRUSTED_ENVIRONMENT, True),
                (check_compliance_tree.HEAD_CHECKOUT_ENVIRONMENT, False)):
            with self.subTest(checks_out_head=checks_out_head):
                self.assertIn(".github/workflows/other.yml: pull_request_target job schema is not "
                              "trusted", self.check(environment, checks_out_head))


class ForkHeadTest(unittest.TestCase):
    """A fork commit exists only under refs/pull of the base repository."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.workspace = Path(temporary.name)
        self.origin = origin = self.workspace / "origin"
        origin.mkdir()
        run_git(origin, "init", "-q", "-b", "main")
        self.base = commit_file(origin, "base.md")
        self.checkout = self.workspace / "trusted-base"
        run_git(origin, "checkout", "-q", "--detach")
        self.head = commit_file(origin, "fork.md")
        run_git(origin, "update-ref", f"refs/pull/{PULL_NUMBER}/head", self.head)
        run_git(origin, "checkout", "-q", "main")
        subprocess.run(["git", "clone", "-q", "--no-local", str(origin), str(self.checkout)],
                       check=True, capture_output=True, env={**os.environ, **GIT_STATE})

    def move_head(self, start: str, name: str) -> None:
        """Point the pull request at a new commit on top of `start`."""
        run_git(self.origin, "checkout", "-q", "--detach", start)
        run_git(self.origin, "update-ref", f"refs/pull/{PULL_NUMBER}/head",
                commit_file(self.origin, name))

    def run_fetch_step(self, number: int) -> subprocess.CompletedProcess:
        """Run the workflow's own fetch command in the workspace."""
        (command,) = [step["run"] for step in list_steps(COMPLIANCE)
                      if step.get("name") == FETCH_STEP]
        return subprocess.run(
            ["bash", "-e", "-c", command], cwd=self.workspace, capture_output=True, text=True,
            check=False, timeout=STEP_TIMEOUT_SECONDS,
            env={**os.environ, **GIT_STATE, "PR_HEAD_SHA": self.head, "PR_NUMBER": str(number)})

    @unittest.skipIf(sys.platform == "win32", "The workflow step runs under bash on Linux")
    def test_fork_head_scans(self) -> None:
        self.assertFalse(integrity._has_revision(self.checkout, self.head))
        result = self.run_fetch_step(PULL_NUMBER)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.checkout / "fork.md").exists())
        checkers = check_compliance_tree._load_checkers()
        self.assertEqual(
            check_compliance_tree._scan_tree(self.checkout, self.head, checkers), [])
        self.assertEqual(
            integrity._changed_paths(self.checkout, self.base, self.head), ["fork.md"])

    @unittest.skipIf(sys.platform == "win32", "The workflow step runs under bash on Linux")
    def test_present_head_skips_fetch(self) -> None:
        run_git(self.checkout, "fetch", "-q", "origin", f"refs/pull/{PULL_NUMBER}/head")
        run_git(self.checkout, "remote", "remove", "origin")
        self.assertEqual(self.run_fetch_step(PULL_NUMBER).returncode, 0)

    @unittest.skipIf(sys.platform == "win32", "The workflow step runs under bash on Linux")
    def test_later_push_keeps_head(self) -> None:
        # The scan still reads the commit of the event, not the newer one.
        self.move_head(self.head, "later.md")
        self.assertEqual(self.run_fetch_step(PULL_NUMBER).returncode, 0)
        self.assertEqual(
            integrity._changed_paths(self.checkout, self.base, self.head), ["fork.md"])

    @unittest.skipIf(sys.platform == "win32", "The workflow step runs under bash on Linux")
    def test_replaced_head_fails_scan(self) -> None:
        # A force push removes the event commit from the pull request.
        self.move_head(self.base, "replaced.md")
        self.run_fetch_step(PULL_NUMBER)
        self.assertFalse(integrity._has_revision(self.checkout, self.head))
        with self.assertRaises(RuntimeError):
            check_compliance_tree._scan_tree(
                self.checkout, self.head, check_compliance_tree._load_checkers())

    @unittest.skipIf(sys.platform == "win32", "The workflow step runs under bash on Linux")
    def test_unknown_pull_fails(self) -> None:
        self.assertNotEqual(self.run_fetch_step(PULL_NUMBER + 1).returncode, 0)


if __name__ == "__main__":
    unittest.main()
