"""The token expiry warning window and its exact warning text."""
import datetime
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import report_adoption_status as report

RUN_DATE = datetime.date(2026, 1, 5)


def expiry_after(days: int) -> str:
    """Return a GitHub expiry header value `days` after the run date."""
    expires_on = RUN_DATE + datetime.timedelta(days=days)
    return f"{expires_on.isoformat()} 00:00:00 UTC"


class ExpiryBoundaryTest(unittest.TestCase):
    """The warning starts one day inside the warning window."""

    def test_window_edge_no_warning(self):
        self.assertIsNone(report.describe_expiry(
            expiry_after(report.EXPIRY_WARNING_DAYS), RUN_DATE))

    def test_inside_window_exact_warning(self):
        days = report.EXPIRY_WARNING_DAYS - 1
        expires_on = RUN_DATE + datetime.timedelta(days=days)
        self.assertEqual(
            report.describe_expiry(expiry_after(days), RUN_DATE),
            f"The report token expires on {expires_on.isoformat()}, "
            f"{days} days from this run. Replace it before that date.")

    def test_offset_exact_warning(self):
        self.assertEqual(
            report.describe_expiry("2026-01-10 03:00:00 +0500", RUN_DATE),
            "The report token expires on 2026-01-09, 4 days from this run. "
            "Replace it before that date.")


if __name__ == "__main__":
    unittest.main()
