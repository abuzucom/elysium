#!/usr/bin/env python3
"""Route pi tool calls and session events through the unchanged canonical gates.

The adapter maps one pi tool call onto the canonical gate scripts that the
registered clients use, reads each canonical decision, and reports one
combined decision to the caller. It fails closed. A request it cannot
inspect, a gate it cannot run, and a decision it cannot read all produce a
denial.

The client-aware gates run with `--client pi`. pi sends Claude-shaped
payloads and offers a native consent prompt, so an ask stays an ask for the
broker. The command form turns an ask into a denial because a bare command
offers no consent channel.

Gates run in order until one denies. An ask waits for the later gates. A
later deny still wins. Malformed arguments for a judged field deny before
any gate runs.

An MCP call arrives as `mcp__<server>__<tool>` or through the `mcp` proxy
tool, whose `server`, `tool`, and `args` fields name the same call. Both
reach the MCP gates with the same name and input.

pi reports a nested call from `codemode` or `tool_search` as its own tool
call with a `parentToolCallId`. The nested call takes the complete gate set.
The outer call carries only script text or a search query, so it takes the
adoption and branch gates.

The caller supplies the request as JSON on standard input and reads the
decision as JSON on standard output. The request names the pi tool, its
arguments, the session working directory, and an optional parent call.

Source: `integrations/pi` chain of the pi-neapple-pizza harness at commit
65f441a5f3f872fddaee7dd72d06fe15bdcfc17b, adapted for the canonical gates.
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
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOOKS = ROOT / "hooks"
ADOPTION_GATE = "enforce_gate_adoption.py"
BRANCH_GATE = "enforce_branch_name.py"
IDENTITY_GATE = "enforce_git_identity.py"
MCP_GATE = "deny_mcp_github_writes.py"
PR_BASE_GATE = "enforce_pr_base.py"
# Denies every file-tool write to a live gate file before the consent gate runs.
STAGED_EDIT_GATE = "enforce_staged_gate_edits.py"
MAX_PAYLOAD_BYTES = 65536
MAX_OUTPUT_BYTES = 1048576
MAX_REASON_CHARACTERS = 512
MAX_CONTEXT_CHARACTERS = 8192
MAX_PARENT_CHARACTERS = 256
CHECK_TIMEOUT_SECONDS = 60
CLIENT_OPTIONS = ("--client", "pi")
MCP_PREFIX = "mcp__"
MCP_SEPARATOR = "__"
# pi MCP adapters expose one proxy tool. Its arguments name the server, the
# server's tool, and that tool's own arguments.
MCP_PROXY_TOOL = "mcp"
PROXY_SERVER_FIELD = "server"
PROXY_TOOL_FIELD = "tool"
PROXY_ARGUMENTS_FIELD = "args"
COMMAND_NO_CONSENT_REASON = (
    "pi command path: no consent prompt. Run pi through its extension "
    "with broker/pi_broker.py. Gate reason:")
UNMAPPED_TOOL_REASON = (
    "the tool {} has no canonical inspection path. pi MCP calls reach the gates as "
    "mcp__<server>__<tool>, or as the mcp tool with server, tool, and args fields")

# Gates that take a client option. Every other gate reads the Claude shape
# with no option.
GATE_OPTIONS = {
    ADOPTION_GATE: CLIENT_OPTIONS,
    BRANCH_GATE: CLIENT_OPTIONS,
    MCP_GATE: CLIENT_OPTIONS,
}
# Every call runs these first. The adoption gate permits read-only discovery
# while the gate set is incomplete.
SESSION_GATES = (ADOPTION_GATE, BRANCH_GATE)
# Order does not change the result. A deny from either gate wins.
MCP_GATES = (MCP_GATE, PR_BASE_GATE)
OUTER_TOOLS = frozenset({"codemode", "tool_search"})

# pi tool name -> canonical tool name and the gates beyond the session gates.
TOOL_GATES = {
    "bash": ("Bash", (IDENTITY_GATE, "block_destructive_bash.py")),
    "powershell": ("PowerShell", (IDENTITY_GATE, "block_destructive_powershell.py")),
    "read": ("Read", ("block_infrastructure_access.py",)),
    "find": ("Glob", ("block_infrastructure_access.py",)),
    "grep": ("Grep", ("block_infrastructure_access.py",)),
    "ls": ("Glob", ("block_infrastructure_access.py",)),
    "write": ("Write", ("block_infrastructure_access.py", STAGED_EDIT_GATE, "require_consent.py")),
    "edit": ("Edit", ("block_infrastructure_access.py", STAGED_EDIT_GATE, "require_consent.py")),
}
# pi edit field -> canonical edit field.
EDIT_FIELDS = (("oldText", "old_string"), ("newText", "new_string"))
# The gates judge these fields. A malformed field would hide the act from them.
COMMAND_TOOLS = frozenset({"bash", "powershell"})
PATH_TOOLS = frozenset({"read", "write", "edit"})


def bounded_reason(text: str) -> str:
    """Return one printable reason bounded for a decision payload."""
    collapsed = " ".join(str(text).splitlines())
    printable = "".join(character for character in collapsed if 32 <= ord(character) < 127)
    return printable[:MAX_REASON_CHARACTERS]


def emit(decision: str, reason: str = "", context: str = "", warning: str = "") -> int:
    """Print one decision and return the exit code the caller reads."""
    payload = {"decision": decision}
    if reason:
        payload["reason"] = bounded_reason(reason)
    if context:
        payload["context"] = context[:MAX_CONTEXT_CHARACTERS]
    if warning:
        payload["warning"] = warning[:MAX_CONTEXT_CHARACTERS]
    print(json.dumps(payload))
    return 0 if decision == "allow" else 2


def read_request() -> dict:
    """Return the request object read from standard input."""
    raw = sys.stdin.read(MAX_PAYLOAD_BYTES + 1)
    if len(raw) > MAX_PAYLOAD_BYTES:
        raise ValueError("the request payload exceeds the inspection bound")
    try:
        payload = json.loads(raw)
    except ValueError as error:
        raise ValueError("the request payload is not valid JSON") from error
    if not isinstance(payload, dict):
        raise ValueError("the request payload is not an object")
    return payload


def session_directory(value: object) -> str:
    """Return the existing session directory named by the request."""
    if not isinstance(value, str) or not value:
        raise ValueError("the session working directory is missing or malformed")
    if not Path(value).is_dir():
        raise ValueError("the session working directory cannot be inspected")
    return os.path.realpath(value)


def check_parent(value: object) -> None:
    """Reject a parent call identifier that is present and malformed."""
    if value is None:
        return
    if not isinstance(value, str) or not value or len(value) > MAX_PARENT_CHARACTERS:
        raise ValueError("the parent tool call identifier is malformed")


def is_text(value: object) -> bool:
    """Return whether a value is a non-empty string."""
    return isinstance(value, str) and bool(value)


def valid_edits(edits: object) -> bool:
    """Return whether a pi edit list holds only well-formed entries."""
    if not isinstance(edits, list) or not edits:
        return False
    return all(isinstance(entry, dict)
               and all(isinstance(entry.get(source), str) for source, _target in EDIT_FIELDS)
               for entry in edits)


def check_arguments(tool: str, arguments: dict) -> None:
    """Reject pi arguments whose judged fields the gates could not read.

    The reason names the tool and the field. It never repeats a value.
    """
    if tool in COMMAND_TOOLS and not is_text(arguments.get("command")):
        raise ValueError(f"the {tool} arguments carry no valid command")
    if tool in PATH_TOOLS and not is_text(arguments.get("path")):
        raise ValueError(f"the {tool} arguments carry no valid path")
    if tool == "edit" and not valid_edits(arguments.get("edits")):
        raise ValueError("the edit arguments carry no valid edits list")


def canonical_edit(entry: dict) -> dict:
    """Return one checked edit entry with the canonical field names added.

    `check_arguments` has already required an object with string texts.
    """
    item = dict(entry)
    for source, target in EDIT_FIELDS:
        item[target] = item[source]
    return item


def canonical_input(tool: str, arguments: dict) -> dict:
    """Return one canonical tool input for a pi tool call."""
    normalized = dict(arguments)
    path = arguments.get("path")
    if isinstance(path, str) and path:
        normalized["file_path"] = path
    edits = arguments.get("edits")
    if tool == "edit" and isinstance(edits, list):
        normalized["edits"] = [canonical_edit(entry) for entry in edits]
    return normalized


def proxy_target(arguments: dict):
    """Return (prefixed tool name, tool input) for one pi MCP proxy call, or None.

    A server or tool holding the `__` separator would split differently in
    the MCP gate, so it reads as malformed. Missing args mean an empty input.
    """
    server = arguments.get(PROXY_SERVER_FIELD)
    action = arguments.get(PROXY_TOOL_FIELD)
    inner = arguments.get(PROXY_ARGUMENTS_FIELD, {})
    if not (is_text(server) and is_text(action) and isinstance(inner, dict)):
        return None
    if MCP_SEPARATOR in server or MCP_SEPARATOR in action:
        return None
    return f"{MCP_PREFIX}{server}{MCP_SEPARATOR}{action}", dict(inner)


def gate_plan(tool: str, arguments: dict):
    """Return the canonical tool, its input, and its gates, or None."""
    if tool.startswith(MCP_PREFIX):
        return tool, dict(arguments), MCP_GATES
    if tool == MCP_PROXY_TOOL:
        target = proxy_target(arguments)
        return None if target is None else (target[0], target[1], MCP_GATES)
    if tool in OUTER_TOOLS:
        return tool, dict(arguments), ()
    mapping = TOOL_GATES.get(tool)
    if mapping is None:
        return None
    canonical_tool, gates = mapping
    return canonical_tool, canonical_input(tool, arguments), gates


def read_decision(verdict: dict, filename: str, returncode: int, errors: str) -> tuple:
    """Return the decision, reason, and context carried by one gate response.

    The canonical gates report a PreToolUse decision in the Claude shape. A
    response in any other shape cannot be inspected, so the adapter refuses
    it instead of guessing. An ask stays an ask so a caller with a consent
    channel can carry it to a human. A canonical gate exits 0 for an allow
    or an ask and exits nonzero only for a deny. An allow or an ask with a
    nonzero exit therefore marks a failed gate.
    """
    details = verdict.get("hookSpecificOutput")
    if not isinstance(details, dict):
        raise ValueError(f"{filename} returned a decision that cannot be inspected")
    decision = details.get("permissionDecision")
    reason = details.get("permissionDecisionReason")
    if decision == "ask" and returncode:
        raise ValueError(errors.strip() or f"{filename} failed validation")
    if decision in ("deny", "ask"):
        return decision, reason if isinstance(reason, str) else f"{filename} denied the call", ""
    if decision == "allow":
        if returncode:
            raise ValueError(errors.strip() or f"{filename} failed validation")
        return "allow", "", ""
    context = details.get("additionalContext")
    if isinstance(context, str) and context.strip():
        return "context", "", context
    raise ValueError(f"{filename} returned an unsupported decision")


def run_gate(filename: str, tool_name: str, tool_input: dict, cwd: str,
             event: str = "PreToolUse") -> tuple:
    """Run one canonical gate and return its decision, reason, and context.

    A gate that denies reports the denial on standard error and exits with a
    nonzero code. That is a decision, so the adapter reads it as one. A gate
    that cannot run at all also fails closed.
    """
    gate = HOOKS / filename
    if not gate.is_file():
        raise ValueError(f"the canonical gate {filename} is absent")
    payload = {"hook_event_name": event, "tool_name": tool_name,
               "tool_input": tool_input, "cwd": cwd, "permission_mode": "default"}
    environment = dict(os.environ)
    environment["CLAUDE_PROJECT_DIR"] = cwd
    command = [sys.executable, "-E", "-s", str(gate), *GATE_OPTIONS.get(filename, ())]
    with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as diagnostic:
        result = subprocess.run(
            command, input=json.dumps(payload).encode("utf-8"), env=environment,
            stdout=output, stderr=diagnostic, cwd=cwd,
            timeout=CHECK_TIMEOUT_SECONDS, check=False)
        output.seek(0)
        raw = output.read(MAX_OUTPUT_BYTES + 1)
        diagnostic.seek(0)
        errors = diagnostic.read(MAX_REASON_CHARACTERS * 8).decode("utf-8", "replace")
    if len(raw) > MAX_OUTPUT_BYTES:
        raise ValueError("the canonical gate response exceeds the inspection bound")
    text = raw.decode("utf-8", "replace").strip()
    if not text:
        if result.returncode:
            return "deny", errors.strip() or f"{filename} failed validation", ""
        return "allow", "", ""
    try:
        verdict = json.loads(text)
    except ValueError as error:
        raise ValueError(f"{filename} returned a response that cannot be read") from error
    if not isinstance(verdict, dict):
        raise ValueError(f"{filename} returned a response that is not an object")
    return read_decision(verdict, filename, result.returncode, errors)


def combine_gates(gates: tuple, tool_name: str, tool_input: dict, cwd: str) -> tuple:
    """Run the gates in order and return the strongest decision and its reason.

    A deny ends the run at once. An ask waits for the later gates. A later
    deny still wins.
    """
    pending_ask = None
    for gate in gates:
        decision, reason, _context = run_gate(gate, tool_name, tool_input, cwd)
        if decision == "deny":
            return "deny", reason
        if decision == "ask" and pending_ask is None:
            pending_ask = reason
    if pending_ask is not None:
        return "ask", pending_ask
    return "allow", ""


def inspect_tool(tool: str, arguments: dict, cwd: str) -> tuple:
    """Return the canonical decision and reason for one pi tool call.

    The decision keeps the canonical wording. An ask stays an ask, and the
    caller decides whether a human can answer it.
    """
    check_arguments(tool, arguments)
    plan = gate_plan(tool, arguments)
    if plan is None:
        return "deny", UNMAPPED_TOOL_REASON.format(bounded_reason(tool))
    canonical_tool, tool_input, gates = plan
    return combine_gates(SESSION_GATES + gates, canonical_tool, tool_input, cwd)


def inspect_session(cwd: str) -> tuple:
    """Return the decision, reason, context, and warning for one session start.

    A deny ends the check at once. An ask waits until every later gate has
    run. A later deny then still wins, as in `combine_gates`.
    """
    asks = []
    decision, reason, _context = run_gate(ADOPTION_GATE, "Bash", {}, cwd,
                                          event="SessionStart")
    if decision == "deny":
        return "deny", reason, "", ""
    if decision == "ask":
        asks.append(reason)
    decision, reason, context = run_gate(BRANCH_GATE, "Bash", {}, cwd, event="SessionStart")
    if decision == "deny":
        return "deny", reason, context, ""
    if decision == "context":
        return ("deny",
                "the branch preflight failed, so ordinary actions stay blocked "
                "until a compliant branch is checked out",
                context, "")
    if decision == "ask":
        asks.append(reason)
    decision, reason, context = run_gate(IDENTITY_GATE, "Bash", {}, cwd, event="SessionStart")
    if decision == "deny":
        return "deny", reason, context, ""
    if decision == "ask":
        asks.append(reason)
    warning = context if decision == "context" else ""
    if asks:
        return "ask", asks[0], "", warning
    return "allow", "", "", warning


def decide_tool_request(request: dict, cwd: str) -> tuple:
    """Return the decision and reason for one validated tool request."""
    check_parent(request.get("parentToolCallId"))
    tool = request.get("tool")
    arguments = request.get("arguments")
    if not isinstance(tool, str) or not tool.strip():
        raise ValueError("the tool name is missing or malformed")
    if not isinstance(arguments, dict):
        raise ValueError("the tool arguments are missing or malformed")
    return inspect_tool(tool, arguments, cwd)


def main() -> int:
    """Decide one pi request and report the result."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--event", choices=("tool", "session"), default="tool")
    options = parser.parse_args()
    try:
        request = read_request()
        cwd = session_directory(request.get("cwd"))
        if options.event == "session":
            decision, reason, context, warning = inspect_session(cwd)
            return emit(decision, reason, context, warning)
        decision, reason = decide_tool_request(request, cwd)
        if decision == "ask":
            decision, reason = "deny", f"{COMMAND_NO_CONSENT_REASON} {reason}"
        return emit(decision, reason)
    except (ValueError, OSError, subprocess.SubprocessError, UnicodeError) as error:
        return emit("deny", str(error))


if __name__ == "__main__":
    raise SystemExit(main())
