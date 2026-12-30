"""A built-in query that raises counts as a failed query.

Each error the query catches returns None. A caller then treats a
configured alias as unconfirmed, never as the command Git runs.
"""
import subprocess
import unittest
from unittest.mock import patch

from tests.test_git_command_resolution import REPO_ROOT, core

QUERY_TIMEOUT_SECONDS = 5
GIT_ERROR_EXIT_CODE = 129
QUERY_ERRORS = (
    core.ConfigReadExitError(GIT_ERROR_EXIT_CODE),
    OSError("trusted Git resolver is missing"),
    UnicodeError("undecodable built-in list"),
    ValueError("unreadable built-in list"),
    subprocess.TimeoutExpired(["git", "--list-cmds=builtins"], QUERY_TIMEOUT_SECONDS),
)


class GitBuiltinQueryErrorTest(unittest.TestCase):
    """Return None for every error the built-in query catches."""

    def setUp(self):
        core.git_builtin_names.cache_clear()
        self.addCleanup(core.git_builtin_names.cache_clear)

    def test_query_errors_fail_closed(self):
        for error in QUERY_ERRORS:
            with self.subTest(error=type(error).__name__):
                core.git_builtin_names.cache_clear()
                with patch.object(core, "_run_config_reader", side_effect=error):
                    self.assertIsNone(core.git_builtin_names(str(REPO_ROOT)))


if __name__ == "__main__":
    unittest.main()
