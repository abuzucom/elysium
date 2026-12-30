#!/usr/bin/env python3
"""Install one verified staged gate set without exposing ordinary work.

This transaction is the only route that changes a live gate file. It runs in
these stages:

1. Copy the candidate into a private snapshot. A link, a hardlink, or a
   special file anywhere in the candidate stops the transaction. Every later
   stage reads the snapshot only. A change to the candidate during the run
   cannot reach the live tree.
2. Copy the live adoption checker and static verifier into the private
   directory. Every check runs those copies. A candidate cannot approve
   itself by replacing a checker.
3. Verify the snapshot with both trusted copies.
4. Take the target list from the live manifest and the live gate inventory.
   A candidate path outside them, or any path under .git/, stops the
   transaction.
5. Install, verify the live tree again with the trusted copies, and restore
   every prior target on any failure.

Messages never echo candidate file names or candidate file text.
"""
import argparse
import ast
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

try:
    import check_gate_adoption as adoption
    import trusted_git
except ImportError:
    from scripts import check_gate_adoption as adoption
    from scripts import trusted_git

STAGING_DIRECTORY = ".gate-staging"
EXTRA_CLIENT_CONFIGS = (".codex/config.toml",)
CHECK_TIMEOUT_SECONDS = 30
LOCAL_PATH_CHECKER = "scripts/check_local_paths.py"
LOCAL_PATH_SCAN_TIMEOUT_SECONDS = 600
# Paths per checker process, so argument lists stay far below OS limits.
LOCAL_PATH_BATCH_SIZE = 500
ADOPTION_CHECKER = "scripts/check_gate_adoption.py"
STATIC_VERIFIER = "scripts/verify_gate_modules.py"
SCRIPTS_DIRECTORY = "scripts"
CANDIDATE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
GIT_DIRECTORY = ".git"
# A git worktree candidate holds a .git file at its top. Bytecode caches are
# regenerated output. Neither belongs to the installed gate set.
SNAPSHOT_SKIPPED_TOP = frozenset({GIT_DIRECTORY})
SNAPSHOT_SKIPPED_ANYWHERE = frozenset({"__pycache__"})
MAX_SNAPSHOT_FILES = 20000
MAX_SNAPSHOT_BYTES = 512 * 1024 * 1024
MAX_SNAPSHOT_DEPTH = 32
MAX_MESSAGE_CHARACTERS = 300
# hooks/enforce_staged_gate_edits.py holds the one gate inventory and the
# route text. A candidate may add to both and never remove from either.
STAGED_GATE_SOURCE = "hooks/enforce_staged_gate_edits.py"
SHARED_GATE_TUPLES = ("GATE_INVENTORY", "ROUTE_STEPS")
ROUTE_TUPLE = "ROUTE_STEPS"
MAX_STAGED_GATE_BYTES = 256 * 1024
WORKFLOW_LISTS = ("hooks/workflow-scripts.txt", "hooks/workflow-scripts.local.txt")
# These verdicts route every run to a person. Any other verdict runs unprompted.
PROMPTED_WORKFLOW_VERDICTS = frozenset({"consent-read", "consent-write"})
MAX_WORKFLOW_LIST_BYTES = 256 * 1024
PRINTABLE_LOW = 32
PRINTABLE_HIGH = 127
DIRECTORY_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
FILE_FLAGS = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)


def _is_under(path: Path, parent: Path) -> bool:
    """Return whether a resolved path remains below its expected parent."""
    try:
        path.relative_to(parent)
    except ValueError:
        return False
    return True


def _candidate(root: Path, value: str) -> Path:
    """Return a verified candidate directory below the fixed staging root."""
    staging = (root / STAGING_DIRECTORY).resolve(strict=True)
    candidate = Path(value).resolve(strict=True)
    if not candidate.is_dir() or not _is_under(candidate, staging):
        raise ValueError("candidate must be a directory below .gate-staging")
    return candidate


def _checked_candidate(root: Path, value: str) -> Path:
    """Return the candidate only when it is a real direct child of .gate-staging.

    Neither the staging directory nor the candidate may be a link. A link
    would let the transaction read files from outside staging.
    """
    staging = root / STAGING_DIRECTORY
    lexical = Path(value) if Path(value).is_absolute() else root / value
    for path in (staging, lexical):
        if path.is_symlink() or not path.is_dir():
            raise ValueError("candidate must be a real directory directly below .gate-staging")
    candidate = _candidate(root, value)
    if candidate.parent != staging.resolve(strict=True) or not CANDIDATE_NAME.fullmatch(
            candidate.name):
        raise ValueError("candidate must be .gate-staging/<name> with a plain name")
    return candidate


def _candidate_paths(candidate: Path) -> list[str]:
    """Return the complete static file set required for one transaction."""
    manifest_path = candidate / adoption.SHARED_MANIFEST
    document = json.loads(manifest_path.read_text(encoding="utf-8"))
    shared = document.get("shared")
    if not isinstance(shared, dict):
        raise ValueError("candidate shared-files.json is invalid")
    paths = set(shared)
    paths.update(adoption.CLIENT_HOOKS)
    paths.update(adoption.REQUIRED_CHECKERS)
    paths.update(adoption.REQUIRED_POLICY)
    paths.update(adoption.CONFIG_PATHS)
    paths.update(relative for relative, _event, _matcher in adoption.TRANSACTION_CONFIGS.values())
    paths.update(EXTRA_CLIENT_CONFIGS)
    # check_gate_adoption.py requires every skill copy, so the install set
    # carries the same list or the installed tree fails validation.
    paths.update(adoption.required_skill_files())
    paths.update(_inventory_paths(candidate))
    return sorted(paths)


def _is_git_path(relative: str) -> bool:
    """Return whether a relative path names .git or anything below it."""
    head = relative.replace("\\", "/").split("/", 1)[0]
    return head.casefold() == GIT_DIRECTORY


def _inventory_entries(tree: Path) -> tuple:
    """Return the GATE_INVENTORY entries of one tree, or () without the gate file.

    A first adoption has no stdlib gate file in the live tree. Every other
    tree must hold a readable copy, or the read raises ValueError.
    """
    path = tree / STAGED_GATE_SOURCE
    if not path.exists() and not path.is_symlink():
        return ()
    return _staged_gate_tuples(tree).get("GATE_INVENTORY", ())


def _files_below(tree: Path, relative: str) -> set:
    """Return every regular file below one tree directory as relative paths.

    Links and bytecode caches stay out. os.walk follows no directory link.
    """
    base = tree / relative
    if base.is_symlink() or not base.is_dir():
        return set()
    found = set()
    for directory, subdirectories, files in os.walk(base):
        # os.walk reads this list after the loop body to choose subfolders.
        subdirectories[:] = [name for name in subdirectories
                             if name not in SNAPSHOT_SKIPPED_ANYWHERE]
        for name in files:
            path = Path(directory) / name
            if not path.is_symlink() and path.is_file():
                found.add(path.relative_to(tree).as_posix())
    return found


def _inventory_paths(tree: Path) -> set:
    """Return the gate inventory files that one tree holds.

    hooks/enforce_staged_gate_edits.py denies every direct write to these
    paths and names this transaction as the only route. A file entry counts
    when the tree holds it. A directory entry, ending in "/", covers every
    regular file below it. Paths under .git stay out.
    """
    found = set()
    for entry in _inventory_entries(tree):
        if _is_git_path(entry):
            continue
        if entry.endswith("/"):
            found.update(_files_below(tree, entry.rstrip("/")))
        elif not (tree / entry).is_symlink() and (tree / entry).is_file():
            found.add(entry)
    return found


def _allowed_targets(root: Path, snapshot: Path) -> list[str]:
    """Return the snapshot's install set after checking it against the live manifest.

    The live shared-files.json, the fixed required sets, and the live gate
    inventory decide which paths a transaction may write. A live inventory
    file entry stays writable while the live tree lacks the file. A new path
    outside those sets joins the live manifest through a reviewed change
    first.
    """
    allowed = {path for path in _candidate_paths(root) if not _is_git_path(path)}
    allowed.update(entry for entry in _inventory_entries(root)
                   if not entry.endswith("/") and not _is_git_path(entry))
    requested = _candidate_paths(snapshot)
    for relative in requested:
        if relative not in allowed:
            raise ValueError("the candidate manifest names a path outside the live gate "
                             "manifest. Land the manifest change through review first")
    return requested


def _adoption_check_code(root: Path, tree: Path, tools: Path = None) -> int:
    """Return the exit code of the adoption checker over one tree.

    `tools` names the private directory that holds the trusted checker copy.
    Without it, the root's own checker runs.
    """
    checker = (tools or root) / ADOPTION_CHECKER
    result = subprocess.run(
        [sys.executable, "-E", "-s", str(checker), "--root", str(tree)],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=CHECK_TIMEOUT_SECONDS,
        check=False,
    )
    return result.returncode


def _static_verifier_code(root: Path, tree: Path, tools: Path) -> int:
    """Return the exit code of the trusted static verifier over one tree."""
    verifier = tools / STATIC_VERIFIER
    if verifier.is_symlink() or not verifier.is_file():
        raise ValueError("the trusted static verifier is missing from the live tree")
    result = subprocess.run(
        [sys.executable, "-I", str(verifier), "--root", str(tree)],
        cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=CHECK_TIMEOUT_SECONDS, check=False)
    return result.returncode


def _staged_gate_tuples(tree: Path) -> dict:
    """Return the literal inventory and route tuples of one tree's stdlib gate.

    The read parses the file and never runs it. A missing, oversized, or
    unparsable file raises ValueError.
    """
    path = tree / STAGED_GATE_SOURCE
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_STAGED_GATE_BYTES:
        raise ValueError("the stdlib gate file is missing or too large")
    try:
        module = ast.parse(path.read_text(encoding="utf-8"))
    except (SyntaxError, UnicodeDecodeError, ValueError) as error:
        raise ValueError("the stdlib gate file cannot be parsed") from error
    found = {}
    for node in module.body:
        if not (isinstance(node, ast.Assign) and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and node.targets[0].id in SHARED_GATE_TUPLES):
            continue
        try:
            found[node.targets[0].id] = tuple(ast.literal_eval(node.value))
        except (ValueError, TypeError) as error:
            raise ValueError("the stdlib gate tuples are not literal") from error
    return found


def _inventory_shrink_problem(root: Path, candidate: Path) -> str:
    """Return why a candidate drops a live inventory entry or route step, or "".

    A first adoption has no live stdlib gate and nothing to shrink. Every
    other live tree must hold a readable copy, and so must the candidate.
    """
    live_path = root / STAGED_GATE_SOURCE
    if not live_path.exists() and not live_path.is_symlink():
        return ""
    try:
        live = _staged_gate_tuples(root)
        staged = _staged_gate_tuples(candidate)
    except (OSError, ValueError):
        return "the candidate stdlib gate inventory cannot be compared with the live one"
    for name in SHARED_GATE_TUPLES:
        if set(live.get(name, ())) - set(staged.get(name, ())):
            return (f"the candidate drops an entry from {name}. A transaction may add "
                    "inventory entries but never remove them")
    if live.get(ROUTE_TUPLE, ()) != staged.get(ROUTE_TUPLE, ()):
        return (f"the candidate changes {ROUTE_TUPLE}. Route text changes only through "
                "a direct edit by a person")
    return ""


def _workflow_lines(path: Path):
    """Return the set of declaration lines in one workflow list, or None.

    A missing list holds no lines. A link, an oversized file, or text that is
    not UTF-8 returns None.
    """
    if not path.exists() and not path.is_symlink():
        return set()
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_WORKFLOW_LIST_BYTES:
        return None
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    lines = (" ".join(line.split()) for line in text.splitlines())
    return {line for line in lines if line and not line.startswith("#")}


def _workflow_list_problem(root: Path, candidate: Path) -> str:
    """Return why a candidate adds a workflow that runs without a prompt, or "".

    A candidate may remove declarations and add consent declarations. An
    added or changed declaration with any other verdict runs with no person
    in the loop, so only a direct edit by a person adds one. A first
    adoption has no live main list to compare. Once the main list exists, a
    missing local list counts as empty.
    """
    main_list = root / WORKFLOW_LISTS[0]
    if not main_list.exists() and not main_list.is_symlink():
        return ""
    for relative in WORKFLOW_LISTS:
        live = _workflow_lines(root / relative)
        staged = _workflow_lines(candidate / relative)
        if live is None or staged is None:
            return f"the workflow list {relative} cannot be read. Stop and report to the active human"
        for line in sorted(staged - live):
            if line.split(" ", 1)[0] not in PROMPTED_WORKFLOW_VERDICTS:
                return (f"the candidate adds a workflow without a prompt to {relative}. Only "
                        "a person editing the file directly adds one. A candidate may add "
                        "consent-read and consent-write lines only")
    return ""


def _validate_candidate(root: Path, candidate: Path, tools: Path = None) -> None:
    """Reject an incomplete or unloadable candidate before any target file changes."""
    problem = _inventory_shrink_problem(root, candidate) or _workflow_list_problem(root, candidate)
    if problem:
        raise ValueError(problem)
    returncode = _adoption_check_code(root, candidate, tools)
    if returncode:
        raise ValueError("candidate fails check_gate_adoption.py")
    if tools is not None and _static_verifier_code(root, candidate, tools):
        raise ValueError(
            "candidate gate modules fail static verification. Run 'python "
            "scripts/verify_gate_modules.py --root .gate-staging/<name>', fix every "
            "finding inside the candidate, then run the transaction again")


def _tracked_files(root: Path) -> list[str]:
    """Return tracked paths from one bounded `git ls-files -z` call."""
    result = trusted_git.run_git(
        root, ["ls-files", "-z"], timeout=CHECK_TIMEOUT_SECONDS)
    if result.returncode:
        raise ValueError("cannot list tracked files for the local-path scan")
    return [name for name in result.stdout.split("\0") if name]


def _validate_local_paths(root: Path, tools: Path = None) -> None:
    """Refuse the transaction while any local-path finding is unresolved.

    The checker reads the installed allowlist from its working directory, so
    this runs after the candidate files land and before the transaction
    returns. A failure restores every prior target.
    """
    files = _tracked_files(root)
    checker = (tools or root) / LOCAL_PATH_CHECKER
    for start in range(0, len(files), LOCAL_PATH_BATCH_SIZE):
        batch = files[start:start + LOCAL_PATH_BATCH_SIZE]
        result = subprocess.run(
            [sys.executable, "-I", str(checker), "--", *batch],
            cwd=root, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=LOCAL_PATH_SCAN_TIMEOUT_SECONDS,
            check=False,
        )
        if result.returncode:
            raise ValueError(
                "unresolved local-path findings or a missing allowlist. "
                "Recovery: run 'python -I scripts/check_local_paths.py "
                "--report' over the tracked files, approve each proposed "
                "allowlist entry or replace the name, then retry.")


def _validate_installed(root: Path, tools: Path = None) -> None:
    """Verify the installed gate set, then the local-path gate."""
    returncode = _adoption_check_code(root, root, tools)
    if returncode:
        raise ValueError(
            "installed gate set fails check_gate_adoption.py. Recovery: the "
            "transaction restores every prior target. Run 'python "
            "scripts/check_gate_adoption.py' to list the missing artifacts.")
    if tools is not None and _static_verifier_code(root, root, tools):
        raise ValueError("installed gate modules fail static verification. The transaction "
                         "restores every prior target")
    _validate_local_paths(root, tools)


def _target_path(root: Path, relative: str) -> Path:
    """Return a non-symlink target path below the repository root."""
    root = root.resolve(strict=True)
    path = root / relative
    if not _is_under(path.parent.resolve(strict=False), root):
        raise ValueError(f"target escapes repository: {relative}")
    if path.is_symlink():
        raise ValueError(f"target is a symlink: {relative}")
    return path


def _replace_file(source: Path, target: Path) -> None:
    """Replace one target through a same-directory temporary file."""
    if source.is_symlink() or not source.is_file():
        raise ValueError("a candidate artifact is missing or is not a regular file")
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(prefix=".gate-adoption-", dir=target.parent)
    os.close(descriptor)
    temporary = Path(temporary_name)
    try:
        shutil.copyfile(source, temporary)
        shutil.copystat(source, temporary)
        os.replace(temporary, target)
    finally:
        if temporary.exists():
            temporary.unlink()


def _ordered_paths(paths: list[str]) -> list[str]:
    """Copy hook registrations last so one run completes the transaction."""
    transaction_paths = {relative for relative, _event, _matcher in adoption.TRANSACTION_CONFIGS.values()}
    ordinary = sorted(path for path in paths if path not in transaction_paths)
    registrations = sorted(path for path in paths if path in transaction_paths)
    return ordinary + registrations


def _backup_path(backup: Path, relative: str) -> Path:
    """Return one backup path below the transaction-owned directory."""
    path = backup / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _restore_paths(
    root: Path,
    backup: Path,
    replaced: list[tuple[str, bool]],
    created_directories: list[Path],
) -> None:
    """Restore all replaced targets in reverse order after transaction failure."""
    for relative, existed in reversed(replaced):
        target = _target_path(root, relative)
        if existed:
            _replace_file(_backup_path(backup, relative), target)
        elif target.exists():
            target.unlink()
    # One parent can gain children from several targets. Removing the
    # deepest directories first empties each parent before its own turn.
    for directory in sorted(created_directories, key=lambda path: len(path.parts), reverse=True):
        directory.rmdir()


def _create_target_parents(root: Path, target: Path) -> list[Path]:
    """Create missing target parents and return only transaction-owned paths."""
    created = []
    current = target.parent
    while current != root and not current.exists():
        created.append(current)
        current = current.parent
    target.parent.mkdir(parents=True, exist_ok=True)
    return created


def _install_each(
    root: Path,
    candidate: Path,
    paths: list[str],
    backup: Path,
    changes: tuple[list, list],
) -> None:
    """Replace each target and record every change for rollback.

    Every target gets a new file, even one with identical bytes. A rewrite
    sets the owner and access control state the same way on every platform.
    A byte compare cannot see owner, ACL, or extended attribute differences.
    """
    replaced, created_directories = changes
    for relative in paths:
        target = _target_path(root, relative)
        created_directories.extend(_create_target_parents(root, target))
        existed = target.exists()
        if existed:
            _replace_file(target, _backup_path(backup, relative))
        _replace_file(candidate / relative, target)
        replaced.append((relative, existed))


def _roll_back(
    root: Path, backup: Path, changes: tuple[list, list], error: Exception,
) -> None:
    """Restore every recorded change and report a rollback that fails."""
    replaced, created_directories = changes
    try:
        _restore_paths(root, backup, replaced, created_directories)
    except (OSError, ValueError, subprocess.TimeoutExpired) as restore_error:
        raise OSError(f"{error}; rollback failed: {restore_error}") from restore_error


def _install_paths(
    root: Path, candidate: Path, paths: list[str], validate=None,
) -> None:
    """Install paths and restore every changed target if any replacement fails."""
    root = root.resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix=".gate-adoption-", dir=root) as temporary:
        backup = Path(temporary)
        changes = ([], [])
        try:
            _install_each(root, candidate, paths, backup, changes)
            if validate is not None:
                validate()
        except (OSError, ValueError, subprocess.TimeoutExpired) as error:
            _roll_back(root, backup, changes, error)
            raise


def _require_safe_open() -> None:
    """Refuse a platform that cannot open files without following links."""
    if not getattr(os, "O_NOFOLLOW", 0) or os.open not in os.supports_dir_fd:
        raise ValueError("this platform cannot open candidate files without following links, "
                         "so the transaction cannot snapshot a candidate safely. This platform "
                         "has no route to change gate files. Stop and report to the active "
                         "human")


def _copy_snapshot_file(directory_fd: int, name: str, target: Path, totals: list) -> None:
    """Copy one regular, single-link candidate file into the snapshot."""
    descriptor = os.open(name, FILE_FLAGS, dir_fd=directory_fd)
    with os.fdopen(descriptor, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("the candidate holds a hardlink or a special file")
        remaining = MAX_SNAPSHOT_BYTES - totals[1]
        data = handle.read(remaining + 1)
    totals[0] += 1
    totals[1] += len(data)
    if totals[0] > MAX_SNAPSHOT_FILES or totals[1] > MAX_SNAPSHOT_BYTES:
        raise ValueError("the candidate exceeds the snapshot size bound")
    target.write_bytes(data)
    os.chmod(target, stat.S_IMODE(info.st_mode))


def _snapshot_directory(directory_fd: int, target: Path, depth: int, totals: list,
                        descriptors: set) -> list:
    """Copy one candidate directory level and return its subdirectories to visit.

    Every child descriptor joins `descriptors` as soon as it opens.
    _snapshot_tree owns that set and closes each descriptor exactly once.
    """
    pending = []
    for name in sorted(os.listdir(directory_fd)):
        if name in SNAPSHOT_SKIPPED_ANYWHERE or (depth == 0 and name in SNAPSHOT_SKIPPED_TOP):
            continue
        info = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
        if stat.S_ISDIR(info.st_mode):
            if depth >= MAX_SNAPSHOT_DEPTH:
                raise ValueError("the candidate exceeds the snapshot depth bound")
            child = target / name
            child.mkdir()
            child_fd = os.open(name, DIRECTORY_FLAGS, dir_fd=directory_fd)
            descriptors.add(child_fd)
            pending.append((child_fd, child, depth + 1))
        elif stat.S_ISREG(info.st_mode):
            _copy_snapshot_file(directory_fd, name, target / name, totals)
        else:
            raise ValueError("the candidate holds a link or a special file")
    return pending


def _snapshot_tree(candidate: Path, snapshot: Path) -> None:
    """Copy the candidate into the snapshot through link-refusing descriptors."""
    _require_safe_open()
    totals = [0, 0]
    descriptors = set()
    try:
        root_fd = os.open(candidate, DIRECTORY_FLAGS)
        descriptors.add(root_fd)
        stack = [(root_fd, snapshot, 0)]
        while stack:
            directory_fd, target, depth = stack.pop()
            stack.extend(_snapshot_directory(directory_fd, target, depth, totals, descriptors))
            # A finished directory closes at once. Only directories still on the
            # stack keep a descriptor.
            descriptors.discard(directory_fd)
            os.close(directory_fd)
    except OSError as error:
        raise ValueError("the candidate snapshot failed: "
                         f"{error.strerror or type(error).__name__}") from error
    finally:
        for descriptor in sorted(descriptors):
            os.close(descriptor)


def _trusted_tools(root: Path, destination: Path) -> Path:
    """Copy the live checker scripts into the private directory and return it.

    The checkers load sibling modules from their own folder, so every live
    top-level script travels with them.
    """
    scripts = destination / SCRIPTS_DIRECTORY
    scripts.mkdir(parents=True)
    for path in sorted((root / SCRIPTS_DIRECTORY).glob("*.py")):
        if path.is_symlink() or not path.is_file():
            continue
        shutil.copyfile(path, scripts / path.name)
    for required in (ADOPTION_CHECKER, STATIC_VERIFIER, LOCAL_PATH_CHECKER):
        if not (destination / required).is_file():
            raise ValueError("a trusted checker is missing from the live tree")
    return destination


def _run_transaction(root: Path, value: str) -> None:
    """Snapshot, verify, install, and verify again with trusted checker copies."""
    candidate = _checked_candidate(root, value)
    with tempfile.TemporaryDirectory(prefix="gate-transaction-") as private:
        tools = _trusted_tools(root, Path(private) / "trusted")
        snapshot = Path(private) / "snapshot"
        snapshot.mkdir()
        _snapshot_tree(candidate, snapshot)
        _validate_candidate(root, snapshot, tools)
        paths = _ordered_paths(_allowed_targets(root, snapshot))
        _install_paths(root, snapshot, paths, lambda: _validate_installed(root, tools))


def _prepare_candidate(root: Path, value: str) -> None:
    """Create .gate-staging/<name> as a detached checkout of the reviewed HEAD."""
    relative = Path(value)
    parts = relative.parts
    if relative.is_absolute() or len(parts) != 2 or parts[0] != STAGING_DIRECTORY or (
            not CANDIDATE_NAME.fullmatch(parts[1])):
        raise ValueError("--prepare takes .gate-staging/<name> with a plain name")
    staging = root / STAGING_DIRECTORY
    if staging.is_symlink() or (staging.exists() and not staging.is_dir()):
        raise ValueError(".gate-staging must be a real directory")
    staging.mkdir(exist_ok=True)
    if (root / relative).exists() or (root / relative).is_symlink():
        raise ValueError("the candidate directory already exists")
    result = trusted_git.run_git(root, ["worktree", "add", "--detach", "--",
                                        relative.as_posix(), "HEAD"],
                                 timeout=CHECK_TIMEOUT_SECONDS)
    if result.returncode:
        raise ValueError("git worktree add failed for the candidate directory")


def _safe_message(error: Exception) -> str:
    """Return one printable ASCII line of bounded length for an error."""
    if isinstance(error, subprocess.TimeoutExpired):
        text = "a check exceeded its time limit"
    elif isinstance(error, OSError) and error.strerror:
        text = error.strerror
    else:
        text = str(error)
    printable = "".join(character if PRINTABLE_LOW <= ord(character) < PRINTABLE_HIGH
                        else "?" for character in " ".join(text.splitlines()))
    return printable[:MAX_MESSAGE_CHARACTERS]


def main(argv: list[str]) -> int:
    """Prepare a candidate, or install a complete staged candidate and verify it."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--candidate")
    action.add_argument("--prepare")
    options = parser.parse_args(argv)
    root = Path.cwd().resolve(strict=True)
    try:
        if options.prepare is not None:
            _prepare_candidate(root, options.prepare)
            print("gate candidate prepared. Make the complete change inside it, then run "
                  "python scripts/complete_gate_adoption.py --candidate <path>")
            return 0
        _run_transaction(root, options.candidate)
    except (OSError, ValueError, json.JSONDecodeError, subprocess.TimeoutExpired) as error:
        print(f"gate adoption transaction failed: {_safe_message(error)}", file=sys.stderr)
        return 1
    print("gate adoption transaction completed")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
