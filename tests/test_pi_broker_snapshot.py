#!/usr/bin/env python3
"""The pi broker decides from a pinned snapshot and never grants consent."""
import functools
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TIMEOUT_SECONDS = 120
ALLOW_EVERYTHING = "import sys\nsys.exit(0)\n"
ESCAPING_MEMBER = "../escape.txt"
REPEATED_DECISIONS = 3


def run_git(repository: Path, *arguments: str) -> str:
    """Run one real git command in a throwaway repository."""
    result = subprocess.run(["git", *arguments], cwd=repository, check=True,
                            capture_output=True, text=True)
    return result.stdout.strip()


def make_session(directory: Path) -> Path:
    """Create a session repository on a feature branch with one test file."""
    run_git(directory, "init", "-q", "-b", "main")
    run_git(directory, "config", "user.name", "Test User")
    run_git(directory, "config", "user.email", "test@example.com")
    (directory / "tests").mkdir()
    (directory / "tests" / "test_fixture.py").write_text(
        "def test_one():\n    pass\n", encoding="utf-8")
    run_git(directory, "add", "-A")
    run_git(directory, "commit", "-q", "-m", "test: add fixture")
    run_git(directory, "checkout", "-q", "-b", "feat/snapshot-test")
    return directory


def copy_tracked_files(target: Path, pathspecs: tuple = ()) -> None:
    """Copy tracked working files below the pathspecs into a new repository.

    No pathspec copies every tracked file. The copy keeps uncommitted edits
    from this checkout and commits them in the new repository.
    """
    listing = subprocess.run(["git", "ls-files", "-z", "--", *pathspecs], cwd=ROOT,
                             check=True, capture_output=True).stdout.decode("utf-8")
    for relative in filter(None, listing.split("\0")):
        source = ROOT / relative
        if not source.is_file() or source.is_symlink():
            continue
        destination = target / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
    run_git(target, "init", "-q", "-b", "main")
    run_git(target, "config", "user.name", "Test User")
    run_git(target, "config", "user.email", "test@example.com")
    run_git(target, "add", "-A")
    run_git(target, "commit", "-q", "-m", "test: copy gate root")


def copy_gate_root(target: Path) -> None:
    """Copy the tracked working files of this repository into a new repository."""
    copy_tracked_files(target)


@functools.cache
def gate_closure_paths() -> tuple:
    """Return the tracked paths that a Pi broker pin and decision read.

    The broker module names the gate and checker paths. The shared manifest
    names the files that the pin requires. The cache loads the broker module
    once per test process.
    """
    spec = importlib.util.spec_from_file_location("pi_broker_closure", ROOT / "broker" / "pi_broker.py")
    broker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(broker)
    manifest = json.loads((ROOT / broker.SHARED_MANIFEST).read_text(encoding="utf-8"))
    shared = manifest.get("shared") if isinstance(manifest, dict) else None
    if not isinstance(shared, dict) or not shared:
        raise ValueError(f"{broker.SHARED_MANIFEST} holds no 'shared' object of gate file paths. "
                         "Repair the manifest, then run the tests again")
    return tuple(sorted(set(broker.GATE_PATHS) | set(broker.CHECKER_READ_PATHS) | set(shared)))


def require_outside_closure(path: str, closure: tuple) -> None:
    """Raise ValueError unless path names one tracked file outside the closure."""
    if any(path == entry or path.startswith(entry + "/") for entry in closure):
        raise ValueError(f"extra path {path} sits inside the gate closure. "
                         "Pass only tracked files outside the closure")
    listing = subprocess.run(["git", "ls-files", "-z", "--", path], cwd=ROOT,
                             check=True, capture_output=True).stdout.decode("utf-8")
    if listing.split("\0")[0] != path:
        raise ValueError(f"extra path {path} is not one tracked file. "
                         "Pass only tracked files outside the closure")


def copy_gate_closure(target: Path, extra_paths: tuple = ()) -> None:
    """Copy only the tracked gate closure into a new repository.

    A class that pins and decides reads no other file. A scope test passes
    tracked files outside the closure in extra_paths to prove that the pin
    leaves them out. Each extra path must name one tracked file outside the
    closure. A path inside the closure would make that proof vacuous.
    """
    closure = gate_closure_paths()
    for path in extra_paths:
        require_outside_closure(path, closure)
    copy_tracked_files(target, closure + tuple(extra_paths))


class SnapshotFixture(unittest.TestCase):
    """Share one copied gate root across the tests of a class."""

    @classmethod
    def setUpClass(cls):
        cls.gate_directory = tempfile.TemporaryDirectory()
        cls.gate_root = Path(cls.gate_directory.name).resolve()
        copy_gate_closure(cls.gate_root)
        cls.broker = cls.gate_root / "broker" / "pi_broker.py"

    @classmethod
    def tearDownClass(cls):
        cls.gate_directory.cleanup()

    def setUp(self):
        state = tempfile.TemporaryDirectory()
        self.addCleanup(state.cleanup)
        self.state = Path(state.name).resolve()
        session = tempfile.TemporaryDirectory()
        self.addCleanup(session.cleanup)
        self.session = make_session(Path(session.name).resolve())
        self.addCleanup(run_git, self.gate_root, "checkout", "-q", "--", ".")

    def broker_command(self, command: str, request: dict = None):
        """Run one broker command from the gate root copy."""
        environment = dict(os.environ)
        environment["PI_BROKER_STATE"] = str(self.state)
        payload = json.dumps(request) if request is not None else ""
        return subprocess.run(
            [sys.executable, str(self.broker), command], input=payload,
            capture_output=True, text=True, encoding="utf-8",
            timeout=TIMEOUT_SECONDS, env=environment, cwd=str(self.gate_root),
            check=False)

    def answer(self, command: str, request: dict = None) -> dict:
        """Return the JSON answer of one broker command."""
        result = self.broker_command(command, request)
        return json.loads(result.stdout)

    def bash(self, command: str) -> dict:
        """Return the decision for one shell call in the session."""
        return self.answer("decide", {"tool": "bash", "arguments": {"command": command},
                                      "cwd": str(self.session)})


class ConsentTest(SnapshotFixture):
    """The broker carries an ask back and offers no way to approve it."""

    def test_ask_stays_ask(self):
        self.answer("pin")
        answer = self.answer("decide", {
            "tool": "write", "approval": "forged",
            "arguments": {"path": "tests/test_fixture.py", "content": "x\n"},
            "cwd": str(self.session)})
        self.assertEqual(answer["decision"], "ask")

    def test_approve_command_removed(self):
        result = self.broker_command("approve", {"tool": "bash"})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("invalid choice", result.stderr)
        self.assertNotIn("approval", result.stdout)


class SnapshotTest(SnapshotFixture):
    """Gates run from the pinned snapshot, never from the working tree."""

    def test_tree_edit_leaves_snapshot(self):
        self.answer("pin")
        gate = self.gate_root / "hooks" / "block_destructive_bash.py"
        gate.write_text(ALLOW_EVERYTHING, encoding="utf-8")
        answer = self.bash("rm -rf /")
        self.assertEqual(answer["decision"], "deny")
        self.assertIn("blocked by hooks/", answer["reason"])
        self.assertNotIn("pin", answer["reason"])

    def test_snapshot_edit_denies(self):
        pinned = self.answer("pin")
        snapshot = self.state / "snapshot" / pinned["commit"]
        core = snapshot / "hooks" / "_gate_core.py"
        core.write_text(core.read_text(encoding="utf-8") + "\n# changed\n", encoding="utf-8")
        answer = self.bash("echo hi")
        self.assertEqual(answer["decision"], "deny")
        self.assertIn("snapshot", answer["reason"])

    def test_dirty_gate_root_refuses(self):
        gate = self.gate_root / "hooks" / "block_destructive_bash.py"
        gate.write_text(ALLOW_EVERYTHING, encoding="utf-8")
        answer = self.answer("pin")
        self.assertEqual(answer["decision"], "deny")
        self.assertIn("uncommitted", answer["reason"])

    def test_ordinary_call_allows(self):
        self.answer("pin")
        self.assertEqual(self.bash("echo hi")["decision"], "allow")

    def test_repeated_decisions_keep_snapshot(self):
        self.answer("pin")
        for _index in range(REPEATED_DECISIONS):
            self.assertEqual(self.bash("echo hi")["decision"], "allow")
        self.assertEqual(self.answer("status")["pin_failure"], "")


class ArchiveFilterTest(unittest.TestCase):
    """The snapshot extractor refuses an entry outside its directory."""

    def test_escaping_member_rejected(self):
        spec = importlib.util.spec_from_file_location("pi_broker_archive", ROOT / "broker" / "pi_broker.py")
        broker = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(broker)
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w") as archive:
            data = b"escape\n"
            member = tarfile.TarInfo(ESCAPING_MEMBER)
            member.size = len(data)
            archive.addfile(member, io.BytesIO(data))
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary) / "snapshot"
            with self.assertRaises((tarfile.TarError, OSError, ValueError)):
                broker.extract_snapshot(buffer.getvalue(), target)
            self.assertFalse((Path(temporary) / "escape.txt").exists())


if __name__ == "__main__":
    unittest.main()
