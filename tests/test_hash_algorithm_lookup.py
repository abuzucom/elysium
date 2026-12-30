#!/usr/bin/env python3
"""The hash algorithm reader asks GitHub which algorithm a repository uses.

A 64-character action pin names a commit only in a SHA-256 repository. The
reader answers that question through one REST endpoint. Every failure raises
one error type. A caller fails the pin on that error. The tests run the real
reader against a loopback stand-in for the endpoint.
"""
import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

try:
    from tests.hash_algorithm_server import HashAlgorithmServer
except ImportError:
    from hash_algorithm_server import HashAlgorithmServer

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import _hash_algorithm

SHA256_REPOSITORY = "example-owner/sha256-action"
SHA1_REPOSITORY = "example-owner/sha1-action"
MOVED_REPOSITORY = "example-owner/moved-action"
SLOW_REPOSITORY = "example-owner/slow-action"
ABSENT_REPOSITORY = "example-owner/absent-action"
TOKEN = "fixture-token"
SHA1_HEX_LENGTH = 40
SHA256_HEX_LENGTH = 64
COMMIT_ID = "c3" * (SHA256_HEX_LENGTH // 2)
OTHER_COMMIT_ID = "d4" * (SHA256_HEX_LENGTH // 2)
HTTP_OK = 200
HTTP_MOVED = 301
HTTP_FORBIDDEN = 403
CLIENT_TIMEOUT_SECONDS = 0.2
SERVER_DELAY_SECONDS = 1.0
DEFAULT_REQUEST_BOUND = 50


class ReaderFixture(unittest.TestCase):
    """Start the loopback stand-in and build a reader for it."""

    def setUp(self):
        self.server = HashAlgorithmServer()
        self.addCleanup(self.server.stop)
        self.server.report(SHA256_REPOSITORY, "sha256")
        self.server.report(SHA1_REPOSITORY, "sha1")

    def reader(self, token: str = "") -> _hash_algorithm.HashAlgorithmReader:
        """Return a reader bound to the stand-in."""
        return _hash_algorithm.HashAlgorithmReader(
            api_url=self.server.url, token=token,
            timeout_seconds=CLIENT_TIMEOUT_SECONDS)

    def assert_lookup_fails(self, repository: str, expected: str) -> None:
        """Assert one lookup raises the reader error with the expected text."""
        with self.assertRaisesRegex(_hash_algorithm.HashAlgorithmError, expected):
            self.reader().read(repository)


class AnswerTest(ReaderFixture):
    """The reader returns the algorithm that the endpoint reports."""

    def test_sha256_repository_reads_sha256(self):
        self.assertEqual(self.reader().read(SHA256_REPOSITORY), "sha256")

    def test_sha1_repository_reads_sha1(self):
        self.assertEqual(self.reader().read(SHA1_REPOSITORY), "sha1")

    def test_request_names_the_endpoint(self):
        self.reader().read(SHA256_REPOSITORY)
        self.assertEqual(
            self.server.requests, [(f"/repos/{SHA256_REPOSITORY}/hash-algorithm", None)])

    def test_repeat_read_uses_one_request(self):
        reader = self.reader()
        reader.read(SHA256_REPOSITORY)
        reader.read(SHA256_REPOSITORY)
        self.assertEqual(len(self.server.requests), 1)

    def test_other_letter_case_reuses_answer(self):
        reader = self.reader()
        self.assertEqual(reader.read(SHA256_REPOSITORY), "sha256")
        self.assertEqual(reader.read(SHA256_REPOSITORY.upper()), "sha256")
        self.assertEqual(
            self.server.requests, [(f"/repos/{SHA256_REPOSITORY}/hash-algorithm", None)])

    def test_token_travels_as_bearer(self):
        reader = _hash_algorithm.HashAlgorithmReader(token=TOKEN)
        request = reader.build_request(SHA256_REPOSITORY)
        self.assertEqual(request.get_header("Authorization"), f"Bearer {TOKEN}")
        self.assertEqual(
            request.full_url,
            f"https://api.github.com/repos/{SHA256_REPOSITORY}/hash-algorithm")

    def test_loopback_request_has_no_token(self):
        self.reader(token=TOKEN).read(SHA256_REPOSITORY)
        self.assertEqual(
            self.server.requests, [(f"/repos/{SHA256_REPOSITORY}/hash-algorithm", None)])

    def test_environment_token_reaches_request(self):
        with patch.dict(os.environ, {_hash_algorithm.TOKEN_VARIABLE: TOKEN}):
            reader = _hash_algorithm.HashAlgorithmReader()
        request = reader.build_request(SHA256_REPOSITORY)
        self.assertEqual(request.get_header("Authorization"), f"Bearer {TOKEN}")

    def test_absent_token_sends_no_header(self):
        environment = {name: value for name, value in os.environ.items()
                       if name != _hash_algorithm.TOKEN_VARIABLE}
        with patch.dict(os.environ, environment, clear=True):
            reader = _hash_algorithm.HashAlgorithmReader()
        request = reader.build_request(SHA256_REPOSITORY)
        self.assertIsNone(request.get_header("Authorization"))


class FailureTest(ReaderFixture):
    """Every failed lookup raises the reader error."""

    def test_unknown_repository_fails(self):
        self.assert_lookup_fails(ABSENT_REPOSITORY, "GitHub answered 404")

    def test_forbidden_answer_fails(self):
        self.server.answer(SHA256_REPOSITORY, HTTP_FORBIDDEN, b"{}")
        self.assert_lookup_fails(SHA256_REPOSITORY, "GitHub answered 403")

    def test_redirect_is_not_followed(self):
        self.server.answer(MOVED_REPOSITORY, HTTP_MOVED, b"{}",
                           location=f"/repos/{SHA256_REPOSITORY}/hash-algorithm")
        self.assert_lookup_fails(MOVED_REPOSITORY, "GitHub answered 301")
        self.assertEqual(len(self.server.requests), 1)

    def test_slow_answer_fails(self):
        self.server.answer(SLOW_REPOSITORY, HTTP_OK, b"{}", delay_seconds=SERVER_DELAY_SECONDS)
        self.assert_lookup_fails(SLOW_REPOSITORY, "GitHub is unreachable")

    def test_oversized_answer_fails(self):
        body = b" " * (_hash_algorithm.MAX_RESPONSE_BYTES + 1)
        self.server.answer(SHA256_REPOSITORY, HTTP_OK, body)
        self.assert_lookup_fails(SHA256_REPOSITORY, "oversized answer")

    def test_malformed_answers_fail(self):
        bodies = (
            b"{not json",
            b"[]",
            json.dumps({"hash_algorithm": "sha3"}).encode("utf-8"),
            json.dumps({"algorithm": "sha256"}).encode("utf-8"),
        )
        for body in bodies:
            with self.subTest(body=body):
                self.server.answer(SHA256_REPOSITORY, HTTP_OK, body)
                self.assert_lookup_fails(SHA256_REPOSITORY, "unexpected answer")

    def test_failed_lookup_sends_new_request(self):
        reader = self.reader()
        for _attempt in range(2):
            with self.assertRaises(_hash_algorithm.HashAlgorithmError):
                reader.read(ABSENT_REPOSITORY)
        self.assertEqual(len(self.server.requests), 2)

    def test_lookup_recovers_after_failure(self):
        reader = self.reader()
        with self.assertRaises(_hash_algorithm.HashAlgorithmError):
            reader.read(ABSENT_REPOSITORY)
        self.server.report(ABSENT_REPOSITORY, "sha256")
        self.assertEqual(reader.read(ABSENT_REPOSITORY), "sha256")


class RepositoryNameTest(ReaderFixture):
    """A malformed repository name sends no request."""

    def test_malformed_names_send_nothing(self):
        names = (
            "", "example-owner", "example-owner/", "/sha256-action",
            "example-owner/..", "example-owner/a/b", "example-owner/a?b",
            "example owner/sha256-action", "-owner/sha256-action",
        )
        for name in names:
            with self.subTest(name=name):
                self.assert_lookup_fails(name, "names no owner/name repository")
        self.assertEqual(self.server.requests, [])


class RequestBoundTest(ReaderFixture):
    """One reader sends a bounded number of requests."""

    def bounded_reader(self, max_requests: int) -> _hash_algorithm.HashAlgorithmReader:
        """Return a reader for the stand-in with a small request bound."""
        return _hash_algorithm.HashAlgorithmReader(
            api_url=self.server.url, token="",
            timeout_seconds=CLIENT_TIMEOUT_SECONDS, max_requests=max_requests)

    def test_lookup_past_bound_sends_nothing(self):
        reader = self.bounded_reader(max_requests=2)
        for name in ("example-owner/absent-one", "example-owner/absent-two"):
            with self.assertRaisesRegex(_hash_algorithm.HashAlgorithmError, "GitHub answered 404"):
                reader.read(name)
        with self.assertRaisesRegex(
                _hash_algorithm.HashAlgorithmError, "limit of 2 requests"):
            reader.read(SHA256_REPOSITORY)
        self.assertEqual(len(self.server.requests), 2)

    def test_answered_repository_reads_past_bound(self):
        reader = self.bounded_reader(max_requests=1)
        self.assertEqual(reader.read(SHA256_REPOSITORY), "sha256")
        self.assertEqual(reader.read(SHA256_REPOSITORY), "sha256")
        self.assertEqual(len(self.server.requests), 1)

    def test_malformed_name_uses_no_request(self):
        reader = self.bounded_reader(max_requests=1)
        with self.assertRaisesRegex(
                _hash_algorithm.HashAlgorithmError, "names no owner/name repository"):
            reader.read("example-owner")
        self.assertEqual(reader.read(SHA256_REPOSITORY), "sha256")

    def test_default_bound_is_fifty(self):
        self.assertEqual(_hash_algorithm.MAX_REQUESTS, DEFAULT_REQUEST_BOUND)


class CommitCheckTest(ReaderFixture):
    """The reader confirms that a 64-character pin names a commit object.

    The Git commit endpoint accepts only commit IDs. A branch or a tag with
    a 64-character name gets a 404 answer there.
    """

    def commit_path(self, commit_id: str) -> str:
        """Return the request path for one commit of the SHA-256 repository."""
        return f"/repos/{SHA256_REPOSITORY}/git/commits/{commit_id}"

    def assert_commit_fails(self, commit_id: str, expected: str) -> None:
        """Assert one commit check raises the reader error with the expected text."""
        with self.assertRaisesRegex(_hash_algorithm.HashAlgorithmError, expected):
            self.reader().verify_commit(SHA256_REPOSITORY, commit_id)

    def test_existing_commit_passes(self):
        self.server.report_commit(SHA256_REPOSITORY, COMMIT_ID)
        self.assertIsNone(self.reader().verify_commit(SHA256_REPOSITORY, COMMIT_ID))
        self.assertEqual(self.server.requests, [(self.commit_path(COMMIT_ID), None)])

    def test_absent_commit_fails(self):
        self.assert_commit_fails(COMMIT_ID, "GitHub answered 404 for commit")

    def test_other_object_id_fails(self):
        self.server.report_commit(SHA256_REPOSITORY, COMMIT_ID, named_id=OTHER_COMMIT_ID)
        self.assert_commit_fails(COMMIT_ID, "unexpected answer for commit")

    def test_malformed_commit_answers_fail(self):
        bodies = (b"{not json", b"[]", json.dumps({"sha": 5}).encode("utf-8"), b"{}")
        for body in bodies:
            with self.subTest(body=body):
                self.server.answer_commit(SHA256_REPOSITORY, COMMIT_ID, HTTP_OK, body)
                self.assert_commit_fails(COMMIT_ID, "unexpected answer for commit")

    def test_malformed_commit_id_sends_nothing(self):
        for commit_id in ("main", "a" * SHA1_HEX_LENGTH, "g" * SHA256_HEX_LENGTH, ""):
            with self.subTest(commit_id=commit_id):
                self.assert_commit_fails(commit_id, "holds no 64-character commit ID")
        self.assertEqual(self.server.requests, [])

    def test_repeat_check_uses_one_request(self):
        self.server.report_commit(SHA256_REPOSITORY, COMMIT_ID)
        reader = self.reader()
        reader.verify_commit(SHA256_REPOSITORY, COMMIT_ID)
        reader.verify_commit(SHA256_REPOSITORY, COMMIT_ID)
        self.assertEqual(len(self.server.requests), 1)

    def test_uppercase_pin_matches_answer(self):
        self.server.report_commit(SHA256_REPOSITORY, COMMIT_ID.upper(), named_id=COMMIT_ID)
        self.assertIsNone(self.reader().verify_commit(SHA256_REPOSITORY, COMMIT_ID.upper()))

    def test_long_commit_answer_passes(self):
        document = {"sha": COMMIT_ID, "message": "m" * (_hash_algorithm.MAX_RESPONSE_BYTES * 2)}
        self.server.answer_commit(
            SHA256_REPOSITORY, COMMIT_ID, HTTP_OK, json.dumps(document).encode("utf-8"))
        self.assertIsNone(self.reader().verify_commit(SHA256_REPOSITORY, COMMIT_ID))

    def test_oversized_commit_answer_fails(self):
        body = b" " * (_hash_algorithm.MAX_COMMIT_RESPONSE_BYTES + 1)
        self.server.answer_commit(SHA256_REPOSITORY, COMMIT_ID, HTTP_OK, body)
        self.assert_commit_fails(COMMIT_ID, "oversized answer for commit")

    def test_commit_check_spends_bound(self):
        self.server.report_commit(SHA256_REPOSITORY, COMMIT_ID)
        reader = _hash_algorithm.HashAlgorithmReader(
            api_url=self.server.url, token="",
            timeout_seconds=CLIENT_TIMEOUT_SECONDS, max_requests=1)
        self.assertEqual(reader.read(SHA256_REPOSITORY), "sha256")
        with self.assertRaisesRegex(_hash_algorithm.HashAlgorithmError, "limit of 1 requests"):
            reader.verify_commit(SHA256_REPOSITORY, COMMIT_ID)
        self.assertEqual(len(self.server.requests), 1)

    def test_commit_request_carries_token(self):
        reader = _hash_algorithm.HashAlgorithmReader(token=TOKEN)
        request = reader.build_commit_request(SHA256_REPOSITORY, COMMIT_ID)
        self.assertEqual(request.get_header("Authorization"), f"Bearer {TOKEN}")
        self.assertEqual(
            request.full_url,
            f"https://api.github.com/repos/{SHA256_REPOSITORY}/git/commits/{COMMIT_ID}")


class LongPinTest(ReaderFixture):
    """A 64-character pin passes only for a real commit of a SHA-256 repository."""

    def find_problem(self, repository: str, commit_id: str) -> str:
        """Return the pin problem that the reader reports for one reference."""
        return _hash_algorithm.find_long_pin_problem(f"{repository}@{commit_id}", self.reader())

    def test_real_commit_has_no_problem(self):
        self.server.report_commit(SHA256_REPOSITORY, COMMIT_ID)
        self.assertEqual(self.find_problem(SHA256_REPOSITORY, COMMIT_ID), "")

    def test_ref_name_pin_fails(self):
        problem = self.find_problem(SHA256_REPOSITORY, COMMIT_ID)
        self.assertIn("GitHub did not verify", problem)
        self.assertIn("GitHub answered 404 for commit", problem)

    def test_sha1_repository_skips_commit_check(self):
        problem = self.find_problem(SHA1_REPOSITORY, COMMIT_ID)
        self.assertIn("GitHub reports sha1", problem)
        self.assertEqual(
            self.server.requests, [(f"/repos/{SHA1_REPOSITORY}/hash-algorithm", None)])


class ApiUrlTest(unittest.TestCase):
    """The reader accepts the GitHub API origin or a loopback test URL."""

    def test_plain_remote_url_is_refused(self):
        with self.assertRaisesRegex(ValueError, "must use https"):
            _hash_algorithm.HashAlgorithmReader(api_url="http://example.invalid", token="")

    def test_other_origins_are_refused(self):
        urls = (
            "https://example.invalid",
            "https://api.github.com.example.invalid",
            "https://api.github.com:8443",
            "https://fixture-user:fixture-word@api.github.com",
            "https://api.github.com/prefix",
            "https://localhost",
        )
        for url in urls:
            with self.subTest(url=url):
                with self.assertRaisesRegex(ValueError, "must use https://api.github.com"):
                    _hash_algorithm.HashAlgorithmReader(api_url=url, token="")

    def test_github_origin_is_accepted(self):
        for url in (_hash_algorithm.API_URL, f"{_hash_algorithm.API_URL}/"):
            with self.subTest(url=url):
                reader = _hash_algorithm.HashAlgorithmReader(api_url=url, token="")
                self.assertEqual(
                    reader.build_request(SHA256_REPOSITORY).full_url,
                    f"https://api.github.com/repos/{SHA256_REPOSITORY}/hash-algorithm")

    def test_default_url_is_github(self):
        self.assertEqual(_hash_algorithm.API_URL, "https://api.github.com")


class TokenHostTest(unittest.TestCase):
    """Only the exact GitHub API origin receives the token."""

    def test_github_host_gets_token(self):
        self.assertEqual(_hash_algorithm.select_token(_hash_algorithm.API_URL, TOKEN), TOKEN)

    def test_trailing_slash_keeps_token(self):
        self.assertEqual(
            _hash_algorithm.select_token(f"{_hash_algorithm.API_URL}/", TOKEN), TOKEN)

    def test_loopback_host_gets_no_token(self):
        for url in ("http://127.0.0.1:8080", "http://localhost"):
            with self.subTest(url=url):
                self.assertEqual(_hash_algorithm.select_token(url, TOKEN), "")

    def test_other_hosts_get_no_token(self):
        urls = (
            "https://example.invalid",
            "https://api.github.com.example.invalid",
            "https://example.invalid/api.github.com",
            "http://api.github.com",
            "https://api.github.com:8443",
            "https://fixture-user:fixture-word@api.github.com",
            "https://api.github.com/prefix",
            "https://api.github.com?query=1",
            "https://API.GITHUB.COM",
        )
        for url in urls:
            with self.subTest(url=url):
                self.assertEqual(_hash_algorithm.select_token(url, TOKEN), "")


class PinPartsTest(unittest.TestCase):
    """A pin reference splits into its repository and its revision."""

    def test_action_reference_splits(self):
        self.assertEqual(
            _hash_algorithm.split_pin("actions/checkout@abc"), ("actions/checkout", "abc"))

    def test_nested_path_keeps_repository(self):
        self.assertEqual(
            _hash_algorithm.split_pin("owner/name/.github/workflows/build.yml@abc"),
            ("owner/name", "abc"))

    def test_long_commit_id_shape(self):
        self.assertTrue(_hash_algorithm.is_long_commit_id("a1" * (SHA256_HEX_LENGTH // 2)))
        self.assertFalse(_hash_algorithm.is_long_commit_id("a" * SHA1_HEX_LENGTH))
        self.assertFalse(_hash_algorithm.is_long_commit_id("g" * SHA256_HEX_LENGTH))
        self.assertFalse(_hash_algorithm.is_long_commit_id("a" * (SHA256_HEX_LENGTH + 1)))


if __name__ == "__main__":
    unittest.main()
