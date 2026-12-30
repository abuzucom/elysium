#!/usr/bin/env python3
"""Only pushed label work unlocks the CI label exemption (Rule 23).

A push runs the approval check on protected paths. Uncommitted edits and
unpushed commits cost nothing, so they keep the block. A human prompt that
names the label grants no exemption either. Injected text can look like a
human prompt in the transcript.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPOSITORY_ROOT / "hooks"))
import _gate_core as core
import _git_probe

from tests.shard_guard_timeout import read_guard_timeout_seconds

HOOK_PATH = REPOSITORY_ROOT / "hooks" / "reinject_agents_policy.py"
HOOK_TIMEOUT_SECONDS = read_guard_timeout_seconds()
GIT_TIMEOUT_SECONDS = read_guard_timeout_seconds()
LABEL = sorted(core.CI_REQUIRED_LABELS)[0]
REMINDER = f"The check stays red until a person adds the {LABEL} label."
FEATURE_BRANCH = "feat/example-work"
FIXTURE_PATH = "hooks/check.txt"
IDENTITY = ["-c", "user.name=Example Tester", "-c", "user.email=tester@example.invalid",
            "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null"]


def run_git(root: Path, *arguments: str) -> None:
    """Run one Git command in `root` and fail the test on a nonzero exit."""
    subprocess.run(["git", "-C", str(root), *IDENTITY, *arguments], check=True,
                   capture_output=True, timeout=GIT_TIMEOUT_SECONDS)


def record_push(root: Path) -> None:
    """Point the origin tracking ref of the feature branch at HEAD, as a push does."""
    run_git(root, "update-ref", f"refs/remotes/origin/{FEATURE_BRANCH}", "HEAD")


def write_label_line(root: Path) -> None:
    """Append a label line to the protected fixture."""
    with (root / FIXTURE_PATH).open("a", encoding="utf-8") as handle:
        handle.write(f"require {LABEL}\n")


def feature_repository(test_case: unittest.TestCase) -> Path:
    """Return a repository on a feature branch with a protected fixture on main."""
    temporary = tempfile.TemporaryDirectory()
    test_case.addCleanup(temporary.cleanup)
    root = Path(temporary.name).resolve()
    run_git(root, "init", "-q", "-b", "main")
    fixture = root / FIXTURE_PATH
    fixture.parent.mkdir(parents=True)
    fixture.write_text("base line\n", encoding="utf-8")
    run_git(root, "add", FIXTURE_PATH)
    run_git(root, "commit", "-q", "-m", "base")
    run_git(root, "switch", "-q", "-c", FEATURE_BRANCH)
    return root


class PushedExemptionTest(unittest.TestCase):
    """The probe reads the pushed branch, not local state."""

    def test_pushed_label_line_exempts(self) -> None:
        root = feature_repository(self)
        write_label_line(root)
        run_git(root, "commit", "-q", "-am", "feature")
        record_push(root)
        self.assertTrue(core.branch_changes_ci_label(str(root)))

    def test_unpushed_commit_keeps_block(self) -> None:
        root = feature_repository(self)
        write_label_line(root)
        run_git(root, "commit", "-q", "-am", "feature")
        self.assertFalse(core.branch_changes_ci_label(str(root)))

    def test_edit_after_push_blocks(self) -> None:
        root = feature_repository(self)
        run_git(root, "commit", "-q", "--allow-empty", "-m", "feature")
        record_push(root)
        write_label_line(root)
        self.assertFalse(core.branch_changes_ci_label(str(root)))

    def test_detached_head_keeps_block(self) -> None:
        root = feature_repository(self)
        write_label_line(root)
        run_git(root, "commit", "-q", "-am", "feature")
        record_push(root)
        run_git(root, "switch", "-q", "--detach", "HEAD")
        self.assertFalse(core.branch_changes_ci_label(str(root)))

    def test_probe_without_git_unknown(self) -> None:
        root = feature_repository(self)
        with patch.object(_git_probe, "_trusted_git", return_value=""):
            self.assertIsNone(_git_probe.pushed_head(str(root)))


class HumanPromptTest(unittest.TestCase):
    """A prompt that names the label does not unlock the Stop check."""

    def test_prompt_naming_label_blocks(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        transcript = Path(directory.name) / "transcript.jsonl"
        entries = [{"type": "user", "message": {"role": "user",
                                                "content": f"What does {LABEL} do?"}},
                   {"type": "assistant", "message": {"role": "assistant",
                                                     "content": [{"type": "text",
                                                                  "text": REMINDER}]}}]
        transcript.write_text("\n".join(json.dumps(entry) for entry in entries) + "\n",
                              encoding="utf-8")
        payload = {"hook_event_name": "Stop", "cwd": directory.name,
                   "transcript_path": str(transcript), "stop_hook_active": False}
        environment = dict(os.environ, CLAUDE_PROJECT_DIR=str(REPOSITORY_ROOT))
        result = subprocess.run([sys.executable, str(HOOK_PATH), "--client", "claude"],
                                input=json.dumps(payload), capture_output=True, text=True,
                                env=environment, check=False, timeout=HOOK_TIMEOUT_SECONDS)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout).get("decision"), "block")


if __name__ == "__main__":
    unittest.main()
