"""Pin the gate, reason, and response of every unquoted ampersand case.

Each case asserts the complete hook message. A denial from another gate, for
another reason, or with the wrong response fails the comparison.
"""
import unittest

from tests.test_command_execution_gate import _load_gate_module
from tests.test_enforce_branch_name import BLOCKING_EXIT_CODE
from tests.test_trusted_gh_api_read_gate import FEATURE_BRANCH, ApiHookFixture

CORE = _load_gate_module().core
GATE_FILE = "hooks/_command_execution_gate.py"
DENIAL_RESPONSE = ("Stop. Report this denial to the active human. Do not retry a variant "
                   "or propose a gate change.")
INPUT_ERROR_RESPONSE = ("No policy rejected the requested operation. Fix the command syntax and "
                        "submit the corrected command once. If the corrected command is denied, "
                        "stop and report both denials to the active human. Do not propose a gate "
                        "change.")
OPAQUE_REASON = "Opaque command execution requires an inspectable operation (rejected: {program})."
SCRIPT_FORM_HINT = ("hooks/workflow-scripts.txt lists the accepted repository script forms. "
                    "Run each repository script as its own command.")
INCOMPLETE_REASON = "Command syntax is incomplete or exceeds the inspection limit."
QUERY_PATH = "repos/OWNER/REPO/actions/runs?head_sha=abc123&per_page=100"
SPLIT_HEAD = "repos/OWNER/REPO/actions/runs?head_sha=abc123"
QUOTED_COMMAND = f"python scripts/trusted_gh.py run api '{QUERY_PATH}'"
PLAIN_REASON = "Example policy reason"
EXAMPLE_GATE = "hooks/example.py"


def blocked_message(reason: str) -> str:
    """Return the full hook message for a standard denial from the command gate."""
    return f"blocked by {GATE_FILE}: {reason} {DENIAL_RESPONSE}"


def opaque_message(program: str, script_hint: bool) -> str:
    """Return the full opaque-program denial, with the script form hint for python."""
    reason = OPAQUE_REASON.format(program=program)
    return blocked_message(f"{reason} {SCRIPT_FORM_HINT}" if script_hint else reason)


DENIED_CASES = (
    ("sleep 1 & echo done", opaque_message("sleep", False)),
    ("python x.py page?a=1 & b=2", opaque_message("python", True)),
    ("python x.py key=a & b=c", opaque_message("python", True)),
    ("curl https://host.example/p?a=1&b=2", opaque_message("curl", False)),
    ("python x.py repos/o/r?a=1&b=2", opaque_message("python", True)),
    ("python scripts/trusted_gh.py run api repos/o/r?a=1&b=2 'open", blocked_message(INCOMPLETE_REASON)),
    ("python scripts/trusted_gh.py run api repos/o/r?a=1&b=2 & echo done", opaque_message("python", True)),
)


class UnquotedAmpersandReasonTest(unittest.TestCase):
    """Compare the complete hook message for each ampersand case."""

    def setUp(self) -> None:
        self.hook = ApiHookFixture(self)
        self.hook.set_head(FEATURE_BRANCH)

    def assert_hook_message(self, command: str, expected: str) -> None:
        """Assert one command blocks with exactly the expected message."""
        result = self.hook.run_hook("Bash", command)
        self.assertEqual(result.returncode, BLOCKING_EXIT_CODE, result.stdout)
        self.assertEqual(result.stderr.strip(), expected)

    def test_denied_cases_full_message(self) -> None:
        for command, expected in DENIED_CASES:
            with self.subTest(command=command):
                self.assert_hook_message(command, expected)

    def test_split_query_full_message(self) -> None:
        expected = (f"input error caught by {GATE_FILE}: {CORE.INPUT_ERROR_PREFIX} An unquoted & split "
                    f"the URL argument '{SPLIT_HEAD}'. Bash runs the first part in the background and "
                    "'per_page=100' as a separate command. Quote the whole URL. Run exactly "
                    f"`{QUOTED_COMMAND}` as its own command. {INPUT_ERROR_RESPONSE}")
        self.assert_hook_message(f"python scripts/trusted_gh.py run api {QUERY_PATH}", expected)

    def test_response_mapping_keeps_reason(self) -> None:
        input_message = f"input error caught by {EXAMPLE_GATE}: {CORE.INPUT_ERROR_PREFIX} Quote it"
        plain_message = f"blocked by {EXAMPLE_GATE}: {PLAIN_REASON}"
        self.assertEqual(CORE.with_denial_response(input_message), f"{input_message}. {INPUT_ERROR_RESPONSE}")
        self.assertEqual(CORE.with_denial_response(plain_message), f"{plain_message}. {DENIAL_RESPONSE}")


if __name__ == "__main__":
    unittest.main()
