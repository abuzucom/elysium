#!/usr/bin/env python3
"""The pi broker pins under its lock and keeps a foreign state directory."""
import importlib.util
import os
import stat
import subprocess
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
BROKER = ROOT / "broker" / "pi_broker.py"
CAPTURED_COMMIT = "a" * 40
LATER_COMMIT = "b" * 40
# A group execute bit alone is enough for the broker to refuse the directory.
SHARED_MODE = 0o710


def load_broker():
    """Return a fresh broker module loaded from the broker directory."""
    spec = importlib.util.spec_from_file_location("pi_broker_pin_lock", BROKER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def pin_document(commit: str) -> dict:
    """Return one well-formed pin document for a commit."""
    return {"version": 2, "commit": commit, "digests": {"hooks/x.py": "0" * 64}}


class CapturedPinTest(unittest.TestCase):
    """A decision runs from the pin that the locked check read."""

    def test_decision_uses_captured_pin(self):
        broker = load_broker()
        snapshots = []

        def record_decision(request, snapshot):
            snapshots.append(snapshot)
            return "allow", "", "", ""

        with tempfile.TemporaryDirectory() as temporary, \
                mock.patch.dict(os.environ, {"PI_BROKER_STATE": temporary}), \
                mock.patch.object(broker, "read_pin", side_effect=[
                    pin_document(CAPTURED_COMMIT), pin_document(LATER_COMMIT)]), \
                mock.patch.object(broker, "check_pin_document", return_value=""), \
                mock.patch.object(broker, "verify_audit_chain", return_value=""), \
                mock.patch.object(broker, "verify_snapshot", return_value=""), \
                mock.patch.object(broker, "validate_request", side_effect=lambda r: r), \
                mock.patch.object(broker, "decide", side_effect=record_decision), \
                mock.patch.object(broker, "report_decision", return_value=0):
            broker.decide_command({"tool": "bash", "arguments": {"command": "x"}})
        self.assertEqual([path.name for path in snapshots], [CAPTURED_COMMIT])


class LockedPinWriteTest(unittest.TestCase):
    """`pin` writes the pin document only while it holds the decision lock."""

    def test_pin_written_inside_lock(self):
        broker = load_broker()
        observed = []
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary).resolve() / "state"
            pin_file = state / "pin.json"

            @contextmanager
            def recording_lock(directory, name):
                observed.append(("enter", name, pin_file.exists()))
                yield
                observed.append(("exit", name, pin_file.exists()))

            archive = subprocess.CompletedProcess([], 0, stdout=b"archive", stderr=b"")
            with mock.patch.object(broker, "state_lock", recording_lock), \
                    mock.patch.object(broker, "require_clean_gate_paths"), \
                    mock.patch.object(broker, "gate_root_commit", return_value=CAPTURED_COMMIT), \
                    mock.patch.object(broker, "_git", return_value=archive), \
                    mock.patch.object(broker, "snapshot_pathspecs", return_value=["hooks"]), \
                    mock.patch.object(broker, "extract_snapshot"), \
                    mock.patch.object(broker, "precompile_snapshot"), \
                    mock.patch.object(broker, "snapshot_digests",
                                      return_value={"hooks/x.py": "0" * 64}), \
                    mock.patch("builtins.print"):
                broker.write_pin(state)
            self.assertTrue(pin_file.is_file())
        self.assertEqual(observed, [
            ("enter", broker.PIN_LOCK, False), ("enter", broker.DECISION_LOCK, False),
            ("exit", broker.DECISION_LOCK, True), ("exit", broker.PIN_LOCK, True)])


class SerialPinTest(unittest.TestCase):
    """Every pin step runs under the pin lock with a unique staged file."""

    def run_pin(self, broker, state: Path, events: list, staged: list) -> None:
        """Run one pin with patched Git collaborators and record its steps."""
        held = []

        @contextmanager
        def recording_lock(directory, name):
            held.append(name)
            yield
            held.remove(name)

        def step(label):
            return lambda *args, **kwargs: events.append((label, tuple(held))) or {
                "hooks/x.py": "0" * 64}

        real_replace = os.replace

        def record_replace(source, target):
            staged.append(Path(source).name)
            real_replace(source, target)

        archive = subprocess.CompletedProcess([], 0, stdout=b"archive", stderr=b"")
        with mock.patch.object(broker, "state_lock", recording_lock), \
                mock.patch.object(broker, "require_clean_gate_paths"), \
                mock.patch.object(broker, "gate_root_commit", return_value=CAPTURED_COMMIT), \
                mock.patch.object(broker, "_git", return_value=archive), \
                mock.patch.object(broker, "snapshot_pathspecs", return_value=["hooks"]), \
                mock.patch.object(broker, "extract_snapshot", step("extract")), \
                mock.patch.object(broker, "precompile_snapshot", step("precompile")), \
                mock.patch.object(broker, "snapshot_digests", step("digests")), \
                mock.patch.object(broker.os, "replace", record_replace), \
                mock.patch("builtins.print"):
            broker.write_pin(state)

    def test_pin_steps_hold_pin_lock(self):
        broker = load_broker()
        events = []
        with tempfile.TemporaryDirectory() as temporary:
            self.run_pin(broker, Path(temporary).resolve() / "state", events, [])
        self.assertEqual([label for label, _held in events],
                         ["extract", "precompile", "digests"])
        for label, held in events:
            with self.subTest(step=label):
                self.assertEqual(held, (broker.PIN_LOCK,))

    def test_staged_names_are_unique(self):
        broker = load_broker()
        staged = []
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary).resolve() / "state"
            self.run_pin(broker, state, [], staged)
            self.run_pin(broker, state, [], staged)
            leftovers = [path.name for path in state.iterdir() if path.suffix == ".staged"]
        self.assertEqual(len(set(staged)), 2)
        self.assertEqual(leftovers, [])


@unittest.skipIf(os.name == "nt", "the mode bits do not apply on this platform")
class ForeignStateDirectoryTest(unittest.TestCase):
    """An existing state directory keeps its mode, and a link refuses."""

    def test_shared_directory_keeps_mode(self):
        broker = load_broker()
        with tempfile.TemporaryDirectory() as temporary:
            shared = Path(temporary) / "shared"
            shared.mkdir()
            os.chmod(shared, SHARED_MODE)
            with self.assertRaisesRegex(OSError, "restrict"):
                broker.ensure_state_directory(shared)
            self.assertEqual(stat.S_IMODE(shared.stat().st_mode), SHARED_MODE)

    def test_symlink_override_refuses(self):
        broker = load_broker()
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary) / "target"
            target.mkdir()
            link = Path(temporary) / "link"
            link.symlink_to(target)
            with mock.patch.dict(os.environ, {"PI_BROKER_STATE": str(link)}):
                with self.assertRaisesRegex(ValueError, "link"):
                    broker.state_directory()


if __name__ == "__main__":
    unittest.main()
