"""Ask before a shell write to a target the gate cannot resolve.

A write target such as `~/$NPMRC` names no startup file or .npmrc until the
shell expands it. The startup file check cannot rule out either file. The
write requests consent. A source operand that holds an expansion does not
decide the write destination. That command still passes.
"""
import unittest

from tests.test_gate_parity import BASH_HOOK, POWERSHELL_HOOK
from tests.test_gate_parity import _gate_core as core
from tests.test_gate_parity import bash, cmd, hook_worker

UNRESOLVED_REASON_TEXT = "a write to an unresolved path"
NPM_REASON_TEXT = "sets the npm registry and its token"
STARTUP_REASON_TEXT = "runs at the start of every future shell session"
# Each command writes to a target that holds an expansion and names no
# protected file in its literal text.
BASH_UNRESOLVED_COMMANDS = (
    "cp x ~/$NPMRC",
    "cp x ${OUT}",
    "cp x $(pwd)/out.txt",
    "cp x `pwd`/out.txt",
    "cp x ~/scripts/$NAME/out.txt",
    "cp -r src $DEST",
    "mv a.txt $DEST",
    "echo a > $RC",
    "echo a >> $LOG",
    'tee "$F"',
    'tee -a "$F"',
)
# Each pair holds the same expansion. The first command reads through it and
# passes. The second command writes through it and requests consent.
BASH_SOURCE_TARGET_PAIRS = (
    ("cp $SRC notes.txt", "cp notes.txt $SRC"),
    ("cat $FILE", "echo a > $FILE"),
    ("mv $OLD kept.txt", "mv kept.txt $OLD"),
)
# The Bash parser splits a backtick substitution from the word it joins. A
# write command with a substitution anywhere in its words requests consent.
BASH_SUBSTITUTION_WRITE_COMMANDS = (
    "cp x `pwd`/out.txt",
    "cp x /a/`pwd`/out.txt",
    "tee /a/`pwd`.log",
    "echo a > /a/`pwd`.log",
    "cp `pwd`/a.txt dest",
    "cp `pwd`/src.txt notes.txt",
    "cp x out`pwd`.txt",
    "cp x `pwd`",
    'cp "a`pwd`.txt" dest',
)
BASH_UNLISTED_WRITE_COMMANDS = (
    "rsync a.txt $DEST",
)
BASH_SUBSTITUTION_READ_COMMANDS = (
    "cat `pwd`/notes.txt",
    "echo `pwd`",
)
BASH_RESOLVED_WRITE_COMMANDS = (
    "cp a.txt b.txt",
    "echo a > notes.txt",
    "tee notes.txt",
)
# (program, args, redirects) for each target shape profile_verdict reads.
DIRECT_UNRESOLVED_CALLS = (
    ("cp", ["x", "~/$NPMRC"], []),
    ("cp", ["x", "`pwd`/out.txt"], []),
    ("tee", ["$F"], []),
    ("echo", ["a"], ["$RC"]),
    ("cat", ["notes.txt"], ["~/scripts/$NAME/out.txt"]),
)
AMBIGUOUS_TOKENS = ("$RC", "~/$NPMRC", "${OUT}", "$(pwd)/out.txt", "`pwd`/out.txt")
RESOLVED_TOKENS = ("notes.txt", "~/.npmrc", "/tmp/out.txt", "%TARGET%")
POWERSHELL_REASON_TEXT = "expansion the gate cannot resolve"


def read_hook_verdict(hook, tool: str, command: str) -> tuple:
    """Return (decision, reason) from one gate for `command`."""
    payload = {
        "hook_event_name": "PreToolUse",
        "tool_name": tool,
        "permission_mode": "default",
        "tool_input": {"command": command},
    }
    output = hook_worker(hook).read_output(payload)
    if output is None:
        return "", ""
    return output["permissionDecision"], output["permissionDecisionReason"]


class UnresolvedWriteTargetTest(unittest.TestCase):
    """Ask for a write to an unresolved target and pass an unresolved source."""

    def test_bash_unresolved_target_asks(self):
        for command in BASH_UNRESOLVED_COMMANDS:
            with self.subTest(command=command):
                decision, reason = read_hook_verdict(BASH_HOOK, "Bash", command)
                self.assertEqual(decision, "ask")
                self.assertIn(UNRESOLVED_REASON_TEXT, reason)

    def test_bash_unresolved_source_passes(self):
        for source_command, target_command in BASH_SOURCE_TARGET_PAIRS:
            with self.subTest(command=source_command):
                self.assertEqual(read_hook_verdict(BASH_HOOK, "Bash", source_command), ("", ""))
                decision, reason = read_hook_verdict(BASH_HOOK, "Bash", target_command)
                self.assertEqual(decision, "ask")
                self.assertIn(UNRESOLVED_REASON_TEXT, reason)

    def test_substitution_in_write_asks(self):
        for command in BASH_SUBSTITUTION_WRITE_COMMANDS:
            with self.subTest(command=command):
                decision, reason = read_hook_verdict(BASH_HOOK, "Bash", command)
                self.assertEqual(decision, "ask")
                self.assertIn(UNRESOLVED_REASON_TEXT, reason)

    def test_substitution_in_read_passes(self):
        for command in BASH_SUBSTITUTION_READ_COMMANDS:
            with self.subTest(command=command):
                self.assertEqual(read_hook_verdict(BASH_HOOK, "Bash", command), ("", ""))

    def test_profile_verdict_reads_substitution_operand(self):
        decision, reason = core.profile_verdict("cp", ["x", "`pwd`", "/out.txt"], [])
        self.assertEqual(decision, "ask")
        self.assertIn(UNRESOLVED_REASON_TEXT, reason)
        decision, reason = core.profile_verdict("echo", ["`date`"], ["log.txt"])
        self.assertEqual(decision, "ask")
        self.assertIn(UNRESOLVED_REASON_TEXT, reason)
        self.assertEqual(core.profile_verdict("cat", ["`pwd`", "/notes.txt"], []), ("", ""))

    def test_profile_verdict_reads_joined_substitution(self):
        # A quoted word keeps its backtick inside one token.
        decision, reason = core.profile_verdict("cp", ["a`pwd`.txt", "dest"], [])
        self.assertEqual(decision, "ask")
        self.assertIn(UNRESOLVED_REASON_TEXT, reason)
        self.assertEqual(core.profile_verdict("cat", ["a`pwd`.txt"], []), ("", ""))

    def test_bash_resolved_target_passes(self):
        for command in BASH_RESOLVED_WRITE_COMMANDS:
            with self.subTest(command=command):
                self.assertEqual(read_hook_verdict(BASH_HOOK, "Bash", command), ("", ""))

    def test_unlisted_write_program_passes(self):
        # The gate reads write targets only for listed programs. This case
        # records that limit for a program outside the list.
        for command in BASH_UNLISTED_WRITE_COMMANDS:
            with self.subTest(command=command):
                self.assertEqual(read_hook_verdict(BASH_HOOK, "Bash", command), ("", ""))

    def test_profile_verdict_names_unresolved_target(self):
        for program, args, redirects in DIRECT_UNRESOLVED_CALLS:
            with self.subTest(program=program, args=args, redirects=redirects):
                decision, reason = core.profile_verdict(program, args, redirects)
                self.assertEqual(decision, "ask")
                self.assertIn(UNRESOLVED_REASON_TEXT, reason)

    def test_profile_verdict_passes_resolved_target(self):
        self.assertEqual(core.profile_verdict("cp", ["$SRC", "notes.txt"], []), ("", ""))
        self.assertEqual(core.profile_verdict("echo", ["$TEXT"], ["notes.txt"]), ("", ""))

    def test_literal_npmrc_keeps_npm_reason(self):
        decision, reason = core.profile_verdict("cp", ["x", "~/.npmrc"], [])
        self.assertEqual(decision, "ask")
        self.assertIn(".npmrc", reason)
        self.assertIn(NPM_REASON_TEXT, reason)
        self.assertNotIn(UNRESOLVED_REASON_TEXT, reason)

    def test_literal_name_outranks_expansion(self):
        decision, reason = core.profile_verdict("cp", ["x", "$HOME/.bashrc"], [])
        self.assertEqual(decision, "ask")
        self.assertIn(STARTUP_REASON_TEXT, reason)
        decision, reason = core.profile_verdict("cp", ["x", "$HOME/.npmrc"], [])
        self.assertEqual(decision, "ask")
        self.assertIn(NPM_REASON_TEXT, reason)

    def test_write_targets_exclude_sources(self):
        self.assertEqual(core._known_write_targets("cp", ["$SRC", "notes.txt"], []), ["notes.txt"])
        self.assertEqual(core._known_write_targets("echo", ["$TEXT"], ["$RC"]), ["$RC"])
        self.assertEqual(core._known_write_targets("cat", ["$FILE"], []), [])

    def test_ambiguity_needs_expansion_marker(self):
        for token in AMBIGUOUS_TOKENS:
            with self.subTest(token=token):
                self.assertTrue(core.is_ambiguous(token))
        for token in RESOLVED_TOKENS:
            with self.subTest(token=token):
                self.assertFalse(core.is_ambiguous(token))

    def test_powershell_unresolved_path_asks(self):
        decision, reason = read_hook_verdict(
            POWERSHELL_HOOK, "PowerShell", "Set-Content -Path $p -Value x")
        self.assertEqual(decision, "ask")
        self.assertIn(POWERSHELL_REASON_TEXT, reason)

    def test_cmd_variable_target_denies(self):
        self.assertEqual(cmd("copy a.txt %TARGET%"), "deny")


if __name__ == "__main__":
    unittest.main()
