#!/usr/bin/env python3
"""Decide pi tool calls from a pinned gate snapshot and record every decision.

The broker grants no consent. A gate that asks stays an ask. The pi
extension carries the ask to a person through the pi dialog, which a tool
call cannot answer. The broker runs as the same user as the agent, so no
check inside the broker can prove that a person approved an act.

The pin records one committed revision of the gate root. `pin` extracts the
gate closure of that revision into the state directory as a snapshot and
records the digest of every snapshot file. The closure holds `GATE_PATHS`,
the paths that `shared-files.json` lists, and the other files that the
adoption checker reads. Other tracked files never reach a gate. A manifest
that is absent, oversized, malformed, or empty stops the pin. A manifest
path that is unsafe or absent from the commit also stops the pin.
Decisions load the adapter and run every gate from the snapshot. An edit to a working tree gate after the pin changes no decision.
A snapshot file edit that leaves the recorded digests in place fails every
decision. `pin` refuses while gate paths in the working tree hold
uncommitted changes. A fresh snapshot therefore matches a reviewable commit.

The audit log records every decision as an appended line. Each line carries
the digest of the line before it. A changed, reordered, or interior removed
record breaks the chain, and the broker reports the break. A lock covers
each append and each chain check. Parallel decisions keep one chain. A
request that fails to read, decode, parse, or validate still gets a deny
record under the digest of its raw bytes. A request must be strict UTF-8.

A log of `MAX_LOG_BYTES` moves to a numbered archive before the next append.
Its whole chain must verify first. The first record of the new log carries the
last digest of that archive. A decision reads the current log and the end of
the newest archive. A missing or changed end denies the decision. `status`
reads every archive in full. The broker removes and replaces no archive.

Both mechanisms detect only edits that leave the recorded digests unchanged.
The agent's user can run `pin`, rewrite the snapshot and `pin.json`, rewrite
the log, and recompute every digest. Removal of the newest records leaves a
valid chain. Neither mechanism proves integrity against that user. A
separate broker account or an external digest anchor would close the gap.
Neither exists yet. `status` prints the pinned commit for review.

The session directory may be any Git work tree. The branch, identity, and
consent gates judge that work tree.

Source: broker of the pi-neapple-pizza harness at commit
65f441a5f3f872fddaee7dd72d06fe15bdcfc17b, adapted for the canonical gates.

Commands:

    pin      snapshot the committed gate root and record its digests
    decide   read one request on standard input and answer it
    status   report the pin and the audit log
"""
import argparse
import errno
import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAX_REQUEST_BYTES = 65536
MAX_REASON_CHARACTERS = 512
MAX_CONTEXT_CHARACTERS = 8192
MAX_AUDIT_LINE_BYTES = 65536
# Every decision reads the whole current log under the decision lock. The
# bound keeps that read well below LOCK_WAIT_SECONDS.
MAX_LOG_BYTES = 4 * 1024 * 1024
# One full line and its line ending always fit in this many bytes.
LOG_TAIL_BYTES = MAX_AUDIT_LINE_BYTES + 2
ARCHIVE_NAME = re.compile(r"decisions\.([0-9]{6,12})\.jsonl")
MAX_SNAPSHOT_BYTES = 64 * 1024 * 1024
LOCK_WAIT_SECONDS = 10
LOCK_POLL_SECONDS = 0.05
# POSIX flock reports a held lock as EAGAIN or EWOULDBLOCK. Windows
# msvcrt.locking reports it as EACCES or EDEADLK. Any other error is permanent.
LOCK_CONTENTION_ERRNOS = frozenset({errno.EAGAIN, errno.EWOULDBLOCK, errno.EACCES, errno.EDEADLK})
GIT_TIMEOUT_SECONDS = 60
PIN_VERSION = 2
STATE_NAME = "agents-pi-broker"
GIT_VARIABLE_PREFIX = "GIT_"
OWNER_ONLY_MODE = 0o700
FOREIGN_MODE_BITS = 0o077
DECISION_LOCK = "decisions.lock"
PIN_LOCK = "pin.lock"
PIN_STAGING_PREFIX = "pin.json."
PIN_STAGING_SUFFIX = ".staged"
SNAPSHOT_DIRECTORY = "snapshot"
ADAPTER_PATH = Path("hooks") / "pi_client_gate.py"
# A SHA-1 gate root names its HEAD with 40 hexadecimal characters. A
# SHA-256 gate root uses 64.
COMMIT_LENGTHS = frozenset((40, 64))
REQUEST_LABEL = "request"
DECISION_FAILURES = (ValueError, OSError, subprocess.SubprocessError, tarfile.TarError)
HEX_DIGITS = frozenset("0123456789abcdef")
# Uncommitted changes below these paths would make the snapshot differ from
# the commit a reviewer reads.
GATE_PATHS = ("hooks", "scripts", "broker", "integrations/pi", ".claude",
              ".codex", ".gemini", ".agents", "AGENTS.md", "shared-files.json")
SHARED_MANIFEST = "shared-files.json"
# scripts/check_gate_adoption.py reads these from the snapshot during every
# decision, beside GATE_PATHS and the paths that SHARED_MANIFEST lists.
CHECKER_READ_PATHS = (".local-path-allowlist", "skills")
# Each pathspec reaches Git as one argument. These bounds keep the argument
# list below the Windows command-line limit of 32767 characters.
MAX_SHARED_ENTRIES = 1024
MAX_PATHSPEC_CHARACTERS = 16384
# The current manifest is about 14 KiB. The bound stops a huge manifest
# before the JSON parser reads it.
MAX_MANIFEST_BYTES = 262144
# A manifest path segment holds only characters that every supported file
# system and Git pathspec read the same way. The class excludes `~`,
# whitespace, `:`, `\`, the characters Windows forbids, and control
# characters. A single character class has no backtracking.
MANIFEST_SEGMENT = re.compile(r"[A-Za-z0-9._-]+")
# Windows maps these names to devices in every directory and with any
# extension.
WINDOWS_DEVICE_NAMES = frozenset(
    ["CON", "PRN", "AUX", "NUL"]
    + [f"COM{number}" for number in range(1, 10)]
    + [f"LPT{number}" for number in range(1, 10)])
PYTHON_SUFFIX = ".py"


def bounded_reason(text: str) -> str:
    """Return one printable reason bounded for a decision payload."""
    collapsed = " ".join(str(text).splitlines())
    printable = "".join(character for character in collapsed if 32 <= ord(character) < 127)
    return printable[:MAX_REASON_CHARACTERS]


def state_directory() -> Path:
    """Return the state directory that holds the pin, the snapshot, and the log."""
    override = os.environ.get("PI_BROKER_STATE", "").strip()
    if override:
        candidate = Path(override).expanduser()
        if candidate.is_symlink():
            raise ValueError("the PI_BROKER_STATE path is a link. Name the directory itself")
        return candidate.resolve()
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA", "").strip()
        if base:
            return Path(base) / STATE_NAME
        return Path.home() / "AppData" / "Local" / STATE_NAME
    base = os.environ.get("XDG_STATE_HOME", "").strip()
    if base:
        return Path(base) / STATE_NAME
    return Path.home() / ".local" / "state" / STATE_NAME


def inside_work_tree(directory: Path) -> bool:
    """Return whether Git reports the directory as part of a work tree.

    A `.git` entry alone proves nothing, because any file can carry that
    name. Git answers the query instead. The query runs without any `GIT_`
    variable, so the caller environment cannot name another repository. A
    failed or timed-out query counts as no work tree.
    """
    environment = {key: value for key, value in os.environ.items()
                   if not key.upper().startswith(GIT_VARIABLE_PREFIX)}
    try:
        result = subprocess.run(
            ["git", "-C", str(directory), "rev-parse", "--is-inside-work-tree"],
            capture_output=True, text=True, timeout=GIT_TIMEOUT_SECONDS,
            env=environment, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0 and result.stdout.strip() == "true"


def pin_path(directory: Path) -> Path:
    """Return the path of the pin file."""
    return directory / "pin.json"


def log_path(directory: Path) -> Path:
    """Return the path of the audit log."""
    return directory / "decisions.jsonl"


def archive_path(directory: Path, number: int) -> Path:
    """Return the path of one numbered archive."""
    return directory / f"decisions.{number:06d}.jsonl"


def list_archives(directory: Path) -> list:
    """Return the number and path of every archive in chain order."""
    if not directory.is_dir():
        return []
    named = [(ARCHIVE_NAME.fullmatch(path.name), path) for path in directory.iterdir()]
    return sorted((int(match.group(1)), path) for match, path in named
                  if match and path.is_file() and not path.is_symlink())


def snapshot_path(directory: Path, commit: str) -> Path:
    """Return the snapshot directory of one pinned commit."""
    return directory / SNAPSHOT_DIRECTORY / commit


def _lock_once(stream) -> None:
    """Take the exclusive lock on one open file."""
    stream.seek(0)
    if os.name == "nt":
        import msvcrt
        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock_once(stream) -> None:
    """Release the exclusive lock on one open file."""
    stream.seek(0)
    if os.name == "nt":
        import msvcrt
        msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def _wait_for_lock(stream, name: str) -> None:
    """Poll for the lock until it is free or the deadline passes.

    Only a contention error waits. Any other lock error raises at once with
    its own cause.
    """
    deadline = time.monotonic() + LOCK_WAIT_SECONDS
    while True:
        try:
            _lock_once(stream)
            return
        except OSError as error:
            if error.errno not in LOCK_CONTENTION_ERRNOS:
                raise
            if time.monotonic() >= deadline:
                raise OSError(
                    f"the {name} lock stayed held for {LOCK_WAIT_SECONDS} "
                    f"seconds: {bounded_reason(str(error))}") from error
        time.sleep(LOCK_POLL_SECONDS)


@contextmanager
def state_lock(directory: Path, name: str):
    """Keep one operating-system lock while a chained store changes.

    The lock covers the read of the previous digest and the append. Two
    brokers therefore cannot fork the chain. The broker polls a held lock
    until a fixed deadline before the call fails closed. The broker unlocks
    before it closes the file. Windows can free a lock at close only after a
    delay. A waiting broker would then miss its deadline.
    """
    path = directory / name
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as stream:
        if os.fstat(stream.fileno()).st_size == 0:
            stream.write(b"\0")
            stream.flush()
            os.fsync(stream.fileno())
        _wait_for_lock(stream, name)
        try:
            yield
        except BaseException as error:
            _unlock_after_failure(stream, error)
            raise
        _unlock_once(stream)


def _unlock_after_failure(stream, error: BaseException) -> None:
    """Release the lock after the locked work failed, keeping that failure first.

    A refused unlock becomes a note on the original error. The file close
    that follows still ends the lock.
    """
    try:
        _unlock_once(stream)
    except OSError as unlock_error:
        error.add_note(f"the lock release also failed: {bounded_reason(str(unlock_error))}")


def request_digest(request: dict) -> str:
    """Return the digest of one request."""
    canonical = json.dumps(request, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def line_digest(record: dict, previous: str) -> str:
    """Return the digest of one audit line and the line before it."""
    body = dict(record)
    body["previous"] = previous
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def ensure_state_directory(directory: Path) -> None:
    """Create the state directory with owner-only permissions.

    Another account on the host must not change the snapshot or the log. A
    directory that keeps group or other access therefore stops the broker.
    The broker restricts only a directory it creates. An existing directory
    keeps its mode, and the broker refuses it when the mode is too wide.
    Windows ignores these mode bits. There the directory relies on the
    per-user ACL of `LOCALAPPDATA`.
    """
    existed = directory.exists()
    directory.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        return
    try:
        if not existed:
            os.chmod(directory, OWNER_ONLY_MODE)
        mode = directory.stat().st_mode
    except OSError as error:
        raise OSError(f"the broker could not restrict the state directory: "
                      f"{bounded_reason(str(error))}. Fix the directory permissions "
                      "and run the command again") from error
    if mode & FOREIGN_MODE_BITS:
        raise OSError("the broker could not restrict the state directory to its owner. "
                      "Fix the directory permissions and run the command again")


def _git(arguments: list, binary: bool = False) -> subprocess.CompletedProcess:
    """Run one fixed Git command in the gate root."""
    return subprocess.run(["git", *arguments], cwd=str(ROOT), capture_output=True,
                          timeout=GIT_TIMEOUT_SECONDS, check=False, text=not binary)


def gate_root_commit() -> str:
    """Return the validated `HEAD` commit of the gate root."""
    result = _git(["rev-parse", "--verify", "HEAD^{commit}"])
    commit = result.stdout.strip()
    if result.returncode != 0 or len(commit) not in COMMIT_LENGTHS or not set(commit) <= HEX_DIGITS:
        raise OSError("the gate root has no readable HEAD commit, so the broker cannot pin it")
    return commit


def require_clean_gate_paths() -> None:
    """Raise OSError while gate paths hold uncommitted or untracked changes."""
    result = _git(["status", "--porcelain", "--untracked-files=all", "--", *GATE_PATHS])
    if result.returncode != 0:
        raise OSError("Git could not read the gate root status, so the broker cannot pin it")
    if result.stdout.strip():
        raise OSError("the gate root holds uncommitted gate changes. Commit or discard "
                      "them, then run pin again")


def extract_snapshot(archive: bytes, target: Path) -> None:
    """Extract one tar archive into a new directory with the data filter.

    The filter refuses absolute paths, parent references, links that leave
    the target, and special files. A failed extraction leaves no target.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".extract-", dir=str(target.parent)))
    try:
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:") as bundle:
            bundle.extractall(staging, filter="data")
        if target.exists():
            shutil.rmtree(target)
        staging.rename(target)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def compiled_snapshot_paths(snapshot: Path) -> list:
    """Return the snapshot entries below GATE_PATHS that hold modules.

    Only modules below GATE_PATHS run during a decision. A tracked `.py`
    file elsewhere, such as an eval fixture or a code sample, never runs and
    need not compile.
    """
    return [str(snapshot / entry) for entry in GATE_PATHS
            if (snapshot / entry).is_dir()
            or ((snapshot / entry).suffix == PYTHON_SUFFIX and (snapshot / entry).is_file())]


def precompile_snapshot(snapshot: Path) -> None:
    """Write the bytecode of every gate module in the snapshot before the digests.

    Gates start child interpreters with `-E`, so no flag or variable stops
    them from writing `__pycache__`. Precompiled files leave them nothing to
    write. The digests then cover every `.pyc`, and a planted or rewritten
    one fails the decision. `decide` must run under the interpreter that ran
    `pin`, because another interpreter writes its own bytecode.
    """
    targets = compiled_snapshot_paths(snapshot)
    if not targets:
        return
    result = subprocess.run(
        [sys.executable, "-E", "-s", "-m", "compileall", "-q", *targets],
        capture_output=True, text=True, timeout=GIT_TIMEOUT_SECONDS, check=False)
    if result.returncode != 0:
        raise OSError("the broker could not precompile the snapshot. Check that every "
                      "pinned module compiles, then run pin again")


def snapshot_digests(snapshot: Path) -> dict:
    """Return the digest of every regular file below one snapshot."""
    digests = {}
    for path in sorted(snapshot.rglob("*")):
        if path.is_symlink():
            raise OSError("the snapshot holds a link, so the broker cannot trust it")
        if path.is_file():
            relative = path.relative_to(snapshot).as_posix()
            digests[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
    return digests


def read_pin(directory: Path) -> dict:
    """Return the recorded pin, or an empty mapping when none exists."""
    path = pin_path(directory)
    if not path.is_file():
        return {}
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return document if isinstance(document, dict) else {}


def is_safe_segment(segment: str) -> bool:
    """Return whether one path segment is portable and names no device."""
    if segment in (".", "..") or not MANIFEST_SEGMENT.fullmatch(segment):
        return False
    return segment.split(".", 1)[0].upper() not in WINDOWS_DEVICE_NAMES


def is_safe_relative(path: object) -> bool:
    """Return whether one manifest entry is a plain portable path inside the gate root.

    Each `/`-separated segment holds only letters, digits, `.`, `_`, and
    `-`. The check rejects an absolute path, an empty segment, a `.` or
    `..` segment, and a Windows device name with any extension.
    """
    if not isinstance(path, str) or not path:
        return False
    return all(is_safe_segment(segment) for segment in path.split("/"))


def manifest_failure(detail: str) -> OSError:
    """Return the pin failure for one manifest defect."""
    return OSError(f"the committed {SHARED_MANIFEST} {detail}, so the broker cannot pin "
                   "it. Fix the manifest, then run pin again")


def quoted_entry(entry: object) -> str:
    """Return one manifest entry as bounded printable text for a reason."""
    return bounded_reason(repr(entry))


def shared_manifest_paths(commit: str) -> list:
    """Return the paths that the committed shared manifest lists.

    The adoption checker requires every listed path, so a manifest that is
    absent, oversized, malformed, empty, or unsafe stops the pin. The byte
    bound applies before the JSON parser reads the manifest.
    """
    result = _git(["show", f"{commit}:{SHARED_MANIFEST}"])
    if result.returncode != 0:
        raise manifest_failure("is absent or unreadable")
    if len(result.stdout.encode("utf-8")) > MAX_MANIFEST_BYTES:
        raise manifest_failure(f"exceeds {MAX_MANIFEST_BYTES} bytes")
    try:
        document = json.loads(result.stdout)
    except ValueError as error:
        raise manifest_failure("is not valid JSON") from error
    shared = document.get("shared") if isinstance(document, dict) else None
    if not isinstance(shared, dict) or not shared:
        raise manifest_failure("lists no shared gate files")
    if len(shared) > MAX_SHARED_ENTRIES:
        raise manifest_failure(f"lists more than {MAX_SHARED_ENTRIES} shared files")
    unsafe = [entry for entry in sorted(shared) if not is_safe_relative(entry)]
    if unsafe:
        raise manifest_failure(f"lists the unsafe path {quoted_entry(unsafe[0])}")
    return sorted(shared)


def collapse_pathspecs(paths: set) -> list:
    """Return the sorted paths that have no ancestor in the same set."""
    return [path for path in sorted(paths)
            if not any("/".join(path.split("/")[:depth]) in paths
                       for depth in range(1, path.count("/") + 1))]


def snapshot_pathspecs(commit: str) -> list:
    """Return the gate closure paths that exist in one commit.

    A decision reads only these paths from the snapshot. A tracked file
    elsewhere never reaches a gate, so the archive and the digests skip it.
    A path below another wanted path adds nothing to the archive and drops
    out. A recursive listing names files only. A wanted directory counts as
    present when it is an ancestor of a listed file. A manifest entry must
    name a file in the commit. An absent entry or a directory entry stops
    the pin.
    A `GATE_PATHS` or `CHECKER_READ_PATHS` entry may be absent, because not
    every adopter carries every client. `git archive` fails on a pathspec
    that matches nothing, so only present paths remain.
    """
    shared = shared_manifest_paths(commit)
    wanted = collapse_pathspecs(set(GATE_PATHS) | set(CHECKER_READ_PATHS) | set(shared))
    if sum(len(path) + 1 for path in wanted) > MAX_PATHSPEC_CHARACTERS:
        raise OSError(f"the gate closure paths exceed {MAX_PATHSPEC_CHARACTERS} characters, "
                      "so the broker cannot pin it. Shorten the shared manifest, then run "
                      "pin again")
    result = _git(["--literal-pathspecs", "ls-tree", "-r", "-z", "--name-only", commit,
                   "--", *wanted])
    if result.returncode != 0:
        raise OSError("Git could not list the gate root commit, so the broker cannot pin it")
    files = set(filter(None, result.stdout.split("\0")))
    present = set()
    for name in files:
        parts = name.split("/")
        present.update("/".join(parts[:depth]) for depth in range(1, len(parts) + 1))
    require_manifest_files(shared, files, present)
    return [path for path in wanted if path in present]


def require_manifest_files(shared: list, files: set, present: set) -> None:
    """Raise OSError unless every manifest entry names a file in the commit.

    A directory entry would pin every tracked file below it and defeat the
    closure bound, so it stops the pin like an absent entry.
    """
    for entry in shared:
        if entry not in present:
            raise manifest_failure(f"lists the path {quoted_entry(entry)}, which the commit "
                                   "does not hold")
        if entry not in files:
            raise manifest_failure(f"lists the path {quoted_entry(entry)}, which names a "
                                   "directory, not a file")


def build_pin(directory: Path) -> dict:
    """Extract the gate closure of the committed gate root and return its pin document."""
    require_clean_gate_paths()
    commit = gate_root_commit()
    pathspecs = snapshot_pathspecs(commit)
    if not pathspecs:
        raise OSError("the gate root commit holds no gate files, so the broker cannot pin it")
    archive = _git(["--literal-pathspecs", "archive", "--format=tar", commit, "--", *pathspecs],
                   binary=True)
    if archive.returncode != 0:
        raise OSError("Git could not archive the gate root commit")
    if len(archive.stdout) > MAX_SNAPSHOT_BYTES:
        raise OSError(f"the gate root archive exceeds {MAX_SNAPSHOT_BYTES} bytes")
    snapshot = snapshot_path(directory, commit)
    extract_snapshot(archive.stdout, snapshot)
    precompile_snapshot(snapshot)
    return {
        "version": PIN_VERSION,
        "created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "commit": commit,
        "digests": snapshot_digests(snapshot),
    }


def publish_pin(directory: Path, document: dict) -> None:
    """Replace the pin document through a staged file with a unique name."""
    descriptor, staged_name = tempfile.mkstemp(dir=str(directory), prefix=PIN_STAGING_PREFIX,
                                               suffix=PIN_STAGING_SUFFIX)
    staged = Path(staged_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(document, indent=2, sort_keys=True) + "\n")
        # A decision reads the pin under this lock. It sees the old pin or
        # the new one and never a partial document.
        with state_lock(directory, DECISION_LOCK):
            os.replace(staged, pin_path(directory))
    finally:
        staged.unlink(missing_ok=True)


def write_pin(directory: Path) -> int:
    """Snapshot the committed gate root and record its digests.

    The pin lock covers every step, so two pin runs never share a snapshot
    or a staged document. The lock order is always the pin lock, then the
    decision lock. Decisions never take the pin lock. A decision that meets
    a snapshot under re-extraction for the same commit fails closed.
    """
    ensure_state_directory(directory)
    with state_lock(directory, PIN_LOCK):
        document = build_pin(directory)
        publish_pin(directory, document)
    print(json.dumps({"pinned": len(document["digests"]), "commit": document["commit"]}))
    return 0


def check_pin_document(pin: dict) -> str:
    """Return a reason when a pin document is absent or malformed."""
    if not pin:
        return ("the broker holds no pin, so an operator must run the pin "
                "command before the broker decides a call")
    commit = pin.get("commit")
    recorded = pin.get("digests")
    if pin.get("version") != PIN_VERSION or not isinstance(commit, str) \
            or not isinstance(recorded, dict) or not recorded:
        return "the recorded pin is not a snapshot pin. Run the pin command again"
    return ""


def verify_snapshot(directory: Path, pin: dict) -> str:
    """Return a reason when the snapshot of a checked pin changed."""
    snapshot = snapshot_path(directory, pin["commit"])
    if not snapshot.is_dir():
        return "the pinned snapshot is absent. Run the pin command again"
    try:
        current = snapshot_digests(snapshot)
    except OSError as error:
        return bounded_reason(str(error))
    if current != pin["digests"]:
        return "the pinned snapshot changed after the pin, so the decision fails closed"
    return ""


def verify_pin(directory: Path) -> str:
    """Return a reason when the snapshot no longer matches the pin."""
    pin = read_pin(directory)
    return check_pin_document(pin) or verify_snapshot(directory, pin)


def read_raw_request() -> bytes:
    """Return the bounded raw request bytes read from standard input."""
    return sys.stdin.buffer.read(MAX_REQUEST_BYTES + 1)


def raw_digest(raw: bytes) -> str:
    """Return the digest of the raw request bytes that the broker read."""
    return hashlib.sha256(raw).hexdigest()


def parse_request(raw: bytes) -> dict:
    """Return the request object parsed from the raw request bytes.

    The bytes must decode as strict UTF-8. No error handler may turn an
    invalid byte into text that later reaches a gate or the audit log.
    """
    if len(raw) > MAX_REQUEST_BYTES:
        raise ValueError("the request exceeds the inspection bound")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValueError("the request is not valid UTF-8") from error
    try:
        request = json.loads(text)
    except ValueError as error:
        raise ValueError("the request is not valid JSON") from error
    if not isinstance(request, dict):
        raise ValueError("the request is not an object")
    return request


def validate_request(request: dict) -> dict:
    """Return the request with the fields the decision path needs.

    The session directory must exist inside a Git work tree. The branch,
    identity, and consent gates read that work tree, and a directory without
    one gives them no repository context to judge.
    """
    tool = request.get("tool")
    arguments = request.get("arguments")
    cwd = request.get("cwd")
    if not isinstance(cwd, str) or not cwd:
        raise ValueError("the request names no session directory")
    resolved = Path(os.path.realpath(cwd))
    if not resolved.is_dir():
        raise ValueError("the session directory cannot be inspected")
    if not inside_work_tree(resolved):
        raise ValueError("the session directory sits outside any Git work tree")
    if tool is None:
        return {"cwd": str(resolved)}
    if not isinstance(tool, str) or not tool.strip():
        raise ValueError("the request names no tool")
    if not isinstance(arguments, dict):
        raise ValueError("the request carries no tool arguments")
    validated = {"tool": tool, "arguments": arguments, "cwd": str(resolved)}
    parent = request.get("parentToolCallId")
    if parent is not None:
        validated["parentToolCallId"] = parent
    return validated


def load_adapter(snapshot: Path):
    """Return the adapter module loaded from one verified snapshot."""
    adapter = snapshot / ADAPTER_PATH
    spec = importlib.util.spec_from_file_location("pi_client_gate_snapshot", adapter)
    if spec is None or spec.loader is None:
        raise OSError("the pinned snapshot holds no pi adapter")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def decide(request: dict, snapshot: Path) -> tuple:
    """Return the decision, reason, context, and warning for one request.

    An ask stays an ask. The broker never turns it into an allow.
    """
    adapter = load_adapter(snapshot)
    if "tool" not in request:
        return adapter.inspect_session(request["cwd"])
    decision, reason = adapter.decide_tool_request(request, request["cwd"])
    return decision, reason, "", ""


def read_last_record(path: Path) -> dict:
    """Return the last record of one log, or an empty mapping for an empty log."""
    with open(path, "rb") as handle:
        size = handle.seek(0, os.SEEK_END)
        handle.seek(max(0, size - LOG_TAIL_BYTES))
        lines = [line for line in handle.read().splitlines() if line.strip()]
    if not lines:
        return {}
    record = json.loads(lines[-1].decode("utf-8"))
    if not isinstance(record, dict):
        raise ValueError(f"the log {path.name} ends with a record that is not an object")
    return record


def read_chain_start(directory: Path) -> str:
    """Return the digest that the first record of the current log must carry.

    Without an archive the chain starts empty. The last record of the newest
    archive must match its own digest. Any other end raises ValueError.
    """
    archives = list_archives(directory)
    if not archives:
        return ""
    newest = archives[-1][1]
    try:
        record = read_last_record(newest)
    except ValueError as error:
        raise ValueError(f"the archive {newest.name} ends with a record that cannot be "
                         "read") from error
    digest = record.get("digest")
    previous = record.get("previous")
    body = {key: value for key, value in record.items() if key != "digest"}
    if not isinstance(digest, str) or not isinstance(previous, str) \
            or line_digest(body, previous) != digest:
        raise ValueError(f"the archive {newest.name} ends with a record that does not match "
                         "its digest")
    return digest


def rotate_full_log(directory: Path) -> None:
    """Move a full log to the next archive number. The caller holds the decision lock.

    A log with a broken chain stays in place, so the next decision still
    reports the break. A crash after the rename leaves no current log. The
    next append then starts one from the archive. A linked log stays in place.
    """
    path = log_path(directory)
    if not path.is_file() or path.stat().st_size < MAX_LOG_BYTES:
        return
    if path.is_symlink():
        # A rename moves the link and not its target. The archive list skips
        # links, so the chain would lose every record behind this one.
        print("warning: the broker could not archive the audit log: "
              f"{path.name} is a symbolic link. Replace it with its target file. "
              "Set PI_BROKER_STATE to keep the state elsewhere", file=sys.stderr)
        return
    if verify_audit_chain(directory):
        return
    archives = list_archives(directory)
    target = archive_path(directory, archives[-1][0] + 1 if archives else 1)
    if os.path.lexists(target):
        raise OSError(f"the archive name {target.name} is taken. Move that entry elsewhere, "
                      "then run the command again")
    try:
        os.rename(path, target)
    except OSError as error:
        # Windows refuses the rename while another process reads the log. The
        # record then goes to the current log, and the next append tries again.
        print(f"warning: the broker could not archive the audit log: "
              f"{bounded_reason(str(error))}. The next decision tries again", file=sys.stderr)


def append_record(path: Path, record: dict) -> str:
    """Append one record to a file and return the digest of the line."""
    path.parent.mkdir(parents=True, exist_ok=True)
    last = read_last_record(path) if path.is_file() else {}
    previous = last.get("digest", "") if last else read_chain_start(path.parent)
    body = dict(record)
    body["previous"] = previous
    body["digest"] = line_digest(body, previous)
    line = json.dumps(body, sort_keys=True, separators=(",", ":"))
    if len(line) > MAX_AUDIT_LINE_BYTES:
        body = {"time": body.get("time"), "decision": "deny",
                "reason": "the audit record exceeds the line bound",
                "previous": previous}
        body["digest"] = line_digest(body, previous)
        line = json.dumps(body, sort_keys=True, separators=(",", ":"))
    digest = body["digest"]
    created = not path.exists()
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(descriptor, "a", encoding="utf-8", newline="\n") as handle:
        handle.write(line + "\n")
        # The record must reach the disk before the caller prints a decision.
        # A failed sync raises, and the request then denies.
        handle.flush()
        os.fsync(handle.fileno())
    if created:
        sync_directory(path.parent)
    return digest


def sync_directory(directory: Path) -> None:
    """Sync one directory entry list so a new file survives a crash.

    Windows cannot open a directory for a sync, so the call does nothing
    there.
    """
    if os.name == "nt":
        return
    descriptor = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def verify_audit_chain(directory: Path) -> str:
    """Return a reason when the audit log chain is broken.

    Every line carries the digest of the line before it and its own digest.
    A changed, reordered, or interior removed record breaks the chain. A log
    that lost its first lines breaks it as well. A log that lost its newest
    lines still verifies. A writer that recomputes every digest also passes.
    The first record must carry the last digest of the newest archive.
    """
    try:
        start = read_chain_start(directory)
    except (OSError, ValueError) as error:
        return bounded_reason(str(error))
    path = log_path(directory)
    if not path.is_file():
        return ""
    return read_chain(path, start, "the audit log")[0]


def verify_archives(directory: Path) -> str:
    """Return a reason when an archive is missing or its chain is broken.

    The current log detects a missing newest archive, because its first
    record names that archive's last digest.
    """
    previous = ""
    for expected, (number, path) in enumerate(list_archives(directory), start=1):
        if number != expected:
            return f"the archive {archive_path(directory, expected).name} is missing"
        failure, previous = read_chain(path, previous, f"the archive {path.name}")
        if failure:
            return failure
    return ""


def read_chain(path: Path, previous: str, label: str) -> tuple:
    """Return a failure reason and the last digest of one log file.

    `previous` is the digest that the first record must carry.
    """
    try:
        with open(path, "r", encoding="utf-8") as handle:
            for line in handle:
                if not line.strip():
                    continue
                try:
                    record = json.loads(line)
                except ValueError:
                    return f"{label} holds a record that cannot be read", previous
                if not isinstance(record, dict):
                    return f"{label} holds a record that is not an object", previous
                if record.get("previous") != previous:
                    return f"{label} chain is broken", previous
                digest = record.get("digest")
                if not isinstance(digest, str) or not digest:
                    return f"{label} holds a record without a digest", previous
                body = {key: value for key, value in record.items() if key != "digest"}
                if line_digest(body, previous) != digest:
                    return f"{label} holds a record that does not match its digest", previous
                previous = digest
    except (OSError, UnicodeDecodeError) as error:
        return f"{label} cannot be read: {bounded_reason(str(error))}", previous
    return "", previous


def decide_command(request: dict) -> int:
    """Answer one request from the pinned snapshot and record the decision."""
    directory = state_directory()
    ensure_state_directory(directory)
    # Appends and pin writes hold the decision lock, so the checks under it
    # never read a partial line or pin. The lock covers only these cheap
    # reads. The snapshot digests and the gates run once the lock is free.
    with state_lock(directory, DECISION_LOCK):
        pin = read_pin(directory)
        failure = check_pin_document(pin) or verify_audit_chain(directory)
    if not failure:
        failure = verify_snapshot(directory, pin)
    if failure:
        # A broken pin or log decides the call before the request is read, so
        # the operator sees the integrity failure first.
        return record_denial(directory, request, failure)
    validated = validate_request(request)
    snapshot = snapshot_path(directory, pin["commit"])
    outcome = decide(validated, snapshot)
    return report_decision(directory, request_digest(validated),
                           validated.get("tool", "session"), outcome)


def report_decision(directory: Path, digest: str, tool: str, outcome: tuple) -> int:
    """Record one decision in the audit log, print it, and return the exit code."""
    decision, reason, context, warning = outcome
    record = {
        "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "request": digest,
        "tool": tool,
        "decision": decision,
        "reason": reason[:MAX_REASON_CHARACTERS],
    }
    with state_lock(directory, DECISION_LOCK):
        rotate_full_log(directory)
        append_record(log_path(directory), record)
    print(json.dumps({"decision": decision, "reason": reason[:MAX_REASON_CHARACTERS],
                      "context": context[:MAX_CONTEXT_CHARACTERS],
                      "warning": warning[:MAX_CONTEXT_CHARACTERS],
                      "record": record["request"]}))
    return 0 if decision in ("allow", "ask") else 2


def record_denial(directory: Path, request: dict, failure: str) -> int:
    """Record an integrity denial for a request the broker did not inspect."""
    tool = request.get("tool")
    label = tool if isinstance(tool, str) and tool else "session"
    return report_decision(directory, request_digest(request), label,
                           ("deny", failure, "", ""))


def record_request_failure(raw: bytes, error: Exception) -> int:
    """Record a deny for a request that failed before a decision.

    A failure to record still denies. The reason then states that the audit
    log holds no record of the denial.
    """
    reason = bounded_reason(str(error))
    try:
        directory = state_directory()
        ensure_state_directory(directory)
        return report_decision(directory, raw_digest(raw), REQUEST_LABEL,
                               ("deny", reason, "", ""))
    except (OSError, ValueError) as record_error:
        detail = bounded_reason(str(record_error))
        unrecorded = (f"{reason}. The audit log could not record this denial: "
                      f"{detail}")
        print(json.dumps({"decision": "deny",
                          "reason": unrecorded[:MAX_REASON_CHARACTERS]}))
        return 2


def decide_entry() -> int:
    """Answer one request from standard input and record every outcome."""
    raw = b""
    try:
        raw = read_raw_request()
        return decide_command(parse_request(raw))
    except DECISION_FAILURES as error:
        return record_request_failure(raw, error)


def count_records(path: Path) -> int:
    """Return the number of records in one log file."""
    if not path.is_file():
        return 0
    with open(path, "rb") as handle:
        return sum(1 for line in handle if line.strip())


def read_audit_status(directory: Path) -> dict:
    """Return the chain state and the record count of the log and its archives.

    The lock keeps a rotation from moving the log between two reads. No
    broker changes an archive, so the long archive reads need no lock.
    """
    if not directory.is_dir():
        return {"chain_failure": "", "archive_failure": "", "records": 0, "archives": 0}
    with state_lock(directory, DECISION_LOCK):
        chain_failure = verify_audit_chain(directory)
        records = count_records(log_path(directory))
        archives = [path for _number, path in list_archives(directory)]
    return {
        "chain_failure": chain_failure,
        "archive_failure": verify_archives(directory),
        "records": records + sum(count_records(path) for path in archives),
        "archives": len(archives),
    }


def status_command() -> int:
    """Report the pin, the audit log, and its archives."""
    directory = state_directory()
    pin = read_pin(directory)
    print(json.dumps({
        "state": str(directory),
        "pinned": bool(pin),
        "commit": pin.get("commit", ""),
        "pin_failure": verify_pin(directory),
        **read_audit_status(directory),
    }))
    return 0


def main() -> int:
    """Run one broker command."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("pin")
    commands.add_parser("decide")
    commands.add_parser("status")
    options = parser.parse_args()
    try:
        if options.command == "pin":
            return write_pin(state_directory())
        if options.command == "status":
            return status_command()
        return decide_entry()
    except DECISION_FAILURES as error:
        reason = " ".join(str(error).splitlines())
        print(json.dumps({"decision": "deny", "reason": reason[:MAX_REASON_CHARACTERS]}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
