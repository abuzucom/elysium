"""Fail a verdict helper when a gate reply and its exit code disagree.

A gate that passes a command exits 0 and leaves both output streams empty.
A deny exits 2. An ask or an allow exits 0. Every printed verdict carries a
reason. Any other reply carries no decision. Each case runs a real worker
against a small gate file and calls the verdict helpers unchanged.
"""
import json
import tempfile
import textwrap
import unittest
from pathlib import Path

from tests import test_gate_parity as parity
from tests import test_unresolved_write_targets as targets

COMMAND = "ls"
REASON = "example reason"
MALFORMED_TEXT = "malformed verdict"
GATE_TEMPLATE = """import sys


def main():
    print({stdout!r}, end="")
    print({stderr!r}, end="", file=sys.stderr)
    return {code!r}
"""
# The gate reads the command and changes its reply between two calls.
CHANGING_GATE = textwrap.dedent("""\
    import json
    import sys


    def main():
        command = json.load(sys.stdin)["tool_input"]["command"]
        return 1 if command == "crash" else 0
    """)


def build_reply(decision, reason=REASON) -> str:
    """Return the JSON text a gate prints for one decision and reason."""
    return json.dumps({"hookSpecificOutput": {
        "permissionDecision": decision,
        "permissionDecisionReason": reason,
    }})


# (label, stdout, stderr, exit code, text the failure message must hold)
FAILED_REPLIES = (
    ("silent nonzero exit", "", "", 1, "exit code 1"),
    ("silent missing exit code", "", "", None, "exit code None"),
    ("silent error output", "", "gate failure", 0, "gate failure"),
    ("ask with exit 1", build_reply("ask"), "", 1, "expected exit code 0"),
    ("ask with exit 2", build_reply("ask"), "", 2, "expected exit code 0"),
    ("allow with exit 1", build_reply("allow"), "", 1, "expected exit code 0"),
    ("deny with exit 0", build_reply("deny"), "", 0, "expected exit code 2"),
    ("deny with exit 1", build_reply("deny"), "", 1, "expected exit code 2"),
    ("text that is not JSON", "not json", "", 0, MALFORMED_TEXT),
    ("two JSON documents", build_reply("ask") * 2, "", 0, MALFORMED_TEXT),
    ("JSON list", "[]", "", 0, MALFORMED_TEXT),
    ("verdict outside hook output", '{"permissionDecision": "ask"}', "", 0, MALFORMED_TEXT),
    ("empty hook output", '{"hookSpecificOutput": {}}', "", 0, MALFORMED_TEXT),
    ("missing reason", '{"hookSpecificOutput": {"permissionDecision": "ask"}}', "", 0,
     MALFORMED_TEXT),
    ("reason that is not text", build_reply("ask", None), "", 0, MALFORMED_TEXT),
    ("unknown decision", build_reply("denied"), "", 0, MALFORMED_TEXT),
)
# (decision, stderr, exit code)
PRINTED_VERDICTS = (
    ("ask", "", 0),
    ("ask", "gate notice", 0),
    ("allow", "", 0),
    ("deny", "", 2),
    ("deny", "gate notice", 2),
)


class HookVerdictExitTest(unittest.TestCase):
    """Read a gate reply only when its exit code agrees with it."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def write_gate(self, name: str, source: str) -> Path:
        """Write one gate file and close its worker after the test."""
        gate = self.root / f"{name.replace(' ', '_')}.py"
        gate.write_text(source, encoding="utf-8")
        self.addCleanup(parity.close_hook_worker, gate)
        return gate

    def write_reply_gate(self, name: str, stdout: str, stderr: str, code) -> Path:
        """Write a gate that prints fixed text and returns `code`."""
        return self.write_gate(
            name, GATE_TEMPLATE.format(stdout=stdout, stderr=stderr, code=code))

    def test_failed_reply_raises(self):
        for label, stdout, stderr, code, expected_text in FAILED_REPLIES:
            gate = self.write_reply_gate(label, stdout, stderr, code)
            for helper in (targets.read_hook_verdict, parity._decision):
                with self.subTest(case=label, helper=helper.__name__):
                    with self.assertRaises(AssertionError) as caught:
                        helper(gate, "Bash", COMMAND)
                    self.assertIn(gate.name, str(caught.exception))
                    self.assertIn(expected_text, str(caught.exception))

    def test_clean_silence_passes(self):
        gate = self.write_reply_gate("clean", "", "", 0)
        self.assertEqual(targets.read_hook_verdict(gate, "Bash", COMMAND), ("", ""))
        self.assertEqual(parity._decision(gate, "Bash", COMMAND), "")

    def test_printed_verdict_is_kept(self):
        for index, (decision, stderr, code) in enumerate(PRINTED_VERDICTS):
            gate = self.write_reply_gate(
                f"verdict {index}", build_reply(decision), stderr, code)
            with self.subTest(decision=decision, stderr=stderr):
                self.assertEqual(
                    targets.read_hook_verdict(gate, "Bash", COMMAND), (decision, REASON))
                self.assertEqual(parity._decision(gate, "Bash", COMMAND), decision)

    def test_reused_worker_reports_failure(self):
        gate = self.write_gate("changing", CHANGING_GATE)
        self.assertEqual(parity._decision(gate, "Bash", COMMAND), "")
        with self.assertRaisesRegex(AssertionError, "exit code 1"):
            parity._decision(gate, "Bash", "crash")

    def test_closed_worker_is_replaced(self):
        gate = self.write_reply_gate("closed", "", "", 0)
        first_worker = parity.hook_worker(gate)
        parity.close_hook_worker(gate)
        parity.close_hook_worker(gate)
        self.assertIsNotNone(first_worker.process.poll())
        self.assertIsNot(parity.hook_worker(gate), first_worker)
        self.assertEqual(parity._decision(gate, "Bash", COMMAND), "")


if __name__ == "__main__":
    unittest.main()
