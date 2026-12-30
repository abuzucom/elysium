#!/usr/bin/env python3
"""The command gate allows checksum and file comparison commands inside the repository."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.test_command_execution_gate import _load_gate_module
from tests.test_enforce_branch_name import HOOK_PATH, REPO_ROOT
from tests.test_gate_hardening import _write_programs

PROJECT_DIR = str(REPO_ROOT)
TIMEOUT_SECONDS = 15
BLOCKING_EXIT_CODE = 2
OPAQUE_REASON = "Opaque command execution requires an inspectable operation"

ALLOWED_COMMANDS = (
    "sha256sum README.md",
    "sha1sum README.md",
    "sha224sum README.md",
    "sha384sum README.md",
    "sha512sum --tag README.md",
    "md5sum README.md",
    "b2sum README.md",
    "shasum -a 256 README.md",
    "md5 -q README.md",
    "cksum README.md",
    "sum README.md",
    "cmp -s README.md CHANGELOG.md",
    "diff -u README.md CHANGELOG.md",
    "diff -r hooks scripts",
    "openssl dgst -sha256 README.md",
    "openssl dgst -sha3-256 -r README.md",
    "Get-FileHash -Algorithm SHA256 -Path README.md",
    "get-filehash -LiteralPath README.md",
    "certutil -hashfile README.md SHA256",
    "certutil -hashfile README.md",
    "sha256sum README.md && md5sum README.md",
)
CONSENT_COMMANDS = (
    "sha256sum /etc/hosts",
    "sha256sum ~/notes.txt",
    "sha256sum ../other/file",
    "diff -u README.md /etc/hosts",
    "Get-FileHash -Path ../other/file",
)
UNMATCHED_COMMANDS = (
    # The repository holds no such manifest, and a missing manifest cannot be inspected.
    "sha256sum -c SHA256SUMS.txt",
    "sha256sum --check --ignore-missing --quiet SHA256SUMS.txt",
    "shasum -c SHA256SUMS.txt",
    "sha256sum README.md > tests/output.py",
    "sha256sum README.md | tee output.txt",
    "sha256sum --unknown README.md",
    "sha256sum $HOME/file",
    "md5sum README.md; rm -rf build",
    "shasum -a 999 README.md",
    "shasum -a",
    "openssl dgst -sha256 -out digest.txt README.md",
    "openssl dgst -sha256 -sign key.pem README.md",
    "openssl dgst README.md",
    "openssl enc -in README.md",
    "openssl dgst -sha256 -md5 README.md",
    "certutil -urlcache -f http://example.invalid/x x",
    "certutil -decode README.md out.bin",
    "certutil -hashfile",
    "certutil -hashfile README.md SHA256 extra",
    "certutil -hashfile README.md WEAK",
    "Get-FileHash -Algorithm WEAK -Path README.md",
    "Get-FileHash -Path",
    "diff --to-file=other README.md",
)


class ChecksumVerdictModuleTest(unittest.TestCase):
    """Classify checksum commands through the gate module."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.gate = _load_gate_module()

    def decide(self, command: str, project_dir: str = PROJECT_DIR) -> tuple:
        """Return the untrusted gate decision for one command."""
        with patch.object(self.gate, "_trusted_project", return_value=False):
            return self.gate.workflow_decision(command, project_dir)

    def test_checksum_forms_allowed(self) -> None:
        for command in ALLOWED_COMMANDS:
            with self.subTest(command=command):
                self.assertEqual(self.decide(command), ("allow", ""))

    def test_checksum_forms_read_only(self) -> None:
        for command in ALLOWED_COMMANDS:
            with self.subTest(command=command):
                self.assertTrue(self.gate.read_only_workflow(command, PROJECT_DIR))

    def test_outside_operands_need_consent(self) -> None:
        for command in CONSENT_COMMANDS:
            with self.subTest(command=command):
                decision, reason = self.decide(command)
                self.assertEqual(decision, "ask")
                self.assertIn("execution consent", reason)

    def test_unlisted_shapes_stay_unmatched(self) -> None:
        for command in UNMATCHED_COMMANDS:
            with self.subTest(command=command):
                self.assertEqual(self.decide(command), ("", ""))

    def test_repository_program_needs_consent(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            planted = root / "bin"
            _write_programs(planted, ("sha256sum",))
            path_value = os.pathsep.join((str(planted), os.environ.get("PATH", "")))
            with patch.dict(os.environ, {"PATH": path_value}):
                decision, _reason = self.decide("sha256sum README.md", str(root))
        self.assertEqual(decision, "ask")


class ChecksumHookTest(unittest.TestCase):
    """Run the registered branch hook as Claude and as Codex."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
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

    def run_candidate(self, command: str, client: str) -> subprocess.CompletedProcess:
        """Send one command payload to the hook without executing the command."""
        payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash",
                   "tool_input": {"command": command}, "permission_mode": "default"}
        return subprocess.run(
            [sys.executable, str(HOOK_PATH), "--client", client], input=json.dumps(payload),
            env=self.environment, capture_output=True, text=True,
            timeout=TIMEOUT_SECONDS, check=False,
        )

    def test_hook_allows_checksum_commands(self) -> None:
        for command in ("sha256sum README.md", "sha512sum --tag README.md",
                        "openssl dgst -sha256 README.md"):
            for client in ("claude", "codex"):
                with self.subTest(command=command, client=client):
                    result = self.run_candidate(command, client)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stdout.strip(), "")

    def test_hook_denies_checksum_redirect(self) -> None:
        for client in ("claude", "codex"):
            with self.subTest(client=client):
                result = self.run_candidate("sha256sum README.md > tests/output.py", client)
                self.assertEqual(result.returncode, BLOCKING_EXIT_CODE, result.stdout)
                self.assertIn(OPAQUE_REASON, result.stderr)


if __name__ == "__main__":
    unittest.main()
