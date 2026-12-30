"""Name an overlong npm view operand without echoing it.

The npm view deny message quotes the first rejected option or field. An
operand longer than the npm name limit is named generically instead, which
keeps a pasted blob out of the message.
"""
from tests.test_npm_workflow_gate import NpmFixture

NPM_NAME_LIMIT = 214
SHAPE_SUFFIX = "Pass one registry package name and listed fields."
OVERLONG_NAME = f"An operand longer than {NPM_NAME_LIMIT} characters"


class NpmViewOverlongOperandTest(NpmFixture):
    """Deny an overlong option or field and name it without its text."""

    def assert_overlong_denial(self, command: str, problem: str, operand: str) -> None:
        """Assert one exact deny reason that omits the overlong operand."""
        expected = f"{problem} {self.gate.NPM_VIEW_SHAPE}. {SHAPE_SUFFIX}"
        decision, reason = self.decide(command)
        self.assertEqual((decision, reason), ("deny", expected))
        self.assertNotIn(operand, reason)

    def test_overlong_option_named_generically(self) -> None:
        option = "--" + "a" * NPM_NAME_LIMIT
        self.assert_overlong_denial(
            f"npm view left-pad version {option}",
            f"{OVERLONG_NAME} is not an allowed option. Only --json passes.", option)

    def test_overlong_field_named_generically(self) -> None:
        field = "f" * (NPM_NAME_LIMIT + 1)
        self.assert_overlong_denial(
            f"npm view left-pad {field}", f"{OVERLONG_NAME} is not an allowed field.", field)
