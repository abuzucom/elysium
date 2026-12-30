#!/usr/bin/env python3
"""The read-only `run api` allow never admits a gh jq filter.

gh evaluates `--jq` with gojq and loads the process environment into
`$ENV` and `env`. A filter such as `env.GH_TOKEN` would print a token, so
every jq filter keeps the earlier prompt.
"""
import unittest

from tests.test_command_execution_gate import _load_gate_module
from tests.test_enforce_branch_name import REPO_ROOT

GATE = _load_gate_module()
PROJECT_DIR = str(REPO_ROOT)
WRAPPER = "python scripts/trusted_gh.py run "

# Each row pairs a request that names a jq filter with the same request
# without the filter. The filtered request asks. The plain request stays on
# the prompt-free allow, so the jq option alone causes the prompt.
JQ_FILTER_PAIRS = (
    ("api user --jq env.GH_TOKEN", "api user"),
    ("api user -q env.GH_TOKEN", "api user"),
    ("api user --jq=env.GH_TOKEN", "api user"),
    ("api user -q=env.GH_TOKEN", "api user"),
    ("api user --jq user", "api user"),
    ("api repos/OWNER/REPO/issues/5 --jq .title", "api repos/OWNER/REPO/issues/5"),
    ("api repos/OWNER/REPO/issues/5 -q .body", "api repos/OWNER/REPO/issues/5"),
    ("api --jq .id repos/OWNER/REPO", "api repos/OWNER/REPO"),
    ("api -X GET repos/OWNER/REPO --jq env", "api -X GET repos/OWNER/REPO"),
    ("api --method GET repos/OWNER/REPO --jq env", "api --method GET repos/OWNER/REPO"),
    (
        "api --paginate repos/OWNER/REPO/issues --jq .[].title",
        "api --paginate repos/OWNER/REPO/issues",
    ),
    (
        "api repos/OWNER/REPO/issues --jq .[].title --paginate",
        "api repos/OWNER/REPO/issues --paginate",
    ),
)

# Each row pairs option-scan arguments that hold a jq option with the same
# arguments without it, and the path the plain arguments yield.
JQ_SCAN_PAIRS = (
    (("user", "--jq", "env"), ("user",), "user"),
    (("-q", "env", "user"), ("user",), "user"),
    (("user", "--jq", "repos"), ("user",), "user"),
    (("user", "--jq=env"), ("user",), "user"),
    (("--jq=env", "repos/OWNER/REPO"), ("repos/OWNER/REPO",), "repos/OWNER/REPO"),
    (("-q=env", "repos/OWNER/REPO"), ("repos/OWNER/REPO",), "repos/OWNER/REPO"),
)

# Each request pairs a jq filter with a shape outside the read allow. None
# may run without a prompt.
JQ_NON_READ_REQUESTS = (
    "api -X POST repos/OWNER/REPO/issues --jq .id",
    "api repos/OWNER/REPO repos/OWNER/OTHER --jq .id",
)

# The gate recognizes no workflow when a command argument depends on shell
# expansion. It returns this empty decision and leaves the command to the
# other shell gates.
UNRECOGNIZED_DECISION = ""


def api_decision(arguments: str) -> str:
    """Return the command gate decision for one wrapper `run` call."""
    decision, _reason = GATE.workflow_decision(WRAPPER + arguments, PROJECT_DIR)
    return decision


class ApiJqFilterTest(unittest.TestCase):
    """A jq filter moves a read from the allow to the prompt."""

    def test_jq_filters_ask(self):
        for filtered, _plain in JQ_FILTER_PAIRS:
            with self.subTest(arguments=filtered):
                self.assertEqual(api_decision(filtered), GATE.ASK)

    def test_plain_requests_stay_allowed(self):
        for _filtered, plain in JQ_FILTER_PAIRS:
            with self.subTest(arguments=plain):
                self.assertEqual(api_decision(plain), GATE.ALLOW)

    def test_env_expansion_not_recognized(self):
        self.assertEqual(api_decision("api user --jq $ENV"), UNRECOGNIZED_DECISION)

    def test_jq_non_reads_not_allowed(self):
        for arguments in JQ_NON_READ_REQUESTS:
            with self.subTest(arguments=arguments):
                self.assertNotEqual(api_decision(arguments), GATE.ALLOW)

    def test_option_scan_rejects_jq(self):
        for filtered, _plain, _path in JQ_SCAN_PAIRS:
            with self.subTest(arguments=filtered):
                self.assertEqual(GATE._api_read_path(filtered), "")

    def test_option_scan_without_jq(self):
        for _filtered, plain, path in JQ_SCAN_PAIRS:
            with self.subTest(arguments=plain):
                self.assertEqual(GATE._api_read_path(plain), path)


if __name__ == "__main__":
    unittest.main()
