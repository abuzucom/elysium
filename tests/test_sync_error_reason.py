#!/usr/bin/env python3
"""A failed policy sync names its reason and the recovery step."""
import errno
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import sync

COPY_NAME = "COPY.md"
# A small cap keeps the synthetic policy tiny while still exceeding it.
SMALL_POLICY_LIMIT = 16
SIZE_REASON = "assembled policy exceeds the policy size limit"
SIZE_RECOVERY = "python scripts/check_policy_size.py"
# An absolute path that must never reach sync output.
PRIVATE_PATH = "/srv/private-checkout/COPY.md"


class SyncErrorReasonTest(unittest.TestCase):
    """Run sync_copies against an isolated synthetic repository."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "repo"
        (self.root / "scripts").mkdir(parents=True)
        (self.root / "docs" / "agent-policy").mkdir(parents=True)
        for relative_name in sync.SUPPORTING_POLICY_FILES:
            (self.root / relative_name).write_text("detail\n", encoding="utf-8")
        (self.root / sync.SOURCE).write_text("source policy\n", encoding="utf-8")
        self.target = self.root / COPY_NAME

    def run_sync(self, check_only: bool = False,
                 policy_limit: int = SMALL_POLICY_LIMIT) -> tuple[int, str]:
        """Run the public copy path and return its exit code and stderr."""
        script = self.root / "scripts" / "sync.py"
        stderr = StringIO()
        with mock.patch.object(sync, "__file__", str(script)), \
                mock.patch.object(sync, "COPIES", [COPY_NAME]), \
                mock.patch.object(sync, "MAX_POLICY_BYTES", policy_limit), \
                redirect_stdout(StringIO()), redirect_stderr(stderr):
            code = sync.sync_copies(check_only=check_only)
        return code, stderr.getvalue()

    def test_size_failure_names_reason(self):
        code, stderr = self.run_sync()
        self.assertEqual(code, 1)
        self.assertIn(COPY_NAME, stderr)
        self.assertIn(SIZE_REASON, stderr)
        self.assertIn(SIZE_RECOVERY, stderr)
        self.assertFalse(self.target.exists())

    def test_size_failure_fails_check(self):
        code, stderr = self.run_sync(check_only=True)
        self.assertEqual(code, 1)
        self.assertIn(SIZE_REASON, stderr)
        self.assertIn(SIZE_RECOVERY, stderr)

    def test_unsafe_target_names_reason(self):
        self.target.mkdir()
        code, stderr = self.run_sync()
        self.assertEqual(code, 1)
        self.assertIn(COPY_NAME, stderr)
        self.assertIn("path is not a regular file", stderr)

    def test_copy_oserror_hides_path(self):
        # An OSError carries the absolute path, which can hold a local account
        # name. The failure line must name the copy and the OS reason only.
        error = PermissionError(errno.EACCES, "Permission denied", PRIVATE_PATH)
        self.target.write_text("stale copy\n", encoding="utf-8")
        with mock.patch.object(sync, "_atomic_copy", side_effect=error):
            code, stderr = self.run_sync(policy_limit=sync.MAX_POLICY_BYTES)
        self.assertEqual(code, 1)
        self.assertEqual(stderr, f"error: sync copy failed for {COPY_NAME}: Permission denied\n")
        self.assertNotIn(PRIVATE_PATH, stderr)


class DescribeSyncErrorTest(unittest.TestCase):
    """describe_sync_error returns one line without file system paths."""

    def test_oserror_reports_strerror_only(self):
        error = OSError(errno.ENOENT, "No such file or directory", PRIVATE_PATH, None, PRIVATE_PATH)
        self.assertEqual(sync.describe_sync_error(error), "No such file or directory")

    def test_oserror_without_strerror_names_type(self):
        self.assertEqual(sync.describe_sync_error(FileNotFoundError()), "FileNotFoundError")

    def test_value_error_joins_lines(self):
        error = ValueError("first line\nsecond   line")
        self.assertEqual(sync.describe_sync_error(error), "first line second line")


if __name__ == "__main__":
    unittest.main()
