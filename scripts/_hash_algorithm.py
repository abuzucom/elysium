#!/usr/bin/env python3
"""Verify a 64-character action pin against GitHub over the REST API.

A 64-character `uses:` pin names a commit only in a SHA-256 repository. In
a SHA-1 repository the same text can name a tag or a branch. The pin
checkers ask GitHub for the algorithm before they accept such a pin.

GitHub documents a push refusal only for branch and tag names of 40
hexadecimal characters. The checkers also ask the Git commit endpoint for
the pinned ID. That endpoint accepts only commit IDs. A branch or a tag
with a 64-character name gets a 404 answer there.
"""
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request

API_URL = "https://api.github.com"
API_VERSION = "2026-03-10"
TOKEN_VARIABLE = "GH_TOKEN"
HTTP_TIMEOUT_SECONDS = 10
# A failed lookup keeps no record. The bound stops a tree with many
# unverified pins from sending one request for each pin without end.
MAX_REQUESTS = 50
# The documented hash algorithm answer is one short JSON object.
MAX_RESPONSE_BYTES = 4096
# A commit answer carries the whole commit message and its signature.
MAX_COMMIT_RESPONSE_BYTES = 1024 * 1024
LOOPBACK_HOSTS = frozenset(("127.0.0.1", "localhost"))
HASH_ALGORITHMS = frozenset(("sha1", "sha256"))
SHA256_ALGORITHM = "sha256"
SHA256_COMMIT_LENGTH = 64
HEX_DIGITS = frozenset("0123456789abcdefABCDEF")
# GitHub limits an owner to 39 characters and a repository name to 100.
REPOSITORY_PATTERN = re.compile(
    r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}\Z")
DOT_NAMES = frozenset((".", ".."))
REPOSITORY_SEGMENTS = 2
ALGORITHM_ADVICE = f"Check the repository name and the token in {TOKEN_VARIABLE}"
COMMIT_ADVICE = "Pin a full commit ID of that repository"
RETRY_ADVICE = "Retry the check"


class HashAlgorithmError(Exception):
    """A failed lookup with a message that states the cause."""


class _RefuseRedirect(urllib.request.HTTPRedirectHandler):
    """Stop at the first redirect. The token then reaches one host only."""

    def redirect_request(self, *_arguments, **_options) -> None:
        """Return no follow-up request. urllib then raises the redirect status."""
        return None


def select_token(api_url: str, token: str) -> str:
    """Return the token for the exact GitHub API origin, or an empty string.

    The comparison covers the whole URL text. Another host, a port, user
    information, a path, or a query gets a request without credentials. A
    loopback test host gets none. That request travels in cleartext.
    """
    return token if api_url.rstrip("/") == API_URL else ""


def split_pin(reference: str) -> tuple[str, str]:
    """Return the repository and the revision of one `uses:` reference."""
    target, _separator, revision = reference.rpartition("@")
    segments = target.split("/")
    return "/".join(segments[:REPOSITORY_SEGMENTS]), revision


def is_long_commit_id(revision: str) -> bool:
    """Return whether a revision has the shape of a SHA-256 commit ID."""
    return len(revision) == SHA256_COMMIT_LENGTH and set(revision) <= HEX_DIGITS


def _require_repository(repository: str) -> None:
    """Raise HashAlgorithmError for a malformed `owner/name` repository."""
    name = repository.rpartition("/")[2]
    if not REPOSITORY_PATTERN.fullmatch(repository) or name in DOT_NAMES:
        raise HashAlgorithmError(
            "the pin names no owner/name repository. Pin an action as "
            "owner/name@commit")


def _parse_document(body: bytes, max_bytes: int, subject: str) -> object:
    """Return the JSON value of one answer, or None for invalid JSON."""
    if len(body) > max_bytes:
        raise HashAlgorithmError(
            f"GitHub sent an oversized answer for {subject}. {RETRY_ADVICE}")
    try:
        return json.loads(body.decode("utf-8"))
    except ValueError:
        return None


def _parse_answer(body: bytes, repository: str) -> str:
    """Return the algorithm named by one endpoint answer."""
    subject = f"the hash algorithm of {repository}"
    document = _parse_document(body, MAX_RESPONSE_BYTES, subject)
    algorithm = document.get("hash_algorithm") if isinstance(document, dict) else None
    if algorithm not in HASH_ALGORITHMS:
        raise HashAlgorithmError(
            f"GitHub sent an unexpected answer for {subject}. {RETRY_ADVICE}")
    return algorithm


def _require_commit_answer(body: bytes, subject: str, commit_id: str) -> None:
    """Raise HashAlgorithmError unless one answer names the requested commit."""
    document = _parse_document(body, MAX_COMMIT_RESPONSE_BYTES, subject)
    named_id = document.get("sha") if isinstance(document, dict) else None
    if not isinstance(named_id, str) or named_id.lower() != commit_id.lower():
        raise HashAlgorithmError(
            f"GitHub sent an unexpected answer for {subject}. {COMMIT_ADVICE}")


class HashAlgorithmReader:
    """Read repository hash algorithms and commit objects from GitHub.

    The reader remembers each successful answer. All requests of one reader
    share one request bound.
    """

    def __init__(self, api_url: str = API_URL, token: str | None = None,
                 timeout_seconds: float = HTTP_TIMEOUT_SECONDS,
                 max_requests: int = MAX_REQUESTS):
        parsed = urllib.parse.urlsplit(api_url)
        loopback = parsed.scheme == "http" and parsed.hostname in LOOPBACK_HOSTS
        if api_url.rstrip("/") != API_URL and not loopback:
            raise ValueError(f"the API URL must use {API_URL}. Fix the API URL")
        self._api_url = api_url.rstrip("/")
        supplied = os.environ.get(TOKEN_VARIABLE, "") if token is None else token
        self._token = select_token(api_url, supplied)
        self._timeout_seconds = timeout_seconds
        self._remaining_requests = max_requests
        self._opener = urllib.request.build_opener(_RefuseRedirect)
        self._algorithms: dict[str, str] = {}
        self._commits: set[tuple[str, str]] = set()
        self._max_requests = max_requests

    def read(self, repository: str) -> str:
        """Return `sha1` or `sha256` for one `owner/name` repository.

        Every failure raises HashAlgorithmError. A repeated read of an
        answered repository sends no second request. A failed read keeps
        no record. The next read asks again.
        """
        key = repository.casefold()
        if key not in self._algorithms:
            request = self.build_request(repository)
            subject = f"the hash algorithm of {repository}"
            body = self._send(request, subject, ALGORITHM_ADVICE, MAX_RESPONSE_BYTES)
            self._algorithms[key] = _parse_answer(body, repository)
        return self._algorithms[key]

    def verify_commit(self, repository: str, commit_id: str) -> None:
        """Raise HashAlgorithmError unless the repository holds that commit.

        The Git commit endpoint accepts only commit IDs. A branch name or a
        tag name gets a 404 answer. A repeated check of a verified commit
        sends no second request. A failed check keeps no record.
        """
        key = (repository.casefold(), commit_id.lower())
        if key in self._commits:
            return
        request = self.build_commit_request(repository, commit_id)
        subject = f"commit {commit_id} of {repository}"
        body = self._send(request, subject, COMMIT_ADVICE, MAX_COMMIT_RESPONSE_BYTES)
        _require_commit_answer(body, subject, commit_id)
        self._commits.add(key)

    def build_request(self, repository: str) -> urllib.request.Request:
        """Return the request for one `owner/name` repository without sending it.

        A malformed repository name raises HashAlgorithmError.
        """
        _require_repository(repository)
        return self._build_get(f"/repos/{repository}/hash-algorithm")

    def build_commit_request(self, repository: str, commit_id: str) -> urllib.request.Request:
        """Return the request for one commit object without sending it.

        A malformed repository name or commit ID raises HashAlgorithmError.
        """
        _require_repository(repository)
        if not is_long_commit_id(commit_id):
            raise HashAlgorithmError(
                "the pin holds no 64-character commit ID. Pin an action as "
                "owner/name@commit")
        return self._build_get(f"/repos/{repository}/git/commits/{commit_id}")

    def _build_get(self, path: str) -> urllib.request.Request:
        """Return a GET request for one validated API path."""
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "action-pin-check",
            "X-GitHub-Api-Version": API_VERSION,
        }
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        return urllib.request.Request(f"{self._api_url}{path}", headers=headers)

    def _send(self, request: urllib.request.Request, subject: str, advice: str,
              max_bytes: int) -> bytes:
        """Send one request within the bound and return at most one extra byte."""
        if self._remaining_requests <= 0:
            raise HashAlgorithmError(
                f"the lookup reached its limit of {self._max_requests} requests in one "
                "run. Reduce the 64-character pins, then run the check again")
        self._remaining_requests -= 1
        try:
            with self._opener.open(request, timeout=self._timeout_seconds) as response:
                return response.read(max_bytes + 1)
        except urllib.error.HTTPError as error:
            raise HashAlgorithmError(
                f"GitHub answered {error.code} for {subject}. {advice}") from error
        except (urllib.error.URLError, OSError) as error:
            raise HashAlgorithmError(
                f"GitHub is unreachable for {subject}. {RETRY_ADVICE}") from error


def find_long_pin_problem(reference: str, reader: HashAlgorithmReader) -> str:
    """Return why a 64-character pin is unverified, or an empty string.

    The pin passes only when GitHub reports SHA-256 for its repository and
    holds a commit with the pinned ID.
    """
    repository, revision = split_pin(reference)
    try:
        algorithm = reader.read(repository)
        if algorithm == SHA256_ALGORITHM:
            reader.verify_commit(repository, revision)
    except HashAlgorithmError as error:
        return f"has a 64-character pin that GitHub did not verify. {error}"
    if algorithm != SHA256_ALGORITHM:
        return (f"has a 64-character pin, and GitHub reports {algorithm} for {repository}. "
                "Use a full commit ID of that repository")
    return ""
