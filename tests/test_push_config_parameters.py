"""The push gate reads `GIT_CONFIG_PARAMETERS` through Git itself.

Git writes every `-c` setting into `GIT_CONFIG_PARAMETERS`. Wrappers and CI
runners set the variable for keys unrelated to push. The push gate in
`hooks/_gate_core.py` hands the variable to the native config reader, so Git
parses it. A forced `remote.<name>.push` refspec there gets the same
destination check as one from a config file. A value Git cannot parse denies.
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
PARAMETERS_VARIABLE = "GIT_CONFIG_PARAMETERS"
STABLE_REFSPEC = "+refs/heads/main:refs/heads/main"
FEATURE_REFSPEC = "+refs/heads/feat/x:refs/heads/feat/x"
UNRELATED_PARAMETERS = "'core.editor'='vi'"
MALFORMED_PARAMETERS = "'remote.origin.push"


def quote_parameter(key: str, value: str) -> str:
    """Return one setting in the `'key'='value'` form Git writes."""
    return f"'{key}'='{value}'"


class PushConfigParametersTest(unittest.TestCase):
    """GIT_CONFIG_PARAMETERS steers the verdict only through its push keys."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        run_git(self.root, "init", "-q", "-b", FEATURE_BRANCH)
        run_git(self.root, "remote", "add", "origin", "https://github.com/example/repo")
        run_git(self.root, "remote", "add", "fork", "https://github.com/example/fork")
        patcher = unittest.mock.patch.dict(os.environ, isolated_environment(), clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def verdict(self, parameters: str) -> tuple:
        """Return the shared gate verdict for a plain push with `parameters`."""
        environment = [(PARAMETERS_VARIABLE, parameters)]
        return _gate_core.git_verdict(["push"], str(self.root), environment)

    def test_unrelated_parameters_push_allowed(self):
        self.assertEqual(self.verdict(UNRELATED_PARAMETERS), ("", ""))

    def test_parameters_stable_refspec_denies(self):
        parameters = quote_parameter("remote.origin.push", STABLE_REFSPEC)
        decision, reason = self.verdict(parameters)
        self.assertEqual(decision, "deny")
        self.assertIn("remote.origin.push", reason)

    def test_parameters_feature_refspec_asks(self):
        parameters = quote_parameter("remote.origin.push", FEATURE_REFSPEC)
        decision, reason = self.verdict(parameters)
        self.assertEqual(decision, "ask")
        self.assertIn("remote.origin.push", reason)

    def test_parameters_select_push_remote(self):
        run_git(self.root, "config", "remote.fork.push", STABLE_REFSPEC)
        parameters = " ".join((UNRELATED_PARAMETERS,
                               quote_parameter("remote.pushDefault", "fork")))
        decision, reason = self.verdict(parameters)
        self.assertEqual(decision, "deny")
        self.assertIn("remote.fork.push", reason)

    def test_malformed_parameters_deny(self):
        self.assertEqual(self.verdict(MALFORMED_PARAMETERS)[0], "deny")


if __name__ == "__main__":
    unittest.main()
