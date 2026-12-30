#!/usr/bin/env python3
"""Run the staging route of complete_gate_adoption.py on copied roots.

Each subprocess case copies the tracked files of this repository into a
new Git repository and runs the script from that copy. The snapshot bound
cases call `_snapshot_tree` directly with one module constant lowered. The
transaction refuses every candidate where files cannot open without
following links. On such a platform each snapshot case asserts that refusal.
"""
import importlib.util
import json
import os
import secrets
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.test_complete_gate_adoption_main import (
    SAFE_OPEN, SCRIPT, TIMEOUT_SECONDS, UNSAFE_OPEN_REFUSAL, file_digest, link_tree)

try:
    from tests.test_pi_broker_snapshot import copy_gate_root
except ImportError:
    from test_pi_broker_snapshot import copy_gate_root

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
TRANSACTION_PATH = REPOSITORY_ROOT / "scripts" / "complete_gate_adoption.py"
CANDIDATE = ".gate-staging/candidate"
STAGING = ".gate-staging"
CORE_HOOK = "hooks/_gate_core.py"
MANIFEST = "shared-files.json"
STATIC_VERIFIER = "scripts/verify_gate_modules.py"
EXTRA_FILE = "docs/fixture-extra.md"
NESTED_GIT_CONFIG = "docs/.git/config"
OUTSIDE_ENTRY = "docs/outside-entry.md"
SHA256_HEX_LENGTH = 64
NAME_TOKEN_BYTES = 4
PREPARE_REFUSAL = "--prepare takes .gate-staging/<name> with a plain name"
EXISTING_REFUSAL = "the candidate directory already exists"
DIRECTORY_REFUSAL = "candidate must be a real directory directly below .gate-staging"
CHECKER_REFUSAL = "candidate fails check_gate_adoption.py"
INVENTORY_REFUSAL = "outside the live gate"
SPECIAL_FILE_REFUSAL = "the candidate holds a link or a special file"
MISSING_CHECKER_REFUSAL = "a trusted checker is missing from the live tree"
LOCAL_PATH_REFUSAL = "unresolved local-path findings"
SIZE_BOUND_REFUSAL = "exceeds the snapshot size bound"
DEPTH_BOUND_REFUSAL = "exceeds the snapshot depth bound"
COMPLETED = "gate adoption transaction completed"
ROUTE_COMMENT = "# Transaction route fixture line.\n"


def load_transaction():
    """Load the transaction script from its checked-in path without running main."""
    spec = importlib.util.spec_from_file_location("complete_gate_adoption_route",
                                                  TRANSACTION_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def run_script(root: Path, *arguments: str) -> subprocess.CompletedProcess:
    """Run the transaction script with `arguments` from one copied root."""
    return subprocess.run(
        [sys.executable, SCRIPT, *arguments], cwd=root, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=TIMEOUT_SECONDS, check=False)


def installable_names(root: Path) -> set:
    """Return every path below root outside staging and bytecode caches.

    Running the checkers writes bytecode caches. The transaction never
    installs one, so a new cache file is not a leftover target.
    """
    skipped = {STAGING, "__pycache__"}
    return {path.relative_to(root) for path in root.rglob("*")
            if not skipped.intersection(path.relative_to(root).parts)}


def tracked_digests(root: Path) -> dict:
    """Return the SHA-256 digest of every tracked regular file below one root."""
    listing = subprocess.run(["git", "-C", str(root), "ls-files", "-z"], check=True,
                             capture_output=True, timeout=TIMEOUT_SECONDS).stdout
    digests = {}
    for relative in filter(None, listing.decode("utf-8").split("\0")):
        path = root / relative
        if path.is_file() and not path.is_symlink():
            digests[relative] = file_digest(path)
    return digests


def profile_path_line() -> str:
    """Return one comment line that the local-path checker flags."""
    return "# /" + "home/z" + secrets.token_hex(NAME_TOKEN_BYTES) + "/project\n"


def replace_bytes(path: Path, content: bytes) -> None:
    """Write one file and create its parents."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


class RouteCase(unittest.TestCase):
    """Shared assertions for one transaction script run."""

    def assert_refused(self, result: subprocess.CompletedProcess, message: str) -> None:
        """Assert the script exited 1 and named `message`."""
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn(message, result.stderr)

    def assert_snapshot_refused(self, result: subprocess.CompletedProcess,
                                message: str) -> None:
        """Assert `message`, or the unsafe-open refusal where snapshots cannot run."""
        self.assert_refused(result, message if SAFE_OPEN else UNSAFE_OPEN_REFUSAL)


class PrepareRouteTest(RouteCase):
    """--prepare creates one plain candidate worktree and --candidate installs it."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.directory = tempfile.TemporaryDirectory()
        cls.root = Path(cls.directory.name).resolve()
        copy_gate_root(cls.root)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.directory.cleanup()

    def test_prepare_invalid_names_refused(self) -> None:
        names = (".gate-staging/outer/inner", "other/name", STAGING,
                 str(self.root / STAGING / "absolute"), ".gate-staging/bad\\name",
                 "../.gate-staging/name")
        for name in names:
            with self.subTest(name=name):
                self.assert_refused(run_script(self.root, "--prepare", name), PREPARE_REFUSAL)
        staging = self.root / STAGING
        created = sorted(path.name for path in staging.iterdir()) if staging.is_dir() else []
        self.assertEqual(created, [])

    def test_prepare_existing_candidate_refused(self) -> None:
        existing = self.root / STAGING / "existing"
        existing.mkdir(parents=True)
        self.addCleanup(existing.rmdir)
        self.assert_refused(run_script(self.root, "--prepare", ".gate-staging/existing"),
                            EXISTING_REFUSAL)
        self.assertEqual(list(existing.iterdir()), [])

    def test_prepared_candidate_installs_listed_only(self) -> None:
        # A gate module carries the change, so the run exercises the route
        # that live gate files take. A comment keeps the module valid.
        prepared = run_script(self.root, "--prepare", ".gate-staging/route")
        self.assertEqual(prepared.returncode, 0, prepared.stderr)
        candidate = self.root / STAGING / "route"
        self.assertTrue((candidate / CORE_HOOK).is_file())
        live = self.root / CORE_HOOK
        original = live.read_bytes()
        self.addCleanup(live.write_bytes, original)
        changed = original + ROUTE_COMMENT.encode("ascii")
        (candidate / CORE_HOOK).write_bytes(changed)
        replace_bytes(candidate / EXTRA_FILE, b"extra\n")
        replace_bytes(candidate / NESTED_GIT_CONFIG, b"[core]\n")
        result = run_script(self.root, "--candidate", ".gate-staging/route")
        if not SAFE_OPEN:
            self.assert_refused(result, UNSAFE_OPEN_REFUSAL)
            self.assertEqual(live.read_bytes(), original)
            return
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(COMPLETED, result.stdout)
        self.assertEqual(live.read_bytes(), changed)
        self.assertFalse((self.root / EXTRA_FILE).exists())
        self.assertFalse((self.root / NESTED_GIT_CONFIG).exists())


class CandidateRefusalTest(RouteCase):
    """--candidate refuses every malformed candidate and keeps the live tree."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.directory = tempfile.TemporaryDirectory()
        cls.root = Path(cls.directory.name).resolve()
        copy_gate_root(cls.root)
        cls.candidate = cls.root / CANDIDATE
        link_tree(cls.root, cls.candidate)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.directory.cleanup()

    def run_candidate(self, value: str = CANDIDATE) -> subprocess.CompletedProcess:
        """Run the transaction for one candidate path from the copied root."""
        return run_script(self.root, "--candidate", value)

    def keep_candidate_file(self, relative: str) -> Path:
        """Restore one candidate file after the test and return its path."""
        path = self.candidate / relative
        self.addCleanup(path.write_bytes, path.read_bytes())
        return path

    def test_regular_file_candidate_refused(self) -> None:
        plain = self.root / STAGING / "plain-file"
        plain.write_text("text\n", encoding="utf-8")
        self.addCleanup(plain.unlink)
        self.assert_refused(self.run_candidate(".gate-staging/plain-file"), DIRECTORY_REFUSAL)

    def test_missing_manifest_refused(self) -> None:
        manifest = self.keep_candidate_file(MANIFEST)
        manifest.unlink()
        self.assert_snapshot_refused(self.run_candidate(), CHECKER_REFUSAL)

    def test_malformed_manifest_refused(self) -> None:
        manifest = self.keep_candidate_file(MANIFEST)
        manifest.write_text("{not json\n", encoding="utf-8")
        self.assert_snapshot_refused(self.run_candidate(), CHECKER_REFUSAL)

    def test_outside_manifest_entry_refused(self) -> None:
        manifest = self.keep_candidate_file(MANIFEST)
        document = json.loads(manifest.read_text(encoding="utf-8"))
        document["shared"][OUTSIDE_ENTRY] = "0" * SHA256_HEX_LENGTH
        manifest.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
        outside = self.candidate / OUTSIDE_ENTRY
        outside.write_text("outside\n", encoding="utf-8")
        self.addCleanup(outside.unlink)
        self.assert_snapshot_refused(self.run_candidate(), INVENTORY_REFUSAL)
        self.assertFalse((self.root / OUTSIDE_ENTRY).exists())

    def test_candidate_fifo_refused(self) -> None:
        if SAFE_OPEN:
            fifo = self.candidate / "docs" / "fixture.fifo"
            os.mkfifo(fifo)
            self.addCleanup(fifo.unlink)
        self.assert_snapshot_refused(self.run_candidate(), SPECIAL_FILE_REFUSAL)

    def test_missing_trusted_checker_refused(self) -> None:
        verifier = self.root / STATIC_VERIFIER
        self.addCleanup(verifier.write_bytes, verifier.read_bytes())
        verifier.unlink()
        self.assert_refused(self.run_candidate(), MISSING_CHECKER_REFUSAL)

    def test_failed_install_rolls_back(self) -> None:
        # The local-path scan runs only after the install, so a flagged line
        # passes candidate validation and fails the installed tree.
        module = self.keep_candidate_file(CORE_HOOK)
        module.write_bytes(module.read_bytes() + profile_path_line().encode("ascii"))
        before = tracked_digests(self.root)
        live_bytes = (self.root / CORE_HOOK).read_bytes()
        names_before = installable_names(self.root)
        result = self.run_candidate()
        self.assert_snapshot_refused(result, LOCAL_PATH_REFUSAL)
        self.assertEqual(tracked_digests(self.root), before)
        self.assertEqual((self.root / CORE_HOOK).read_bytes(), live_bytes)
        self.assertEqual(installable_names(self.root) - names_before, set())
        leftovers = [path.name for path in self.root.iterdir()
                     if path.name.startswith(".gate-adoption-")]
        self.assertEqual(leftovers, [])


class SnapshotBoundTest(unittest.TestCase):
    """The snapshot stops at each of its file, byte, and depth bounds."""

    def setUp(self) -> None:
        self.transaction = load_transaction()
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        base = Path(directory.name)
        self.candidate = base / "candidate"
        self.candidate.mkdir()
        self.snapshot = base / "snapshot"
        self.snapshot.mkdir()

    def assert_bound_refused(self, name: str, value: int, message: str) -> None:
        """Lower one bound constant and assert the snapshot refuses the candidate."""
        expected = message if SAFE_OPEN else UNSAFE_OPEN_REFUSAL
        with patch.object(self.transaction, name, value):
            with self.assertRaisesRegex(ValueError, expected):
                self.transaction._snapshot_tree(self.candidate, self.snapshot)

    def test_file_count_bound_refused(self) -> None:
        for index in range(2):
            replace_bytes(self.candidate / f"file{index}.txt", b"x")
        self.assert_bound_refused("MAX_SNAPSHOT_FILES", 1, SIZE_BOUND_REFUSAL)

    def test_byte_total_bound_refused(self) -> None:
        replace_bytes(self.candidate / "large.txt", b"x" * 10)
        self.assert_bound_refused("MAX_SNAPSHOT_BYTES", 4, SIZE_BOUND_REFUSAL)

    def test_directory_depth_bound_refused(self) -> None:
        replace_bytes(self.candidate / "outer" / "inner" / "file.txt", b"x")
        self.assert_bound_refused("MAX_SNAPSHOT_DEPTH", 1, DEPTH_BOUND_REFUSAL)


if __name__ == "__main__":
    unittest.main()
