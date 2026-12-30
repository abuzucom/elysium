"""Per-call guard timeouts that stay inside the test shard limit."""
import os

from scripts.check_hook_coverage import read_test_limits

# Each guarded call gets half of the shard limit. A hung call then stops with
# its own TimeoutExpired and names itself before the shard runner kills the
# whole class. The shard limit comes from AGENTS_TEST_SHARD_TIMEOUT_SECONDS,
# so the guard follows a raised limit on slow runners.
SHARD_LIMIT_SHARE = 2


def read_guard_timeout_seconds(environment: dict | None = None) -> float:
    """Return the per-call guard timeout for the shard limit in `environment`.

    The process environment applies when `environment` is None.
    """
    limits = read_test_limits(os.environ if environment is None else environment)
    return limits[1] / SHARD_LIMIT_SHARE
