"""Token expiry values with a `+HH:MM` offset read as aware UTC instants."""
import datetime
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import report_adoption_status as report

UTC = datetime.timezone.utc
EXPECTED_INSTANT = datetime.datetime(2026, 1, 9, 22, tzinfo=UTC)


class ColonOffsetTest(unittest.TestCase):
    """parse_expiry accepts the `+HH:MM` form in both layouts."""

    def test_spaced_colon_offset(self):
        self.assertEqual(report.parse_expiry("2026-01-10 03:00:00 +05:00"), EXPECTED_INSTANT)

    def test_iso_colon_offset(self):
        self.assertEqual(report.parse_expiry("2026-01-10T03:00:00+05:00"), EXPECTED_INSTANT)

    def test_negative_colon_offset(self):
        self.assertEqual(report.parse_expiry("2026-01-09T17:00:00-05:00"), EXPECTED_INSTANT)


if __name__ == "__main__":
    unittest.main()
