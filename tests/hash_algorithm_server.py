#!/usr/bin/env python3
"""A loopback stand-in for the GitHub hash algorithm and Git commit endpoints.

Tests register one answer for each repository and for each commit. The
server records every request path and Authorization header for later
assertions.
"""
import http.server
import json
import socketserver
import threading
import time

HTTP_OK = 200
HTTP_NOT_FOUND = 404
SERVER_POLL_SECONDS = 0.05
ENDPOINT_PREFIX = "/repos/"
ENDPOINT_SUFFIX = "/hash-algorithm"
COMMIT_MARKER = "/git/commits/"
NOT_FOUND_ANSWER = (HTTP_NOT_FOUND, b"{}", 0.0)


def json_answer(algorithm: str) -> tuple:
    """Return the answer tuple for one reported hash algorithm."""
    return HTTP_OK, json.dumps({"hash_algorithm": algorithm}).encode("utf-8"), 0.0


def commit_answer(named_id: str) -> tuple:
    """Return the answer tuple for a commit object that carries one ID."""
    return HTTP_OK, json.dumps({"sha": named_id}).encode("utf-8"), 0.0


class HashAlgorithmHandler(http.server.BaseHTTPRequestHandler):
    """Answer hash algorithm requests from the server's answer table."""

    def log_message(self, *_arguments) -> None:
        """Keep the test output free of request lines."""

    def do_GET(self):
        """Answer one request. http.server dispatches on this exact method name."""
        self.server.requests.append((self.path, self.headers.get("Authorization")))
        repository = ""
        if self.path.startswith(ENDPOINT_PREFIX) and self.path.endswith(ENDPOINT_SUFFIX):
            repository = self.path[len(ENDPOINT_PREFIX):-len(ENDPOINT_SUFFIX)]
        status, body, delay_seconds = self.find_answer(repository)
        time.sleep(delay_seconds)
        try:
            self.send_response(status)
            location = self.server.locations.get(repository)
            if location:
                self.send_header("Location", location)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            # A client that timed out has already closed the connection.
            return

    def find_answer(self, repository: str) -> tuple:
        """Return the registered answer for the request path, or a 404 answer.

        A non-empty repository marks a hash algorithm request.
        """
        if repository:
            return self.server.answers.get(repository, NOT_FOUND_ANSWER)
        if not self.path.startswith(ENDPOINT_PREFIX):
            return NOT_FOUND_ANSWER
        target, _marker, commit_id = self.path[len(ENDPOINT_PREFIX):].partition(COMMIT_MARKER)
        return self.server.commits.get((target, commit_id), NOT_FOUND_ANSWER)


class LoopbackServer(socketserver.ThreadingTCPServer):
    """A threaded loopback server without the HTTPServer host name lookup."""

    allow_reuse_address = True


class HashAlgorithmServer:
    """Run the stand-in on a free loopback port until stopped."""

    def __init__(self):
        self._server = LoopbackServer(("127.0.0.1", 0), HashAlgorithmHandler)
        self._server.answers = {}
        self._server.commits = {}
        self._server.locations = {}
        self._server.requests = []
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            kwargs={"poll_interval": SERVER_POLL_SECONDS})
        self._thread.start()

    @property
    def url(self) -> str:
        """Return the base URL of the stand-in."""
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    @property
    def requests(self) -> list:
        """Return the recorded (path, Authorization header) pairs."""
        return self._server.requests

    def answer(self, repository: str, status: int, body: bytes,
               delay_seconds: float = 0.0, location: str = "") -> None:
        """Register the raw answer for one repository."""
        self._server.answers[repository] = (status, body, delay_seconds)
        if location:
            self._server.locations[repository] = location

    def report(self, repository: str, algorithm: str) -> None:
        """Register a successful answer that names one hash algorithm."""
        self._server.answers[repository] = json_answer(algorithm)

    def report_commit(self, repository: str, commit_id: str, named_id: str = "") -> None:
        """Register a commit object for one requested ID.

        The answer carries `named_id`, or the requested ID when none is given.
        """
        self._server.commits[(repository, commit_id)] = commit_answer(named_id or commit_id)

    def answer_commit(self, repository: str, commit_id: str, status: int, body: bytes) -> None:
        """Register the raw answer for one commit request."""
        self._server.commits[(repository, commit_id)] = (status, body, 0.0)

    def stop(self) -> None:
        """Stop the server and join its threads so no task outlives a test."""
        self._server.shutdown()
        self._server.server_close()
        self._thread.join()
