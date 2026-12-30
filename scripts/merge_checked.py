#!/usr/bin/env python3
"""Commit one checked merge and move the branch only by compare and swap.

The shell gates deny a direct `git merge`. A gate judges a command before
it runs. A chained command or another process can move HEAD between that
verdict and the merge. This helper calls no `git merge`. It previews the
merge of the checked HEAD and the target, then builds the merge commit with
`git merge-tree` and `git commit-tree`. Ordinary conflicts accept a patch
in a temporary worktree. The pre-commit and commit-msg hooks run there.
`git update-ref` moves the branch only while it still names the checked
HEAD. The working tree changes only after that swap succeeds.
"""
import argparse
import codecs
import json
import os
import signal
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from contextlib import nullcontext
from functools import cache
from pathlib import Path

HOOKS_DIRECTORY = Path(__file__).resolve().parent.parent / "hooks"
GIT_TIMEOUT_SECONDS = 120
# The pre-commit hooks include the parallel test suite.
HOOK_TIMEOUT_SECONDS = 1800
FAILURE_EXIT_CODE = 1
MAX_LISTED_PATHS = 20
BRANCH_PREFIX = "refs/heads/"
COMMITTED_HOOKS = ("pre-commit", "commit-msg")
OPERATION_MARKERS = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD")
REBASE_DIRECTORIES = ("rebase-merge", "rebase-apply")
NO_CHANGE = "No ref changed"
SCRATCH_DIRECTORY = ".scratch"
MAX_MESSAGE_BYTES = 64 * 1024
MAX_RESOLUTION_BYTES = 1024 * 1024
MAX_OUTPUT_BYTES = 8 * 1024 * 1024
MAX_REASON_CHARACTERS = 300
# check_conflict_markers.py prints this advisory ahead of its findings on a
# Git older than 2.45. The advisory changes no verdict. A failure reason names
# the finding after it.
SCANNER_ADVISORY_PREFIX = "warning: this git predates cat-file --no-lazy-fetch"
OUTPUT_POLL_SECONDS = 0.1
MERGE_CONFLICT_EXIT = 1
SHARED_MANIFEST = "shared-files.json"
RESOLUTION_TREE_KEY = b"Resolution-Tree: "
# These files are needed to establish or verify the gate inventory itself.
GATE_BOOTSTRAP_FILES = frozenset(path.casefold() for path in (
    ".gitattributes", ".local-path-allowlist", ".pre-commit-config.yaml",
    SHARED_MANIFEST, "policy-digests.json", "scripts/banned_models.txt",
    "scripts/check_gate_adoption.py", "scripts/check_conflict_markers.py",
    "scripts/merge_checked.py", "scripts/sync.py",
))
# Each Git child leads its own process group. A stop then reaches its hooks.
if os.name == "nt":
    PROCESS_GROUP = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
else:
    PROCESS_GROUP = {"start_new_session": True}
# Windows has no O_NOFOLLOW. The symlink check before the open still applies.
OPEN_NO_FOLLOW = getattr(os, "O_NOFOLLOW", 0)
DESCRIPTOR_RELATIVE = (os.open in os.supports_dir_fd and hasattr(os, "O_DIRECTORY")
                       and hasattr(os, "O_NOFOLLOW"))


@cache
def _load_gate_core():
    """Import the shared gate core that owns the conflict preview."""
    # A directory at the front of sys.path wins over the standard library for
    # every later import. Appending keeps a planted hooks/ file from replacing it.
    if str(HOOKS_DIRECTORY) not in sys.path:
        sys.path.append(str(HOOKS_DIRECTORY))
    import _gate_core
    return _gate_core


def _first_line(text: str, skipped_prefix: str = "") -> str:
    """Return the first nonblank line of Git output as short printable ASCII.

    A nonempty `skipped_prefix` drops lines that start with it while another
    line remains. A lone skipped line stays the reason.
    """
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if skipped_prefix:
        kept = [line for line in lines if not line.startswith(skipped_prefix)]
        lines = kept or lines
    reason = lines[0] if lines else "no reason given"
    # The reason comes from Git or hook output. Keep it on one printable line.
    printable = "".join(character for character in reason if " " <= character <= "~")
    return printable[:MAX_REASON_CHARACTERS]


def _read_capture(capture) -> str:
    """Return at most MAX_OUTPUT_BYTES of one captured stream as text."""
    capture.seek(0)
    return capture.read(MAX_OUTPUT_BYTES).decode("utf-8", errors="replace")


def _wait_bounded(process: subprocess.Popen, captures: tuple, timeout: int) -> tuple[int, str]:
    """Wait for one child and return (exit code, overrun reason).

    The child writes to temporary files. The helper stops it when either
    file passes MAX_OUTPUT_BYTES or the run passes `timeout` seconds. Hook
    output, such as a test suite run, then never fills the helper's memory.
    """
    deadline = time.monotonic() + timeout
    overrun = f"the output exceeded {MAX_OUTPUT_BYTES} bytes and the run was stopped"
    while True:
        try:
            code = process.wait(timeout=OUTPUT_POLL_SECONDS)
        except subprocess.TimeoutExpired:
            if _capture_overrun(captures):
                reason = overrun
            elif time.monotonic() > deadline:
                reason = f"the run timed out after {timeout} seconds and was stopped"
            else:
                continue
            _stop_tree(process)
            return -1, reason
        # Output past the bound would reach callers truncated. Refuse it.
        return (-1, overrun) if _capture_overrun(captures) else (code, "")


def _stop_tree(process: subprocess.Popen) -> None:
    """Stop a child and every process it started, then reap the child.

    A hook runs below `git hook run`. Killing only Git leaves the hook shell
    running in the temporary worktree. On Windows that open directory also
    blocks the worktree removal.
    """
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)],
                       capture_output=True, timeout=GIT_TIMEOUT_SECONDS, check=False)
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            # The group exited between the last poll and the kill.
            process.wait()
            return
    process.kill()
    process.wait()


def _capture_overrun(captures: tuple) -> bool:
    """Return whether any captured stream holds more than MAX_OUTPUT_BYTES."""
    return any(os.fstat(capture.fileno()).st_size > MAX_OUTPUT_BYTES for capture in captures)


def _git(root: Path, *args: str, timeout: int = GIT_TIMEOUT_SECONDS,
         input_data: bytes | None = None) -> tuple[int, str, str]:
    """Run one bounded Git command and return its code, stdout, and reason."""
    command = ["git", "-C", str(root), "-c", "core.fsmonitor=false", *args]
    return _run_command(command, timeout, input_data)


def _run_command(command: list[str], timeout: int,
                 input_data: bytes | None = None,
                 skipped_prefix: str = "") -> tuple[int, str, str]:
    """Capture one process within the output and time bounds.

    `skipped_prefix` reaches `_first_line` for the returned reason.
    """
    input_stream = tempfile.TemporaryFile() if input_data is not None else nullcontext(subprocess.DEVNULL)
    with input_stream as stdin, tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
        if input_data is not None:
            stdin.write(input_data)
            stdin.seek(0)
        try:
            process = subprocess.Popen(command, stdin=stdin,
                                       stdout=stdout, stderr=stderr, **PROCESS_GROUP)
        except OSError as error:
            return -1, "", _first_line(str(error))
        code, overrun = _wait_bounded(process, (stdout, stderr), timeout)
        if overrun:
            return -1, "", overrun
        output, errors = _read_capture(stdout), _read_capture(stderr)
    return code, output, _first_line(errors or output, skipped_prefix)


def _resolve(root: Path, revision: str) -> str:
    """Return the full commit ID of one revision, or "" when it does not resolve."""
    code, output, _reason = _git(
        root, "rev-parse", "--verify", "--quiet", "--end-of-options",
        f"{revision}^{{commit}}")
    if code != 0:
        return ""
    return output.strip()


def _operation_error(root: Path) -> str:
    """Return a reason when a merge, rebase, cherry-pick, or revert is open."""
    code, output, _reason = _git(root, "rev-parse", "--absolute-git-dir")
    if code != 0 or not output.strip():
        return "the target directory is not a Git repository"
    git_dir = Path(output.strip())
    for marker in OPERATION_MARKERS:
        if (git_dir / marker).exists():
            return f"a Git operation is in progress: {marker}"
    for name in REBASE_DIRECTORIES:
        if (git_dir / name).is_dir():
            return f"a Git rebase is in progress: {name}"
    return ""


def _position(root: Path) -> tuple[str, str]:
    """Return (branch ref, branch tip) for HEAD, or ("", "") when detached."""
    code, output, _reason = _git(root, "symbolic-ref", "--quiet", "HEAD")
    branch = output.strip()
    if code != 0 or not branch.startswith(BRANCH_PREFIX):
        return "", ""
    return branch, _resolve(root, branch)


def _read_scratch_file(root: Path, supplied: Path, kind: str, limit: int) -> tuple[bytes, str]:
    """Return (input bytes, refusal reason) for a file below the scratch directory.

    The path comes from the caller. A link or a path outside the session zone
    could put `.git/config` or another credential file into a pushed commit.
    The helper reads the file once, and the commit uses those bytes.
    """
    refusal = f"the {kind} file must be a regular file below .scratch/ in the repository"
    scratch = Path(os.path.abspath(root / SCRATCH_DIRECTORY))
    # Resolve relative inputs from the selected repository.
    candidate = supplied if supplied.is_absolute() else root / supplied
    lexical = Path(os.path.abspath(candidate))
    if not lexical.is_relative_to(scratch) or _has_linked_component(scratch, lexical):
        return b"", refusal
    try:
        descriptor = _open_message(scratch, lexical)
    except OSError:
        return b"", refusal
    with os.fdopen(descriptor, "rb") as handle:
        opened = os.fstat(handle.fileno())
        if not stat.S_ISREG(opened.st_mode) or not _names_opened_file(lexical, opened):
            return b"", refusal
        content = handle.read(limit + 1)
    if len(content) > limit:
        return b"", f"the {kind} file exceeds {limit} bytes"
    if not content.strip():
        return b"", f"the {kind} file is empty"
    return content, ""


def _open_message(scratch: Path, lexical: Path) -> int:
    """Open the message file below `.scratch` and return its descriptor.

    Where the platform supports it, each component opens relative to its
    parent directory with O_NOFOLLOW. A directory swapped for a link after
    the link check then fails to open. Windows lacks descriptor-relative
    opens. There the path opens once, and `_names_opened_file` checks the
    result. A swap of an intermediate directory there stays a narrower race.
    Raises OSError when a component is missing, is a link, or is not a
    directory.
    """
    if not DESCRIPTOR_RELATIVE:
        return os.open(lexical, os.O_RDONLY | OPEN_NO_FOLLOW)
    parts = lexical.relative_to(scratch).parts
    if not parts:
        raise IsADirectoryError(f"{lexical} names the scratch directory")
    directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    directory = os.open(scratch, directory_flags)
    try:
        for part in parts[:-1]:
            child = os.open(part, directory_flags, dir_fd=directory)
            os.close(directory)
            directory = child
        return os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory)
    finally:
        os.close(directory)


def _has_linked_component(scratch: Path, lexical: Path) -> bool:
    """Return whether `.scratch` or any path component below it is a link."""
    current = scratch
    if current.is_symlink():
        return True
    for part in lexical.relative_to(scratch).parts:
        current = current / part
        if current.is_symlink():
            return True
    return False


def _names_opened_file(lexical: Path, opened: os.stat_result) -> bool:
    """Return whether the checked path still names the file the helper opened.

    Windows has no O_NOFOLLOW. A path swapped for a link between the link
    check and the open names another file than the open descriptor.
    """
    try:
        current = os.lstat(lexical)
    except OSError:
        return False
    return not stat.S_ISLNK(current.st_mode) and os.path.samestat(current, opened)


def _tracked_change_error(root: Path) -> str:
    """Return a reason when the index or a tracked file differs from HEAD."""
    code, output, reason = _git(root, "status", "--porcelain", "--untracked-files=no")
    if code != 0:
        return f"git status failed: {reason}"
    if output.strip():
        return ("the index or the working tree holds uncommitted tracked changes. "
                "Commit or stash them first")
    return ""


def _preflight(root: Path, target: str, message_file: Path) -> tuple[str, str, bytes, str]:
    """Return (branch ref, checked HEAD, message, refusal reason) for one merge target."""
    core = _load_gate_core()
    if not core.FULL_COMMIT_ID.fullmatch(target):
        return "", "", b"", core.COMMIT_ID_REASON
    error = _operation_error(root)
    message, refusal = _read_scratch_file(root, message_file, "message", MAX_MESSAGE_BYTES)
    error = error or refusal or _tracked_change_error(root)
    if error:
        return "", "", b"", error
    branch, head = _position(root)
    if not branch or not head:
        return "", "", b"", "HEAD is detached. Switch to the branch that receives the merge"
    return branch, head, message, ""


def _matches_gate_path(path: str, shared_paths: set[str]) -> bool:
    """Match a case-folded path against the gate inventory."""
    core = _load_gate_core()
    first, _separator, rest = path.partition("/")
    directory = first in core.PROTECTED_PATH_PARTS and first not in {"scripts", "integrations", ".git"}
    integration = first == "integrations" and rest.split("/", 1)[0] in {"pi", "broker"}
    return (path in GATE_BOOTSTRAP_FILES or path in shared_paths or core.is_policy_relative(path)
            or directory or integration)


def _is_gate_path(root: Path, path: str, shared_paths: set[str], parents: tuple[str, str]) -> bool:
    """Recognize gate files and the names Git uses when it relocates a conflict."""
    folded = path.casefold()
    if _matches_gate_path(folded, shared_paths):
        return True
    original = "/".join(_strip_relocation(part, parents) for part in path.split("/"))
    if original == path or not _matches_gate_path(original.casefold(), shared_paths):
        return False
    if any(_tree_has_path(root, parent, path) for parent in parents):
        return False
    return any(_tree_has_path(root, parent, original) for parent in parents)


def _strip_relocation(part: str, parents: tuple[str, str]) -> str:
    """Strip the commit ID and optional collision number Git appends to a path."""
    original, _separator, suffix = part.rpartition("~")
    revision, separator, collision = suffix.partition("_")
    if not original or revision not in parents:
        return part
    if separator and not (collision.isascii() and collision.isdecimal()):
        return part
    return original


def _tree_has_path(root: Path, revision: str, path: str) -> bool:
    """Check a literal path in a parent without interpreting Git pathspec patterns."""
    code, output, _reason = _git(root, "--literal-pathspecs", "ls-tree", "-z",
                                 "--full-tree", revision, "--", path)
    if code != 0:
        raise ValueError("Git could not check the original conflict path")
    return bool(output)


def _read_shared_paths(root: Path, revision: str) -> set[str]:
    """Return paths named by a committed gate manifest."""
    code, listing, _reason = _git(root, "ls-tree", "--object-only", revision, "--", SHARED_MANIFEST)
    if code != 0:
        raise ValueError(f"Git could not locate {SHARED_MANIFEST}")
    object_id = listing.strip()
    if not object_id:
        return set()
    if not _load_gate_core().FULL_COMMIT_ID.fullmatch(object_id):
        raise ValueError("Git returned an invalid manifest object ID")
    code, text, _reason = _git(root, "cat-file", "blob", object_id)
    if code != 0:
        raise ValueError(f"Git could not read {SHARED_MANIFEST} within the {MAX_OUTPUT_BYTES}-byte limit")
    data = json.loads(text)
    shared = data.get("shared", {}) if isinstance(data, dict) else None
    if not isinstance(shared, dict):
        raise ValueError("the manifest must hold a shared path mapping")
    return {path.casefold() for path in shared}


def _decode_preview_path(path: str) -> str:
    """Decode the C-style quoting Git uses in newline-delimited path lists."""
    if path.startswith('"') and path.endswith('"'):
        decoded, _length = codecs.escape_decode(path[1:-1].encode("utf-8"))
        return decoded.decode("utf-8")
    return path


def _list_conflicts(paths: list[str]) -> str:
    """Format a bounded list without control characters from Git paths."""
    return ", ".join(ascii(path)[:MAX_REASON_CHARACTERS] for path in paths[:MAX_LISTED_PATHS])


def _preview_conflicts(root: Path, head: str, target: str) -> tuple[set[str], str]:
    """Return the preview's ordinary conflict paths or a gate refusal."""
    core = _load_gate_core()
    preview_paths, error = core.preview_merge_conflicts(str(root), head, target)
    if error or not preview_paths:
        return set(), error
    try:
        preview = {_decode_preview_path(path) for path in preview_paths}
        error = _gate_conflict_error(root, sorted(preview), (head, target))
    except ValueError as failure:
        reason = _first_line(str(failure))
        return set(), f"Git could not verify the gate conflict preview: {reason}. {NO_CHANGE}"
    return preview, error


def _merge_candidate(root: Path, head: str, target: str) -> tuple[str, list[str], str]:
    """Return the candidate tree only when both Git runs identify the same paths."""
    preview, error = _preview_conflicts(root, head, target)
    if error:
        return "", [], error
    code, output, reason = _git(root, "merge-tree", "--write-tree", "--name-only",
                                "--no-messages", "-z", head, target)
    tree, *paths = output.removesuffix("\0").split("\0")
    tree = tree.removesuffix("\n")
    valid_tree = _load_gate_core().FULL_COMMIT_ID.fullmatch(tree)
    if code not in (0, MERGE_CONFLICT_EXIT) or not valid_tree:
        return "", [], f"git merge-tree refused the merge: {reason}. {NO_CHANGE}"
    if (code == MERGE_CONFLICT_EXIT and not paths) or any(not path or "\ufffd" in path for path in paths):
        return "", [], f"Git did not identify every conflicting path. {NO_CHANGE}"
    if preview != set(paths) or bool(paths) != (code == MERGE_CONFLICT_EXIT):
        return "", [], f"Git's conflicting paths differ from the preview. {NO_CHANGE}"
    if paths:
        try:
            error = _gate_conflict_error(root, paths, (head, target), tree)
        except ValueError as failure:
            reason = _first_line(str(failure))
            return "", [], f"Git could not verify the candidate gate inventory: {reason}. {NO_CHANGE}"
        if error:
            return "", [], error
    return tree, paths, ""


def _gate_conflict_error(root: Path, paths: list[str], parents: tuple[str, str], tree: str = "") -> str:
    """Report critical paths before opening a temporary worktree."""
    revisions = (*parents, tree) if tree else parents
    shared_paths = set().union(*(_read_shared_paths(root, revision) for revision in revisions))
    protected = [path for path in paths if _is_gate_path(root, path, shared_paths, parents)]
    if protected:
        return f"the merge conflicts on critical gate files: {_list_conflicts(protected)}. {NO_CHANGE}"
    return ""


def _parse_patch_paths(output: str) -> set[str]:
    """Return paths from Git's NUL-delimited patch statistics."""
    records = iter(output.removesuffix("\0").split("\0")) if output else iter(())
    paths = set()
    for record in records:
        _added, _removed, path = record.split("\t", 2)
        if path:
            paths.add(path)
        else:
            paths.update((next(records, ""), next(records, "")))
    if any(not path or "\ufffd" in path for path in paths):
        raise ValueError("Git did not identify every patch path")
    return paths


def _check_resolution_paths(expected: set[str], changed: set[str]) -> str:
    """Require the same paths in the conflict, patch, and staged change sets."""
    if changed == expected:
        return ""
    missing = _list_conflicts(sorted(expected - changed)) or "none"
    additional = _list_conflicts(sorted(changed - expected)) or "none"
    return (f"the resolution patch must change exactly the conflicting paths. "
            f"Missing paths: {missing}. Additional paths: {additional}. {NO_CHANGE}")


def _apply_resolution(worktree: Path, tree: str, paths: list[str], patch: bytes) -> str:
    """Apply the verified patch to the index and worktree together."""
    code, output, reason = _git(worktree, "apply", "--numstat", "-z", "-", input_data=patch)
    if code != 0:
        return f"Git could not read the resolution patch paths: {reason}. {NO_CHANGE}"
    try:
        expected = set(paths)
        error = _check_resolution_paths(expected, _parse_patch_paths(output))
    except ValueError:
        return f"Git did not identify every resolution patch path. {NO_CHANGE}"
    if error:
        return error
    code, _output, reason = _git(worktree, "apply", "--index", "--whitespace=nowarn", "-", input_data=patch)
    if code != 0:
        return f"git apply refused the resolution patch: {reason}. {NO_CHANGE}"
    code, names, reason = _git(worktree, "diff", "--cached", "--name-only", "--no-renames", "-z", tree, "--")
    if code != 0:
        return f"Git could not verify the staged resolution paths: {reason}. {NO_CHANGE}"
    changed = set(names.removesuffix("\0").split("\0")) if names else set()
    return _check_resolution_paths(expected, changed)


def _run_hooks(root: Path, worktree: Path, merge: tuple[str, str],
               message_copy: Path, paths: list[str], resolution: bytes) -> tuple[str, str]:
    """Run the commit hooks on the merged tree and return (final tree, refusal reason).

    `merge` holds the checked HEAD and the merged tree. The hook worktree
    sits on that HEAD with the merged tree staged, as `git commit` sees a
    merge. The hooks are the repository's own commit hooks. Each hook keeps
    the trust and the environment it has under `git commit`. A hook can
    stage edits. The commit therefore uses the hook worktree's index.
    """
    head, tree = merge
    code, _output, reason = _git(root, "worktree", "add", "--quiet", "--detach",
                                 "--no-checkout", str(worktree), head)
    if code != 0:
        return "", f"git worktree add failed: {reason}. {NO_CHANGE}"
    try:
        code, _output, reason = _git(worktree, "read-tree", "--reset", "-u", tree)
        if code != 0:
            return "", f"git read-tree failed in the hook worktree: {reason}. {NO_CHANGE}"
        if resolution:
            error = _apply_resolution(worktree, tree, paths, resolution)
            if error:
                return "", error
        for hook in COMMITTED_HOOKS:
            arguments = ["--", str(message_copy)] if hook == "commit-msg" else []
            code, _output, reason = _git(worktree, "hook", "run", "--ignore-missing", hook,
                                         *arguments, timeout=HOOK_TIMEOUT_SECONDS)
            if code != 0:
                return "", f"the {hook} hook refused the merge: {reason}. {NO_CHANGE}"
        code, output, reason = _git(worktree, "write-tree")
        if code != 0 or not output.strip():
            return "", f"git write-tree failed in the hook worktree: {reason}. {NO_CHANGE}"
        return output.strip(), ""
    finally:
        _git(root, "worktree", "remove", "--force", str(worktree))
        _git(root, "worktree", "prune")


def _build_commit(root: Path, head: str, target: str, message: bytes,
                  resolution_file: Path | None) -> tuple[str, str]:
    """Return (merge commit, refusal reason) without touching the working tree."""
    tree, paths, error = _merge_candidate(root, head, target)
    if error:
        return "", error
    resolution, error = _read_resolution(root, tree, paths, resolution_file)
    if error:
        return "", error
    # A hook that a stop could not reach can keep a file open on Windows. The
    # refusal still reports. The leftover temporary directory holds no ref.
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as scratch:
        message_copy = Path(scratch) / "MERGE_MSG"
        # A commit-msg hook can rewrite the message. The commit uses the result.
        message_copy.write_bytes(message)
        final_tree, error = _run_hooks(root, Path(scratch) / "worktree", (head, tree),
                                       message_copy, paths, resolution)
        if error:
            return "", error
        if paths:
            error = _check_resolved_tree(root, final_tree)
            if error:
                return "", error
        code, output, reason = _git(root, "commit-tree", final_tree, "-p", head, "-p", target,
                                    "-F", str(message_copy))
    if code != 0 or not output.strip():
        return "", f"git commit-tree refused the merge commit: {reason}. {NO_CHANGE}"
    return output.strip(), ""


def _read_resolution(root: Path, tree: str, paths: list[str],
                     resolution_file: Path | None) -> tuple[bytes, str]:
    """Match a proposed patch to a conflicting merge."""
    if resolution_file is None:
        if paths:
            return b"", (f"the merge would conflict on {_list_conflicts(paths)}. "
                         f"Supply --resolution-file with a patch against tree {tree}. {NO_CHANGE}")
        return b"", ""
    if not paths:
        return b"", f"omit --resolution-file when the candidate has no conflicts. {NO_CHANGE}"
    patch, error = _read_scratch_file(root, resolution_file, "resolution", MAX_RESOLUTION_BYTES)
    if error:
        return b"", error
    header, _newline, content = patch.partition(b"\n")
    if header.rstrip(b"\r") != RESOLUTION_TREE_KEY + tree.encode("ascii"):
        return b"", f"the resolution patch must begin with Resolution-Tree: {tree}. {NO_CHANGE}"
    if not content.strip():
        return b"", f"the resolution file contains no Git patch after its header. {NO_CHANGE}"
    return content, ""


def _check_resolved_tree(root: Path, tree: str) -> str:
    """Run the repository conflict scanner against the final staged tree."""
    scanner = Path(__file__).resolve().with_name("check_conflict_markers.py")
    command = [sys.executable, str(scanner), "--tree", tree, "--repo", str(root)]
    code, output, reason = _run_command(command, GIT_TIMEOUT_SECONDS,
                                        skipped_prefix=SCANNER_ADVISORY_PREFIX)
    if code != 0:
        details = _first_line(output, SCANNER_ADVISORY_PREFIX) if output.strip() else reason
        return f"the resolved tree failed the conflict markers check: {details}. {NO_CHANGE}"
    return ""


def _swap_ready_error(root: Path, head: str, commit: str) -> str:
    """Return a refusal when the index and the working tree cannot follow the swap.

    The hooks can run for a long time. A tracked edit or an untracked file
    in a merged path can appear during them. The dry run refuses before any
    ref moves.
    """
    error = _tracked_change_error(root)
    if error:
        return f"{error}. {NO_CHANGE}"
    _git(root, "update-index", "-q", "--refresh")
    code, _output, reason = _git(root, "read-tree", "-n", "-m", "-u", head, commit)
    if code != 0:
        return f"git read-tree refused the working tree update: {reason}. {NO_CHANGE}"
    return ""


def _roll_back(root: Path, checked: tuple[str, str, str], cause: str) -> tuple[int, str]:
    """Move the branch back from the merge to the checked HEAD after a failed update."""
    branch, head, commit = checked
    name = branch.removeprefix(BRANCH_PREFIX)
    code, _output, reason = _git(root, "update-ref", "-m", "merge_checked rollback",
                                 branch, head, commit)
    if code == 0:
        rolled_back = f"{cause}. The helper rolled back {name} to {head}"
        # A failed update normally writes nothing. Report any leftover change
        # rather than claim a clean state.
        if _tracked_change_error(root):
            return FAILURE_EXIT_CODE, (f"{rolled_back}. The index or tracked files still "
                                       "differ from HEAD. Inspect git status before any commit")
        return FAILURE_EXIT_CODE, rolled_back
    branch_tip = _resolve(root, branch) or "no commit"
    head_tip = _resolve(root, "HEAD") or "no commit"
    return FAILURE_EXIT_CODE, (f"{cause}. The rollback failed: {reason}. {name} names "
                               f"{branch_tip} and HEAD names {head_tip}. Inspect {name} "
                               "before any commit")


def _swap_branch(root: Path, checked: tuple[str, str, str],
                 stages: tuple[Callable[[], None], Callable[[], None]]) -> tuple[int, str]:
    """Move the branch from the checked HEAD to the merge, then update the tree.

    `checked` holds the branch ref, the checked HEAD, and the merge commit.
    `stages` holds the after-update and before-verify test seams.
    """
    branch, head, commit = checked
    after_update, before_verify = stages
    error = _swap_ready_error(root, head, commit)
    if error:
        return FAILURE_EXIT_CODE, error
    code, _output, reason = _git(root, "update-ref", "-m", "merge_checked", branch, commit, head)
    if code != 0:
        return FAILURE_EXIT_CODE, (f"the branch moved after the check. git update-ref refused "
                                   f"the swap: {reason}. {NO_CHANGE}")
    after_update()
    name = branch.removeprefix(BRANCH_PREFIX)
    if _position(root)[0] != branch:
        return _roll_back(root, checked, f"HEAD left {name} before the working tree update")
    code, _output, reason = _git(root, "read-tree", "-m", "-u", head, commit)
    if code != 0:
        return _roll_back(root, checked, f"git read-tree refused the working tree update: {reason}")
    before_verify()
    current = _resolve(root, "HEAD") or "no commit"
    if current != commit:
        return FAILURE_EXIT_CODE, (f"HEAD names {current} after the update, not the merge "
                                   f"{commit}. The index and the working tree show the merge. "
                                   f"Inspect {name} before any commit")
    return 0, f"merged into {name} as {commit}"


def _no_action() -> None:
    """Do nothing between two merge stages."""
    return None


def merge_checked(root: Path, target: str, message_file: Path,
                  after_check: Callable[[], None] = _no_action,
                  before_update: Callable[[], None] = _no_action,
                  after_update: Callable[[], None] = _no_action,
                  before_verify: Callable[[], None] = _no_action, *,
                  resolution_file: Path | None = None) -> tuple[int, str]:
    """Merge `target` into the current branch only when the checked pair stays current.

    The four callables run between the stages. They expose the windows in
    which another process could move HEAD, the branch, or the working tree.
    """
    branch, head, message, refusal = _preflight(root, target, message_file)
    if refusal:
        return FAILURE_EXIT_CODE, refusal
    code, _output, _reason = _git(root, "merge-base", "--is-ancestor", target, head)
    if code == 0:
        if resolution_file is not None:
            return FAILURE_EXIT_CODE, f"omit --resolution-file because the target is already merged. {NO_CHANGE}"
        return 0, f"already up to date: {target} is in {head}"
    commit, refusal = _build_commit(root, head, target, message, resolution_file)
    if refusal:
        return FAILURE_EXIT_CODE, refusal
    after_check()
    before_update()
    if _position(root) != (branch, head):
        return FAILURE_EXIT_CODE, f"HEAD moved after the conflict preview. {NO_CHANGE}"
    return _swap_branch(root, (branch, head, commit), (after_update, before_verify))


def main(argv: list[str] | None = None) -> int:
    """Merge one full commit ID and report the result."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("target", help="full commit ID to merge")
    parser.add_argument("--message-file", required=True, type=Path,
                        help="repository file that holds the merge commit message")
    parser.add_argument("--resolution-file", type=Path,
                        help="patch below .scratch/ against the reported merge tree")
    parser.add_argument("--root", default=".", help="repository root to merge in")
    args = parser.parse_args(argv)
    # The root keeps the caller's spelling. A resolved root would no longer
    # prefix a message path that reaches it through a link, such as /var on macOS.
    root = Path(os.path.abspath(args.root))
    code, message = merge_checked(root, args.target, args.message_file,
                                  resolution_file=args.resolution_file)
    stream = sys.stdout if code == 0 else sys.stderr
    print(f"merge_checked: {message}", file=stream)
    return code


if __name__ == "__main__":
    sys.exit(main())
