"""The built-in query runs once per verdict. A name outside the built-ins gets the none status.

An empty built-in list counts as a failed query. The main gate then asks
for a configured alias with a built-in name. The query runs exactly once
for that verdict. A name that is no built-in gets the named none status.
"""
import tempfile
import unittest
from unittest.mock import patch

from tests.test_git_builtin_subcommands import make_repository
from tests.test_git_command_resolution import REPO_ROOT, core

BUILTIN_QUERY_OPTION = "--list-cmds=builtins"
UNKNOWN_NAME = "frobnicate-xyz"
UPDATE_REF = ["update-ref", "refs/heads/feat/x", "HEAD"]
ORIGINAL_READER = core._run_config_reader


class GitBuiltinQueryCallTest(unittest.TestCase):
    """Pin the query path and the none status."""

    def setUp(self):
        core.git_builtin_names.cache_clear()
        self.addCleanup(core.git_builtin_names.cache_clear)

    def test_empty_query_runs_once(self):
        query_commands = []

        def read_empty_builtins(command: list, environment: dict) -> bytes:
            """Return no output for the built-in query and run every other read."""
            if BUILTIN_QUERY_OPTION in command:
                query_commands.append(command)
                return b""
            return ORIGINAL_READER(command, environment)

        with tempfile.TemporaryDirectory() as repository:
            make_repository(repository, ("alias.update-ref", "status"))
            with patch.object(core, "_run_config_reader", side_effect=read_empty_builtins):
                verdict = core.git_verdict(UPDATE_REF, repository)
        self.assertEqual(verdict, ("ask", core.BUILTIN_UNKNOWN_REASON.format("update-ref")))
        self.assertEqual(len(query_commands), 1)

    def test_unknown_name_status_none(self):
        self.assertEqual(core._builtin_status(UNKNOWN_NAME, str(REPO_ROOT)), core.BUILTIN_NONE)


if __name__ == "__main__":
    unittest.main()
