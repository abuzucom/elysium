#!/usr/bin/env python3
"""Deny ordinary work when the complete cross-client gate set is absent."""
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

POLICY_DENIAL_EXIT_CODE = 2

try:
    import _gate_core as core
except (ImportError, SyntaxError) as error:
    # Conflict markers in a shared module raise SyntaxError. Deny the same way.
    print(f"shared gate core import failed ({error}). Stop. Report this "
          "denial to the active human. Do not retry a variant or propose "
          "a gate change.", file=sys.stderr)
    sys.exit(POLICY_DENIAL_EXIT_CODE)

GATE = "enforce_gate_adoption.py"
CHECKER_PATH = os.path.join("scripts", "check_gate_adoption.py")
CHECKER_TIMEOUT_SECONDS = 10
QUESTION_TOOLS = frozenset({"AskUserQuestion", "ask_question"})
READ_ONLY_TOOLS = frozenset({
    "Read", "Glob", "Grep", "view_file", "list_dir", "find_by_name", "grep_search",
})
STAGING_WRITE_TOOLS = frozenset({
    "Edit", "MultiEdit", "NotebookEdit", "Write", "write_to_file", "replace_file_content",
})
STAGING_DIRECTORY = ".gate-staging"
RECOVERY_COMMANDS = frozenset({
    "python scripts/check_gate_adoption.py",
    "python3 scripts/check_gate_adoption.py",
    "python scripts/check_hook_launchers.py",
    "python3 scripts/check_hook_launchers.py",
    "python scripts/check_hook_coverage.py",
    "python3 scripts/check_hook_coverage.py",
    "python scripts/sync.py --check",
    "python3 scripts/sync.py --check",
})
RECOVERY_TRANSACTION = re.compile(
    r"(?:python|python3) scripts/complete_gate_adoption\.py --candidate "
    r"\.gate-staging/[A-Za-z0-9][A-Za-z0-9._-]*"
)
# A merge that writes conflict markers into a gate fails the set check. The
# abort for the in-progress operation restores the verified tree. Rebase
# directories come first because a stopped rebase can also hold MERGE_HEAD.
# An "applying" file inside rebase-apply marks git am.
REBASE_MERGE_DIRECTORY = "rebase-merge"
REBASE_APPLY_DIRECTORY = "rebase-apply"
AM_MARKER_FILE = "applying"
OPERATION_STATE_FILES = (
    ("MERGE_HEAD", "merge", "git merge --abort"),
    ("CHERRY_PICK_HEAD", "cherry-pick", "git cherry-pick --abort"),
    ("REVERT_HEAD", "revert", "git revert --abort"),
)
# These clients receive a plain deny format with no ask verdict.
DENY_ONLY_CLIENTS = frozenset({"gemini", "antigravity"})
# Bounds the walk from a working directory up to its repository top.
MAX_PARENT_STEPS = 64


def _tool_call(payload: dict, client: str) -> tuple[object, object]:
    """Return one client-normalized tool name and argument mapping."""
    if client == "antigravity":
        call = payload.get("toolCall")
        if not isinstance(call, dict):
            return None, None
        return call.get("name"), call.get("args")
    return payload.get("tool_name"), payload.get("tool_input")


def _command(tool_input: object) -> str:
    """Return one exact shell command from supported tool input shapes."""
    if not isinstance(tool_input, dict):
        return ""
    for name in ("command", "CommandLine"):
        value = tool_input.get(name)
        if isinstance(value, str):
            return value
    return ""


def _deny(client: str, reason: str) -> int:
    """Emit the native deny response for one supported client."""
    message = core.with_denial_response(f"blocked by hooks/{GATE}: {reason}")
    if client in ("gemini", "antigravity"):
        print(json.dumps({"decision": "deny", "reason": message}))
        return 0
    return core.emit(GATE, "deny", reason)


def _is_recovery_command(command: str) -> bool:
    """Return whether a command is fixed verification or staged recovery."""
    return command in RECOVERY_COMMANDS or bool(RECOVERY_TRANSACTION.fullmatch(command))


def _staging_write(tool_name: object, tool_input: object) -> bool:
    """Return whether one file write stays below the fixed staging directory."""
    if tool_name not in STAGING_WRITE_TOOLS or not isinstance(tool_input, dict):
        return False
    value = tool_input.get(
        "file_path", tool_input.get("notebook_path", tool_input.get("TargetFile")),
    )
    if not isinstance(value, str) or not value:
        return False
    root = core.policy_root()
    staging = core.resolved_under(root, STAGING_DIRECTORY)
    candidate = core.resolved_under(root, value)
    if staging is None or candidate is None:
        return False
    return candidate.startswith(staging + os.sep)


def _check_complete_set() -> str:
    """Return a bounded failure reason or an empty string for a valid set."""
    root = core.policy_root()
    checker = core.resolved_under(root, CHECKER_PATH)
    if checker is None or not os.path.isfile(checker):
        return "the gate-adoption checker is missing"
    try:
        result = subprocess.run(
            [sys.executable, "-E", "-s", checker, "--root", root, "--fast"],
            cwd=root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=CHECKER_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return f"the gate-adoption checker failed: {core.sanitize(error)}"
    if result.returncode == 0:
        return ""
    detail = result.stderr.strip() or "the gate-adoption checker rejected the set"
    return core.sanitize(detail)


def _git_directory(root: str) -> str:
    """Return the Git directory through the branch gate's bounded reader, or ""."""
    try:
        import enforce_branch_name as branch_gate
        return branch_gate._git_directory(root)
    except (ImportError, SyntaxError, OSError):
        # A broken or absent branch gate leaves the plain deny in place.
        return ""


def _in_progress_operation(root: str) -> tuple[str, str]:
    """Return (operation, abort command) for an in-progress Git operation."""
    git_dir = _git_directory(root)
    if not git_dir:
        return "", ""
    if os.path.isdir(os.path.join(git_dir, REBASE_MERGE_DIRECTORY)):
        return "rebase", "git rebase --abort"
    apply_directory = os.path.join(git_dir, REBASE_APPLY_DIRECTORY)
    if os.path.isdir(apply_directory):
        if os.path.exists(os.path.join(apply_directory, AM_MARKER_FILE)):
            return "am", "git am --abort"
        return "rebase", "git rebase --abort"
    for state_file, operation, abort in OPERATION_STATE_FILES:
        if os.path.isfile(os.path.join(git_dir, state_file)):
            return operation, abort
    return "", ""


def _repository_top(path: str) -> str:
    """Return the nearest ancestor of path that holds a .git entry, or ""."""
    current = os.path.realpath(path)
    for _ in range(MAX_PARENT_STEPS):
        if os.path.lexists(os.path.join(current, ".git")):
            return current
        parent = os.path.dirname(current)
        if parent == current:
            return ""
        current = parent
    return ""


def _cwd_in_root(payload: dict, root: str) -> bool:
    """Return whether the call runs in the working tree that holds the read state.

    A nested linked worktree has its own .git entry, so its top differs
    from root and the abort there stays denied.
    """
    cwd = payload.get("cwd")
    if not isinstance(cwd, str) or not cwd:
        return False
    return _repository_top(cwd) == os.path.realpath(root)


def _recovery_decision(client: str, payload: dict, tool_input: object, failure: str) -> int:
    """Route the one matching abort to the human, and deny everything else with a hint."""
    root = core.policy_root()
    operation, abort = _in_progress_operation(root)
    if not abort:
        return _deny(client, failure)
    reason = (f"{failure}. A git {operation} is in progress. {abort} restores the "
              "tree from before the operation")
    # Only an interactive session has a human to answer the ask. Plan mode
    # forbids the write the abort performs.
    mode = core.require_str(payload.get("permission_mode"))
    attended = mode in core.INTERACTIVE_MODES and mode != core.PLAN_MODE
    if (_command(tool_input) == abort and attended and client not in DENY_ONLY_CLIENTS
            and _cwd_in_root(payload, root)):
        return core.decide(GATE, payload, "ask", reason)
    return _deny(client, f"{reason}. Only the exact command {abort} can run, "
                         "with the active human's consent. Run it from this "
                         "repository's working tree")


def main() -> int:
    """Allow only fixed verification while the adoption transaction is invalid."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--client",
        choices=("claude", "codex", "gemini", "antigravity", "pi"),
        required=True,
    )
    options = parser.parse_args()
    payload = core.read_payload()
    if payload is None:
        return _deny(options.client, "the hook payload cannot be inspected")
    failure = _check_complete_set()
    if not failure:
        return 0
    tool_name, tool_input = _tool_call(payload, options.client)
    if (tool_name in QUESTION_TOOLS or tool_name in READ_ONLY_TOOLS
            or _staging_write(tool_name, tool_input)
            or _is_recovery_command(_command(tool_input))):
        return 0
    return _recovery_decision(options.client, payload, tool_input, failure)


if __name__ == "__main__":
    sys.exit(main())
