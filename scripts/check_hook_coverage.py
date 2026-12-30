#!/usr/bin/env python3
"""Fail when a hook statement no test reaches is not a recorded one.

The gates run as subprocesses, so ordinary in-process coverage sees
almost none of their decision code and reports the opposite of the truth.
This runs the suite with tools/hook-trace on PYTHONPATH to trace
every interpreter, and compares what went unrun against a committed baseline.

The baseline is per function instead of per line, so an edit above a
function does not churn it. A function gaining unreached statements fails
the check, and so does a baseline that has gone stale: a gate nobody can
fail is the failure mode this whole check exists to avoid.

Regenerate with --write-baseline and commit the result.
"""
import argparse
import ast
import concurrent.futures
import ctypes
import functools
import io
import json
import os
import re
import signal
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from collections import deque
from dataclasses import dataclass
from threading import Lock

BASELINE = "hook-coverage-baseline.json"
TARGET = "hooks"
# Not tools/coverage: a "coverage/" line is one of the commonest
# .gitignore entries, and it excluded this file without warning from an
# adopting repository. The gate would then report every statement as
# unreached.
TRACER_DIR = os.path.join("tools", "hook-trace")
DEFAULT_WORKERS = 4
TEST_SHARD_TIMEOUT_SECONDS = 30
# A slow runner, such as a loaded Windows host, can push a healthy shard past
# the default limit. These variables let an adopter tune both values without
# editing this shared file, so shared digests stay equal across repositories.
WORKERS_VARIABLE = "AGENTS_TEST_WORKERS"
TIMEOUT_VARIABLE = "AGENTS_TEST_SHARD_TIMEOUT_SECONDS"
WORKER_RANGE = (1, 32)
TIMEOUT_RANGE = (1, 600)
# ASCII digits only. int() also accepts surrounding whitespace and non-ASCII
# digits, which would let a malformed value through.
LIMIT_PATTERN = re.compile(r"[0-9]{1,4}")
USAGE_ERROR_EXIT_CODE = 2
RESOURCE_SHARD_TIMEOUT_SECONDS = 180
PROGRESS_INTERVAL_SECONDS = 10
PROCESS_SHUTDOWN_TIMEOUT_SECONDS = 5
# The descendant walk stops at this depth, so a corrupt process table that
# forms a cycle or a deep chain cannot hold the runner.
MAX_DESCENDANT_DEPTH = 64
SURVIVOR_POLL_SECONDS = 0.05
PROC_DIRECTORY = "/proc"
# /proc/<pid>/stat field 22, starttime, sits at this index after the
# closing parenthesis. Field 3, the state, is index 0.
PROC_STARTTIME_INDEX = 22 - 3
# ps rows hold pid, ppid, stat, and the five lstart words.
PS_LSTART_INDEX = 3
PS_ROW_FIELDS = PS_LSTART_INDEX + 5
PS_LSTART_FORMAT = "%a %b %d %H:%M:%S %Y"
ZOMBIE_STATE = "Z"
FORCED_EXIT_CODE = 1
WINDOWS_PROCESS_TERMINATE = 0x0001
WINDOWS_PROCESS_SET_QUOTA = 0x0100
WINDOWS_SNAPSHOT_PROCESSES = 0x00000002
WINDOWS_MAX_PATH = 260
WINDOWS_PROCESS_QUERY_LIMITED = 0x1000
WINDOWS_PROCESS_TIME_COUNT = 4
SURVIVOR_REPORT = ("process %d did not exit after a forced kill. Stop it by "
                   "process ID before the next run.")
TRACE_RECORD_LENGTH = 2
FAILURE_OUTPUT_TAIL_CHARS = 2000
BASELINE_JSON_INDENT = 2
PRIORITY_TEST_SHARDS = (
    "test_enforce_git_identity.py::PreToolUseTest",
    "test_immutable_compliance.py::ImmutableComplianceScannerTest",
    "test_check_conflict_markers.py::CliExecutionTest",
    "test_check_conflict_markers.py::GitOptionSupportTest",
    "test_enforce_git_identity.py::CheckerContractTest",
    "test_enforce_git_identity.py::SessionStartTest",
    "test_block_destructive_bash.py::RepoExecutesOnReadTest",
    "test_enforce_branch_name.py::PreToolUseTest",
    "test_check_commit_message.py::MergeCommitTest",
    "test_enforce_git_identity.py::CommitRangeTest",
    "test_check_conflict_markers.py::SecurityHardeningTest",
    "test_check_conflict_markers.py::SparseCheckoutTest",
    "test_branch_review_regressions.py::BranchReviewTest",
    "test_check_changelog_daily_entries.py::ProcessTimezoneTest",
    "test_branch_validation_contexts.py::BranchContextTest",
    "test_branch_write_destinations.py::BranchWriteDestinationTest",
    "test_check_gate_adoption.py::PartialAdoptionTest",
    "test_gate_adoption_transaction.py::TransactionRegistrationTest",
    # Each broker pin archives, extracts, and precompiles a gate root copy.
    "test_pi_broker.py::BrokerStateTest",
    "test_pi_broker.py::ChangedGateTest",
    "test_pi_broker_hardening.py::AuditLockTest",
    "test_pi_adapter_gaps.py::BrokerSessionDirectoryTest",
    "test_pi_broker_snapshot.py::SnapshotTest",
    "test_pi_broker_snapshot.py::ConsentTest",
    "test_pi_broker_request_audit.py::ValidationFailureAuditTest",
    # These classes also copy a gate root and run a full pin. On a loaded
    # Windows runner FixtureModuleTest exceeded the default limit at 90
    # seconds while the other pin shards ran beside it.
    "test_pi_broker_fixture_modules.py::FixtureModuleTest",
    "test_pi_broker_snapshot_scope.py::SnapshotScopeTest",
    "test_pi_broker_path_rules.py::SnapshotCheckerTest",
    "test_pi_broker_manifest_rules.py::OptionalGatePathTest",
    # Each case runs a complete chain of real gate processes.
    "test_pi_client_gate.py::PiClientGateTest",
    # Each case builds fixture repositories and runs real commit hooks. A
    # Windows runner takes close to the default limit for this shard.
    "test_merge_checked.py::MergeCheckedTest",
    # Each case builds a fixture repository with several real Git commits. A
    # Windows runner took 30.3 seconds and exceeded the default limit.
    "test_plan_template_upgrade.py::PlanTemplateUpgradeTest",
)
RESOURCE_HEAVY_TEST_SHARDS = frozenset(PRIORITY_TEST_SHARDS)
# Shards listed here run alone, with no other shard active. The set ships empty.
# tests/test_shard_priority.py exercises the isolation path with a patched set.
EXCLUSIVE_TEST_SHARDS: frozenset[str] = frozenset()
PRIORITY_INDEX = {
    label: index for index, label in enumerate(PRIORITY_TEST_SHARDS)
}


@dataclass(frozen=True)
class TestShardResult:
    """Store one traced test class result."""

    name: str
    elapsed: float
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool


class ActiveProcessRegistry:
    """Track active shard processes for fail-fast process-tree termination."""

    def __init__(self) -> None:
        self.processes: dict[str, subprocess.Popen] = {}
        self.lock = Lock()

    def register_process(self, label: str, process: subprocess.Popen) -> None:
        """Register one active test process by shard label."""
        with self.lock:
            self.processes[label] = process

    def unregister_process(self, label: str) -> None:
        """Remove one completed test process."""
        with self.lock:
            self.processes.pop(label, None)

    def terminate_all_processes(self) -> None:
        """Terminate every active process tree from a stable snapshot."""
        with self.lock:
            active_processes = tuple(self.processes.values())
        for active_process in active_processes:
            if active_process.poll() is None:
                terminate_process_tree(active_process)


def is_docstring(node, parent) -> bool:
    """Return True if `node` is `parent`'s docstring and not code.

    A docstring compiles into __doc__ instead of executing, so it never
    appears in a trace count. Counting one as unreached measures the
    tracer, not the code.
    """
    return (bool(parent.body) and node is parent.body[0]
            and isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str))


def function_statements(path: str) -> dict:
    """Return {line: function name} for every real statement in a function."""
    with io.open(path, encoding="utf-8") as handle:
        tree = ast.parse(handle.read(), path)
    owned = {}
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for child in ast.walk(node):
            if not isinstance(child, ast.stmt) or child is node:
                continue
            if is_docstring(child, node):
                continue
            owned.setdefault(child.lineno, node.name)
    return owned


def traced_lines(out_dir: str) -> set:
    """Return every (path, line) any traced interpreter executed."""
    hit = set()
    for name in os.listdir(out_dir):
        with io.open(os.path.join(out_dir, name), encoding="utf-8") as handle:
            records = json.load(handle)
        if not isinstance(records, list):
            raise ValueError("trace file must contain a list")
        for record in records:
            valid = (isinstance(record, list) and len(record) == TRACE_RECORD_LENGTH
                     and isinstance(record[0], str)
                     and isinstance(record[1], int)
                     and not isinstance(record[1], bool))
            if not valid:
                raise ValueError("trace file contains an invalid line record")
            hit.add((record[0], record[1]))
    return hit


def unreached_counts(root: str, hit: set) -> dict:
    """Return {"file.py::function": unreached statement count}."""
    counts = {}
    target = os.path.join(root, TARGET)
    for name in sorted(os.listdir(target)):
        if not name.endswith(".py"):
            continue
        path = os.path.join(target, name)
        resolved_path = os.path.abspath(path)
        owned = function_statements(path)
        for line, function in owned.items():
            if (resolved_path, line) in hit:
                continue
            key = "%s::%s" % (name, function)
            counts[key] = counts.get(key, 0) + 1
    return counts


def iterate_tests(suite: unittest.TestSuite):
    """Yield every test case in a nested suite in discovery order."""
    stack = [suite]
    while stack:
        item = stack.pop()
        if isinstance(item, unittest.TestSuite):
            stack.extend(reversed(list(item)))
            continue
        yield item


def discover_tests(root: str) -> unittest.TestSuite:
    """Return the discovered test suite below root/tests."""
    tests = os.path.join(root, "tests")
    resolved_root = os.path.abspath(root)
    if resolved_root not in sys.path:
        sys.path.insert(0, resolved_root)
    remove_stale_test_modules(tests)
    return unittest.TestLoader().discover(tests, pattern="test_*.py")


def shards_from_suite(suite: unittest.TestSuite) -> list[tuple[str, str]]:
    """Return sorted (display label, import name) pairs, one per test class."""
    shards = {}
    for test in iterate_tests(suite):
        test_class = test.__class__
        import_name = "%s.%s" % (
            test_class.__module__, test_class.__qualname__)
        module_path = test_class.__module__.replace(".", "/") + ".py"
        shards[import_name] = "%s::%s" % (
            module_path, test_class.__qualname__)
    return sorted((label, name) for name, label in shards.items())


def discover_test_shards(root: str) -> list[tuple[str, str]]:
    """Return display labels and import names for discovered test classes."""
    return shards_from_suite(discover_tests(root))


def remove_stale_test_modules(tests_directory: str) -> None:
    """Remove temporary test modules imported from a previous test root."""
    resolved_tests_directory = os.path.realpath(tests_directory)
    for module_name, module in tuple(sys.modules.items()):
        module_path = getattr(module, "__file__", "")
        if not module_name.startswith("test_") or not module_path:
            continue
        resolved_module_path = os.path.realpath(module_path)
        if not resolved_module_path.startswith(resolved_tests_directory + os.sep):
            sys.modules.pop(module_name, None)


def prioritize_test_shards(
        test_shards: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Return measured slow shards first and all other shards lexically."""
    ordinary_priority = len(PRIORITY_TEST_SHARDS)
    decorated_shards = [
        (
            shard_priority(label, ordinary_priority),
            label,
            import_name,
        )
        for label, import_name in test_shards
    ]
    decorated_shards.sort()
    return [
        (label, import_name)
        for _priority, label, import_name in decorated_shards
    ]


def normalize_shard_label(label: str) -> str:
    """Return the label without an optional tests/ path prefix."""
    return label.removeprefix("tests/")


def matching_shard_label(label: str, listed_labels) -> str:
    """Return the listed class label that a class or method label names, or ""."""
    normalized = normalize_shard_label(label)
    if normalized in listed_labels:
        return normalized
    class_label = normalized.rpartition(".")[0]
    while class_label:
        if class_label in listed_labels:
            return class_label
        class_label = class_label.rpartition(".")[0]
    return ""


def shard_priority(label: str, ordinary_priority: int) -> int:
    """Return the configured priority for one class or method label."""
    listed = matching_shard_label(label, PRIORITY_INDEX)
    return PRIORITY_INDEX[listed] if listed else ordinary_priority


def is_resource_heavy(label: str) -> bool:
    """Return whether a class or method label receives the resource timeout."""
    return bool(matching_shard_label(label, RESOURCE_HEAVY_TEST_SHARDS))


def is_exclusive_shard(label: str) -> bool:
    """Return whether a class or method label requires isolated execution."""
    return bool(matching_shard_label(label, EXCLUSIVE_TEST_SHARDS))


@dataclass(frozen=True)
class ProcessRecord:
    """One process table row: parent ID, zombie state, and start stamp.

    Linux rows carry the /proc starttime in clock ticks. macOS rows carry
    the ps lstart second. Windows rows carry the creation time or None
    when unreadable. A reused process ID gets a new stamp, so the survivor
    check never kills an unrelated process.
    """

    parent: int
    zombie: bool
    started: int | None


class WindowsProcessEntry(ctypes.Structure):
    """The PROCESSENTRY32W layout that the Toolhelp snapshot fills."""

    _fields_ = [
        ("dwSize", ctypes.c_ulong), ("cntUsage", ctypes.c_ulong),
        ("th32ProcessID", ctypes.c_ulong), ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", ctypes.c_ulong), ("cntThreads", ctypes.c_ulong),
        ("th32ParentProcessID", ctypes.c_ulong), ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", ctypes.c_ulong), ("szExeFile", ctypes.c_wchar * WINDOWS_MAX_PATH),
    ]


WINDOWS_INVALID_HANDLE = ctypes.c_void_p(-1).value
_windows_jobs: dict[int, int] = {}
_windows_jobs_lock = Lock()


@functools.cache
def windows_kernel32():
    """Return kernel32 with the handle-sized signatures the helpers need."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = ctypes.c_void_p
    entry = ctypes.POINTER(WindowsProcessEntry)
    stamp = ctypes.POINTER(ctypes.c_ulonglong)
    signatures = {
        "CreateJobObjectW": (handle, (handle, ctypes.c_wchar_p)),
        "OpenProcess": (handle, (ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong)),
        "AssignProcessToJobObject": (ctypes.c_int, (handle, handle)),
        "TerminateJobObject": (ctypes.c_int, (handle, ctypes.c_uint)),
        "TerminateProcess": (ctypes.c_int, (handle, ctypes.c_uint)),
        "CloseHandle": (ctypes.c_int, (handle,)),
        "CreateToolhelp32Snapshot": (handle, (ctypes.c_ulong, ctypes.c_ulong)),
        "Process32FirstW": (ctypes.c_int, (handle, entry)),
        "Process32NextW": (ctypes.c_int, (handle, entry)),
        "GetProcessTimes": (ctypes.c_int, (handle, stamp, stamp, stamp, stamp)),
    }
    for name, (result_type, argument_types) in signatures.items():
        function = getattr(kernel32, name)
        function.restype = result_type
        function.argtypes = argument_types
    return kernel32


def report_process_problem(message: str) -> None:
    """Print one process cleanup problem to stderr."""
    print("hook coverage: %s" % message, file=sys.stderr, flush=True)


def windows_start_time(kernel32, pid: int) -> int | None:
    """Return a Windows process creation time, or None when unreadable."""
    handle = kernel32.OpenProcess(WINDOWS_PROCESS_QUERY_LIMITED, False, pid)
    if not handle:
        return None
    times = [ctypes.c_ulonglong() for _ in range(WINDOWS_PROCESS_TIME_COUNT)]
    try:
        read = kernel32.GetProcessTimes(handle, *(ctypes.byref(item) for item in times))
    finally:
        kernel32.CloseHandle(handle)
    return times[0].value if read else None


def read_windows_process_table() -> dict:
    """Return every Windows process from one Toolhelp snapshot."""
    kernel32 = windows_kernel32()
    snapshot = kernel32.CreateToolhelp32Snapshot(WINDOWS_SNAPSHOT_PROCESSES, 0)
    if snapshot in (None, WINDOWS_INVALID_HANDLE):
        report_process_problem("could not snapshot processes (error %d). Descendants "
                               "go unchecked." % ctypes.get_last_error())
        return {}
    rows = {}
    entry = WindowsProcessEntry()
    entry.dwSize = ctypes.sizeof(WindowsProcessEntry)
    try:
        more = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            rows[entry.th32ProcessID] = entry.th32ParentProcessID
            more = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snapshot)
    return {pid: ProcessRecord(parent, False, windows_start_time(kernel32, pid))
            for pid, parent in rows.items()}


def read_proc_record(directory: str) -> ProcessRecord | None:
    """Return one /proc row, or None for a process gone since the listing."""
    try:
        with open(os.path.join(directory, "stat"), encoding="utf-8",
                  errors="replace") as handle:
            text = handle.read()
    except OSError:
        # The process exited between the directory listing and this read.
        return None
    # The command name sits in parentheses and can hold spaces or ")".
    fields = text.rpartition(")")[2].split()
    if (len(fields) <= PROC_STARTTIME_INDEX or not fields[1].isdigit()
            or not fields[PROC_STARTTIME_INDEX].isdigit()):
        return None
    return ProcessRecord(int(fields[1]), fields[0] == ZOMBIE_STATE,
                         int(fields[PROC_STARTTIME_INDEX]))


def read_proc_process_table() -> dict:
    """Return every Linux process from /proc."""
    table = {}
    with os.scandir(PROC_DIRECTORY) as entries:
        for entry in entries:
            record = read_proc_record(entry.path) if entry.name.isdigit() else None
            if record is not None:
                table[int(entry.name)] = record
    return table


def read_ps_process_table() -> dict:
    """Return every POSIX process from one ps listing, as macOS has no /proc."""
    try:
        completed = subprocess.run(
            ["ps", "-A", "-o", "pid=", "-o", "ppid=", "-o", "stat=", "-o", "lstart="],
            stdin=subprocess.DEVNULL, capture_output=True, text=True,
            env={**os.environ, "LC_ALL": "C"},
            timeout=PROCESS_SHUTDOWN_TIMEOUT_SECONDS, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        report_process_problem("could not list processes (%s). Descendants go "
                               "unchecked." % " ".join(str(error).split()))
        return {}
    table = {}
    for line in completed.stdout.splitlines():
        record = parse_ps_row(line.split())
        if record is not None:
            table[record[0]] = record[1]
    return table


def parse_ps_row(fields: list) -> tuple | None:
    """Return (pid, record) for one ps row, or None for a malformed row.

    The lstart column holds five words in the C locale, such as
    `Mon Dec 14 23:41:27 2026`. Its epoch second is the start stamp.
    """
    if len(fields) != PS_ROW_FIELDS or not fields[0].isdigit() or not fields[1].isdigit():
        return None
    try:
        started = int(time.mktime(time.strptime(" ".join(fields[PS_LSTART_INDEX:]),
                                                PS_LSTART_FORMAT)))
    except (ValueError, OverflowError):
        return None
    return int(fields[0]), ProcessRecord(int(fields[1]), fields[2].startswith(ZOMBIE_STATE),
                                         started)


def read_process_table() -> dict:
    """Return the current process table for this platform."""
    if os.name == "nt":
        return read_windows_process_table()
    if os.path.isdir(PROC_DIRECTORY):
        return read_proc_process_table()
    return read_ps_process_table()


def started_after(child: ProcessRecord, parent: ProcessRecord | None) -> bool:
    """Return whether a child row can descend from its listed parent.

    Windows keeps a dead parent's ID in the child row. A later process can
    reuse that ID. A child older than its listed parent therefore belongs
    to another process tree.
    """
    if parent is None or child.started is None or parent.started is None:
        return False
    return child.started >= parent.started


def next_generation(frontier: list, children: dict, table: dict, visited: set) -> list:
    """Return the unvisited children of one generation of processes."""
    generation = []
    for parent in frontier:
        for child in children.get(parent, ()):
            if child in visited or not started_after(table[child], table.get(parent)):
                continue
            visited.add(child)
            generation.append(child)
    return generation


def descendant_pids(root_pid: int, table: dict) -> dict:
    """Return {pid: start stamp} for every recorded descendant of one process."""
    children = {}
    for pid, record in table.items():
        children.setdefault(record.parent, []).append(pid)
    found = {}
    visited = {root_pid}
    frontier = [root_pid]
    for _depth in range(MAX_DESCENDANT_DEPTH):
        frontier = next_generation(frontier, children, table, visited)
        if not frontier:
            break
        found.update((pid, table[pid].started) for pid in frontier)
    return found


def surviving_pids(descendants: dict) -> list:
    """Return recorded descendants that still run under their recorded start stamp."""
    table = read_process_table()
    return [pid for pid, started in descendants.items()
            if pid in table and not table[pid].zombie and table[pid].started == started]


def force_kill_pid(pid: int) -> None:
    """Send one forced kill to a process by its ID."""
    if os.name == "nt":
        kernel32 = windows_kernel32()
        handle = kernel32.OpenProcess(WINDOWS_PROCESS_TERMINATE, False, pid)
        if handle:
            kernel32.TerminateProcess(handle, FORCED_EXIT_CODE)
            kernel32.CloseHandle(handle)
        return
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        return
    except PermissionError as error:
        report_process_problem("could not kill process %d (%s)" % (pid, error))


def stop_surviving_descendants(descendants: dict) -> None:
    """Kill each recorded descendant that outlived the stop and report survivors."""
    if not descendants:
        return
    survivors = surviving_pids(descendants)
    for pid in survivors:
        force_kill_pid(pid)
    deadline = time.monotonic() + PROCESS_SHUTDOWN_TIMEOUT_SECONDS
    while survivors and time.monotonic() < deadline:
        time.sleep(SURVIVOR_POLL_SECONDS)
        survivors = surviving_pids({pid: descendants[pid] for pid in survivors})
    for pid in survivors:
        report_process_problem(SURVIVOR_REPORT % pid)


def attach_windows_job(process: subprocess.Popen) -> None:
    """Place a new Windows shard in its own Job Object.

    Every process the shard starts later joins the same job. One
    TerminateJobObject call then stops the whole tree. A failed attach keeps
    taskkill and the descendant snapshot as the stop route.
    """
    kernel32 = windows_kernel32()
    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        report_process_problem("could not create a job for process %d (error %d)"
                               % (process.pid, ctypes.get_last_error()))
        return
    access = WINDOWS_PROCESS_SET_QUOTA | WINDOWS_PROCESS_TERMINATE
    handle = kernel32.OpenProcess(access, False, process.pid)
    assigned = bool(handle) and bool(kernel32.AssignProcessToJobObject(job, handle))
    error = ctypes.get_last_error()
    if handle:
        kernel32.CloseHandle(handle)
    if not assigned:
        kernel32.CloseHandle(job)
        report_process_problem("could not place process %d in a job (error %d)"
                               % (process.pid, error))
        return
    with _windows_jobs_lock:
        _windows_jobs[process.pid] = job


def terminate_windows_job(process: subprocess.Popen) -> bool:
    """Stop every process in the shard's job. Return False with no job."""
    with _windows_jobs_lock:
        job = _windows_jobs.get(process.pid)
    if job is None:
        return False
    return bool(windows_kernel32().TerminateJobObject(job, FORCED_EXIT_CODE))


def release_windows_job(process: subprocess.Popen) -> None:
    """Close the shard's job handle once the shard has ended."""
    with _windows_jobs_lock:
        job = _windows_jobs.pop(process.pid, None)
    if job is not None:
        windows_kernel32().CloseHandle(job)


def terminate_windows_process_tree(process: subprocess.Popen) -> None:
    """Stop a Windows process tree through its job, then taskkill, then kill."""
    if terminate_windows_job(process):
        return
    try:
        completed = subprocess.run(
            ["taskkill", "/PID", str(process.pid), "/T", "/F"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=PROCESS_SHUTDOWN_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        cause = " ".join(str(error).split())
    else:
        if completed.returncode == 0:
            return
        cause = "exit code %d" % completed.returncode
    # taskkill also fails for a process that exited after the timeout fired.
    # That race leaves nothing to stop, so it prints no report.
    if process.poll() is not None:
        return
    print("hook coverage: taskkill could not stop process %d (%s). Stopping "
          "the shard process alone. The descendant check follows."
          % (process.pid, cause), file=sys.stderr, flush=True)
    process.kill()


def signal_process_group(process: subprocess.Popen, signal_number: int) -> None:
    """Signal the shard's process group, or the shard process alone on failure.

    A group can be gone already. macOS also refuses killpg with EPERM on a
    group that holds only an unreaped zombie. Either way the shard process
    still gets a kill.
    """
    try:
        os.killpg(process.pid, signal_number)
    except (ProcessLookupError, PermissionError) as error:
        print("hook coverage: could not signal process group %d (%s). "
              "Stopping the shard process alone." % (process.pid, error),
              file=sys.stderr, flush=True)
        if process.poll() is None:
            process.kill()


def terminate_process_tree(process: subprocess.Popen) -> None:
    """Stop a timed-out test process and all descendants.

    The descendant record comes first. A failed group stop or taskkill
    leaves the descendants running, and the record then names each one.
    """
    descendants = descendant_pids(process.pid, read_process_table())
    if os.name == "nt":
        terminate_windows_process_tree(process)
    else:
        signal_process_group(process, signal.SIGTERM)
    try:
        process.wait(timeout=PROCESS_SHUTDOWN_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        if os.name == "nt":
            process.kill()
        else:
            signal_process_group(process, signal.SIGKILL)
        try:
            process.wait(timeout=PROCESS_SHUTDOWN_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            report_process_problem(SURVIVOR_REPORT % process.pid)
    stop_surviving_descendants(descendants)


def run_test_shard(
    root: str,
    environment: dict,
    label: str,
    import_name: str,
    timeout: float,
    process_registry: ActiveProcessRegistry | None = None,
) -> TestShardResult:
    """Run one test class with a timeout and return its captured result."""
    print("hook coverage: started %s" % label, file=sys.stderr, flush=True)
    started = time.monotonic()
    process = start_shard_process(root, environment, import_name)
    if process_registry is not None:
        process_registry.register_process(label, process)
    try:
        stdout, stderr, timed_out = collect_shard_output(process, timeout)
    finally:
        if process_registry is not None:
            process_registry.unregister_process(label)
        release_windows_job(process)
    elapsed = time.monotonic() - started
    return TestShardResult(
        label, elapsed, process.returncode, stdout, stderr, timed_out)


def start_shard_process(root: str, environment: dict, import_name: str) -> subprocess.Popen:
    """Start one test class in its own process group with captured output.

    On Windows the shard also joins its own Job Object. The interpreter
    imports unittest before any test starts a child, so each child joins.
    """
    creationflags = 0
    if os.name == "nt":
        creationflags = subprocess.CREATE_NEW_PROCESS_GROUP
    process = subprocess.Popen(
        [sys.executable, "-m", "unittest", import_name],
        cwd=root, env=environment, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
        start_new_session=os.name != "nt", creationflags=creationflags)
    if os.name == "nt":
        attach_windows_job(process)
    return process


def collect_shard_output(process: subprocess.Popen, timeout: float) -> tuple:
    """Return (stdout, stderr, timed out) and stop the tree after a timeout."""
    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        terminate_process_tree(process)
    else:
        return stdout, stderr, False
    try:
        stdout, stderr = process.communicate(timeout=PROCESS_SHUTDOWN_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        stdout, stderr = "", "process shutdown timed out waiting for pipes"
    return stdout, stderr, True


def result_problem(result: TestShardResult, timeout: float) -> str:
    """Return an actionable problem for a failed worker."""
    if result.timed_out:
        return "%s timed out after %.1f seconds" % (result.name, timeout)
    output = result.stderr or result.stdout
    return "%s failed with exit code %d:\n%s" % (
        result.name, result.returncode, output[-FAILURE_OUTPUT_TAIL_CHARS:])


def record_result(result: TestShardResult, timeout: float) -> str:
    """Report one completed shard and return its actionable problem."""
    status = "passed"
    problem = ""
    if result.timed_out:
        status = "timed out"
        problem = result_problem(result, timeout)
    elif result.returncode != 0:
        status = "failed"
        problem = result_problem(result, timeout)
    print("hook coverage: %s %s (%.1fs)"
          % (status, result.name, result.elapsed),
          file=sys.stderr, flush=True)
    return problem


def submit_available_shards(
    executor: concurrent.futures.ThreadPoolExecutor,
    active_futures: dict,
    ordinary_shards: deque,
    exclusive_shards: deque,
    worker_count: int,
    shard_arguments: tuple,
) -> None:
    """Fill workers while keeping exclusive work isolated."""
    root, environment, default_timeout, process_registry = shard_arguments
    exclusive_is_active = any(
        exclusive for _label, _import_name, exclusive, _timeout in active_futures.values())
    if exclusive_is_active:
        return
    while len(active_futures) < worker_count:
        is_exclusive = False
        if exclusive_shards and not active_futures:
            label, import_name = exclusive_shards.popleft()
            is_exclusive = True
        elif ordinary_shards:
            label, import_name = ordinary_shards.popleft()
        else:
            return
        shard_timeout = default_timeout
        if is_resource_heavy(label):
            shard_timeout = max(shard_timeout, RESOURCE_SHARD_TIMEOUT_SECONDS)
        future = executor.submit(
            run_test_shard,
            root,
            environment,
            label,
            import_name,
            shard_timeout,
            process_registry,
        )
        active_futures[future] = (
            label, import_name, is_exclusive, shard_timeout)
        if is_exclusive:
            return


def collect_completed_results(
    completed_futures: set,
    active_futures: dict,
    timings: list | None = None,
) -> str:
    """Record completed futures and return the first actionable failure.

    Each shard that reports a result appends (label, elapsed seconds) to
    `timings` when the caller passes a list.
    """
    for completed_future in completed_futures:
        details = active_futures.pop(completed_future)
        label, _import_name, _is_exclusive, shard_timeout = details
        try:
            shard_result = completed_future.result()
        # A worker thread can raise any type, such as OSError from Popen or
        # MemoryError. Each one becomes a reported shard failure.
        except Exception as error:
            return f"{label} worker failed before reporting a result: {error}"
        if timings is not None:
            timings.append((label, shard_result.elapsed))
        problem = record_result(shard_result, shard_timeout)
        if problem:
            return problem
    return ""


def run_test_shards(root: str, environment: dict,
                    workers: int = DEFAULT_WORKERS,
                    timeout: float = TEST_SHARD_TIMEOUT_SECONDS,
                    test_shards: list[tuple[str, str]] | None = None,
                    timings: list | None = None) -> list[str]:
    """Run traced test classes concurrently and return worker problems.

    A `timings` list receives (label, elapsed seconds) for every shard that
    reports a result.
    """
    test_shards = _validated_test_shards(root, workers, timeout, test_shards)
    exclusive_shards = deque(
        shard for shard in test_shards
        if is_exclusive_shard(shard[0]))
    ordinary_shards = deque(
        shard for shard in test_shards
        if not is_exclusive_shard(shard[0]))
    worker_count = min(workers, len(test_shards))
    print("hook coverage: starting %d test shards with %d workers"
          % (len(test_shards), worker_count), file=sys.stderr, flush=True)
    shard_arguments = (root, _coverage_environment(root, environment), timeout,
                       ActiveProcessRegistry())
    executor = concurrent.futures.ThreadPoolExecutor(worker_count)
    try:
        return _drive_test_shards(
            executor, ordinary_shards, exclusive_shards, worker_count,
            shard_arguments, timings)
    finally:
        # Every result is collected before this point. Waiting here would let one stuck
        # worker thread hang the run after its process was terminated.
        executor.shutdown(wait=False, cancel_futures=True)


def _validated_test_shards(root: str, workers: int, timeout: float,
                           test_shards: list[tuple[str, str]] | None) -> list:
    """Return prioritized shards after the worker and timeout bounds pass."""
    if workers <= 0:
        raise ValueError("coverage workers must be positive")
    if timeout <= 0:
        raise ValueError("coverage timeout must be positive")
    if test_shards is None:
        test_shards = discover_test_shards(root)
    test_shards = prioritize_test_shards(test_shards)
    if not test_shards:
        raise ValueError("coverage test discovery returned no shards")
    return test_shards


def _coverage_environment(root: str, environment: dict) -> dict:
    """Return a copy of `environment` with the test directory on PYTHONPATH."""
    environment = dict(environment)
    test_path = os.path.join(root, "tests")
    environment["PYTHONPATH"] = os.pathsep.join(filter(None, (
        environment.get("PYTHONPATH", ""), test_path)))
    return environment


def _drive_test_shards(executor: concurrent.futures.Executor,
                       ordinary_shards: deque, exclusive_shards: deque,
                       worker_count: int, shard_arguments: tuple,
                       timings: list | None = None) -> list[str]:
    """Submit and collect shards until all finish or one reports a problem."""
    process_registry = shard_arguments[-1]
    active_futures = {}
    submit_available_shards(
        executor, active_futures, ordinary_shards,
        exclusive_shards, worker_count, shard_arguments)
    while active_futures:
        completed_futures, _pending_futures = concurrent.futures.wait(
            set(active_futures), timeout=PROGRESS_INTERVAL_SECONDS,
            return_when=concurrent.futures.FIRST_COMPLETED)
        if not completed_futures:
            remaining_count = (len(active_futures) + len(ordinary_shards)
                               + len(exclusive_shards))
            print("hook coverage: %d test shards remain" % remaining_count,
                  file=sys.stderr, flush=True)
            continue
        problem = collect_completed_results(completed_futures, active_futures, timings)
        if problem:
            process_registry.terminate_all_processes()
            for active_future in active_futures:
                active_future.cancel()
            return [problem]
        submit_available_shards(
            executor, active_futures, ordinary_shards,
            exclusive_shards, worker_count, shard_arguments)
    return []


class ShardLimitError(ValueError):
    """A shard limit variable holds a value outside its documented range."""


def _read_limit(environment: dict, name: str, default: int, bounds: tuple) -> int:
    """Return one limit from `environment`, or `default` when the variable is unset."""
    raw = environment.get(name)
    if raw is None:
        return default
    lower, upper = bounds
    # The message omits the value. An unchecked value could carry a line break
    # that forges a log line.
    if not LIMIT_PATTERN.fullmatch(raw) or not lower <= int(raw) <= upper:
        raise ShardLimitError(
            f"{name} must be a whole number from {lower} to {upper}. "
            f"Set it inside that range or unset it to use the default")
    return int(raw)


def read_test_limits(environment: dict) -> tuple:
    """Return (worker count, shard timeout seconds) from the environment."""
    workers = _read_limit(environment, WORKERS_VARIABLE, DEFAULT_WORKERS, WORKER_RANGE)
    timeout = _read_limit(environment, TIMEOUT_VARIABLE, TEST_SHARD_TIMEOUT_SECONDS,
                          TIMEOUT_RANGE)
    return workers, timeout


def measure(root: str, workers: int | None = None,
            timeout: float | None = None) -> dict:
    """Run the suite under the tracer and return the unreached counts.

    A missing worker count or timeout comes from the environment limits.
    """
    if workers is None or timeout is None:
        environment_workers, environment_timeout = read_test_limits(os.environ)
        workers = environment_workers if workers is None else workers
        timeout = environment_timeout if timeout is None else timeout
    out_dir = tempfile.mkdtemp(prefix="hook-coverage-")
    try:
        environment = dict(os.environ)
        environment["PYTHONPATH"] = os.path.join(root, TRACER_DIR)
        environment["HOOK_COVERAGE_TARGET"] = os.path.join(root, TARGET)
        environment["HOOK_COVERAGE_OUT"] = out_dir
        problems = run_test_shards(root, environment, workers=workers, timeout=timeout)
        if problems:
            print("the suite failed under tracing, so coverage says nothing:",
                  file=sys.stderr)
            for problem in problems:
                print(problem, file=sys.stderr)
            raise SystemExit(1)
        return unreached_counts(root, traced_lines(out_dir))
    finally:
        shutil.rmtree(out_dir, ignore_errors=True)


def compare(actual: dict, recorded: dict) -> list:
    """Return one line per disagreement between the run and the baseline."""
    problems = []
    for key in sorted(set(actual) | set(recorded)):
        now = actual.get(key, 0)
        was = recorded.get(key, 0)
        if now > was:
            problems.append(
                "%s: %d unreached statements, %d recorded. New code no test "
                "reaches." % (key, now, was))
        elif now < was:
            problems.append(
                "%s: %d unreached statements, %d recorded. The baseline is "
                "stale." % (key, now, was))
    return problems


def read_baseline(root: str) -> dict:
    """Return the committed baseline, or an empty mapping when absent."""
    path = os.path.join(root, BASELINE)
    if not os.path.isfile(path):
        return {}
    with io.open(path, encoding="utf-8") as handle:
        data = json.load(handle)
    unreached = data.get("unreached", {}) if isinstance(data, dict) else None
    if not isinstance(unreached, dict):
        raise ValueError("%s must hold a JSON object whose \"unreached\" entry "
                         "is a JSON object" % BASELINE)
    return unreached


def write_baseline(root: str, counts: dict) -> int:
    """Record `counts` as the baseline and return an exit code.

    Refuses to run as root. Permission-dependent branches do not fire for
    root. Root reads a mode 000 file without error. A baseline written here
    records fewer unreached statements than CI finds and fails the check
    it was written to satisfy. Two OSError branches in require_consent.py
    behave exactly this way.
    """
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        print("refusing to write a baseline as root: a mode 000 file is "
              "readable for root, so the permission-dependent branches this "
              "records would not fire, and the result would not match CI. "
              "Run this as an ordinary user.", file=sys.stderr)
        return 1
    body = {
        "note": ("Statements in hooks/ that the suite, subprocesses included, "
                 "does not run, counted per function. Regenerate with "
                 "scripts/check_hook_coverage.py --write-baseline. Every entry "
                 "needs a reason in docs/gate-threat-model.md; an entry nobody "
                 "can explain is untested code, not a recorded limit."),
        "unreached": dict(sorted(counts.items())),
    }
    path = os.path.join(root, BASELINE)
    with io.open(path, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(body, indent=BASELINE_JSON_INDENT) + "\n")
    print("recorded %d functions with unreached statements in %s"
          % (len(counts), BASELINE))
    return 0


def parse_arguments(argv: list) -> argparse.Namespace:
    """Parse the optional --write-baseline flag. Unknown flags exit 2."""
    parser = argparse.ArgumentParser(
        prog="check_hook_coverage.py", allow_abbrev=False,
        description="Compare hook statement coverage with the baseline.")
    parser.add_argument("--write-baseline", action="store_true",
                        help="record the measured counts as the baseline")
    return parser.parse_args(argv)


def main(argv: list) -> int:
    """Measure, then either record the result or check it. Return an exit code."""
    arguments = parse_arguments(argv)
    # Validate before any shard starts. measure() rereads the same values.
    try:
        read_test_limits(os.environ)
    except ShardLimitError as error:
        print(f"error: {error}", file=sys.stderr)
        return USAGE_ERROR_EXIT_CODE
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    actual = measure(root)
    if arguments.write_baseline:
        return write_baseline(root, actual)
    try:
        recorded = read_baseline(root)
    except ValueError as error:
        print("error: %s. Recovery: restore %s from the base branch, then "
              "rerun this check." % (error, BASELINE), file=sys.stderr)
        return 1
    problems = compare(actual, recorded)
    if not problems:
        print("hook coverage matches %s (%d functions recorded)"
              % (BASELINE, len(actual)))
        return 0
    for line in problems:
        print(line, file=sys.stderr)
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        print("Running as root. A mode 000 file is readable for root, so the "
              "permission-dependent branches read as unreached here and do "
              "not in CI, which is where this baseline was measured. Compare "
              "as an ordinary user before believing this.", file=sys.stderr)
    print("Add a test, or record the limit: run "
          "scripts/check_hook_coverage.py --write-baseline and say in "
          "docs/gate-threat-model.md why the statement is unreachable.",
          file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
