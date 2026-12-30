#!/usr/bin/env python3
"""Checksum check mode and direct operands stay inside the repository after symlinks resolve."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.test_command_execution_gate import _load_gate_module
from tests.test_enforce_branch_name import HOOK_PATH
from tests.test_gate_hardening import CAN_SYMLINK

TIMEOUT_SECONDS = 15
DIGEST = "0" * 64
MANIFEST_NAME = "SHA256SUMS"
# One byte over the gate's manifest cap.
OVERSIZE_MANIFEST_BYTES = 256 * 1024 + 1
OPAQUE_REASON = "Opaque command execution requires an inspectable operation"


class ManifestFixture(unittest.TestCase):
    """Build a temporary project beside an outside directory."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.gate = _load_gate_module()

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name).resolve()
        self.root = base / "project"
        self.outside = base / "outside"
        self.root.mkdir()
        self.outside.mkdir()
        (self.root / "data.txt").write_text("data\n", encoding="utf-8")
        (self.root / "other.txt").write_text("other\n", encoding="utf-8")
        (self.outside / "secret.txt").write_text("secret\n", encoding="utf-8")

    def write_manifest(self, content: str, name: str = MANIFEST_NAME) -> None:
        """Write one manifest file at the project root."""
        (self.root / name).write_text(content, encoding="utf-8", newline="")

    def decide(self, command: str) -> tuple:
        """Return the untrusted gate decision for one command in the fixture project."""
        with patch.object(self.gate, "_trusted_project", return_value=False):
            return self.gate.workflow_decision(command, str(self.root))

    def assert_decision(self, command: str, expected: str) -> None:
        """Assert the decision word for one command."""
        self.assertEqual(self.decide(command)[0], expected, command)


class ManifestAllowTest(ManifestFixture):
    """Manifests that list only repository files allow."""

    def test_gnu_text_manifest_allows(self) -> None:
        self.write_manifest(f"{DIGEST}  data.txt\n{DIGEST}  other.txt\n")
        self.assert_decision(f"sha256sum -c {MANIFEST_NAME}", "allow")

    def test_gnu_binary_manifest_allows(self) -> None:
        self.write_manifest(f"{DIGEST} *data.txt\n")
        self.assert_decision(f"sha256sum --check {MANIFEST_NAME}", "allow")

    def test_bsd_tag_manifest_allows(self) -> None:
        self.write_manifest(f"SHA256 (data.txt) = {DIGEST}\n")
        self.assert_decision(f"shasum -a 256 -c {MANIFEST_NAME}", "allow")

    def test_missing_entry_allows(self) -> None:
        self.write_manifest(f"{DIGEST}  absent.txt\n")
        self.assert_decision(f"sha256sum -c --ignore-missing {MANIFEST_NAME}", "allow")

    def test_directory_diff_allows(self) -> None:
        (self.root / "left").mkdir()
        (self.root / "right").mkdir()
        self.assert_decision("diff -r left right", "allow")


class ManifestAskTest(ManifestFixture):
    """Entries and operands that can leave the repository need consent."""

    def test_absolute_entry_asks(self) -> None:
        self.write_manifest(f"{DIGEST}  {self.outside / 'secret.txt'}\n")
        self.assert_decision(f"sha256sum -c {MANIFEST_NAME}", "ask")

    def test_parent_entry_asks(self) -> None:
        self.write_manifest(f"{DIGEST}  ../outside/secret.txt\n")
        self.assert_decision(f"sha256sum -c {MANIFEST_NAME}", "ask")

    def test_drive_entry_asks(self) -> None:
        self.write_manifest(f"SHA256 (C:secret.txt) = {DIGEST}\n")
        self.assert_decision(f"sha256sum -c {MANIFEST_NAME}", "ask")

    @unittest.skipUnless(CAN_SYMLINK, "Symlinks require elevated privileges on Windows")
    def test_symlink_entry_asks(self) -> None:
        (self.root / "link.txt").symlink_to(self.outside / "secret.txt")
        self.write_manifest(f"{DIGEST}  link.txt\n")
        self.assert_decision(f"sha256sum -c {MANIFEST_NAME}", "ask")

    @unittest.skipUnless(hasattr(os, "mkfifo"), "FIFOs need POSIX")
    def test_fifo_entry_asks(self) -> None:
        os.mkfifo(self.root / "pipe")
        self.write_manifest(f"{DIGEST}  pipe\n")
        self.assert_decision(f"sha256sum -c {MANIFEST_NAME}", "ask")

    @unittest.skipUnless(CAN_SYMLINK, "Symlinks require elevated privileges on Windows")
    def test_symlink_operand_asks(self) -> None:
        (self.root / "link.txt").symlink_to(self.outside / "secret.txt")
        self.assert_decision("sha256sum link.txt", "ask")

    @unittest.skipUnless(CAN_SYMLINK, "Symlinks require elevated privileges on Windows")
    def test_symlink_manifest_asks(self) -> None:
        (self.outside / MANIFEST_NAME).write_text(f"{DIGEST}  data.txt\n", encoding="utf-8")
        (self.root / MANIFEST_NAME).symlink_to(self.outside / MANIFEST_NAME)
        self.assert_decision(f"sha256sum -c {MANIFEST_NAME}", "ask")


class ManifestUnmatchedTest(ManifestFixture):
    """Manifests the gate cannot inspect keep the opaque denial."""

    def test_missing_manifest_unmatched(self) -> None:
        self.assert_decision(f"sha256sum -c {MANIFEST_NAME}", "")

    def test_check_without_operand_unmatched(self) -> None:
        self.assert_decision("sha256sum -c", "")

    def test_stdin_manifest_unmatched(self) -> None:
        self.assert_decision("sha256sum -c -", "")

    def test_zero_terminated_manifest_unmatched(self) -> None:
        self.write_manifest(f"{DIGEST}  data.txt\n")
        self.assert_decision(f"sha256sum -c -z {MANIFEST_NAME}", "")

    def test_unparseable_manifests_unmatched(self) -> None:
        contents = {
            "escaped name": f"\\{DIGEST}  data\\ntxt\n",
            "malformed line": "not a checksum line\n",
            "blank line": f"{DIGEST}  data.txt\n\n",
            "carriage return": f"{DIGEST}  data.txt\r\n",
            "stdin entry": f"{DIGEST}  -\n",
            "short separator": f"{DIGEST} data.txt\n",
            "bad tag digest": "SHA256 (data.txt) = xyz\n",
        }
        for label, content in contents.items():
            with self.subTest(label=label):
                self.write_manifest(content)
                self.assert_decision(f"sha256sum -c {MANIFEST_NAME}", "")

    def test_oversize_manifest_unmatched(self) -> None:
        self.write_manifest("x" * OVERSIZE_MANIFEST_BYTES)
        self.assert_decision(f"sha256sum -c {MANIFEST_NAME}", "")

    def test_non_utf8_manifest_unmatched(self) -> None:
        (self.root / MANIFEST_NAME).write_bytes(DIGEST.encode("ascii") + b"  \xff\xfe\n")
        self.assert_decision(f"sha256sum -c {MANIFEST_NAME}", "")


class ManifestHookTest(ManifestFixture):
    """Run the registered branch hook as Claude and as Codex."""

    def setUp(self) -> None:
        super().setUp()
        admin = self.root / ".git"
        (admin / "objects").mkdir(parents=True)
        (admin / "refs" / "heads").mkdir(parents=True)
        (admin / "config").write_text("[core]\nbare = false\n", encoding="utf-8")
        (admin / "HEAD").write_text("ref: refs/heads/fix/example\n", encoding="utf-8")
        global_config = self.root.parent / "global.config"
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

    def test_hook_allows_inside_manifest(self) -> None:
        self.write_manifest(f"{DIGEST}  data.txt\n")
        for client in ("claude", "codex"):
            with self.subTest(client=client):
                result = self.run_candidate(f"sha256sum -c {MANIFEST_NAME}", client)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.strip(), "")

    def test_hook_asks_outside_entry(self) -> None:
        self.write_manifest(f"{DIGEST}  ../outside/secret.txt\n")
        result = self.run_candidate(f"sha256sum -c {MANIFEST_NAME}", "claude")
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)["hookSpecificOutput"]
        self.assertEqual(output["permissionDecision"], "ask")


if __name__ == "__main__":
    unittest.main()
