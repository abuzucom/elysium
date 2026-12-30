#!/usr/bin/env python3
"""Run every unittest class concurrently with bounded subprocesses."""
import collections
import os
import sys
import time
import unittest

try:
    from scripts import check_hook_coverage as shard_runner
except ImportError:
    import check_hook_coverage as shard_runner

DIAGNOSTIC_LIMIT = 4000
USAGE_ERROR_EXIT_CODE = 2
# The summary lists this many of the slowest shards. Fixture work in a few
# heavy classes sets most of the suite time.
TIMING_SUMMARY_LIMIT = 25
TIMING_SUMMARY_PREFIX = "timing summary:"


def _suite_ids(suite: unittest.TestSuite) -> collections.Counter:
    """Return every test ID in a nested suite."""
    return collections.Counter(test.id() for test in shard_runner.iterate_tests(suite))


def _discovered_tests(
        root: str) -> tuple[collections.Counter, list[tuple[str, str]]]:
    """Return test IDs and class shards from one discovery pass."""
    suite = shard_runner.discover_tests(root)
    return _suite_ids(suite), shard_runner.shards_from_suite(suite)


def _sharded_ids(shards: list[tuple[str, str]]) -> collections.Counter:
    """Return test IDs loaded through every class shard."""
    loader = unittest.TestLoader()
    identifiers = collections.Counter()
    for _, import_name in shards:
        identifiers.update(_suite_ids(loader.loadTestsFromName(import_name)))
    return identifiers


def _test_module_names(root: str) -> set[str]:
    """Return import names that test discovery can load below root."""
    tests = os.path.join(root, "tests")
    names = set()
    for directory, _, files in os.walk(tests):
        relative = os.path.relpath(directory, tests)
        package = [] if relative == "." else relative.split(os.sep)
        for filename in files:
            if filename.startswith("test_") and filename.endswith(".py"):
                stem = filename.removesuffix(".py")
                names.add(".".join(package + [stem]))
                names.add(".".join(["tests"] + package + [stem]))
    return names


def validated_test_shards(root: str) -> list[tuple[str, str]]:
    """Return shards only when sharding preserves exact discovery."""
    module_names = _test_module_names(root)
    saved_modules = {
        name: sys.modules.pop(name)
        for name in module_names
        if name in sys.modules
    }
    original_path = list(sys.path)
    try:
        expected, shards = _discovered_tests(root)
        actual = _sharded_ids(shards)
        if not expected or actual != expected:
            raise RuntimeError("class sharding changed the discovered test set")
        return shards
    finally:
        sys.path[:] = original_path
        for name in module_names:
            sys.modules.pop(name, None)
        sys.modules.update(saved_modules)


def _safe_diagnostic(problem: str) -> str:
    """Return bounded escaped test output."""
    rendered = ascii(problem[-DIAGNOSTIC_LIMIT:])
    return rendered[:DIAGNOSTIC_LIMIT]


def format_timing_summary(timings: list[tuple[str, float]], wall_seconds: float,
                          limit: int = TIMING_SUMMARY_LIMIT) -> list[str]:
    """Return summary lines for shard times, slowest shard first.

    Measured shards are the shards that reported a result. Shard wall
    seconds cover the shard run and exclude discovery. Average busy workers
    divides the shard seconds by the shard wall seconds. A run with no
    measured wall time omits that figure.
    """
    worker_seconds = sum(elapsed for _label, elapsed in timings)
    header = (f"{TIMING_SUMMARY_PREFIX} {len(timings)} measured shards, "
              f"{worker_seconds:.1f} worker-seconds, "
              f"{wall_seconds:.1f} shard wall seconds")
    if wall_seconds > 0:
        header += f", {worker_seconds / wall_seconds:.2f} average busy workers"
    slowest = sorted(timings, key=lambda timing: (-timing[1], timing[0]))[:limit]
    return [header] + [f"{TIMING_SUMMARY_PREFIX} {elapsed:.1f}s {label}"
                       for label, elapsed in slowest]


def run_suite(root: str, *, workers: int, timeout: float,
              timings: list | None = None) -> int:
    """Run validated class shards and return a process exit code.

    The run prints a timing summary once the shards stop. A `timings` list
    also receives (label, elapsed seconds) for every shard that reports a
    result.
    """
    collected = [] if timings is None else timings
    try:
        shards = validated_test_shards(root)
        started = time.monotonic()
        problems = shard_runner.run_test_shards(
            root,
            dict(os.environ),
            workers=workers,
            timeout=timeout,
            test_shards=shards,
            timings=collected,
        )
        shard_seconds = time.monotonic() - started
    except (ImportError, OSError, RuntimeError, ValueError) as error:
        diagnostic = _safe_diagnostic(f"{type(error).__name__}: {error}")
        print(diagnostic, file=sys.stderr, flush=True)
        print(
            "error: test discovery failed; repair the suite and retry",
            file=sys.stderr,
            flush=True,
        )
        return 1
    for line in format_timing_summary(collected, shard_seconds):
        print(line, flush=True)
    if not problems:
        print("all test shards passed", flush=True)
        return 0
    for problem in problems:
        print(_safe_diagnostic(problem), file=sys.stderr, flush=True)
    print(
        "error: test shards failed; fix the reported tests and retry",
        file=sys.stderr,
        flush=True,
    )
    return 1


def main(argv: list[str]) -> int:
    """Run the repository suite with project defaults."""
    if argv:
        print(
            "error: run_tests.py accepts no arguments",
            file=sys.stderr,
            flush=True,
        )
        return USAGE_ERROR_EXIT_CODE
    try:
        workers, timeout = shard_runner.read_test_limits(os.environ)
    except shard_runner.ShardLimitError as error:
        print(f"error: {error}", file=sys.stderr, flush=True)
        return USAGE_ERROR_EXIT_CODE
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    started = time.monotonic()
    result = run_suite(root, workers=workers, timeout=timeout)
    elapsed = time.monotonic() - started
    print(f"test suite finished in {elapsed:.1f}s", flush=True)
    return result


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
