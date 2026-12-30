#!/usr/bin/env python3
"""Exercise native client payloads through the real canonical gates."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ADAPTER = ROOT / "hooks" / "native_client_gate.py"
TIMEOUT_SECONDS = 60
DENY_EXIT = 2
CREDENTIAL = str(ROOT / ".aws" / "credentials")
EXISTING_TEST = str(ROOT / "tests" / "test_check_gate_pr_integrity.py")
SHELL_KEYS = (("codex", "Bash", "command"), ("gemini", "run_shell_command", "command"),
              ("antigravity", "run_command", "CommandLine"))


def invoke(client: str, tool: str, arguments: dict, cwd: Path = ROOT,
           adapter: Path = ADAPTER) -> subprocess.CompletedProcess:
    """Run the adapter on one native payload without executing the operation."""
    payload = {"cwd": str(cwd), "tool_name": tool, "tool_input": arguments}
    if client == "antigravity":
        payload = {"workspacePaths": [str(cwd)], "toolCall": {"name": tool, "args": arguments}}
    return subprocess.run([sys.executable, str(adapter), "--client", client],
                          input=json.dumps(payload), capture_output=True, text=True,
                          encoding="utf-8", timeout=TIMEOUT_SECONDS, check=False)


def native_decision(client: str, result: subprocess.CompletedProcess) -> str:
    """Return the decision a client reads from one adapter run, or an empty string."""
    if not result.stdout.strip():
        return ""
    output = json.loads(result.stdout)
    if client == "codex":
        return output["hookSpecificOutput"]["permissionDecision"]
    return output["decision"]


class NativeGateCase(unittest.TestCase):
    """Shared assertions for native adapter runs."""

    adapter = ADAPTER

    def run_call(self, client, tool, arguments, cwd=ROOT):
        """Return the result of one adapter run."""
        return invoke(client, tool, arguments, cwd, self.adapter)

    def assert_denied(self, client, tool, arguments, cwd=ROOT):
        result = self.run_call(client, tool, arguments, cwd)
        self.assertEqual(native_decision(client, result), "deny", result.stderr)
        self.assertEqual(result.returncode, DENY_EXIT if client == "codex" else 0)

    def assert_passed(self, client, tool, arguments, cwd=ROOT):
        result = self.run_call(client, tool, arguments, cwd)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "")


class ShellEnforcementTest(NativeGateCase):
    """Native shell calls keep the canonical shell decisions."""

    def test_destructive_shell_denies(self):
        for client, tool, key in SHELL_KEYS:
            for command in ("rm -rf /", "ssh example.com"):
                with self.subTest(client=client, command=command):
                    self.assert_denied(client, tool, {key: command})

    def test_ordinary_shell_passes(self):
        for client, tool, key in SHELL_KEYS:
            with self.subTest(client=client):
                self.assert_passed(client, tool, {key: "echo hello"})

    def test_shell_ask_follows_client(self):
        # A fixed repository keeps the verdict independent of the checkout
        # that runs the test.
        with tempfile.TemporaryDirectory() as temporary:
            repository = Path(temporary).resolve()
            subprocess.run(["git", "init", "-q", "-b", "feat/ask-fixture", str(repository)],
                           check=True, capture_output=True)
            subprocess.run(["git", "-C", str(repository), "-c", "user.name=Fixture",
                            "-c", "user.email=fixture@example.test", "commit", "-q",
                            "--allow-empty", "-m", "test: add fixture"],
                           check=True, capture_output=True)
            for client, tool, key in SHELL_KEYS:
                with self.subTest(client=client):
                    result = self.run_call(client, tool,
                                           {key: "git push --force-with-lease origin feat/x"},
                                           repository)
                    expected = "force_ask" if client == "antigravity" else "deny"
                    self.assertEqual(native_decision(client, result), expected)

    def test_malformed_shell_denies(self):
        self.assert_denied("codex", "Bash", {"command": []})
        self.assert_denied("codex", "Bash", {"command": "echo hello",
                                             "workdir": str(ROOT / "absent-directory")})


class IdentityEnforcementTest(NativeGateCase):
    """A native Git commit runs the canonical identity gate."""

    def test_invalid_identity_commit_denies(self):
        # The identity gate judges a repository that carries its own
        # checker copy. This repository does, so the override must deny.
        for client, tool, key in SHELL_KEYS:
            with self.subTest(client=client):
                self.assert_denied(client, tool,
                                   {key: "git -c user.email=invalid commit -m 'feat: add x'"})


class FileEnforcementTest(NativeGateCase):
    """Native file calls keep the infrastructure and consent decisions."""

    def test_credential_access_denies(self):
        for client, tool, key in (("codex", "Read", "file_path"), ("gemini", "read_file", "path"),
                                  ("antigravity", "view_file", "AbsolutePath")):
            with self.subTest(client=client):
                self.assert_denied(client, tool, {key: CREDENTIAL})

    def test_protected_edit_follows_client(self):
        for client, tool, key in (("gemini", "replace", "file_path"),
                                  ("antigravity", "replace_file_content", "TargetFile")):
            with self.subTest(client=client):
                result = self.run_call(client, tool, {key: str(ROOT / "hooks" / "require_consent.py")})
                # A live gate file changes only through the staging transaction,
                # so every client denies a direct edit.
                self.assertEqual(native_decision(client, result), "deny")

    def test_patch_checks_every_destination(self):
        patch = ("*** Begin Patch\n*** Add File: safe.txt\n+x\n*** Update File: README.md\n"
                 "*** Move to: hooks/new_gate.py\n@@\n-x\n+y\n*** End Patch")
        self.assert_denied("codex", "apply_patch", {"command": patch})

    def test_malformed_patch_denies(self):
        for patch in ("uninspectable", "*** Begin Patch\n*** End Patch",
                      "*** Begin Patch\n*** Add File: x.txt\n+x",
                      "*** Begin Patch\n*** Delete File: README.md\n*** End Patch"):
            with self.subTest(patch=patch):
                self.assert_denied("codex", "apply_patch", {"command": patch})

    def test_ordinary_write_passes(self):
        self.assert_passed("antigravity", "write_to_file",
                           {"TargetFile": str(ROOT / "native-fixture.txt"), "Content": "text"})


class ToolRoutingTest(NativeGateCase):
    """MCP names pass to the MCP gate and uninspected tools deny."""

    def test_mcp_tools_pass_untouched(self):
        for client, tool in (("codex", "mcp__github__delete_repository"),
                             ("gemini", "mcp_github_delete_repository"),
                             ("antigravity", "call_mcp_tool"),
                             ("antigravity", "mcp_github_delete_repository")):
            with self.subTest(client=client, tool=tool):
                self.assert_passed(client, tool, {"ServerName": "github", "ToolName": "x"})

    def test_unknown_tool_denies(self):
        for client in ("codex", "gemini", "antigravity"):
            with self.subTest(client=client):
                self.assert_denied(client, "future_tool", {"path": CREDENTIAL})

    def test_non_file_tools_pass(self):
        for client, tool in (("codex", "update_plan"), ("gemini", "google_web_search"),
                             ("gemini", "write_todos"), ("antigravity", "read_url_content")):
            with self.subTest(client=client, tool=tool):
                self.assert_passed(client, tool, {"query": "policy"})

    def test_many_files_check_each_entry(self):
        readme = str(ROOT / "README.md")
        for arguments in ({"paths": [readme, CREDENTIAL]}, {"include": [readme, CREDENTIAL]},
                          {}, {"paths": "README.md"}, {"paths": [7]}, {"paths": [readme] * 65}):
            with self.subTest(arguments=arguments):
                self.assert_denied("gemini", "read_many_files", arguments)
        self.assert_passed("gemini", "read_many_files", {"paths": [readme]})

    def test_view_outline_reads_path(self):
        self.assert_denied("antigravity", "view_file_outline", {"AbsolutePath": CREDENTIAL})
        self.assert_passed("antigravity", "view_file_outline",
                           {"AbsolutePath": str(ROOT / "README.md")})


class PayloadBoundaryTest(NativeGateCase):
    """Payloads the adapter cannot inspect deny."""

    def run_raw(self, client: str, raw: str) -> subprocess.CompletedProcess:
        """Run the adapter on raw standard input."""
        return subprocess.run([sys.executable, str(self.adapter), "--client", client], input=raw,
                              capture_output=True, text=True, encoding="utf-8",
                              timeout=TIMEOUT_SECONDS, check=False)

    def test_malformed_payloads_deny(self):
        payloads = ("[]", "{}", json.dumps({"tool_name": [], "tool_input": {}, "cwd": str(ROOT)}),
                    json.dumps({"tool_name": "Bash", "tool_input": {}, "cwd": "absent-root"}),
                    json.dumps({"toolCall": [], "workspacePaths": [str(ROOT)]}),
                    json.dumps({"toolCall": {}, "workspacePaths": [str(ROOT), str(ROOT)]}),
                    " " * 65537)
        for raw in payloads:
            with self.subTest(raw=raw[:40]):
                result = self.run_raw("antigravity", raw)
                self.assertEqual(native_decision("antigravity", result), "deny")


if __name__ == "__main__":
    unittest.main()
