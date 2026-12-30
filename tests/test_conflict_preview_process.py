"""Exercise the timeout with a child process that stays alive until stopped."""

import os
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hooks"))
import _gate_core as core


class PreviewProcessTest(unittest.TestCase):
    """The preview stops a running subprocess when its time limit expires."""

    def test_running_preview_stops_on_timeout(self) -> None:
        child_runtime = 30
        started = time.monotonic()
        context = {
            "command": [sys.executable],
            "deadline": started + core.CONFLICT_PREVIEW_TOTAL_SECONDS,
            "environment": dict(os.environ),
        }
        # A normal Git command can exit before the runner checks whether it is alive.
        arguments = ["-c", f"import time; time.sleep({child_runtime})"]
        with mock.patch.object(core, "CONFLICT_PREVIEW_TIMEOUT_SECONDS", 0):
            with self.assertRaisesRegex(core.PreviewFailure, "did not finish within its limits"):
                core._run_preview_git(context, arguments)
        self.assertLess(time.monotonic() - started, core.CONFLICT_PREVIEW_TOTAL_SECONDS)
