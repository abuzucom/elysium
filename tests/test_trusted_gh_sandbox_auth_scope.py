#!/usr/bin/env python3
"""Tests that the authentication message requires a host rerun."""
import sys
import unittest
from pathlib import Path


REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPOSITORY_ROOT / "scripts"))

import trusted_gh

GH_AUTH_REQUIRED_EXIT_CODE = 4


class SandboxAuthScopeTest(unittest.TestCase):
    """A sandbox authentication failure never prompts a sign-in request."""

    def authentication_message(self) -> str:
        """Return the message for an authentication category failure."""
        error = trusted_gh.GitHubAccessError("authentication", GH_AUTH_REQUIRED_EXIT_CODE)
        return str(error)

    def test_authentication_message_requires_host_rerun(self):
        self.assertIn("rerun on the host before requesting sign-in", self.authentication_message())

    def test_message_omits_sign_in_demand(self):
        self.assertNotIn("must sign in", self.authentication_message())


if __name__ == "__main__":
    unittest.main()
