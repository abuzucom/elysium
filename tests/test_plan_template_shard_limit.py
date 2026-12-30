#!/usr/bin/env python3
"""Test the hook coverage time limit for the plan template upgrade shard."""
import unittest
from unittest.mock import patch

from scripts import check_hook_coverage as shard_runner

# The module that holds the plan template upgrade test class.
PLAN_TEMPLATE_MODULE = "tests.test_plan_template_upgrade"
# An ordinary shard that receives the default limit.
ORDINARY_SHARD = ("test_alpha.py::Alpha", "test_alpha.Alpha")
# The shard that the priority list names directly before this one.
EARLIER_PRIORITY_SHARD = (
    "test_merge_checked.py::MergeCheckedTest",
    "test_merge_checked.MergeCheckedTest",
)
# The stand-in runner reports a shard that finishes at once.
INSTANT_SHARD_DURATION_SECONDS = 0


def discover_plan_template_shard() -> tuple[str, str]:
    """Return the runner label and import name for the plan template test class."""
    suite = unittest.TestLoader().loadTestsFromName(PLAN_TEMPLATE_MODULE)
    shards = shard_runner.shards_from_suite(suite)
    if len(shards) != 1:
        raise AssertionError("expected one plan template test class, found %r" % shards)
    label, import_name = shards[0]
    return shard_runner.normalize_shard_label(label), import_name


class PlanTemplateShardLimitTest(unittest.TestCase):
    """The plan template upgrade shard receives the resource time limit."""

    def setUp(self) -> None:
        self.plan_shard = discover_plan_template_shard()

    def test_plan_template_shard_resource_limit(self) -> None:
        observed_timeouts = {}

        def run_shard(_root, _environment, label, _name, timeout, _registry):
            observed_timeouts[label] = timeout
            return shard_runner.TestShardResult(
                label, INSTANT_SHARD_DURATION_SECONDS, 0, "", "", False)

        shards = [ORDINARY_SHARD, self.plan_shard]
        with patch.object(shard_runner, "run_test_shard", side_effect=run_shard):
            problems = shard_runner.run_test_shards(
                ".", {}, workers=1,
                timeout=shard_runner.TEST_SHARD_TIMEOUT_SECONDS,
                test_shards=shards)

        self.assertEqual(problems, [])
        self.assertEqual(observed_timeouts, {
            self.plan_shard[0]: shard_runner.RESOURCE_SHARD_TIMEOUT_SECONDS,
            ORDINARY_SHARD[0]: shard_runner.TEST_SHARD_TIMEOUT_SECONDS,
        })

    def test_plan_template_shard_priority_order(self) -> None:
        shards = [ORDINARY_SHARD, self.plan_shard, EARLIER_PRIORITY_SHARD]
        ordered = shard_runner.prioritize_test_shards(shards)
        self.assertEqual(ordered, [EARLIER_PRIORITY_SHARD, self.plan_shard, ORDINARY_SHARD])


if __name__ == "__main__":
    unittest.main()
