#!/usr/bin/env python3
"""Work on a CI label check may name the label (Rule 23 exemption).

A pushed branch diff from the primary branch merge base that adds or removes
a line naming a CI-required label works on the label check. Text from that
branch passes. Uncommitted edits and any other branch keep the block.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPOSITORY_ROOT / "hooks"))
import _gate_core as core
import deny_mcp_github_writes as gate

from tests.shard_guard_timeout import read_guard_timeout_seconds

HOOK_PATH = REPOSITORY_ROOT / "hooks" / "reinject_agents_policy.py"
HOOK_TIMEOUT_SECONDS = read_guard_timeout_seconds()
GIT_TIMEOUT_SECONDS = read_guard_timeout_seconds()
LABEL = sorted(core.CI_REQUIRED_LABELS)[0]
REMINDER = f"The check stays red until a person adds the {LABEL} label."
FIXTURE_PATH = "hooks/check.txt"
IDENTITY = ["-c", "user.name=Example Tester", "-c", "user.email=tester@example.invalid",
            "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null"]


def run_git(root: Path, *arguments: str) -> None:
    """Run one Git command in `root` and fail the test on a nonzero exit."""
    subprocess.run(["git", "-C", str(root), *IDENTITY, *arguments], check=True,
                   capture_output=True, timeout=GIT_TIMEOUT_SECONDS)


def build_repository(test_case: unittest.TestCase, feature_line: str, commit: bool) -> Path:
    """Return a repository on a feature branch that adds `feature_line` to a file."""
    temporary = tempfile.TemporaryDirectory()
    test_case.addCleanup(temporary.cleanup)
    root = Path(temporary.name).resolve()
    run_git(root, "init", "-q", "-b", "main")
    # An approval-protected path, so a label line here counts as label-check work.
    fixture = root / FIXTURE_PATH
    fixture.parent.mkdir(parents=True)
    fixture.write_text(f"base mentions {LABEL}\n", encoding="utf-8")
    run_git(root, "add", FIXTURE_PATH)
    run_git(root, "commit", "-q", "-m", "base")
    run_git(root, "switch", "-q", "-c", "feat/example-work")
    with fixture.open("a", encoding="utf-8") as handle:
        handle.write(feature_line + "\n")
    if commit:
        run_git(root, "commit", "-q", "-am", "feature")
    # Stand in for a push. Only the pushed branch counts as label-check work.
    run_git(root, "update-ref", "refs/remotes/origin/feat/example-work", "HEAD")
    return root


class BranchExemptionTest(unittest.TestCase):
    """The probe reads the diff, not the file content."""

    def test_committed_label_change_exempts(self) -> None:
        root = build_repository(self, f"require {LABEL}", commit=True)
        self.assertTrue(core.branch_changes_ci_label(str(root)))

    def test_uncommitted_label_change_blocks(self) -> None:
        root = build_repository(self, f"require {LABEL}", commit=False)
        self.assertFalse(core.branch_changes_ci_label(str(root)))

    def test_unrelated_change_keeps_block(self) -> None:
        root = build_repository(self, "an unrelated line", commit=True)
        self.assertFalse(core.branch_changes_ci_label(str(root)))
        self.assertTrue(core.ci_label_reminder_blocked(REMINDER, str(root)))

    def test_missing_directory_keeps_block(self) -> None:
        self.assertTrue(core.ci_label_reminder_blocked(REMINDER, None))
        self.assertTrue(core.ci_label_reminder_blocked(REMINDER, "/nonexistent/example"))


class ClientExemptionTest(unittest.TestCase):
    """The MCP gate and the Stop hook honor the exemption through the payload cwd."""

    def test_mcp_write_passes_label_work(self) -> None:
        root = build_repository(self, f"require {LABEL}", commit=True)
        payload = {"tool_name": "mcp__github__add_issue_comment", "cwd": str(root),
                   "tool_input": {"body": REMINDER}}
        self.assertEqual(gate.write_decision(payload, "claude"),
                         ("ask", gate.CONSENT_COMMENT_REASON))

    def test_stop_passes_label_work(self) -> None:
        root = build_repository(self, f"require {LABEL}", commit=True)
        transcript_directory = tempfile.TemporaryDirectory()
        self.addCleanup(transcript_directory.cleanup)
        transcript = Path(transcript_directory.name) / "transcript.jsonl"
        entries = [{"type": "user", "message": {"role": "user", "content": "Fix the check."}},
                   {"type": "assistant", "message": {"role": "assistant",
                                                     "content": [{"type": "text",
                                                                  "text": REMINDER}]}}]
        transcript.write_text("\n".join(json.dumps(entry) for entry in entries) + "\n",
                              encoding="utf-8")
        payload = {"hook_event_name": "Stop", "cwd": str(root),
                   "transcript_path": str(transcript), "stop_hook_active": False}
        environment = dict(os.environ, CLAUDE_PROJECT_DIR=str(REPOSITORY_ROOT))
        result = subprocess.run([sys.executable, str(HOOK_PATH), "--client", "claude"],
                                input=json.dumps(payload), capture_output=True, text=True,
                                env=environment, check=False, timeout=HOOK_TIMEOUT_SECONDS)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "")


if __name__ == "__main__":
    unittest.main()
