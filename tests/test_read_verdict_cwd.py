"""Resolve read operands against the shell working directory."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.test_enforce_branch_name import REPO_ROOT, hook

gate = hook.command_gate
HOOK_PATH = REPO_ROOT / "hooks" / "enforce_branch_name.py"
TIMEOUT_SECONDS = 30
CODEX_DENIAL_EXIT_CODE = 2
TRUSTED_ORIGIN_CONFIG = ('[core]\nbare = false\n[remote "origin"]\n'
                         "\turl = https://github.com/abuzucom/agents.git\n")
OUTSIDE_READS = (
    "rg -n branch README.md",
    "rg -n branch",
    "grep -n branch README.md",
    "stat README.md",
    "sha256sum README.md",
)


def make_directory(test: unittest.TestCase) -> Path:
    """Return one resolved temporary directory removed after the test."""
    temporary = tempfile.TemporaryDirectory()
    test.addCleanup(temporary.cleanup)
    return Path(temporary.name).resolve()


class ReadBaseTest(unittest.TestCase):
    """Judge read operands from the directory the shell runs in."""

    def setUp(self) -> None:
        self.root = make_directory(self)
        self.outside = make_directory(self)
        (self.root / "README.md").write_text("branch\n", encoding="utf-8")
        (self.root / "docs").mkdir()
        (self.root / "docs" / "notes.md").write_text("branch\n", encoding="utf-8")
        (self.outside / "README.md").write_text("branch\n", encoding="utf-8")

    def decide(self, command: str, cwd: str = "") -> str:
        """Return the workflow decision for one Bash command and working directory."""
        return gate.workflow_decision(command, str(self.root), tool_name="Bash", cwd=cwd)[0]

    def test_outside_cwd_asks(self) -> None:
        for command in OUTSIDE_READS:
            with self.subTest(command=command):
                self.assertEqual(self.decide(command, str(self.outside)), gate.ASK)

    def test_missing_cwd_keeps_root(self) -> None:
        self.assertEqual(self.decide("rg -n branch README.md"), gate.ALLOW)

    def test_root_cwd_allows(self) -> None:
        self.assertEqual(self.decide("rg -n branch README.md", str(self.root)), gate.ALLOW)

    def test_nested_cwd_resolves_operands(self) -> None:
        nested = str(self.root / "docs")
        self.assertEqual(self.decide("rg -n branch notes.md", nested), gate.ALLOW)
        self.assertEqual(self.decide("rg -n branch README.md", nested), gate.ASK)

    def test_outside_cwd_keeps_unmatched(self) -> None:
        self.assertEqual(gate.workflow_decision("node build.js", str(self.root), tool_name="Bash",
                                                cwd=str(self.outside)), ("", ""))

    def test_nested_cwd_asks_for_runner(self) -> None:
        admin = self.root / ".git"
        admin.mkdir()
        (admin / "HEAD").write_text("ref: refs/heads/fix/example\n", encoding="utf-8")
        (admin / "config").write_text(TRUSTED_ORIGIN_CONFIG, encoding="utf-8")
        nested = str(self.root / "docs")
        self.assertEqual(gate.workflow_decision("make test", str(self.root), tool_name="Bash"),
                         (gate.ALLOW, ""))
        decision, reason = gate.workflow_decision("make test", str(self.root), tool_name="Bash",
                                                  cwd=nested)
        self.assertEqual((decision, reason), (gate.ASK, gate.NESTED_CWD_REASON))

    def test_cd_chain_denies(self) -> None:
        reason = hook.command_execution_violation(
            "cd /tmp && rg -n branch README.md", str(self.root), "Bash")[1]
        self.assertIn("rejected: cd", reason)


class ReadBaseHookTest(unittest.TestCase):
    """Send the payload working directory through the registered hook."""

    def setUp(self) -> None:
        self.root = make_directory(self)
        self.outside = make_directory(self)
        admin = self.root / ".git"
        (admin / "objects").mkdir(parents=True)
        (admin / "refs" / "heads").mkdir(parents=True)
        (admin / "config").write_text("[core]\nbare = false\n", encoding="utf-8")
        (admin / "HEAD").write_text("ref: refs/heads/fix/example\n", encoding="utf-8")
        global_config = self.root / "global.config"
        global_config.write_text("", encoding="utf-8")
        self.environment = {key: value for key, value in os.environ.items()
                            if not key.startswith("GIT_")}
        self.environment.update({"CLAUDE_PROJECT_DIR": str(self.root), "GIT_CONFIG_NOSYSTEM": "1",
                                 "GIT_CONFIG_GLOBAL": str(global_config)})
        (self.root / "README.md").write_text("branch\n", encoding="utf-8")

    def run_process(self, payload: dict, client: str) -> subprocess.CompletedProcess:
        """Send one payload to the hook without executing its command."""
        payload = {"hook_event_name": "PreToolUse", "permission_mode": "default", **payload}
        return subprocess.run(
            [sys.executable, str(HOOK_PATH), "--client", client], input=json.dumps(payload),
            env=self.environment, capture_output=True, text=True,
            timeout=TIMEOUT_SECONDS, check=False)

    def run_hook(self, payload: dict, client: str) -> str:
        """Return the permission decision the hook prints for one payload."""
        result = self.run_process(payload, client)
        self.assertEqual(result.returncode, 0, result.stderr)
        if not result.stdout.strip():
            return ""
        return json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"]

    def test_claude_outside_cwd_asks(self) -> None:
        payload = {"tool_name": "Bash", "cwd": str(self.outside),
                   "tool_input": {"command": "rg -n branch README.md"}}
        self.assertEqual(self.run_hook(payload, "claude"), gate.ASK)
        result = self.run_process(payload, "claude")
        reason = json.loads(result.stdout)["hookSpecificOutput"]["permissionDecisionReason"]
        self.assertIn(gate.OUTSIDE_CWD_REASON, reason)

    def test_claude_root_cwd_allows(self) -> None:
        payload = {"tool_name": "Bash", "cwd": str(self.root),
                   "tool_input": {"command": "rg -n branch README.md"}}
        self.assertEqual(self.run_hook(payload, "claude"), "")

    def test_codex_workdir_outside_blocks(self) -> None:
        def codex_result(workdir: Path) -> subprocess.CompletedProcess:
            payload = {"tool_name": "Bash", "cwd": str(self.root),
                       "tool_input": {"command": "rg -n branch README.md", "workdir": str(workdir)}}
            return self.run_process(payload, "codex")

        inside = codex_result(self.root)
        self.assertEqual((inside.returncode, inside.stdout.strip(), inside.stderr.strip()), (0, "", ""))
        outside = codex_result(self.outside)
        # Codex has no consent prompt, so the branch hook denies where Claude asks.
        self.assertEqual((outside.returncode, outside.stdout.strip()), (CODEX_DENIAL_EXIT_CODE, ""))
        self.assertIn(gate.OUTSIDE_CWD_REASON, outside.stderr)


if __name__ == "__main__":
    unittest.main()
