#!/usr/bin/env python3
"""Failure paths of the CI label check keep the block (Rule 23).

A probe failure, an unusable primary branch file, an unreadable transcript, and
malformed transcript lines all leave the label reminder blocked.
"""
import importlib.util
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
REMINDER = f"Waiting on the {LABEL} label."
BASE_REFS = ("refs/heads/main",)
IDENTITY = ["-c", "user.name=Example Tester", "-c", "user.email=tester@example.invalid",
            "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null"]


def load_hook():
    """Load the reinjection hook by path under a private module name."""
    spec = importlib.util.spec_from_file_location("reinject_label_paths", HOOK_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def build_repository(test_case: unittest.TestCase) -> Path:
    """Return a repository with one commit on main."""
    temporary = tempfile.TemporaryDirectory()
    test_case.addCleanup(temporary.cleanup)
    root = Path(temporary.name).resolve()
    for arguments in (["init", "-q", "-b", "main"], ["commit", "-q", "--allow-empty", "-m", "base"]):
        subprocess.run(["git", "-C", str(root), *IDENTITY, *arguments], check=True,
                       capture_output=True, timeout=GIT_TIMEOUT_SECONDS)
    return root


class ProbeFailureTest(unittest.TestCase):
    """Every probe failure returns None."""

    def test_probe_without_git_unknown(self) -> None:
        root = build_repository(self)
        with patch.object(_git_probe, "_trusted_git", return_value=""):
            self.assertIsNone(_git_probe.diff_changes_lines(str(root), BASE_REFS, LABEL))

    def test_probe_without_base_unknown(self) -> None:
        root = build_repository(self)
        missing = ("refs/heads/absent-base",)
        self.assertIsNone(_git_probe.diff_changes_lines(str(root), missing, LABEL))

    def test_probe_bad_pattern_unknown(self) -> None:
        root = build_repository(self)
        self.assertIsNone(_git_probe.diff_changes_lines(str(root), BASE_REFS, "("))

    def test_unusable_primary_file_blocks(self) -> None:
        root = build_repository(self)
        (root / "hooks" / "primary-branch.txt").mkdir(parents=True)
        self.assertFalse(core.branch_changes_ci_label(str(root)))


class TranscriptShapeTest(unittest.TestCase):
    """Malformed transcript lines and entries never count as a human prompt."""

    def setUp(self):
        self.hook = load_hook()

    def test_entry_without_content_ignored(self) -> None:
        self.assertFalse(self.hook._is_human_prompt({"type": "user", "message": {}}))

    def test_malformed_lines_skipped(self) -> None:
        lines = ["not json", json.dumps(["a", "list"]),
                 json.dumps({"type": "user", "message": {"content": "Hi."}}),
                 json.dumps({"type": "assistant", "message": {"content": REMINDER}})]
        self.assertEqual(self.hook._latest_turn("\n".join(lines)), [REMINDER])


class UnreadableTranscriptTest(unittest.TestCase):
    """The last message field still blocks when the transcript cannot be read."""

    def test_unreadable_transcript_still_blocks(self) -> None:
        payload = {"hook_event_name": "Stop", "cwd": "/nonexistent/example",
                   "transcript_path": "/nonexistent/example/transcript.jsonl",
                   "stop_hook_active": False, "last_assistant_message": REMINDER}
        environment = dict(os.environ, CLAUDE_PROJECT_DIR=str(REPOSITORY_ROOT))
        result = subprocess.run([sys.executable, str(HOOK_PATH), "--client", "claude"],
                                input=json.dumps(payload), capture_output=True, text=True,
                                env=environment, check=False, timeout=HOOK_TIMEOUT_SECONDS)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout).get("decision"), "block")


if __name__ == "__main__":
    unittest.main()
