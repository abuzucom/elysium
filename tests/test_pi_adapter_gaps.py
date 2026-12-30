#!/usr/bin/env python3
"""Cover the pi adapter and broker behavior that the canonical port adds.

The harness adapter ran the client-aware gates without `--client pi`, called
the adoption checker directly, denied every MCP call, and dropped `oldText`
from edits. The harness broker refused a session directory outside its own
tree. These tests pin the canonical behavior for each of those points.
"""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

try:
    from tests.test_pi_broker_snapshot import copy_gate_closure
except ImportError:
    from test_pi_broker_snapshot import copy_gate_closure

ROOT = Path(__file__).resolve().parent.parent
ADAPTER = ROOT / "hooks" / "pi_client_gate.py"
BROKER = ROOT / "broker" / "pi_broker.py"
TIMEOUT_SECONDS = 120
CLIENT_ARGUMENTS = ["--client", "pi"]
CLIENT_AWARE_GATES = ("enforce_branch_name.py", "enforce_gate_adoption.py")
GATE_POSITION = 3
MCP_DELETE = "mcp__github__delete_repository"
MCP_COMMENT = "mcp__github__add_issue_comment"
MCP_CREATE_PULL = "mcp__github__create_pull_request"
OUTER_TOOLS = ("codemode", "tool_search")


def load_adapter():
    """Return a fresh adapter module loaded from the hooks directory."""
    spec = importlib.util.spec_from_file_location("pi_client_gate_under_test", ADAPTER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run_git(repository: Path, *arguments: str) -> None:
    """Run a real git command in a throwaway test repository."""
    subprocess.run(["git", *arguments], cwd=repository, check=True,
                   capture_output=True, text=True)


def make_repository(directory: Path) -> Path:
    """Create a fixture repository on a compliant feature branch."""
    run_git(directory, "init", "-q", "-b", "main")
    run_git(directory, "config", "user.name", "Test User")
    run_git(directory, "config", "user.email", "test@example.com")
    (directory / "README.md").write_text("# Fixture\n", encoding="utf-8")
    run_git(directory, "add", "README.md")
    run_git(directory, "commit", "-q", "-m", "feat: add fixture")
    run_git(directory, "checkout", "-q", "-b", "feat/pi-gap-test")
    return directory


class GateRecorder:
    """Run every real gate and record its name, options, and payload."""

    def __init__(self, real_run):
        self.real_run = real_run
        self.calls = []

    def __call__(self, command, *arguments, **options):
        """Record one gate invocation and run it unchanged."""
        if len(command) > GATE_POSITION:
            payload = options.get("input") or b"{}"
            self.calls.append((Path(command[GATE_POSITION]).name,
                               list(command[GATE_POSITION + 1:]),
                               json.loads(payload)))
        return self.real_run(command, *arguments, **options)

    def names(self) -> list:
        """Return the gate file names in call order."""
        return [name for name, _options, _payload in self.calls]

    def options_for(self, name: str) -> list:
        """Return the options of the first call to one gate."""
        for gate, options, _payload in self.calls:
            if gate == name:
                return options
        raise AssertionError(f"{name} never ran")

    def payload_for(self, name: str) -> dict:
        """Return the payload of the first call to one gate."""
        for gate, _options, payload in self.calls:
            if gate == name:
                return payload
        raise AssertionError(f"{name} never ran")


class AdapterGapTest(unittest.TestCase):
    """The adapter runs the complete canonical gate set for pi."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.repository = make_repository(Path(temporary.name).resolve())
        self.adapter = load_adapter()

    def inspect(self, tool: str, arguments: dict) -> tuple:
        """Return the decision, reason, and gate record for one call."""
        recorder = GateRecorder(subprocess.run)
        with mock.patch.object(self.adapter.subprocess, "run", recorder):
            decision, reason = self.adapter.inspect_tool(
                tool, arguments, str(self.repository))
        return decision, reason, recorder

    def test_client_aware_gates_receive_pi(self):
        decision, _reason, recorder = self.inspect("bash", {"command": "echo hi"})
        self.assertEqual(decision, "allow")
        for name in CLIENT_AWARE_GATES:
            with self.subTest(gate=name):
                self.assertEqual(recorder.options_for(name), CLIENT_ARGUMENTS)
        self.assertEqual(recorder.options_for("block_destructive_bash.py"), [])

    def test_adoption_runs_through_its_hook(self):
        _decision, _reason, recorder = self.inspect("read", {"path": "README.md"})
        self.assertIn("enforce_gate_adoption.py", recorder.names())
        self.assertNotIn("check_gate_adoption.py", recorder.names())

    def test_destructive_mcp_call_denies(self):
        decision, reason, _recorder = self.inspect(
            MCP_DELETE, {"owner": "octo", "repo": "fixture"})
        self.assertEqual(decision, "deny")
        self.assertIn("deny_mcp_github_writes.py", reason)

    def test_mcp_issue_comment_asks(self):
        decision, _reason, _recorder = self.inspect(
            MCP_COMMENT, {"owner": "octo", "repo": "fixture",
                          "issue_number": 1, "body": "note"})
        self.assertEqual(decision, "ask")

    def test_deny_outranks_an_earlier_ask(self):
        decision, reason, recorder = self.inspect(
            MCP_CREATE_PULL, {"owner": "octo", "repo": "fixture", "title": "t",
                              "head": "feat/x", "base": "feature/side",
                              "draft": True})
        self.assertEqual(decision, "deny")
        self.assertIn("enforce_pr_base.py", reason)
        self.assertIn("deny_mcp_github_writes.py", recorder.names())

    def test_outer_tools_run_session_gates(self):
        for tool in OUTER_TOOLS:
            with self.subTest(tool=tool):
                decision, _reason, recorder = self.inspect(tool, {"code": "1"})
                self.assertEqual(decision, "allow")
                self.assertEqual(recorder.names(),
                                 ["enforce_gate_adoption.py", "enforce_branch_name.py"])

    def test_edit_maps_both_texts(self):
        _decision, _reason, recorder = self.inspect(
            "edit", {"path": "notes.txt",
                     "edits": [{"oldText": "old", "newText": "new"}]})
        entry = recorder.payload_for("require_consent.py")["tool_input"]["edits"][0]
        self.assertEqual(entry["old_string"], "old")
        self.assertEqual(entry["new_string"], "new")


class NestedCallTest(unittest.TestCase):
    """A nested call carries a parent identifier and takes the full gate set."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.repository = make_repository(Path(temporary.name).resolve())

    def run_adapter(self, request: dict) -> dict:
        """Run the adapter as a command and return its decision."""
        result = subprocess.run(
            [sys.executable, str(ADAPTER), "--event", "tool"],
            input=json.dumps(request), capture_output=True, text=True,
            encoding="utf-8", cwd=str(self.repository),
            timeout=TIMEOUT_SECONDS, check=False)
        return json.loads(result.stdout)

    def nested(self, command: str, parent: object) -> dict:
        """Return the decision for one nested shell call."""
        return self.run_adapter({"tool": "bash", "arguments": {"command": command},
                                 "cwd": str(self.repository),
                                 "parentToolCallId": parent})

    def test_nested_destructive_call_denies(self):
        self.assertEqual(self.nested("rm -rf /", "call-1")["decision"], "deny")

    def test_nested_ordinary_call_allows(self):
        self.assertEqual(self.nested("echo hi", "call-1")["decision"], "allow")

    def test_malformed_parent_identifier_denies(self):
        decision = self.nested("echo hi", ["call-1"])
        self.assertEqual(decision["decision"], "deny")
        self.assertIn("parent", decision["reason"])


class BrokerSessionDirectoryTest(unittest.TestCase):
    """The broker accepts any Git work tree and refuses other directories."""

    def setUp(self):
        state = tempfile.TemporaryDirectory()
        self.addCleanup(state.cleanup)
        self.state = Path(state.name).resolve()
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.workspace = Path(workspace.name).resolve()

    @classmethod
    def setUpClass(cls):
        # A committed copy of the gate root keeps pin independent of
        # uncommitted edits in this checkout.
        cls.gate_directory = tempfile.TemporaryDirectory()
        cls.gate_root = Path(cls.gate_directory.name).resolve()
        copy_gate_closure(cls.gate_root)

    @classmethod
    def tearDownClass(cls):
        cls.gate_directory.cleanup()

    def run_broker(self, command: str, request: dict = None) -> dict:
        """Run one broker command and return its answer."""
        environment = dict(os.environ)
        environment["PI_BROKER_STATE"] = str(self.state)
        payload = json.dumps(request) if request is not None else ""
        result = subprocess.run(
            [sys.executable, str(self.gate_root / "broker" / "pi_broker.py"), command],
            input=payload, capture_output=True, text=True, encoding="utf-8",
            timeout=TIMEOUT_SECONDS, env=environment, cwd=str(self.gate_root), check=False)
        return json.loads(result.stdout)

    def test_work_tree_outside_root_allows(self):
        repository = make_repository(self.workspace)
        self.run_broker("pin")
        answer = self.run_broker("decide", {
            "tool": "bash", "arguments": {"command": "echo hi"},
            "cwd": str(repository)})
        self.assertEqual(answer["decision"], "allow")

    def test_directory_without_git_denies(self):
        self.run_broker("pin")
        answer = self.run_broker("decide", {
            "tool": "bash", "arguments": {"command": "echo hi"},
            "cwd": str(self.workspace)})
        self.assertEqual(answer["decision"], "deny")
        self.assertIn("Git work tree", answer["reason"])


if __name__ == "__main__":
    unittest.main()
