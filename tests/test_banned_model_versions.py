#!/usr/bin/env python3
"""Per-version model bans outside the xAI and Grok provenance bans."""
import importlib.util
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CHECKER_PATH = REPO_ROOT / "scripts" / "check_banned_agents.py"
SHA_HEX_LENGTH = 40


def _load_checker():
    """Load the banned-agent checker directly from its script path."""
    spec = importlib.util.spec_from_file_location("check_banned_agents", CHECKER_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load checker: {CHECKER_PATH}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


banned_agents = _load_checker()


def _commit(body: str, author_email: str = "author@example.invalid") -> dict:
    """Return clean commit metadata with the supplied message body."""
    return {
        "sha": "a" * SHA_HEX_LENGTH,
        "author_name": "Human Author",
        "author_email": author_email,
        "committer_name": "Human Committer",
        "committer_email": "committer@example.invalid",
        "body": body,
    }


class BannedModelVersionTest(unittest.TestCase):
    """An entry outside xAI and Grok bans only the named version and type."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.denylist = Path(directory.name) / "banned_models.txt"
        self.denylist.write_text(
            "grok*\n*xai*\ngrok-example\nmodel-v4\nmodel-v11.0\n", encoding="utf-8"
        )

    def _violations(self, trailer: str, author_email: str = "author@example.invalid"):
        """Return violations for one commit carrying the supplied trailer."""
        commit = _commit(f"Implement feature.\n\n{trailer}\n", author_email)
        return banned_agents.find_violations([commit], banned_models_file=self.denylist)

    def _pr_violations(self, line: str):
        """Return violations for one PR description disclosure line."""
        body = f"PR summary.\n\n{line}\n"
        return banned_agents.find_violations(
            [], pr_body=body, banned_models_file=self.denylist
        )

    def test_version_ban_excludes_point_release(self):
        self.assertEqual(self._violations("Assisted-by: model-v4.1"), [])
        self.assertEqual(self._pr_violations("Assisted by: model-v4.1"), [])

    def test_version_ban_excludes_other_type(self):
        self.assertEqual(self._violations("Assisted-by: model-v4-lite"), [])
        self.assertEqual(self._pr_violations("Assisted by: model-v4-lite"), [])

    def test_version_ban_matches_exact_name(self):
        for trailer in ("Assisted-by: model-v4", "Assisted by: Model V4"):
            with self.subTest(trailer=trailer):
                violations = self._violations(trailer)
                self.assertEqual(len(violations), 1)
                self.assertIn("banned-agent model", violations[0])
        self.assertEqual(len(self._pr_violations("Assisted by: model-v4")), 1)

    def test_dotted_versions_stay_distinct(self):
        self.assertEqual(self._violations("Assisted-by: model-v1.10"), [])
        self.assertEqual(len(self._violations("Assisted-by: model-v11.0")), 1)

    def test_grok_xai_provenance_still_banned(self):
        for trailer in (
            "Assisted-by: grok-example-preview",
            "Assisted-by: Grok Example",
            "Co-authored-by: Grok Example",
            "Assisted-by: xai-example-agent",
        ):
            with self.subTest(trailer=trailer):
                self.assertEqual(len(self._violations(trailer)), 1)
        email_violations = self._violations("", author_email="example@x.ai")
        self.assertEqual(len(email_violations), 1)
        self.assertIn("banned-agent author", email_violations[0])


if __name__ == "__main__":
    unittest.main()
