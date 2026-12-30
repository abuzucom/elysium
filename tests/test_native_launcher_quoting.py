#!/usr/bin/env python3
"""Native launcher commands split the same way on every platform."""
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import check_native_hook_launchers as launchers

GEMINI_COMMAND = 'python "$GEMINI_PROJECT_DIR"/hooks/native_client_gate.py --client gemini'


class LauncherQuotingTest(unittest.TestCase):
    """The quoted Gemini root expands to a plain path on Windows too."""

    def test_windows_split_drops_quotes(self):
        with mock.patch.object(launchers.sys, "platform", "win32"):
            arguments = launchers.launch_arguments(GEMINI_COMMAND, ROOT)
        self.assertEqual(arguments, ["python", f"{ROOT}/hooks/native_client_gate.py",
                                     "--client", "gemini"])

    def test_posix_split_matches_windows(self):
        with mock.patch.object(launchers.sys, "platform", "linux"):
            posix = launchers.launch_arguments(GEMINI_COMMAND, ROOT)
        with mock.patch.object(launchers.sys, "platform", "win32"):
            windows = launchers.launch_arguments(GEMINI_COMMAND, ROOT)
        self.assertEqual(posix, windows)


if __name__ == "__main__":
    unittest.main()
