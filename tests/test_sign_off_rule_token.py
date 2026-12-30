#!/usr/bin/env python3
"""A sign-off rule reference names a whole rule, not a numbered subsection.

The question gates accept a sign-off label only when it names Rule 2, 3, 6,
9, or 22. A reference such as `Rule 2.1` names no gated rule. Sentence
punctuation after the rule number still counts as the rule.
"""
import unittest

from tests.test_sign_off_rule_label import GATES, SIGN_OFF

SUBSECTION_LABELS = (
    ("Rule 2.1", (f"Proceed under Rule 2.1 {SIGN_OFF}", "Stop")),
    ("Rule 3.5", (f"Proceed under Rule 3.5 {SIGN_OFF}", "Stop")),
    ("Rule 22.1", (f"Proceed under Rule 22.1 {SIGN_OFF}", "Stop")),
)
PUNCTUATED_LABELS = (
    ("period", (f"Edit the hook. Rule 22. {SIGN_OFF}", "Stop")),
    ("comma", (f"Edit the test, Rule 3, {SIGN_OFF}", "Stop")),
    ("parenthesis", (f"Delete the file (Rule 2) {SIGN_OFF}", "Stop")),
)


class SignOffRuleTokenTest(unittest.TestCase):
    """Accept only a whole gated rule number in a sign-off label."""

    def test_rule_subsection_denied(self) -> None:
        for gate_name, run_gate in GATES:
            for case, labels in SUBSECTION_LABELS:
                with self.subTest(gate=gate_name, case=case):
                    self.assertEqual(run_gate(labels), "deny")

    def test_punctuated_rule_passes(self) -> None:
        for gate_name, run_gate in GATES:
            for case, labels in PUNCTUATED_LABELS:
                with self.subTest(gate=gate_name, case=case):
                    self.assertEqual(run_gate(labels), "")


if __name__ == "__main__":
    unittest.main()
