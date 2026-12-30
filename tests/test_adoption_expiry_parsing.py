"""Behavior tests for token expiry parsing in report_adoption_status.py."""

import datetime
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import report_adoption_status as report

RUN_DATE = datetime.date(2026, 1, 5)
UTC = datetime.timezone.utc


class ParseExpiryTest(unittest.TestCase):
    """parse_expiry returns one aware UTC instant or None."""

    def test_github_utc_form(self):
        parsed = report.parse_expiry("2026-01-10 00:00:00 UTC")
        self.assertEqual(parsed, datetime.datetime(2026, 1, 10, tzinfo=UTC))

    def test_numeric_offset_form(self):
        parsed = report.parse_expiry("2026-01-10 03:00:00 +0500")
        self.assertEqual(parsed, datetime.datetime(2026, 1, 9, 22, tzinfo=UTC))

    def test_iso_zulu_form(self):
        parsed = report.parse_expiry("2026-01-10T00:00:00Z")
        self.assertEqual(parsed, datetime.datetime(2026, 1, 10, tzinfo=UTC))

    def test_unreadable_value_none(self):
        self.assertIsNone(report.parse_expiry("next tuesday"))

    def test_naive_value_none(self):
        self.assertIsNone(report.parse_expiry("2026-01-10T00:00:00"))


class DescribeExpiryTest(unittest.TestCase):
    """describe_expiry reads the UTC day and warns on unreadable values."""

    def test_offset_moves_utc_day(self):
        warning = report.describe_expiry("2026-01-10 03:00:00 +0500", RUN_DATE)
        self.assertIn("2026-01-09", warning)

    def test_unreadable_value_warns(self):
        warning = report.describe_expiry("next tuesday", RUN_DATE)
        self.assertIsNotNone(warning)
        self.assertIn(report.EXPIRY_HEADER, warning)

    def test_absent_value_no_warning(self):
        self.assertIsNone(report.describe_expiry(None, RUN_DATE))
        self.assertIsNone(report.describe_expiry("", RUN_DATE))

    def test_distant_value_no_warning(self):
        self.assertIsNone(report.describe_expiry("2026-12-31 00:00:00 UTC", RUN_DATE))


if __name__ == "__main__":
    unittest.main()
