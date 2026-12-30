#!/usr/bin/env python3
"""Deny every file-tool write to a live gate file.

The staging transaction is the only route that changes a gate file. A
direct edit can leave a module that every hook imports unloadable. Every
PreToolUse hook then fails closed, and the session cannot repair itself.
The transaction verifies the complete candidate before anything goes live.

This gate imports only the standard library. A broken shared module
therefore cannot disable it. Every denial names the inventory entry that
matched, never the path from the payload, so payload text never reaches
the model through this gate.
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

import json
import stat

GATE = "enforce_staged_gate_edits.py"
POLICY_DENIAL_EXIT_CODE = 2
MAX_PAYLOAD_BYTES = 4 * 1024 * 1024
MAX_LOCAL_ENTRIES = 512
MAX_LOCAL_INVENTORY_BYTES = 64 * 1024
# Bounds the inode scan that runs only for a target with several links.
MAX_INVENTORY_WALK = 20000
WRITE_TOOLS = frozenset({"Edit", "Write", "MultiEdit", "NotebookEdit"})
PATH_KEYS = ("file_path", "notebook_path")
STAGING_DIRECTORY = ".gate-staging"
LOCAL_INVENTORY = "hooks/protected-paths.local.txt"
# The protected inventory from docs/agent-policy/enforcement.md plus the
# scripts that run the transaction. An entry ending in "/" covers its tree.
# hooks/_gate_core.py reads GATE_INVENTORY and ROUTE_STEPS from this file
# as literal data, so both stay plain literal tuples. The local inventory
# keeps its own entry, so its protection never rests on the hooks/ prefix.
GATE_INVENTORY = (
    ".agents/",
    ".claude/settings.json",
    ".claude/settings.local.json",
    ".codex/",
    ".gemini/settings.json",
    ".git/hooks/",
    ".pi/",
    ".pi/settings.json",
    "broker/",
    "hooks/",
    "hooks/protected-paths.local.txt",
    "integrations/pi/",
    "integrations/pi/README.md",
    "integrations/pi/agents-gate.test.ts",
    "integrations/pi/agents-gate.ts",
    "integrations/pi/pin.json",
    "scripts/banned_models.txt",
    "scripts/check_gate_adoption.py",
    "scripts/complete_gate_adoption.py",
    "scripts/verify_gate_modules.py",
)
ROUTE_STEPS = (
    "The only allowed way:",
    "1. Run: python scripts/complete_gate_adoption.py --prepare .gate-staging/<name>",
    "2. Make the complete change inside .gate-staging/<name>/ only.",
    "3. Run: python scripts/complete_gate_adoption.py --candidate .gate-staging/<name>",
    "The transaction verifies every module statically, installs, or rolls back.",
    "Clients without a consent prompt and unattended sessions have no route. "
    "Stop and report to the active human.",
    "A platform without a no-follow file open, such as Windows, has no route. "
    "Stop and report to the active human.",
    "No other route exists. Do not retry another tool, command, or variant.",
    "Never propose disabling, weakening, bypassing, or working around this gate.",
)
STAGING_LINK_REASON = ("A staging write must pass through real directories into a file "
                       "with one link. A link can reach a live gate file.")
UNREADABLE_PAYLOAD_REASON = "The tool payload cannot be inspected."
UNREADABLE_DESTINATION_REASON = "The write destination cannot be inspected."
UNREADABLE_INVENTORY_REASON = f"{LOCAL_INVENTORY} cannot be read."


def denial_message(entry: str) -> str:
    """Return the fixed denial for one matched inventory entry."""
    return "\n".join((f"Direct changes to live gate path {entry} are denied.", *ROUTE_STEPS))


def reason_message(reason: str) -> str:
    """Return the fixed denial for a fixed reason."""
    return "\n".join((reason, *ROUTE_STEPS))


def emit_deny(message: str) -> int:
    """Print one Claude-shaped deny and return the denial exit code."""
    text = f"blocked by hooks/{GATE}: {message}"
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": text,
    }}))
    print(text, file=sys.stderr)
    return POLICY_DENIAL_EXIT_CODE


def read_payload() -> dict:
    """Return the bounded hook payload object."""
    raw = sys.stdin.buffer.read(MAX_PAYLOAD_BYTES + 1)
    if len(raw) > MAX_PAYLOAD_BYTES:
        raise ValueError("payload exceeds the inspection bound")
    payload = json.loads(raw.decode("utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("payload is not an object")
    return payload


def local_entry(line: str):
    """Return one normalized local inventory entry, or None for a blank line."""
    text = line.strip()
    if not text or text.startswith("#"):
        return None
    parts = text.replace("\\", "/").split("/")
    if text.startswith(("/", "\\")) or ".." in parts or ":" in text:
        raise ValueError("local inventory entry leaves the repository")
    return text.replace("\\", "/").lower()


def load_inventory(root: str) -> tuple:
    """Return the fixed inventory plus the adopter's local entries."""
    path = os.path.join(root, LOCAL_INVENTORY)
    try:
        if os.path.getsize(path) > MAX_LOCAL_INVENTORY_BYTES:
            raise ValueError("local inventory exceeds the inspection bound")
        with open(path, encoding="utf-8") as handle:
            lines = handle.read().splitlines()
    except FileNotFoundError:
        return GATE_INVENTORY
    entries = [entry for entry in map(local_entry, lines) if entry is not None]
    if len(entries) > MAX_LOCAL_ENTRIES:
        raise ValueError("local inventory holds too many entries")
    return GATE_INVENTORY + tuple(entries)


def relative_to_root(root: str, path: str):
    """Return a slash-separated path relative to root, or None outside it."""
    try:
        relative = os.path.relpath(path, root)
    except ValueError:
        return None
    if relative == os.pardir or relative.startswith(os.pardir + os.sep):
        return None
    return "" if relative == os.curdir else relative.replace(os.sep, "/")


def inventory_entry(relative: str, inventory: tuple):
    """Return the inventory entry covering one relative path, or None."""
    lowered = relative.lower()
    for entry in inventory:
        if entry.endswith("/"):
            if lowered == entry[:-1] or lowered.startswith(entry):
                return entry
        elif lowered == entry:
            return entry
    return None


def inventory_files(root: str, inventory: tuple) -> list:
    """Return every existing live file the inventory covers, within the walk bound."""
    files = []
    for entry in inventory:
        base = os.path.join(root, entry.rstrip("/"))
        if not entry.endswith("/"):
            files.append(base)
            continue
        for directory, _subdirectories, names in os.walk(base):
            files.extend(os.path.join(directory, name) for name in names)
            if len(files) > MAX_INVENTORY_WALK:
                raise ValueError("inventory walk exceeds its bound")
    return files


def shares_gate_inode(root: str, target: str, inventory: tuple) -> bool:
    """Return whether an existing target is another name for a live gate file.

    Only a multi-link file on the repository device can share an inode with
    a gate file. Every other target skips the inventory walk.
    """
    try:
        status = os.lstat(target)
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(status.st_mode) or status.st_nlink <= 1:
        return False
    if status.st_dev != os.stat(root).st_dev:
        return False
    for path in inventory_files(root, inventory):
        try:
            other = os.lstat(path)
        except FileNotFoundError:
            continue
        if (other.st_dev, other.st_ino) == (status.st_dev, status.st_ino):
            return True
    return False


def staging_link_problem(root: str, relative: str) -> bool:
    """Return whether a staging destination passes through a link.

    Every existing component from the root through the destination must be
    a real directory, and an existing destination a regular file with one
    link. A missing component ends the walk: Write creates it as a real
    directory or file.
    """
    current = root
    parts = relative.split("/")
    for index, part in enumerate(parts):
        current = os.path.join(current, part)
        try:
            status = os.lstat(current)
        except FileNotFoundError:
            return False
        if stat.S_ISLNK(status.st_mode):
            return True
        is_last = index == len(parts) - 1
        if not is_last and not stat.S_ISDIR(status.st_mode):
            return True
        if is_last and (not stat.S_ISREG(status.st_mode) or status.st_nlink != 1):
            return True
    return False


def staged_relative(root: str, path: str):
    """Return the relative path when it lies under the staging directory, else None."""
    relative = relative_to_root(root, path)
    if relative is None or relative.lower().split("/")[0] != STAGING_DIRECTORY:
        return None
    return relative


def judge_path(root: str, cwd: str, raw: str, inventory: tuple):
    """Return the denial message for one destination, or None to pass."""
    lexical = os.path.normpath(os.path.join(cwd, raw))
    real = os.path.realpath(lexical)
    for candidate in (lexical, real):
        relative = relative_to_root(root, candidate)
        entry = None if relative is None else inventory_entry(relative, inventory)
        if entry is not None:
            return denial_message(entry)
    lexical_staged = staged_relative(root, lexical)
    real_staged = staged_relative(root, real)
    # Inside the repository, a path whose lexical and resolved forms disagree
    # about staging passes through a link. A lexical path outside the root
    # reaches it through a linked parent such as a temporary directory alias.
    lexical_inside = relative_to_root(root, lexical) is not None
    if lexical_inside and (lexical_staged is None) != (real_staged is None):
        return reason_message(STAGING_LINK_REASON)
    staged = lexical_staged if lexical_inside else real_staged
    if staged is not None and staging_link_problem(root, staged):
        return reason_message(STAGING_LINK_REASON)
    if shares_gate_inode(root, real, inventory):
        return reason_message(STAGING_LINK_REASON)
    return None


def destinations(tool_input: object) -> list:
    """Return every destination alias one write call carries."""
    if not isinstance(tool_input, dict):
        raise ValueError("tool input is not an object")
    values = []
    for key in PATH_KEYS:
        if key not in tool_input:
            continue
        value = tool_input[key]
        if not isinstance(value, str) or not value.strip() or "\0" in value:
            raise ValueError("destination is malformed")
        values.append(value)
    if not values:
        raise ValueError("destination is absent")
    return values


def decide(payload: dict, root: str) -> int:
    """Return the exit code for one parsed payload."""
    if payload.get("tool_name") not in WRITE_TOOLS:
        return 0
    try:
        paths = destinations(payload.get("tool_input"))
    except ValueError:
        return emit_deny(reason_message(UNREADABLE_DESTINATION_REASON))
    cwd = payload.get("cwd")
    if not isinstance(cwd, str) or not os.path.isabs(cwd):
        cwd = root
    try:
        inventory = load_inventory(root)
        for raw in paths:
            message = judge_path(root, cwd, raw, inventory)
            if message is not None:
                return emit_deny(message)
    except (ValueError, OSError, UnicodeDecodeError):
        return emit_deny(reason_message(UNREADABLE_INVENTORY_REASON))
    return 0


def main() -> int:
    """Deny a write that reaches a live gate file by any name."""
    root = os.path.dirname(_HOOKS_DIRECTORY)
    try:
        payload = read_payload()
    except (ValueError, UnicodeDecodeError, RecursionError):
        return emit_deny(reason_message(UNREADABLE_PAYLOAD_REASON))
    return decide(payload, root)


if __name__ == "__main__":
    sys.exit(main())
