"""Deny reasons of the `remote.<name>.mirror` boolean read.

A value Git rejects denies with the value reason. A failed Git read denies
with the read failure reason. Both differ from the forced every-branch
reason a true value gets.
"""
import os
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
UNREADABLE_DENY = ("deny", _gate_core.CONFIGURED_MIRROR_UNREADABLE_REASON.format(
    _gate_core.CONFIGURED_MIRROR_INVALID_DETAIL.format(_gate_core.sanitize(MIRROR_KEY))))
MIRROR_DENY = ("deny", _gate_core.FORCED_EVERY_BRANCH_REASON)
READ_FAILURE_CAUSE = "Git configuration read failed or exceeded the output limit"
READ_FAILED_DENY = ("deny", _gate_core.CONFIGURED_MIRROR_READ_FAILED_REASON.format(
    _gate_core.CONFIGURED_MIRROR_READ_FAILED_DETAIL.format(
        _gate_core.sanitize(MIRROR_KEY), _gate_core.sanitize(READ_FAILURE_CAUSE))))


class MirrorReadFailureTest(unittest.TestCase):
    """A rejected value and a failed read deny with distinct reasons."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        run_git(self.root, "init", "-q", "-b", FEATURE_BRANCH)
        run_git(self.root, "remote", "add", "origin", "https://github.com/example/repo")
        patcher = unittest.mock.patch.dict(os.environ, isolated_environment(), clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def verdict(self) -> tuple:
        """Return the shared gate verdict for a plain push in the fixture."""
        return _gate_core.git_verdict(["push"], str(self.root), [])

    def test_rejected_value_exact_reason(self):
        run_git(self.root, "config", MIRROR_KEY, "maybe")
        self.assertEqual(self.verdict(), UNREADABLE_DENY)
        self.assertNotEqual(UNREADABLE_DENY, MIRROR_DENY)

    def test_failed_bool_read_denies(self):
        """Only the boolean read fails. The config listing still succeeds."""
        run_git(self.root, "config", MIRROR_KEY, "false")
        real_reader = _gate_core._run_config_reader

        def fail_bool_read(command: list, environment: dict) -> bytes:
            if BOOL_READ_OPTION in command:
                raise OSError(READ_FAILURE_CAUSE)
            return real_reader(command, environment)

        with unittest.mock.patch.object(_gate_core, "_run_config_reader", fail_bool_read):
            self.assertEqual(self.verdict(), READ_FAILED_DENY)
        self.assertEqual(self.verdict(), ("", ""))


if __name__ == "__main__":
    unittest.main()
