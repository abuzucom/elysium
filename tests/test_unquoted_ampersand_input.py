"""An unquoted & inside a URL query reports malformed input, not a policy block."""
import unittest

from tests.test_command_execution_gate import _load_gate_module
from tests.test_enforce_branch_name import BLOCKING_EXIT_CODE
from tests.test_trusted_gh_api_read_gate import FEATURE_BRANCH, ApiHookFixture
from tests.test_unquoted_ampersand_reasons import opaque_message

GATE = _load_gate_module()
CORE = GATE.core
QUERY_PATH = "repos/OWNER/REPO/actions/runs?head_sha=abc123&per_page=100"
UNQUOTED_COMMAND = f"python scripts/trusted_gh.py run api {QUERY_PATH}"
QUOTED_COMMAND = f"python scripts/trusted_gh.py run api '{QUERY_PATH}'"
INPUT_ERROR_OPENING = "input error caught by hooks/"
INPUT_ERROR_RESPONSE = ("No policy rejected the requested operation. Fix the command syntax and "
                        "submit the corrected command once. If the corrected command is denied, "
                        "stop and report both denials to the active human. Do not propose a gate "
                        "change.")
DENIAL_RESPONSE = ("Stop. Report this denial to the active human. Do not retry a variant "
                   "or propose a gate change.")
NON_URL_COMMANDS = (
    "sleep 1 & echo done",
    "python x.py page?a=1 & b=2",
    "python x.py key=a & b=c",
)
NON_URL_MESSAGES = {
    "sleep 1 & echo done": opaque_message("sleep", False),
    "python x.py page?a=1 & b=2": opaque_message("python", True),
    "python x.py key=a & b=c": opaque_message("python", True),
}


class UnquotedAmpersandInputTest(unittest.TestCase):
    """Run the registered branch hook against URL queries split by an unquoted &."""

    def setUp(self) -> None:
        self.hook = ApiHookFixture(self)
        self.hook.set_head(FEATURE_BRANCH)

    def test_unquoted_query_reports_input_error(self) -> None:
        result = self.hook.run_hook("Bash", UNQUOTED_COMMAND)
        self.assertEqual(result.returncode, BLOCKING_EXIT_CODE, result.stdout)
        message = result.stderr.strip()
        self.assertTrue(message.startswith(INPUT_ERROR_OPENING), message)
        self.assertIn(f"`{QUOTED_COMMAND}`", message)
        self.assertTrue(message.endswith(INPUT_ERROR_RESPONSE), message)
        self.assertNotIn("Do not retry a variant", message)

    def test_quoted_query_runs_allowed(self) -> None:
        result = self.hook.run_hook("Bash", QUOTED_COMMAND)
        self.assertEqual(self.hook.decision(result), "allow", result.stderr)

    def test_non_url_ampersand_keeps_denial(self) -> None:
        for command in NON_URL_COMMANDS:
            with self.subTest(command=command):
                result = self.hook.run_hook("Bash", command)
                self.assertEqual(result.returncode, BLOCKING_EXIT_CODE, result.stdout)
                message = result.stderr.strip()
                self.assertTrue(message.endswith(DENIAL_RESPONSE), message)
                self.assertNotIn(INPUT_ERROR_OPENING, message)
                self.assertEqual(message, NON_URL_MESSAGES[command])

    def test_denial_response_maps_input_prefix(self) -> None:
        source = f"input error caught by hooks/example.py: {CORE.INPUT_ERROR_PREFIX} Quote it"
        message = CORE.with_denial_response(source)
        self.assertTrue(message.endswith(INPUT_ERROR_RESPONSE), message)
        self.assertEqual(message, f"{source}. {INPUT_ERROR_RESPONSE}")
        self.assertNotIn(DENIAL_RESPONSE, message)


if __name__ == "__main__":
    unittest.main()
