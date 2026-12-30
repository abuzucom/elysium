#!/usr/bin/env python3
"""The pi broker moves a full audit log into an archive and keeps one chain."""
import contextlib
import importlib.util
import io
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
BROKER = ROOT / "broker" / "pi_broker.py"
ALLOW_OUTCOME = ("allow", "", "", "")
DIGEST = "0" * 64
# One record takes about 280 bytes, so a log passes this limit at two records.
SMALL_LIMIT_BYTES = 500
RECORD_COUNT = 7
PLANNED_LIMIT_BYTES = 4 * 1024 * 1024


def load_broker():
    """Return a fresh broker module loaded from the broker directory."""
    spec = importlib.util.spec_from_file_location("pi_broker_rotation", BROKER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def read_records(path: Path) -> list:
    """Return the records of one log file."""
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


class RotationFixture(unittest.TestCase):
    """Give each test a state directory and a broker with a small log limit."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.state = Path(temporary.name).resolve()
        self.log = self.state / "decisions.jsonl"
        self.broker = load_broker()
        self.assertEqual(self.broker.MAX_LOG_BYTES, PLANNED_LIMIT_BYTES)
        self.broker.MAX_LOG_BYTES = SMALL_LIMIT_BYTES

    def record(self, count: int) -> None:
        """Record decisions through the real append path."""
        with contextlib.redirect_stdout(io.StringIO()):
            for _index in range(count):
                self.assertEqual(self.broker.report_decision(
                    self.state, DIGEST, "bash", ALLOW_OUTCOME), 0)

    def archives(self) -> list:
        """Return the archive files in chain order."""
        return sorted(self.state.glob("decisions.*.jsonl"))

    def change_line(self, path: Path, index: int) -> None:
        """Replace the tool name in one record without a new digest."""
        lines = path.read_text(encoding="utf-8").splitlines()
        lines[index] = lines[index].replace('"tool":"bash"', '"tool":"read"')
        path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


class RotationTest(RotationFixture):
    """A full log becomes a numbered archive and loses no record."""

    def test_full_log_moves(self) -> None:
        self.record(RECORD_COUNT)
        archives = self.archives()
        self.assertEqual([path.name for path in archives],
                         ["decisions.000001.jsonl", "decisions.000002.jsonl",
                          "decisions.000003.jsonl"])
        records = [record for path in [*archives, self.log] for record in read_records(path)]
        self.assertEqual(len(records), RECORD_COUNT)
        previous = ""
        for record in records:
            self.assertEqual(record["previous"], previous)
            previous = record["digest"]
        self.assertEqual(self.broker.verify_audit_chain(self.state), "")
        self.assertEqual(self.broker.verify_archives(self.state), "")

    def test_small_log_stays(self) -> None:
        self.broker.MAX_LOG_BYTES = PLANNED_LIMIT_BYTES
        self.record(RECORD_COUNT)
        self.assertEqual(self.archives(), [])
        self.assertEqual(len(read_records(self.log)), RECORD_COUNT)

    @unittest.skipIf(os.name == "nt", "the mode bits do not apply on this platform")
    def test_archive_stays_owner_only(self) -> None:
        self.record(RECORD_COUNT)
        for path in self.archives():
            self.assertEqual(path.stat().st_mode & 0o077, 0)

    def test_interrupted_rotation_recovers(self) -> None:
        # A crash after the rename leaves an archive and no current log.
        self.record(1)
        self.log.rename(self.state / "decisions.000001.jsonl")
        self.record(1)
        self.assertEqual(self.broker.verify_audit_chain(self.state), "")
        self.assertNotEqual(read_records(self.log)[0]["previous"], "")

    def test_number_never_repeats(self) -> None:
        # A person can move old archives elsewhere. The numbers go on.
        self.record(RECORD_COUNT)
        self.archives()[0].unlink()
        self.record(RECORD_COUNT)
        names = [path.name for path in self.archives()]
        self.assertNotIn("decisions.000001.jsonl", names)
        self.assertIn("decisions.000004.jsonl", names)
        self.assertEqual(self.broker.verify_audit_chain(self.state), "")

    def test_refused_rename_keeps_log(self) -> None:
        # Windows refuses the rename while another process reads the log.
        self.record(2)
        with mock.patch.object(self.broker.os, "rename", side_effect=PermissionError("in use")), \
                contextlib.redirect_stderr(io.StringIO()) as warning:
            self.record(1)
        self.assertIn("could not archive the audit log: in use", warning.getvalue())
        self.assertEqual(self.archives(), [])
        self.assertEqual(len(read_records(self.log)), 3)
        self.record(1)
        self.assertEqual(len(self.archives()), 1)
        self.assertEqual(self.broker.verify_audit_chain(self.state), "")

    @unittest.skipIf(os.name == "nt", "a link needs a privilege on this platform")
    def test_linked_log_stays(self) -> None:
        # A rename would move the link and leave its records out of the chain.
        target = self.state / "elsewhere.jsonl"
        target.touch()
        self.log.symlink_to(target)
        with contextlib.redirect_stderr(io.StringIO()) as warning:
            self.record(RECORD_COUNT)
        self.assertIn("is a symbolic link", warning.getvalue())
        self.assertEqual(self.archives(), [])
        self.assertTrue(self.log.is_symlink())
        self.assertEqual(len(read_records(target)), RECORD_COUNT)
        self.assertEqual(self.broker.verify_audit_chain(self.state), "")


class ArchiveIntegrityTest(RotationFixture):
    """A changed or missing archive breaks the chain."""

    def setUp(self) -> None:
        super().setUp()
        self.record(RECORD_COUNT)

    def test_missing_newest_archive_denies(self) -> None:
        self.archives()[-1].unlink()
        self.assertIn("chain is broken", self.broker.verify_audit_chain(self.state))

    def test_missing_every_archive_denies(self) -> None:
        for path in self.archives():
            path.unlink()
        self.assertIn("chain is broken", self.broker.verify_audit_chain(self.state))

    def test_changed_archive_end_denies(self) -> None:
        self.change_line(self.archives()[-1], -1)
        self.assertIn("archive", self.broker.verify_audit_chain(self.state))

    def test_unreadable_archive_end_denies(self) -> None:
        for content in ("not json\n", "[]\n", "", "{}\n"):
            with self.subTest(content=content):
                self.archives()[-1].write_text(content, encoding="utf-8")
                self.assertIn("archive", self.broker.verify_audit_chain(self.state))

    def test_changed_old_archive_reported(self) -> None:
        # A decision reads the newest archive end only. Status reads the rest.
        self.change_line(self.archives()[0], 0)
        self.assertEqual(self.broker.verify_audit_chain(self.state), "")
        self.assertIn("decisions.000001.jsonl", self.broker.verify_archives(self.state))

    def test_missing_old_archive_reported(self) -> None:
        for index in (1, 0):
            with self.subTest(index=index):
                self.archives()[index].unlink()
                self.assertIn("missing", self.broker.verify_archives(self.state))

    def test_broken_log_stays_current(self) -> None:
        self.log.unlink()
        self.record(2)
        self.change_line(self.log, 0)
        before = self.archives()
        self.record(1)
        self.assertEqual(self.archives(), before)
        self.assertNotEqual(self.broker.verify_audit_chain(self.state), "")


class FullLogReadTest(RotationFixture):
    """The read of a full log leaves room for other brokers on the lock."""

    def test_full_log_reads_quickly(self) -> None:
        previous, lines, size = "", [], 0
        while size < PLANNED_LIMIT_BYTES:
            body = {"decision": "allow", "previous": previous, "reason": "", "request": DIGEST,
                    "time": "2026-01-01T00:00:00Z", "tool": "bash"}
            previous = self.broker.line_digest(body, previous)
            lines.append(json.dumps({**body, "digest": previous}, sort_keys=True,
                                    separators=(",", ":")))
            size += len(lines[-1]) + 1
        self.log.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
        started = time.monotonic()
        self.assertEqual(self.broker.verify_audit_chain(self.state), "")
        self.assertLess(time.monotonic() - started, self.broker.LOCK_WAIT_SECONDS / 2)


class StatusTest(RotationFixture):
    """The status command reports the current log and every archive."""

    def read_status(self) -> dict:
        """Run the status command and return its answer."""
        with mock.patch.dict(os.environ, {"PI_BROKER_STATE": str(self.state)}), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(self.broker.status_command(), 0)
        return json.loads(output.getvalue())

    def test_status_counts_archives(self) -> None:
        self.record(RECORD_COUNT)
        status = self.read_status()
        self.assertEqual((status["records"], status["archives"]), (RECORD_COUNT, 3))
        self.assertEqual((status["chain_failure"], status["archive_failure"]), ("", ""))

    def test_status_reports_changed_archive(self) -> None:
        self.record(RECORD_COUNT)
        self.change_line(self.archives()[0], 0)
        status = self.read_status()
        self.assertEqual(status["chain_failure"], "")
        self.assertIn("decisions.000001.jsonl", status["archive_failure"])

    def test_status_without_state_directory(self) -> None:
        self.state = self.state / "absent"
        status = self.read_status()
        self.assertEqual((status["records"], status["archives"]), (0, 0))
        self.assertFalse(self.state.exists())


if __name__ == "__main__":
    unittest.main()
