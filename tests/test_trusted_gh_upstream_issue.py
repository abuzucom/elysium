#!/usr/bin/env python3
"""Issue creation in an upstream core repository over REST."""
import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from tests.test_command_execution_gate import _load_gate_module

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPOSITORY_ROOT / "scripts"))

import trusted_gh

GATE = _load_gate_module()
# The adopting checkout has its own origin. The upstream target differs.
ORIGIN_REPOSITORY = "abuzucom/infiniteprep"
CORE_REPOSITORIES = (
    "abuzucom/agents",
    "abuzucom/agents-personas",
    "abuzucom/pi-neapple-pizza",
    "abuzucom/portableops",
)
UPSTREAM = "abuzucom/agents"
NON_CORE_REPOSITORY = "example-owner/example-repo"
NON_CORE_REFUSAL = (
    "error: --repo must name a core repository with a .comment-drafts/ body: "
    "abuzucom/agents, abuzucom/agents-personas, abuzucom/pi-neapple-pizza, "
    "abuzucom/portableops\n"
)
HEAD_BRANCH = "fix/example-change"
DRAFT_ARGUMENT = ".comment-drafts/body.md"
DRAFT_TEXT = "Summary line.\nDetail line.\n"
ISSUE_TITLE = "Wrapper refuses upstream issues"
USAGE_EXIT_CODE = 2
SAFE_DRAFT_OPEN = trusted_gh._safe_draft_open_supported()
NO_SAFE_DRAFT_OPEN = "this platform lacks dir_fd and O_NOFOLLOW, so body reads refuse"


def completed(stdout: str = "", stderr: str = "", returncode: int = 0):
    """Return a fixed GitHub CLI result."""
    return subprocess.CompletedProcess([], returncode, stdout, stderr)


def create_call(repository: str) -> list:
    """Return the REST CLI arguments for an issue create in one repository."""
    return ["api", "-X", "POST", f"repos/{repository}/issues", "--input", "-"]


def issue_create(*target: str) -> list:
    """Return `issue create` arguments with an optional target option pair."""
    return ["issue", "create", *target, "--title", ISSUE_TITLE, "--body-file", DRAFT_ARGUMENT]


class UpstreamIssueHarness(unittest.TestCase):
    """Run `trusted_gh.py run` in a temporary checkout with a recording CLI."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        git_dir = self.root / ".git"
        git_dir.mkdir()
        (git_dir / "HEAD").write_text(f"ref: refs/heads/{HEAD_BRANCH}\n", encoding="utf-8")
        drafts = self.root / trusted_gh.COMMENT_DRAFT_DIRECTORY
        drafts.mkdir()
        (drafts / "body.md").write_bytes(DRAFT_TEXT.encode("ascii"))
        self.calls = []
        self.inputs = []

    def run_wrapper(self, argv: list, response_repository: str = UPSTREAM) -> tuple[int, str, str]:
        """Run main() with `run` arguments and return code and both streams."""
        url = f"https://github.com/{response_repository}/issues/9"
        response = completed(stdout=json.dumps({"html_url": url}))

        def record(_repo_root, arguments, **keywords):
            self.calls.append(list(arguments))
            self.inputs.append(keywords.get("input_text"))
            return response

        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.object(sys, "argv", ["trusted_gh.py", "run", *argv]), \
                patch.object(trusted_gh.os, "getcwd", return_value=str(self.root)), \
                patch.object(trusted_gh, "repository_target", return_value=ORIGIN_REPOSITORY), \
                patch.object(trusted_gh, "verify_account", return_value=None), \
                patch.object(trusted_gh, "run_gh", side_effect=record), \
                redirect_stdout(stdout), redirect_stderr(stderr):
            code = trusted_gh.main()
        return code, stdout.getvalue(), stderr.getvalue()

    def sent_payloads(self) -> list:
        """Return every JSON request body sent on stdin."""
        return [json.loads(text) for text in self.inputs if text is not None]


@unittest.skipUnless(SAFE_DRAFT_OPEN, NO_SAFE_DRAFT_OPEN)
class UpstreamIssueCreateTest(UpstreamIssueHarness):
    """`issue create --repo <core repository>` posts to that repository over REST."""

    def test_each_core_repository_posts(self):
        for repository in CORE_REPOSITORIES:
            with self.subTest(repository=repository):
                self.calls.clear()
                self.inputs.clear()
                code, stdout, _stderr = self.run_wrapper(issue_create("--repo", repository), repository)
                self.assertEqual(code, 0)
                self.assertEqual(self.calls, [create_call(repository)])
                self.assertEqual(self.sent_payloads(), [{"body": DRAFT_TEXT, "title": ISSUE_TITLE}])
                self.assertEqual(stdout, f"https://github.com/{repository}/issues/9\n")

    def test_short_repo_option_posts(self):
        code, _stdout, _stderr = self.run_wrapper(issue_create("-R", UPSTREAM))
        self.assertEqual(code, 0)
        self.assertEqual(self.calls, [create_call(UPSTREAM)])

    def test_option_order_is_free(self):
        argv = ["issue", "create", "--title", ISSUE_TITLE, "--body-file", DRAFT_ARGUMENT,
                "--repo", UPSTREAM]
        code, _stdout, _stderr = self.run_wrapper(argv)
        self.assertEqual(code, 0)
        self.assertEqual(self.calls, [create_call(UPSTREAM)])

    def test_target_case_is_canonical(self):
        code, _stdout, _stderr = self.run_wrapper(issue_create("--repo", "Abuzucom/Agents"))
        self.assertEqual(code, 0)
        self.assertEqual(self.calls, [create_call(UPSTREAM)])

    def test_origin_default_stays(self):
        code, _stdout, _stderr = self.run_wrapper(issue_create(), ORIGIN_REPOSITORY)
        self.assertEqual(code, 0)
        self.assertEqual(self.calls, [create_call(ORIGIN_REPOSITORY)])


@unittest.skipUnless(SAFE_DRAFT_OPEN, NO_SAFE_DRAFT_OPEN)
class NonCoreTargetRefusalTest(UpstreamIssueHarness):
    """A target outside the core list never reaches the CLI with a draft body."""

    def test_non_core_target_refused(self):
        code, _stdout, stderr = self.run_wrapper(issue_create("--repo", NON_CORE_REPOSITORY))
        self.assertEqual(code, USAGE_EXIT_CODE)
        self.assertEqual(self.calls, [])
        for repository in CORE_REPOSITORIES:
            self.assertIn(repository, stderr)
        self.assertIn("error: --repo must name a core repository", stderr)
        self.assertIn(trusted_gh.COMMENT_DRAFT_DIRECTORY, stderr)
        self.assertEqual(stderr, NON_CORE_REFUSAL)
        # The wrapper cuts error text at MAX_REPORTED_PATH characters. The
        # whole refusal must fit, or the agent loses part of the core list.
        refusal = stderr.removeprefix("error: ").rstrip("\n")
        self.assertLessEqual(len(refusal), trusted_gh.MAX_REPORTED_PATH)

    def test_short_non_core_target_named(self):
        code, _stdout, stderr = self.run_wrapper(issue_create("-R", NON_CORE_REPOSITORY))
        self.assertEqual(code, USAGE_EXIT_CODE)
        self.assertEqual(self.calls, [])
        self.assertIn("error: -R must name a core repository", stderr)

    def test_repeated_target_refused(self):
        argv = issue_create("--repo", UPSTREAM, "--repo", "abuzucom/portableops")
        code, _stdout, stderr = self.run_wrapper(argv)
        self.assertEqual(code, USAGE_EXIT_CODE)
        self.assertEqual(self.calls, [])
        self.assertIn("error: an option repeats or lacks a value", stderr)

    def test_edit_target_stays_unmapped(self):
        argv = ["issue", "edit", "5", "--repo", UPSTREAM, "--body-file", DRAFT_ARGUMENT]
        code, _stdout, stderr = self.run_wrapper(argv)
        self.assertEqual(code, USAGE_EXIT_CODE)
        self.assertEqual(self.calls, [])
        self.assertIn("error: --repo is outside the REST form", stderr)
        self.assertIn("issue edit <n> --body-file", stderr)

    def test_option_value_is_not_target(self):
        # `--repo` here is the title value, so the refusal must name the
        # option that really falls outside the REST form.
        argv = ["issue", "create", "--title", "--repo", "--body-file", DRAFT_ARGUMENT,
                "--assignee", "someone"]
        code, _stdout, stderr = self.run_wrapper(argv)
        self.assertEqual(code, USAGE_EXIT_CODE)
        self.assertEqual(self.calls, [])
        self.assertIn("error: --assignee is outside the REST form", stderr)
        self.assertNotIn("must name a core repository", stderr)

    def test_mixed_spelling_repeat_refused(self):
        # `--repo` and `-R` share one key, so the second spelling is a repeat.
        argv = issue_create("--repo", UPSTREAM, "-R", "abuzucom/portableops")
        code, _stdout, stderr = self.run_wrapper(argv)
        self.assertEqual(code, USAGE_EXIT_CODE)
        self.assertEqual(self.calls, [])
        self.assertIn("error: an option repeats or lacks a value", stderr)
        self.assertNotIn("must name a core repository", stderr)

    def test_no_target_gets_generic_refusal(self):
        argv = issue_create("--assignee", "someone")
        code, _stdout, stderr = self.run_wrapper(argv)
        self.assertEqual(code, USAGE_EXIT_CODE)
        self.assertEqual(self.calls, [])
        self.assertIn("error: --assignee is outside the REST form", stderr)
        self.assertNotIn("must name a core repository", stderr)

    def test_valueless_target_gets_generic_refusal(self):
        argv = [*issue_create(), "--repo"]
        code, _stdout, stderr = self.run_wrapper(argv)
        self.assertEqual(code, USAGE_EXIT_CODE)
        self.assertEqual(self.calls, [])
        self.assertIn("error: an option repeats or lacks a value", stderr)
        self.assertNotIn("must name a core repository", stderr)

    def test_absolute_body_core_target_refused(self):
        # The REST form reads only `.comment-drafts/<name>`. An absolute body
        # with a core target fails closed and never reaches gh over GraphQL.
        absolute_body = str(self.root / trusted_gh.COMMENT_DRAFT_DIRECTORY / "body.md")
        argv = ["issue", "create", "--repo", UPSTREAM, "--title", ISSUE_TITLE,
                "--body-file", absolute_body]
        code, _stdout, stderr = self.run_wrapper(argv)
        self.assertEqual(code, USAGE_EXIT_CODE)
        self.assertEqual(self.calls, [])
        self.assertIn("error: comment body file must be .comment-drafts/<name>", stderr)


class UpstreamRestCallTargetTest(unittest.TestCase):
    """The REST call builder accepts only a core repository as its target."""

    def test_non_core_override_refused(self):
        with patch.object(trusted_gh, "repository_target", return_value=ORIGIN_REPOSITORY), \
                patch.object(trusted_gh, "refuse_ci_label_mention", return_value=None):
            with self.assertRaises(trusted_gh.RestWriteError):
                trusted_gh._rest_call(REPOSITORY_ROOT, "POST", "issues", {"title": "T"},
                                      NON_CORE_REPOSITORY)

    def test_core_override_builds_endpoint(self):
        with patch.object(trusted_gh, "repository_target", return_value=ORIGIN_REPOSITORY), \
                patch.object(trusted_gh, "refuse_ci_label_mention", return_value=None):
            arguments, _body = trusted_gh._rest_call(REPOSITORY_ROOT, "POST", "issues",
                                                     {"title": "T"}, UPSTREAM)
        self.assertEqual(arguments, create_call(UPSTREAM))


class UpstreamIssueGateVerdictTest(unittest.TestCase):
    """The command gate routes an upstream issue create to consent."""

    def test_upstream_create_asks(self):
        project = str(REPOSITORY_ROOT)
        for repository in CORE_REPOSITORIES:
            command = ("python scripts/trusted_gh.py run issue create --repo "
                       f"{repository} --title Report --body-file {DRAFT_ARGUMENT}")
            with self.subTest(command=command):
                decision, _reason = GATE.workflow_decision(command, project)
                self.assertEqual(decision, "ask")


if __name__ == "__main__":
    unittest.main()
