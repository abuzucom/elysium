#!/usr/bin/env python3
"""The gh gate reads clustered and attached short options the way gh does."""
import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "hooks"))

import _gate_core
from scripts import trusted_gh

OWNER = "example-owner"
EXTERNAL = "other-owner/other-repo"
POLICY_DENIAL_EXIT_CODE = 2
ALLOW = ("", "")
MUTATION = ("deny", "gh api can mutate hosted GitHub resources")
FIELD = ("deny", "gh api fields default to a state-changing request")
UNLISTED = ("deny", "gh api carries an option outside the gate's reviewed list")
LABEL = ("deny", "agents never add, remove, or change labels (Rule 23)")
TOKEN = ("deny", "gh auth prints the account token into agent context")
EXTERNAL_REASON = "targets other-owner, an owner outside this repository"


def verdict(args: list) -> tuple:
    """Return the decision and reason for one GitHub CLI argument list."""
    return _gate_core.github_cli_verdict(args, repo_owner=OWNER)


class ApiClusterTest(unittest.TestCase):
    """A mutating API request denies in every short option spelling."""

    def test_clustered_method_denies(self):
        for args in (["api", "repos/o/r", "-iXDELETE"],
                     ["api", "repos/o/r", "-iX", "DELETE"],
                     ["api", "repos/o/r", "-iX=DELETE"],
                     ["api", "-X", "GET", "-iXPOST", "repos/o/r"],
                     ["api", "-X", "DELETE", "-X", "GET", "repos/o/r"]):
            with self.subTest(args=args):
                self.assertEqual(verdict(args), MUTATION)

    def test_attached_field_denies(self):
        for args in (["api", "repos/o/r/issues/1/labels", "-flabels[]=bug"],
                     ["api", "repos/o/r/issues", "-Ftitle=x"],
                     ["api", "repos/o/r/issues", "-if", "title=x"],
                     ["api", "graphql", "-Fquery=@query.txt"]):
            with self.subTest(args=args):
                self.assertEqual(verdict(args), FIELD)

    def test_unknown_api_option_denies(self):
        for option in ("--unlisted", "--unlisted=x", "-z", "-iz", "-x"):
            with self.subTest(option=option):
                self.assertEqual(verdict(["api", "repos/o/r", option]), UNLISTED)

    def test_get_forms_pass(self):
        for args in (["api", "-iXGET", "repos/o/r"],
                     ["api", "-XGET", "search/issues", "-fq=x"],
                     ["api", "repos/o/r", "--jq", ".id"],
                     ["api", "repos/o/r", "-q.id"],
                     ["api", "repos/o/r", "-HAccept: application/json"],
                     ["api", "repos/o/r", "--cache", "1h", "--paginate"]):
            with self.subTest(args=args):
                self.assertEqual(verdict(args), ALLOW)


class WriteClusterTest(unittest.TestCase):
    """Label, token, base, and target options deny or ask inside a cluster."""

    def test_clustered_label_denies(self):
        for args in (["pr", "create", "-dl", "bug"],
                     ["pr", "create", "-dlbug"],
                     ["pr", "create", "-dfl=bug"],
                     ["issue", "create", "-wl", "bug"]):
            with self.subTest(args=args):
                self.assertEqual(verdict(args), LABEL)

    def test_attached_text_keeps_verdict(self):
        for args in (["pr", "create", "-dtall titles"],
                     ["pr", "create", "-dbplain body"]):
            with self.subTest(args=args):
                self.assertEqual(verdict(args), ALLOW)

    def test_clustered_token_display_denies(self):
        for args in (["auth", "status", "-at"], ["auth", "status", "-ta"]):
            with self.subTest(args=args):
                self.assertEqual(verdict(args), TOKEN)

    def test_hostname_value_passes(self):
        # -h takes a value, so gh reads the t in -aht as the host name.
        self.assertEqual(verdict(["auth", "status", "-aht"]), ALLOW)

    def test_clustered_base_denies(self):
        with tempfile.TemporaryDirectory() as root:
            for option in (["-dBfeature/x"], ["-dB", "feature/x"], ["-dB=feature/x"]):
                with self.subTest(option=option):
                    decision, reason = _gate_core.pull_request_base_verdict(
                        ["pr", "create", *option], root)
                    self.assertEqual(decision, "deny")
                    self.assertIn("base `feature/x` is not a stable branch", reason)
            self.assertEqual(
                _gate_core.pull_request_base_verdict(["pr", "create", "-dBmain"], root), ALLOW)

    def test_clustered_target_asks(self):
        # Each command has its own letters. Every command accepts -R.
        for args in (["pr", "create", f"-dR{EXTERNAL}"],
                     ["pr", "edit", "1", f"-R{EXTERNAL}"],
                     ["pr", "review", "1", f"-aR{EXTERNAL}"],
                     ["pr", "comment", "1", f"-wR{EXTERNAL}"],
                     ["pr", "close", "1", f"-dR{EXTERNAL}"],
                     ["pr", "reopen", "1", f"-R{EXTERNAL}"],
                     ["issue", "comment", "1", "-wR", EXTERNAL],
                     ["issue", "close", "1", f"-R={EXTERNAL}"],
                     ["issue", "reopen", "1", f"-R{EXTERNAL}"]):
            with self.subTest(args=args):
                decision, reason = verdict(args)
                self.assertEqual(decision, "ask")
                self.assertIn(EXTERNAL_REASON, reason)


class WrapperClusterTest(unittest.TestCase):
    """The wrapper refuses the same forms without any client hook."""

    def test_wrapper_refuses_clusters(self):
        for args, expected in ((["api", "repos/o/r", "-iXDELETE"], MUTATION),
                               (["api", "repos/o/r/issues/1/labels", "-flabels[]=bug"], FIELD),
                               (["pr", "create", "-dl", "bug"], LABEL)):
            with self.subTest(args=args), patch.object(trusted_gh, "run_gh") as run_gh, \
                    contextlib.redirect_stderr(io.StringIO()) as stderr:
                code = trusted_gh._run_requested_command(REPO_ROOT, args)
                self.assertEqual(code, POLICY_DENIAL_EXIT_CODE)
                self.assertIn(f"denied by policy: {expected[1]}", stderr.getvalue())
                run_gh.assert_not_called()


if __name__ == "__main__":
    unittest.main()
