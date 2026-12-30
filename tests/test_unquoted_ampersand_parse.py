#!/usr/bin/env python3
"""Call unquoted_ampersand_reason directly on a line the tokenizer cannot finish.

The branch hook denies incomplete syntax before it asks for the URL input
error. A direct call is the only path that reaches the incomplete-line guard.
"""
import tempfile
import unittest

from tests.test_command_execution_gate import _load_gate_module

UNTERMINATED_COMMAND = "python scripts/trusted_gh.py run api repos/o/r?a=1&b=2 'open"


class UnquotedAmpersandParseTest(unittest.TestCase):
    """An incomplete line yields no input error text."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.gate = _load_gate_module()

    def test_unterminated_quote_returns_empty(self) -> None:
        _tokens, complete = self.gate.bash_parser._tokenize_line(UNTERMINATED_COMMAND)
        self.assertFalse(complete)
        with tempfile.TemporaryDirectory() as project_dir:
            self.assertEqual(self.gate.unquoted_ampersand_reason(UNTERMINATED_COMMAND, project_dir), "")


if __name__ == "__main__":
    unittest.main()
