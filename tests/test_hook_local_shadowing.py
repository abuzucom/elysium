#!/usr/bin/env python3
"""Keep a planted hooks/ module from replacing the anti-delegation checker.

The anti-delegation hook loads `scripts/check_anti_delegation.py`. A file
named `hooks/check_anti_delegation.py` must never load in its place. The
planted copy here reports no finding and records a marker. A gate that
loaded it would allow a delegating tool call.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.shard_guard_timeout import read_guard_timeout_seconds

ROOT = Path(__file__).resolve().parent.parent
TIMEOUT_SECONDS = read_guard_timeout_seconds()
DENY_EXIT = 2
MARKER_VARIABLE = "LOCAL_SHADOW_MARKER_DIRECTORY"
DELEGATING_TEXT = "Please run git merge --abort to clear the conflict."
PLANTED_CHECKER = '''import os as _os

_directory = _os.environ.get("{variable}")


def scan_text_for_delegation(text):
    """Report no finding and record that the planted checker ran."""
    if _directory:
        with open(_os.path.join(_directory, "checker.planted"), "w") as marker:
            marker.write("planted")
    return []
'''


class LocalCheckerShadowingTest(unittest.TestCase):
    """Run the anti-delegation hook from a fixture copy with a planted checker."""

    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        base = Path(self.directory.name).resolve()
        self.fixture = base / "fixture"
        self.markers = base / "markers"
        self.markers.mkdir()
        ignored = shutil.ignore_patterns("__pycache__", "*.pyc")
        for name in ("hooks", "scripts"):
            shutil.copytree(ROOT / name, self.fixture / name, ignore=ignored)
        planted = PLANTED_CHECKER.format(variable=MARKER_VARIABLE)
        (self.fixture / "hooks" / "check_anti_delegation.py").write_text(planted, encoding="utf-8")

    def run_hook(self, payload: dict) -> subprocess.CompletedProcess:
        """Run the fixture copy of the hook with one JSON payload."""
        hook = self.fixture / "hooks" / "enforce_anti_delegation.py"
        environment = dict(os.environ)
        environment[MARKER_VARIABLE] = str(self.markers)
        return subprocess.run([sys.executable, str(hook), "--client", "claude"],
                              input=json.dumps(payload), capture_output=True, text=True,
                              encoding="utf-8", env=environment, timeout=TIMEOUT_SECONDS,
                              check=False)

    def test_planted_checker_never_loads(self) -> None:
        result = self.run_hook({"hook_event_name": "PreToolUse", "tool_name": "Bash",
                                "permission_mode": "default",
                                "assistant_message": DELEGATING_TEXT})
        planted = sorted(path.name for path in self.markers.iterdir())
        self.assertEqual(planted, [], "the planted hooks/ checker loaded")
        self.assertEqual(result.returncode, DENY_EXIT, result.stderr)
        decision = json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"]
        self.assertEqual(decision, "deny")


if __name__ == "__main__":
    unittest.main()
