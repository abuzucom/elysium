#!/usr/bin/env python3
"""Test the hook coverage time limit for the checked merge helper shard."""
import unittest
from unittest.mock import patch

from scripts import check_hook_coverage as shard_runner

# The module that holds the merge helper test class.
MERGE_CHECKED_MODULE = "tests.test_merge_checked"
# An ordinary shard that receives the default limit.
ORDINARY_SHARD = ("test_alpha.py::Alpha", "test_alpha.Alpha")
# A slow shard that the priority list names before the merge helper shard.
EARLIER_PRIORITY_SHARD = (
    "test_pi_client_gate.py::PiClientGateTest",
    "test_pi_client_gate.PiClientGateTest",
)
SHARD_DURATION_SECONDS = 0


def discover_merge_checked_shard() -> tuple[str, str]:
    """Return the runner label and import name for the merge helper test class."""
    suite = unittest.TestLoader().loadTestsFromName(MERGE_CHECKED_MODULE)
    shards = shard_runner.shards_from_suite(suite)
    if len(shards) != 1:
        raise AssertionError("expected one merge helper test class, found %r" % shards)
    label, import_name = shards[0]
    return shard_runner.normalize_shard_label(label), import_name


class MergeCheckedShardLimitTest(unittest.TestCase):
    """The checked merge helper shard receives the resource time limit."""

    def setUp(self) -> None:
        self.merge_shard = discover_merge_checked_shard()

    def test_merge_checked_shard_resource_limit(self) -> None:
        observed_timeouts = {}

        def run_shard(_root, _environment, label, _name, timeout, _registry):
            observed_timeouts[label] = timeout
            return shard_runner.TestShardResult(
                label, SHARD_DURATION_SECONDS, 0, "", "", False)

        shards = [ORDINARY_SHARD, self.merge_shard]
        with patch.object(shard_runner, "run_test_shard", side_effect=run_shard):
            problems = shard_runner.run_test_shards(
                ".", {}, workers=1,
                timeout=shard_runner.TEST_SHARD_TIMEOUT_SECONDS,
                test_shards=shards)

        self.assertEqual(problems, [])
        self.assertEqual(observed_timeouts, {
            self.merge_shard[0]: shard_runner.RESOURCE_SHARD_TIMEOUT_SECONDS,
            ORDINARY_SHARD[0]: shard_runner.TEST_SHARD_TIMEOUT_SECONDS,
        })

    def test_merge_checked_shard_priority_order(self) -> None:
        shards = [ORDINARY_SHARD, self.merge_shard, EARLIER_PRIORITY_SHARD]
        ordered = shard_runner.prioritize_test_shards(shards)
        self.assertEqual(ordered, [EARLIER_PRIORITY_SHARD, self.merge_shard, ORDINARY_SHARD])


if __name__ == "__main__":
    unittest.main()
