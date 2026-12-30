"""The mirror boolean read denies with one reason per failure cause.

A value Git rejects as a boolean names the value. Any other failed read
names the read and its cause.
"""
import os
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

# discover -s tests puts this directory on the path; a direct
# `unittest tests.<module>` run does not, and CI uses both.
TESTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS_DIR))
sys.path.insert(0, str(TESTS_DIR.parent / "hooks"))
import _gate_core
from test_configured_push_refspec import isolated_environment, run_git

FEATURE_BRANCH = "feat/x"
MIRROR_KEY = "remote.origin.mirror"
BOOL_READ_OPTION = "--type=bool"
READ_CAUSE = "simulated read failure"
TIMEOUT_SECONDS = 1
SANITIZED_KEY = _gate_core.sanitize(MIRROR_KEY)
VALUE_DENY = ("deny", _gate_core.CONFIGURED_MIRROR_UNREADABLE_REASON.format(
    _gate_core.CONFIGURED_MIRROR_INVALID_DETAIL.format(SANITIZED_KEY)))


def read_failed_deny(cause: str) -> tuple:
    """Return the read failure verdict for one cause text."""
    return ("deny", _gate_core.CONFIGURED_MIRROR_READ_FAILED_REASON.format(
        f"`{SANITIZED_KEY}`: {_gate_core.sanitize(cause)}"))


class MirrorDenyReasonTest(unittest.TestCase):
    """The value reason and the read failure reason stay distinct."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        run_git(self.root, "init", "-q", "-b", FEATURE_BRANCH)
        run_git(self.root, "remote", "add", "origin", "https://github.com/example/repo")
        run_git(self.root, "config", MIRROR_KEY, "false")
        patcher = unittest.mock.patch.dict(os.environ, isolated_environment(), clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def verdict_with_bool_error(self, error: BaseException) -> tuple:
        """Return the push verdict while only the boolean read raises `error`."""
        real_reader = _gate_core._run_config_reader

        def fail_bool_read(command: list, environment: dict) -> bytes:
            if BOOL_READ_OPTION in command:
                raise error
            return real_reader(command, environment)

        with unittest.mock.patch.object(_gate_core, "_run_config_reader", fail_bool_read):
            return _gate_core.git_verdict(["push"], str(self.root), [])

    def test_rejected_value_names_value(self):
        for value in ("maybe", "1_000"):
            with self.subTest(value=value):
                run_git(self.root, "config", MIRROR_KEY, value)
                self.assertEqual(_gate_core.git_verdict(["push"], str(self.root), []),
                                 VALUE_DENY)

    def test_failed_read_names_read(self):
        self.assertEqual(self.verdict_with_bool_error(OSError(READ_CAUSE)),
                         read_failed_deny(READ_CAUSE))

    def test_timeout_names_read(self):
        error = subprocess.TimeoutExpired(BOOL_READ_OPTION, TIMEOUT_SECONDS)
        verdict = self.verdict_with_bool_error(error)
        self.assertEqual(verdict, read_failed_deny(str(error)))
        self.assertNotEqual(verdict, VALUE_DENY)

    def test_reasons_differ(self):
        self.assertNotEqual(VALUE_DENY, read_failed_deny(READ_CAUSE))


if __name__ == "__main__":
    unittest.main()
