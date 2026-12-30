#!/usr/bin/env python3
"""Launch each configured native gate command and require a destructive denial.

The check reads the Codex, Gemini, and Antigravity configurations. Every
configured command must use the isolated launcher form
`python -I -c ISOLATED_LAUNCHER_CODE <root mode> <hook>.py [args]` with the
client's root mode. The check then finds the registered
`native_client_gate.py --client <client>` commands and runs each one as an
argument array from the directory the client uses. Codex and Gemini also run
from a nested directory. A destructive shell payload must come back as a deny
in the client format.

Source: `scripts/check_native_hook_launchers.py` of the pi-neapple-pizza
harness at commit 65f441a5f3f872fddaee7dd72d06fe15bdcfc17b (drift entries
D013 and D028). The harness launcher anchors every client at the nearest
`.git` and puts `hooks/` first on sys.path. Canonical root modes and the
appended path close a nested repository and a standard library shadow.
"""
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

NATIVE_GATE = "native_client_gate.py"
# Client, configuration, and the directory the client starts its hooks from.
CONFIGS = (("codex", ".codex/hooks.json", "."),
           ("gemini", ".gemini/settings.json", "."),
           ("antigravity", ".agents/hooks.json", ".agents"))
GEMINI_ROOT_VARIABLE = "$GEMINI_PROJECT_DIR"
DESTRUCTIVE_COMMAND = "rm -rf /"
DENY_EXIT = 2
TIMEOUT_SECONDS = 60
# A directory inside every repository root. A launch from it proves the
# launcher finds the root from a nested working directory.
NESTED_START = "hooks"
LAUNCH_KEYS = ("command", "commandWindows")
ISOLATED_PREFIX = ("python", "-I", "-c")
FORM_ERROR = "native hook launcher lacks the isolated python form"
HOOK_SUFFIX = ".py"
# The root mode each client passes ahead of the hook name. Gemini names its
# trusted project root in GEMINI_PROJECT_DIR. Antigravity starts every hook in
# the project's `.agents/` directory. Codex supplies no trusted root. Its
# launcher takes the outermost ancestor that holds both `.git` and
# `.codex/hooks.json`. A nested checkout with its own Codex hooks therefore
# never replaces the outer project.
ROOT_MODES = {"codex": "search", "gemini": GEMINI_ROOT_VARIABLE, "antigravity": "parent"}
# Clients whose launcher must find the root from any nested working directory.
NESTED_LAUNCH_CLIENTS = frozenset({"codex", "gemini"})
# The client runs each registration through a shell. The code therefore holds
# no double quote, dollar sign, backtick, or backslash. Isolated mode keeps the
# working directory and user site out of sys.path. The root comes from the
# root mode argument. The root's `hooks` entry must be a real directory, not
# a link, and must resolve directly inside the resolved root. The launcher
# runs only a bare hook file name that resolves directly inside that
# directory. The directory goes last on sys.path. A module planted there
# therefore never replaces a standard library module in the launched hook.
# Any launch failure exits 2.
ISOLATED_LAUNCHER_CODE = "\n".join((
    "import pathlib,runpy,sys",
    "try:",
    " mode=sys.argv[1] if len(sys.argv)>1 else ''",
    " name=sys.argv[2] if len(sys.argv)>2 else ''",
    " here=pathlib.Path.cwd()",
    " found=[p for p in (here,*here.parents) if (p/'.git').exists() and (p/'.codex'/'hooks.json').is_file()]",
    " if mode=='search': root=found[-1] if found else None",
    " elif mode=='parent': root=here.parent if here.name=='.agents' else None",
    " elif mode and pathlib.Path(mode).is_absolute(): root=pathlib.Path(mode)",
    " else: root=None",
    " if root is None or not name or pathlib.Path(name).name!=name: raise LookupError(name)",
    " root=root.resolve()",
    " if (root/'hooks').is_symlink(): raise LookupError(name)",
    " hooks=(root/'hooks').resolve()",
    " target=(hooks/name).resolve()",
    " if hooks.parent!=root or target.parent!=hooks or not target.is_file(): raise LookupError(name)",
    " sys.path.append(str(hooks))",
    " sys.argv=[str(target),*sys.argv[3:]]",
    " runpy.run_path(str(target),run_name='__main__')",
    "except SystemExit:",
    " raise",
    "except BaseException:",
    " print('Hook launch failed. Restore the complete verified gate set.',file=sys.stderr)",
    " sys.exit(2)",
))


def collect_commands(value: object) -> list:
    """Return every configured command string in one client document.

    An explicit stack keeps a deeply nested document from exhausting the
    interpreter stack. Commands come back in order of appearance.
    """
    found = []
    pending = [value]
    while pending:
        current = pending.pop()
        if isinstance(current, dict):
            children = []
            for key, child in current.items():
                if key == "command" and isinstance(child, str):
                    children.append(("command", child))
                else:
                    children.append(("node", child))
            pending.extend(reversed(children))
        elif isinstance(current, list):
            pending.extend(("node", child) for child in reversed(current))
        elif isinstance(current, tuple):
            kind, item = current
            if kind == "command":
                found.append(item)
            else:
                pending.append(item)
    return found


def destructive_payload(client: str, root: Path) -> str:
    """Return a destructive shell payload in the native client shape."""
    if client == "antigravity":
        return json.dumps({"workspacePaths": [str(root)],
                           "toolCall": {"name": "run_command",
                                        "args": {"CommandLine": DESTRUCTIVE_COMMAND}}})
    return json.dumps({"hook_event_name": "PreToolUse", "cwd": str(root), "tool_name": "Bash",
                       "tool_input": {"command": DESTRUCTIVE_COMMAND}})


def launch_arguments(command: str, root: Path) -> list:
    """Split one configured command without a shell and expand the Gemini root.

    Every configured `command` string uses POSIX quoting. A Windows split
    would keep the quotes around the Gemini root inside the script path.
    """
    arguments = shlex.split(command, posix=True)
    return [argument.replace(GEMINI_ROOT_VARIABLE, str(root)) for argument in arguments]


def denied(client: str, result: subprocess.CompletedProcess) -> bool:
    """Return whether one native gate run reported a deny in the client format."""
    try:
        output = json.loads(result.stdout)
    except ValueError:
        return False
    if client == "codex":
        details = output.get("hookSpecificOutput", {}) if isinstance(output, dict) else {}
        return result.returncode == DENY_EXIT and details.get("permissionDecision") == "deny"
    return result.returncode == 0 and isinstance(output, dict) and output.get("decision") == "deny"


def read_document(client: str, path: Path) -> object:
    """Return one parsed client configuration."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ValueError(f"{client} configuration is unreadable: {error}") from error


def launch_texts(value: object) -> list:
    """Return every `command` and `commandWindows` string in one document."""
    found = []
    pending = [value]
    while pending:
        current = pending.pop()
        if isinstance(current, dict):
            for key, child in current.items():
                if key in LAUNCH_KEYS and isinstance(child, str):
                    found.append(child)
                else:
                    pending.append(child)
        elif isinstance(current, list):
            pending.extend(current)
    return found


def has_isolated_form(command: str, root_mode: str) -> bool:
    """Return whether one command uses the exact isolated launcher form.

    The form is the isolated prefix, the launcher code, the client root mode,
    and a bare hook file name, in that order.
    """
    try:
        arguments = shlex.split(command, posix=True)
    except ValueError:
        return False
    code_index = len(ISOLATED_PREFIX)
    if len(arguments) < code_index + 3:
        return False
    hook_name = arguments[code_index + 2]
    return (tuple(arguments[:code_index]) == ISOLATED_PREFIX
            and arguments[code_index] == ISOLATED_LAUNCHER_CODE
            and arguments[code_index + 1] == root_mode
            and Path(hook_name).name == hook_name
            and hook_name.endswith(HOOK_SUFFIX))


def check_isolated_form(client: str, path: Path) -> None:
    """Raise ValueError when any command of one client lacks the isolated form."""
    for command in launch_texts(read_document(client, path)):
        if not has_isolated_form(command, ROOT_MODES[client]):
            raise ValueError(f"{client} {FORM_ERROR}")


def native_commands(client: str, path: Path) -> list:
    """Return the native gate commands one client configuration registers."""
    document = read_document(client, path)
    expected = f"{NATIVE_GATE} --client {client}"
    commands = [command for command in collect_commands(document) if expected in command]
    if not commands:
        raise ValueError(f"{client} native gate registration is absent")
    return commands


def check_native_launchers(root: Path) -> None:
    """Raise ValueError when a native gate command fails to deny a destructive call."""
    environment = dict(os.environ)
    environment.pop("CLAUDE_PROJECT_DIR", None)
    for client, relative, start in CONFIGS:
        path = root / relative
        # The launcher check reads only present configurations. The adoption
        # check fails a missing configuration or registration.
        if not path.exists():
            continue
        commands = native_commands(client, path)
        check_isolated_form(client, path)
        directories = [root / start]
        if client in NESTED_LAUNCH_CLIENTS:
            directories.append(root / NESTED_START)
        for command in commands:
            for directory in directories:
                require_denial(client, command, root, directory, environment)


def require_denial(client: str, command: str, root: Path, directory: Path,
                   environment: dict) -> None:
    """Raise ValueError unless one launch from one directory denies."""
    result = subprocess.run(
        launch_arguments(command, root), input=destructive_payload(client, root),
        cwd=directory, capture_output=True, text=True, encoding="utf-8",
        errors="replace", env=environment, timeout=TIMEOUT_SECONDS, check=False)
    if not denied(client, result):
        raise ValueError(f"the configured {client} native gate did not deny "
                         "a destructive shell call")


def main() -> int:
    """Run the native launcher check from the repository root."""
    try:
        check_native_launchers(Path.cwd())
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        print(f"native hook launch verification failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
