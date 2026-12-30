"""An empty built-in list counts as a failed query.

A working Git always lists its built-ins. An empty list means a failed or
foreign binary. A failed query never revives the alias verdict for a name
that may be a built-in.
"""
import tempfile
import unittest
from unittest.mock import patch

from tests.test_git_builtin_subcommands import make_repository
from tests.test_git_command_resolution import branch_reason, core

BUILTIN_QUERY_OPTION = "--list-cmds=builtins"
UPDATE_REF = ["update-ref", "refs/heads/feat/x", "HEAD"]
ALIASES = (("alias.update-ref", "status"), ("alias.send-pack", "status"))
ORIGINAL_READER = core._run_config_reader


def read_empty_builtins(command: list, environment: dict) -> bytes:
    """Return no output for the built-in query and run every other read."""
    if BUILTIN_QUERY_OPTION in command:
        return b""
    return ORIGINAL_READER(command, environment)


class GitBuiltinQueryEdgeTest(unittest.TestCase):
    """Fail closed when the built-in query returns no names."""

    @classmethod
    def setUpClass(cls):
        cls._repository = tempfile.TemporaryDirectory()
        cls.repository = cls._repository.name
        make_repository(cls.repository, *ALIASES)

    @classmethod
    def tearDownClass(cls):
        cls._repository.cleanup()

    def setUp(self):
        core.git_builtin_names.cache_clear()
        self.addCleanup(core.git_builtin_names.cache_clear)
        reader = patch.object(core, "_run_config_reader", side_effect=read_empty_builtins)
        reader.start()
        self.addCleanup(reader.stop)

    def test_empty_query_output_fails_closed(self):
        self.assertIsNone(core.git_builtin_names(self.repository))

    def test_empty_query_alias_asks(self):
        expected = ("ask", core.BUILTIN_UNKNOWN_REASON.format("update-ref"))
        self.assertEqual(core.git_verdict(UPDATE_REF, self.repository), expected)

    def test_empty_query_branch_denies(self):
        expected = core.BUILTIN_UNKNOWN_REASON.format("send-pack")
        self.assertEqual(branch_reason("git send-pack origin", self.repository), expected)


if __name__ == "__main__":
    unittest.main()
