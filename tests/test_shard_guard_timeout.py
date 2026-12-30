#!/usr/bin/env python3
"""A per-call guard timeout stays below the shard limit it runs under."""
import unittest

try:
    from tests.shard_guard_timeout import SHARD_LIMIT_SHARE, read_guard_timeout_seconds
except ImportError:
    from shard_guard_timeout import SHARD_LIMIT_SHARE, read_guard_timeout_seconds

from scripts.check_hook_coverage import (TEST_SHARD_TIMEOUT_SECONDS, TIMEOUT_VARIABLE,
                                         ShardLimitError)

WINDOWS_SHARD_SECONDS = 90
MALFORMED_LIMITS = ("ninety", "0", "601", " 90")


class GuardTimeoutTest(unittest.TestCase):
    """The guard takes half of the shard limit from the environment."""

    def test_default_limit_halves(self):
        expected = TEST_SHARD_TIMEOUT_SECONDS / SHARD_LIMIT_SHARE
        self.assertEqual(read_guard_timeout_seconds({}), expected)

    def test_raised_limit_halves(self):
        environment = {TIMEOUT_VARIABLE: str(WINDOWS_SHARD_SECONDS)}
        expected = WINDOWS_SHARD_SECONDS / SHARD_LIMIT_SHARE
        self.assertEqual(read_guard_timeout_seconds(environment), expected)

    def test_guard_stays_below_limit(self):
        environment = {TIMEOUT_VARIABLE: str(WINDOWS_SHARD_SECONDS)}
        self.assertLess(read_guard_timeout_seconds(environment), WINDOWS_SHARD_SECONDS)

    def test_malformed_limit_raises(self):
        for value in MALFORMED_LIMITS:
            with self.subTest(value=value):
                with self.assertRaises(ShardLimitError):
                    read_guard_timeout_seconds({TIMEOUT_VARIABLE: value})


if __name__ == "__main__":
    unittest.main()
