"""A split URL query keeps the standard denial when quoting would not clear the command."""
import unittest

from tests.test_enforce_branch_name import BLOCKING_EXIT_CODE
from tests.test_trusted_gh_api_read_gate import FEATURE_BRANCH, ApiHookFixture
from tests.test_unquoted_ampersand_reasons import opaque_message

INPUT_ERROR_OPENING = "input error caught by hooks/"
DENIAL_RESPONSE = ("Stop. Report this denial to the active human. Do not retry a variant "
                   "or propose a gate change.")


class UnquotedAmpersandScopeTest(unittest.TestCase):
    """Run the registered branch hook against split queries the gate denies once quoted."""

    def setUp(self) -> None:
        self.hook = ApiHookFixture(self)
        self.hook.set_head(FEATURE_BRANCH)

    def assert_standard_denial(self, command: str, expected: str) -> None:
        """Assert one command blocks with exactly the expected stop message and no input error."""
        result = self.hook.run_hook("Bash", command)
        self.assertEqual(result.returncode, BLOCKING_EXIT_CODE, result.stdout)
        message = result.stderr.strip()
        self.assertTrue(message.endswith(DENIAL_RESPONSE), message)
        self.assertNotIn(INPUT_ERROR_OPENING, message)
        self.assertEqual(message, expected)

    def test_opaque_program_keeps_denial(self) -> None:
        self.assert_standard_denial("curl https://host.example/p?a=1&b=2", opaque_message("curl", False))

    def test_unlisted_script_keeps_denial(self) -> None:
        self.assert_standard_denial("python x.py repos/o/r?a=1&b=2", opaque_message("python", True))


if __name__ == "__main__":
    unittest.main()
