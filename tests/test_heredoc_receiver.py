"""Keep a heredoc body as commands unless a known data reader receives it."""
import tempfile
import unittest
from pathlib import Path

from tests.test_block_destructive_bash import run_hook
from tests.test_enforce_branch_name import hook

gate = hook.command_gate
BLOCKING_EXIT_CODE = 2


class HeredocReceiverTest(unittest.TestCase):
    """Judge the body by the program that reads it."""

    def test_code_runner_body_denies(self) -> None:
        for receiver in ("source /dev/stdin", ". /dev/stdin", "awk -f -", "xargs git",
                         "env source /dev/stdin"):
            command = f"{receiver} <<'EOF'\nrm -rf /\nEOF"
            with self.subTest(command=command):
                self.assertEqual(run_hook(command)[0], BLOCKING_EXIT_CODE)

    def test_data_reader_body_allowed(self) -> None:
        for receiver in ("git commit -F -", "cat", "tee notes.txt", "grep -n x", "wc -l"):
            command = f"{receiver} <<'EOF'\nrm -rf /\nEOF"
            with self.subTest(command=command):
                self.assertEqual(run_hook(command), (0, ""))

    def test_unreadable_receiver_keeps_commands(self) -> None:
        for command in ("<<'EOF'\nrm -rf /\nEOF", "cat <<'EOF' \"open\nrm -rf /\nEOF"):
            with self.subTest(command=command):
                self.assertEqual(run_hook(command)[0], BLOCKING_EXIT_CODE)

    def test_piped_reader_body_denies(self) -> None:
        self.assertEqual(run_hook("cat <<'EOF' | awk -f -\nrm -rf /\nEOF")[0], BLOCKING_EXIT_CODE)


class RelativeCwdTest(unittest.TestCase):
    """Ask when the working directory is relative."""

    def test_relative_cwd_asks(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            (root / "README.md").write_text("branch\n", encoding="utf-8")
            (root / "docs").mkdir()
            decision, reason = gate.workflow_decision(
                "rg -n branch README.md", str(root), tool_name="Bash", cwd="docs")
            self.assertEqual((decision, reason), (gate.ASK, gate.OUTSIDE_CWD_REASON))


if __name__ == "__main__":
    unittest.main()
