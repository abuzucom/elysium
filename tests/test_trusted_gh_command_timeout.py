#!/usr/bin/env python3
"""The GitHub CLI wrapper stops a stalled command and reports an unknown result."""
import contextlib
import functools
import io
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from scripts import trusted_gh

COMMAND_LIMIT_SECONDS = 120
CHILD_SLEEP_SECONDS = 60
SHORT_LIMIT_SECONDS = 0.5
# The bound leaves room for a slow process start on a loaded runner.
STOP_BOUND_SECONDS = 15
CHILD_EXIT_CODE = 3
STALLED_CHILD = ["-c", f"import time; time.sleep({CHILD_SLEEP_SECONDS})"]
FINISHED_CHILD = ["-c", "print('child output')"]
FAILED_CHILD = ["-c", "import sys; print('child error', file=sys.stderr); "
                f"sys.exit({CHILD_EXIT_CODE})"]


class CommandTimeoutTest(unittest.TestCase):
    """Every requested command carries a limit, and the limit stops the child."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.repository = Path(temporary.name)
        # The Python interpreter stands in for a gh binary that stalls.
        resolver = patch.object(trusted_gh, "resolve_gh", return_value=sys.executable)
        resolver.start()
        self.addCleanup(resolver.stop)

    def execute(self, verify, input_text: str | None = None) -> tuple:
        """Run the real command path with a short limit and a stalled child."""
        limited = functools.partial(trusted_gh.run_gh, timeout=SHORT_LIMIT_SECONDS)
        with patch.object(trusted_gh, "run_gh", limited), \
                patch.object(trusted_gh, "verify_account", verify), \
                contextlib.redirect_stderr(io.StringIO()) as stderr:
            code = trusted_gh._execute(self.repository, STALLED_CHILD, input_text=input_text)
        return code, stderr.getvalue()

    def execute_child(self, child: list[str]) -> tuple:
        """Run the real command path under the default limit."""
        with patch.object(trusted_gh, "verify_account", lambda _root: None), \
                contextlib.redirect_stdout(io.StringIO()) as stdout, \
                contextlib.redirect_stderr(io.StringIO()) as stderr:
            code = trusted_gh._execute(self.repository, child)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_default_limit_reaches_runner(self) -> None:
        seen = {}

        def record(_arguments, **options):
            seen.update(options)
            return subprocess.CompletedProcess([], 0, "", "")

        trusted_gh.run_gh(self.repository, ["api", "user"], runner=record)
        self.assertEqual(seen["timeout"], COMMAND_LIMIT_SECONDS)

    def test_stalled_command_stops(self) -> None:
        started = time.monotonic()
        code, message = self.execute(lambda _root: None)
        self.assertLess(time.monotonic() - started, STOP_BOUND_SECONDS)
        self.assertEqual(code, 1)
        self.assertIn("result is unknown", message)
        self.assertIn("before a retry", message)

    def test_stalled_write_stops(self) -> None:
        code, message = self.execute(lambda _root: None, input_text="{}")
        self.assertEqual(code, 1)
        self.assertIn("result is unknown", message)

    def test_finished_command_relays_output(self) -> None:
        code, output, message = self.execute_child(FINISHED_CHILD)
        self.assertEqual((code, output.strip(), message), (0, "child output", ""))

    def test_failed_command_keeps_error(self) -> None:
        # A command that fails before the limit has a known result.
        code, output, message = self.execute_child(FAILED_CHILD)
        self.assertEqual((code, output, message.strip()), (CHILD_EXIT_CODE, "", "child error"))

    def test_account_timeout_keeps_message(self) -> None:
        # No command ran yet, so no write can have reached GitHub.
        def expire(_root):
            raise subprocess.TimeoutExpired(["gh"], trusted_gh.GH_TIMEOUT_SECONDS)

        code, message = self.execute(expire)
        self.assertEqual(code, 1)
        self.assertEqual(message.strip(), trusted_gh.TIMEOUT_ERROR_MESSAGE)


if __name__ == "__main__":
    unittest.main()
