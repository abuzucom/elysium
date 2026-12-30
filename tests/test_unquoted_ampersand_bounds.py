"""A split URL query keeps the standard denial when the command does not parse or end at the query."""
import unittest

from tests.test_enforce_branch_name import BLOCKING_EXIT_CODE
from tests.test_trusted_gh_api_read_gate import FEATURE_BRANCH, ApiHookFixture
from tests.test_unquoted_ampersand_reasons import INCOMPLETE_REASON, blocked_message, opaque_message

INPUT_ERROR_OPENING = "input error caught by hooks/"
DENIAL_RESPONSE = ("Stop. Report this denial to the active human. Do not retry a variant "
                   "or propose a gate change.")


class UnquotedAmpersandBoundsTest(unittest.TestCase):
    """Run the registered branch hook against split queries outside the input error form."""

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

    def test_unterminated_quote_keeps_denial(self) -> None:
        self.assert_standard_denial("python scripts/trusted_gh.py run api repos/o/r?a=1&b=2 'open",
                                    blocked_message(INCOMPLETE_REASON))

    def test_trailing_command_keeps_denial(self) -> None:
        self.assert_standard_denial("python scripts/trusted_gh.py run api repos/o/r?a=1&b=2 & echo done",
                                    opaque_message("python", True))


if __name__ == "__main__":
    unittest.main()
