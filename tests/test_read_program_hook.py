#!/usr/bin/env python3
"""The registered branch hook applies the strict read-only program forms."""
import unittest

# A module import keeps ChecksumHookTest out of this namespace, so discovery runs it once.
import tests.test_checksum_commands_allowed as checksum_tests

BLOCKING_EXIT_CODE = checksum_tests.BLOCKING_EXIT_CODE
OPAQUE_REASON = checksum_tests.OPAQUE_REASON

CLIENTS = ("claude", "codex")
ALLOWED_COMMANDS = (
    "date -u +%F",
    "stat -c %n README.md",
    "grep -n stat README.md",
    "diff -rq --exclude=__pycache__ first second",
    "diff -u first second; diff -u third fourth",
)
DENIED_COMMANDS = (
    "date -s 2020-01-01",
    "file -C -m magic",
    "diff -l first second",
    "grep -r stat .",
)
READ_ONLY_HEAD = "ref: refs/heads/main\n"
READ_ONLY_REASON = ("`main` permits read-only inspection; run "
                    "git switch -c <type>/<description> before writing")


class ReadProgramHookTest(unittest.TestCase):
    """Run the branch hook as Claude and as Codex on read-only program forms."""

    # The checksum hook fixture builds the same temporary repository. Reusing its
    # methods keeps one fixture without inheriting and rerunning its tests.
    setUp = checksum_tests.ChecksumHookTest.setUp
    run_candidate = checksum_tests.ChecksumHookTest.run_candidate

    def assert_allowed(self, command: str, client: str) -> None:
        """Assert that the hook exits 0 with no decision output."""
        result = self.run_candidate(command, client)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "")

    def test_hook_allows_read_forms(self) -> None:
        for command in ALLOWED_COMMANDS:
            for client in CLIENTS:
                with self.subTest(command=command, client=client):
                    self.assert_allowed(command, client)

    def test_hook_denies_write_forms(self) -> None:
        for command in DENIED_COMMANDS:
            for client in CLIENTS:
                with self.subTest(command=command, client=client):
                    result = self.run_candidate(command, client)
                    self.assertEqual(result.returncode, BLOCKING_EXIT_CODE, result.stdout)
                    self.assertIn(OPAQUE_REASON, result.stderr)

    def test_read_only_branch_allows_reads(self) -> None:
        (self.root / ".git" / "HEAD").write_text(READ_ONLY_HEAD, encoding="utf-8")
        for client in CLIENTS:
            with self.subTest(client=client):
                self.assert_allowed("stat -c %n README.md", client)

    def test_read_only_branch_denies_writes(self) -> None:
        (self.root / ".git" / "HEAD").write_text(READ_ONLY_HEAD, encoding="utf-8")
        for client in CLIENTS:
            with self.subTest(client=client):
                result = self.run_candidate("date -s 2020-01-01", client)
                self.assertEqual(result.returncode, BLOCKING_EXIT_CODE, result.stdout)
                self.assertIn(READ_ONLY_REASON, result.stderr)


if __name__ == "__main__":
    unittest.main()
