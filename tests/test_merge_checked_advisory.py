#!/usr/bin/env python3
"""Test that the scanner advisory never stands in for a merge helper failure."""
import importlib.util
import io
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
HELPER_PATH = REPOSITORY_ROOT / "scripts" / "merge_checked.py"
SCANNER_PATH = REPOSITORY_ROOT / "scripts" / "check_conflict_markers.py"
GIT_USAGE_EXIT_CODE = 129
ADVISORY_LINE = ("warning: this git predates cat-file --no-lazy-fetch (Git 2.45), "
                 "so no verdict changes.")
FINDING_LINE = "notes.txt:1: unclosed conflict marker opener"
GIT_WARNING_LINE = "warning: unable to access '.gitconfig': Permission denied"
GIT_FATAL_LINE = "fatal: unknown error occurred while reading the configuration files"
# The stand-in scanner prints the advisory, then a finding, and fails.
STAND_IN_SCANNER = (
    "import sys\n"
    f"print({ADVISORY_LINE!r}, file=sys.stderr)\n"
    f"print({FINDING_LINE!r}, file=sys.stderr)\n"
    "sys.exit(1)\n"
)


def load_module(name: str, path: Path):
    """Load one repository script as a module from the given path."""
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


class FirstLineAdvisoryTest(unittest.TestCase):
    """Only the named scanner advisory gives way to a later line."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.helper = load_module("merge_checked_advisory", HELPER_PATH)

    def test_first_line_keeps_git_warning(self) -> None:
        output = f"{GIT_WARNING_LINE}\n{GIT_FATAL_LINE}\n"
        self.assertEqual(self.helper._first_line(output), GIT_WARNING_LINE)

    def test_first_line_skips_scanner_advisory(self) -> None:
        output = f"{ADVISORY_LINE}\n{FINDING_LINE}\n"
        reason = self.helper._first_line(output, self.helper.SCANNER_ADVISORY_PREFIX)
        self.assertEqual(reason, FINDING_LINE)

    def test_first_line_keeps_lone_advisory(self) -> None:
        reason = self.helper._first_line(f"{ADVISORY_LINE}\n",
                                         self.helper.SCANNER_ADVISORY_PREFIX)
        self.assertEqual(reason, ADVISORY_LINE)


class ResolvedTreeReasonTest(unittest.TestCase):
    """The resolved tree check reports the finding behind the advisory."""

    def test_resolved_tree_reports_finding(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            scripts = Path(temporary)
            shutil.copy(HELPER_PATH, scripts / "merge_checked.py")
            (scripts / "check_conflict_markers.py").write_text(STAND_IN_SCANNER,
                                                               encoding="utf-8")
            helper = load_module("merge_checked_stand_in", scripts / "merge_checked.py")
            message = helper._check_resolved_tree(scripts, "0" * 40)
        self.assertIn(FINDING_LINE, message)
        self.assertNotIn("predates", message)


class ScannerAdvisoryTest(unittest.TestCase):
    """The scanner advisory matches the helper prefix and disclaims failure."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.helper = load_module("merge_checked_prefix", HELPER_PATH)
        sys.path.insert(0, str(SCANNER_PATH.parent))
        try:
            cls.scanner = load_module("check_conflict_markers_advisory", SCANNER_PATH)
        finally:
            sys.path.remove(str(SCANNER_PATH.parent))

    def setUp(self) -> None:
        self.scanner._supports_no_lazy_fetch.cache_clear()

    def tearDown(self) -> None:
        self.scanner._supports_no_lazy_fetch.cache_clear()

    def capture_advisory(self) -> str:
        """Return the stderr text the scanner prints for a Git without the option."""
        probe = MagicMock(returncode=GIT_USAGE_EXIT_CODE, stdout=b"",
                          stderr=b"unknown option: --no-lazy-fetch\n")
        with patch("subprocess.run", return_value=probe), \
             patch("sys.stderr", new_callable=io.StringIO) as captured:
            self.scanner._supports_no_lazy_fetch(".")
        return captured.getvalue()

    def test_advisory_matches_helper_prefix(self) -> None:
        advisory = self.capture_advisory()
        self.assertTrue(advisory.startswith(self.helper.SCANNER_ADVISORY_PREFIX))

    def test_advisory_disclaims_scan_failure(self) -> None:
        self.assertIn("not a scan failure", self.capture_advisory())


if __name__ == "__main__":
    unittest.main()
