#!/usr/bin/env python3
"""Route native Codex, Gemini, and Antigravity tool calls through the canonical gates.

The adapter maps one native tool call onto the unchanged canonical shell,
identity, infrastructure, and consent gates. It fails closed. A payload it
cannot inspect, a gate it cannot run, and a decision it cannot read deny.

An MCP tool name passes untouched only when that client's own MCP matcher
catches it. `deny_mcp_github_writes.py` then decides it. Every other tool
without an inspection path denies.

A canonical ask denies on Codex and Gemini, which offer a hook no consent
prompt. Antigravity receives `force_ask`, which a cached "Always Allow"
cannot skip.

Every call shares one deadline below the client hook timeout. Each child gate
gets the smaller of its own timeout and the time left. A spent deadline
denies.

Source: `hooks/native_client_gate.py` of the pi-neapple-pizza harness at
commit 65f441a5f3f872fddaee7dd72d06fe15bdcfc17b, adapted for the canonical
gates and output formats.
"""
import os
import sys

# Python puts the script directory first on sys.path. A hooks/ file named like a
# standard library module would then replace that module in this gate. The
# interpreter loads os and sys during startup, so these two imports skip hooks/.
_HOOKS_DIRECTORY = os.path.realpath(os.path.dirname(os.path.abspath(__file__)))
sys.path[:] = [entry for entry in sys.path
               if os.path.realpath(entry or os.curdir) != _HOOKS_DIRECTORY]
sys.path.append(_HOOKS_DIRECTORY)

import argparse
import json
import re
import subprocess
import tempfile
import time
from pathlib import Path

import _gate_core as core

GATE = "native_client_gate.py"
HOOKS = Path(__file__).resolve().parent
CODEX = "codex"
GEMINI = "gemini"
ANTIGRAVITY = "antigravity"
CLIENTS = (CODEX, GEMINI, ANTIGRAVITY)
DENY_ONLY_CLIENTS = frozenset({CODEX, GEMINI})
ANTIGRAVITY_ASK = "force_ask"
NO_CONSENT_REASON = "This client offers the hook no consent prompt, so the gate denies."
MAX_PAYLOAD_BYTES = 65536
MAX_OUTPUT_BYTES = 1048576
MAX_REASON_CHARACTERS = 512
CHECK_TIMEOUT_SECONDS = 20
# The registrations give the gate 30 seconds. A client that stops the hook
# at that limit could let the call run, so the gate decides before it.
CALL_DEADLINE_SECONDS = 25
MCP_PREFIXES = ("mcp__", "mcp_")
# Each pattern equals the MCP gate matcher in that client's configuration. A
# name the matcher misses never reaches the MCP gate, so it must not pass here.
MCP_MATCHERS = {CODEX: re.compile("^mcp__.*"), GEMINI: re.compile("^mcp_.*"),
                ANTIGRAVITY: re.compile("^(call_mcp_tool|mcp_.+)$")}
MCP_TOOLS = frozenset({"call_mcp_tool"})
SHELL_TOOLS = frozenset({"Bash", "PowerShell", "Cmd", "CMD", "CommandPrompt",
                         "run_shell_command", "run_command", "exec_command"})
FILE_TOOLS = {"Read": "Read", "read_file": "Read", "view_file": "Read",
              "view_file_outline": "Read",
              "Write": "Write", "write_file": "Write", "write_to_file": "Write",
              "Edit": "Edit", "replace": "Edit", "replace_file_content": "Edit",
              "MultiEdit": "MultiEdit", "multi_replace_file_content": "MultiEdit",
              "NotebookEdit": "NotebookEdit", "Glob": "Glob", "Grep": "Grep",
              "glob": "Glob", "grep_search": "Grep", "search_file_content": "Grep",
              "find_by_name": "Glob", "list_directory": "Glob", "list_dir": "Glob"}
WRITE_TOOLS = frozenset({"Edit", "Write", "MultiEdit", "NotebookEdit"})
SEARCH_TOOLS = frozenset({"Glob", "Grep"})
# A native tool may read any of these aliases, so the gate inspects every
# alias a call carries.
PATH_KEYS = ("file_path", "TargetFile", "AbsolutePath", "DirectoryPath",
             "SearchDirectory", "path", "notebook_path")
COMMAND_KEYS = ("command", "CommandLine")
WORKDIR_KEYS = ("workdir", "Cwd")
MULTI_READ_TOOLS = frozenset({"read_many_files"})
MULTI_READ_KEYS = ("paths", "include")
# Each entry runs a gate subprocess. The cap keeps a call inside the client hook budget.
MAX_MULTI_READ_ENTRIES = 64
# These tools reach no workspace file or shell.
# Codex runs the tool calls of a spawned subagent under the same hooks.
NON_FILE_TOOLS = frozenset({"update_plan", "spawn_agent", "write_todos", "TodoWrite", "WebFetch",
                            "WebSearch", "web_fetch", "web_search", "google_web_search",
                            "search_web", "read_url_content"})
# Codex renders option buttons only for this tool. The Claude question gate
# checks the same one-question, one-recommendation shape.
QUESTION_TOOLS = {"request_user_input": "AskUserQuestion"}
QUESTION_GATE = "enforce_single_question.py"
SHELL_GATES = (("block_destructive_bash.py", "Bash"),
               ("block_destructive_powershell.py", "PowerShell"),
               ("block_destructive_cmd.py", "Cmd"))
IDENTITY_GATE = "enforce_git_identity.py"
INFRASTRUCTURE_GATE = "block_infrastructure_access.py"
CONSENT_GATE = "require_consent.py"
# Denies every file-tool write to a live gate file. It runs before the
# consent gate so no consent prompt can stand in for the staging transaction.
STAGED_EDIT_GATE = "enforce_staged_gate_edits.py"
PATCH_START = "*** Begin Patch\n"
PATCH_END = "*** End Patch"
PATCH_DELETE = "*** Delete File: "
PATCH_TARGETS = ("*** Add File: ", "*** Update File: ", "*** Move to: ")
PRINTABLE_LOW = 32
PRINTABLE_HIGH = 127


def bounded_reason(text: str) -> str:
    """Return one printable single-line reason within the reason bound."""
    collapsed = " ".join(str(text).splitlines())
    printable = "".join(character for character in collapsed
                        if PRINTABLE_LOW <= ord(character) < PRINTABLE_HIGH)
    return printable[:MAX_REASON_CHARACTERS]


def emit_decision(client: str, decision: str, reason: str) -> int:
    """Print the native response for a deny or an ask and return the exit code."""
    if decision == "ask" and client in DENY_ONLY_CLIENTS:
        decision, reason = "deny", f"{reason.rstrip('.')}. {NO_CONSENT_REASON}"
    if client == CODEX:
        return core.emit(GATE, decision, reason)
    message = f"blocked by hooks/{GATE}: {reason}"
    if decision == "deny":
        message = core.with_denial_response(message)
    native = ANTIGRAVITY_ASK if decision == "ask" else decision
    print(json.dumps({"decision": native, "reason": message}))
    return 0


def read_call(client: str) -> tuple:
    """Return the tool name, arguments, and working directory of one native call."""
    raw = sys.stdin.buffer.read(MAX_PAYLOAD_BYTES + 1)
    if len(raw) > MAX_PAYLOAD_BYTES:
        raise ValueError("tool payload exceeds the inspection bound")
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        raise ValueError("tool payload is not an object")
    if client == ANTIGRAVITY and "toolCall" in payload:
        call = payload["toolCall"]
        workspaces = payload.get("workspacePaths")
        if not isinstance(call, dict) or not isinstance(workspaces, list) or len(workspaces) != 1:
            raise ValueError("workspace or tool metadata is ambiguous")
        name, arguments, cwd = call.get("name"), call.get("args"), workspaces[0]
    else:
        name, arguments, cwd = payload.get("tool_name"), payload.get("tool_input"), payload.get("cwd")
    if not isinstance(name, str) or not isinstance(arguments, dict):
        raise ValueError("tool name or arguments cannot be inspected")
    if not isinstance(cwd, str) or not Path(cwd).is_dir():
        raise ValueError("tool working directory cannot be inspected")
    return name, arguments, cwd


def read_verdict(raw: bytes, returncode: int) -> tuple:
    """Return the decision and reason carried by one canonical gate response.

    A canonical gate exits 0 for an allow or an ask and nonzero only for a
    deny. Any other combination marks a failed gate.
    """
    if not raw.strip():
        if returncode:
            raise ValueError("the canonical gate failed validation")
        return "allow", ""
    verdict = json.loads(raw)
    if not isinstance(verdict, dict):
        raise ValueError("the canonical gate response cannot be inspected")
    details = verdict.get("hookSpecificOutput")
    if not isinstance(details, dict):
        raise ValueError("the canonical gate decision is absent or malformed")
    decision = details.get("permissionDecision")
    reason = details.get("permissionDecisionReason")
    reason = reason if isinstance(reason, str) else "the canonical gate requires review"
    if decision == "deny":
        return "deny", reason
    if returncode:
        raise ValueError("the canonical gate failed validation")
    if decision in ("allow", "ask"):
        return decision, reason if decision == "ask" else ""
    raise ValueError("the canonical gate response is unsupported")


def gate_timeout(deadline: float = None) -> float:
    """Return the child gate timeout within the shared deadline."""
    if deadline is None:
        return CHECK_TIMEOUT_SECONDS
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise ValueError("the native policy gate ran out of time")
    return min(CHECK_TIMEOUT_SECONDS, remaining)


def run_gate(filename: str, tool: str, arguments: dict, cwd: str,
             deadline: float = None) -> tuple:
    """Run one canonical gate with bounded capture and return its decision."""
    timeout = gate_timeout(deadline)
    gate = HOOKS / filename
    if not gate.is_file():
        raise ValueError("a required policy gate is absent")
    payload = {"hook_event_name": "PreToolUse", "tool_name": tool,
               "tool_input": arguments, "cwd": cwd, "permission_mode": "default"}
    environment = dict(os.environ)
    environment["CLAUDE_PROJECT_DIR"] = cwd
    with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as diagnostic:
        result = subprocess.run([sys.executable, "-E", "-s", str(gate)],
                                input=json.dumps(payload).encode("utf-8"), env=environment,
                                stdout=output, stderr=diagnostic, cwd=cwd,
                                timeout=timeout, check=False)
        output.seek(0)
        raw = output.read(MAX_OUTPUT_BYTES + 1)
    if len(raw) > MAX_OUTPUT_BYTES:
        raise ValueError("the canonical gate response exceeds the inspection bound")
    return read_verdict(raw, result.returncode)


def require_gate(filename: str, tool: str, arguments: dict, cwd: str, asks: list,
                 deadline: float = None) -> None:
    """Run one gate, raise on a deny, and record an ask for later gates."""
    decision, reason = run_gate(filename, tool, arguments, cwd, deadline)
    if decision == "deny":
        raise ValueError(reason)
    if decision == "ask":
        asks.append(reason)


def alias_values(arguments: dict, keys: tuple, reason: str) -> list:
    """Return the distinct values of every present alias, in key order.

    A present alias that is not a non-empty string raises, so no alias can
    carry a value the gates never see.
    """
    values = []
    for key in keys:
        if key not in arguments:
            continue
        value = arguments[key]
        if not isinstance(value, str) or not value.strip():
            raise ValueError(reason)
        if value not in values:
            values.append(value)
    return values


def inspect_shell(arguments: dict, cwd: str, asks: list, deadline: float = None) -> None:
    """Run every shell family gate and the identity gate on each command alias."""
    commands = alias_values(arguments, COMMAND_KEYS, "shell command cannot be inspected")
    if not commands:
        raise ValueError("shell command cannot be inspected")
    workdirs = alias_values(arguments, WORKDIR_KEYS,
                            "shell working directory cannot be inspected") or [cwd]
    if not all(Path(workdir).is_dir() for workdir in workdirs):
        raise ValueError("shell working directory cannot be inspected")
    for command in commands:
        for workdir in workdirs:
            inspect_command(command, workdir, asks, deadline)


def inspect_command(command: str, workdir: str, asks: list, deadline: float = None) -> None:
    """Run every shell family gate and the identity gate on one command."""
    for filename, tool in SHELL_GATES:
        require_gate(filename, tool, {"command": command}, workdir, asks, deadline)
    require_gate(IDENTITY_GATE, "Bash", {"command": command}, workdir, asks, deadline)


def inspect_file(tool: str, arguments: dict, cwd: str, asks: list,
                 deadline: float = None) -> None:
    """Run the file gates on every path alias without changing content."""
    paths = alias_values(arguments, PATH_KEYS, "file destination cannot be inspected")
    if not paths and tool in SEARCH_TOOLS:
        paths = [cwd]
    if not paths:
        raise ValueError("file destination cannot be inspected")
    for path in paths:
        inspect_path(tool, arguments, path, cwd, asks, deadline)


def inspect_path(tool: str, arguments: dict, path: str, cwd: str, asks: list,
                 deadline: float = None) -> None:
    """Run the file gates on one destination of one native file call."""
    normalized = dict(arguments)
    normalized["file_path"] = path
    normalized["path"] = path
    if "Content" in arguments:
        normalized["content"] = arguments["Content"]
    if "ReplacementContent" in arguments:
        normalized["new_string"] = arguments["ReplacementContent"]
    require_gate(INFRASTRUCTURE_GATE, tool, normalized, cwd, asks, deadline)
    if tool in WRITE_TOOLS:
        require_gate(STAGED_EDIT_GATE, tool, normalized, cwd, asks, deadline)
        require_gate(CONSENT_GATE, tool, normalized, cwd, asks, deadline)


def inspect_many(arguments: dict, cwd: str, asks: list, deadline: float = None) -> None:
    """Inspect every path and include entry of a multi-file read."""
    entries = []
    for key in MULTI_READ_KEYS:
        if key not in arguments:
            continue
        values = arguments[key]
        if not isinstance(values, list) or not all(isinstance(value, str) and value
                                                   for value in values):
            raise ValueError("multi-file read entries cannot be inspected")
        entries.extend(values)
    if not entries:
        raise ValueError("multi-file read destinations are absent")
    if len(entries) > MAX_MULTI_READ_ENTRIES:
        raise ValueError("multi-file read entries exceed the inspection bound")
    for entry in entries:
        inspect_file("Read", {"file_path": entry}, cwd, asks, deadline)


def patch_targets(patch: object) -> list:
    """Return every destination of one patch without executing its text."""
    if not isinstance(patch, str) or not patch.startswith(PATCH_START):
        raise ValueError("patch structure cannot be inspected")
    lines = patch.splitlines()
    if lines[-1] != PATCH_END:
        raise ValueError("patch terminator is absent")
    paths = []
    for line in lines[1:-1]:
        if line.startswith(PATCH_DELETE):
            raise ValueError("patch deletion requires active-human authorization")
        paths.extend(line[len(prefix):] for prefix in PATCH_TARGETS if line.startswith(prefix))
    if not paths:
        raise ValueError("patch destinations are absent")
    return paths


def inspect_patch(arguments: dict, cwd: str, asks: list, deadline: float = None) -> None:
    """Run the write gates on every destination of one patch."""
    patch = arguments.get("command")
    for path in patch_targets(patch):
        inspect_file("Write", {"file_path": path, "content": patch}, cwd, asks, deadline)


def is_mcp_tool(name: str) -> bool:
    """Return whether the MCP gate owns the decision for one tool name."""
    return name in MCP_TOOLS or name.startswith(MCP_PREFIXES)


def owned_by_mcp_gate(client: str, name: str) -> bool:
    """Return whether the client's own MCP matcher sends a name to the MCP gate."""
    return MCP_MATCHERS[client].search(name) is not None


def inspect_call(name: str, arguments: dict, cwd: str, deadline: float = None) -> list:
    """Return the asks raised for one native call. A deny raises ValueError."""
    asks = []
    if name in SHELL_TOOLS:
        inspect_shell(arguments, cwd, asks, deadline)
    elif name == "apply_patch":
        inspect_patch(arguments, cwd, asks, deadline)
    elif name in FILE_TOOLS:
        inspect_file(FILE_TOOLS[name], arguments, cwd, asks, deadline)
    elif name in MULTI_READ_TOOLS:
        inspect_many(arguments, cwd, asks, deadline)
    elif name in QUESTION_TOOLS:
        require_gate(QUESTION_GATE, QUESTION_TOOLS[name], arguments, cwd, asks, deadline)
    elif name not in NON_FILE_TOOLS:
        raise ValueError("the native policy gate has no inspection path for the tool")
    return asks


def main() -> int:
    """Deny malformed requests and carry each canonical decision to the client."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--client", required=True, choices=CLIENTS)
    options = parser.parse_args()
    deadline = time.monotonic() + CALL_DEADLINE_SECONDS
    try:
        name, arguments, cwd = read_call(options.client)
        if owned_by_mcp_gate(options.client, name):
            return 0
        asks = inspect_call(name, arguments, cwd, deadline)
    # A payload nested too deep to parse raises RecursionError. It denies
    # like any other payload the gate cannot inspect.
    except (ValueError, OSError, subprocess.SubprocessError, UnicodeError,
            RecursionError) as error:
        return emit_decision(options.client, "deny", bounded_reason(str(error)))
    if asks:
        return emit_decision(options.client, "ask", bounded_reason(asks[0]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
