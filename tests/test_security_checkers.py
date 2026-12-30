#!/usr/bin/env python3
"""Adversarial coverage for the repository's security checkers."""
import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_ROOT = REPO_ROOT / "scripts"
SHA_HEX_LENGTH = 40
ROOT_CONTAINER_VIOLATION_COUNT = 2
WEAK_HASH_VIOLATION_COUNT = 2
OVERSIZED_BANNED_MODELS_BYTES = 64 * 1024 + 1
AUTHOR_AND_COMMITTER_VIOLATION_COUNT = 2
TOKEN_BODY_LENGTH = 36
GIT_FATAL_EXIT_CODE = 128
EXECUTABLE_FILE_MODE = 0o755


def _load_checker(name: str):
    """Load a checker directly from its script path."""
    path = SCRIPTS_ROOT / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load checker: {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


persist_credentials = _load_checker("check_persist_credentials")
dockerfile_root = _load_checker("check_dockerfile_root")
weak_hashing = _load_checker("check_weak_hashing")
banned_agents = _load_checker("check_banned_agents")
secrets_heuristic = _load_checker("check_secrets_heuristic")
branch_name = _load_checker("check_branch_name")


def _commit(body: str) -> dict:
    """Return clean commit metadata with the supplied message body."""
    return {
        "sha": "a" * SHA_HEX_LENGTH,
        "author_name": "Human Author",
        "author_email": "author@example.invalid",
        "committer_name": "Human Committer",
        "committer_email": "committer@example.invalid",
        "body": body,
    }


class PersistCredentialsTest(unittest.TestCase):
    """Only a valid YAML boolean false satisfies Rule 11."""

    def test_comment_false_rejected(self):
        text = (
            "jobs:\n"
            "  test:\n"
            "    steps:\n"
            "      - uses: actions/checkout@v4\n"
            "        # persist-credentials: false\n"
        )

        self.assertTrue(persist_credentials.find_violations(text, "ci.yml"))

    def test_boolean_false_passes(self):
        text = (
            "jobs:\n"
            "  test:\n"
            "    steps:\n"
            "      - uses: actions/checkout@v4\n"
            "        with:\n"
            "          persist-credentials: false\n"
        )

        self.assertEqual(persist_credentials.find_violations(text, "ci.yml"), [])

    def test_quoted_false_fails(self):
        for value in ('"false"', "'false'"):
            with self.subTest(value=value):
                text = (
                    "jobs:\n"
                    "  test:\n"
                    "    steps:\n"
                    "      - uses: actions/checkout@v4\n"
                    "        with:\n"
                    f"          persist-credentials: {value}\n"
                )
                self.assertTrue(
                    persist_credentials.find_violations(text, "ci.yml")
                )

    def test_checkout_match_case_insensitive(self):
        text = "steps:\n  - uses: Actions/Checkout@v4\n"

        self.assertTrue(persist_credentials.find_violations(text, "ci.yml"))

    def test_block_scalar_exception_text(self):
        text = (
            "steps:\n"
            "  - uses: actions/checkout@v4\n"
            "    env:\n"
            "      NOTE: |\n"
            "        # persist-credentials: true: this job reads history "
            "(Rule 11 exception).\n"
        )

        self.assertTrue(persist_credentials.find_violations(text, "ci.yml"))

    def test_quoted_scalar_exception_text(self):
        text = (
            "steps:\n  - uses: actions/checkout@v4\n    env:\n"
            "      NOTE: '\n"
            "        # persist-credentials: true: this job reads history "
            "(Rule 11 exception).\n        '\n"
        )

        self.assertTrue(persist_credentials.find_violations(text, "ci.yml"))

    def test_malformed_yaml_fails_closed(self):
        text = (
            "jobs:\n"
            "  test:\n"
            "    steps:\n"
            "      - uses: actions/checkout@v4\n"
            "        with:\n"
            "\t  persist-credentials: false\n"
        )

        self.assertTrue(persist_credentials.find_violations(text, "ci.yml"))


class ContainerRootTest(unittest.TestCase):
    """Final runtime identities govern every container independently."""

    def test_final_user_wins(self):
        text = (
            "FROM python:3.12-slim\n"
            "RUN useradd -m appuser\n"
            "USER appuser\n"
            "USER root\n"
            'CMD ["python", "app.py"]\n'
        )

        self.assertTrue(dockerfile_root.find_violations(text, "Dockerfile"))

    def test_compose_root_users(self):
        for user in ("root", "0", "+0"):
            with self.subTest(user=user):
                text = (
                    "services:\n"
                    "  api:\n"
                    "    image: example.invalid/app:1\n"
                    f"    user: {user}\n"
                )
                self.assertTrue(
                    dockerfile_root.find_violations(text, "compose.yml")
                )

    def test_container_overrides_pod(self):
        text = (
            "apiVersion: v1\n"
            "kind: Pod\n"
            "spec:\n"
            "  securityContext:\n"
            "    runAsNonRoot: true\n"
            "  containers:\n"
            "    - name: inherited\n"
            "      image: example.invalid/safe:1\n"
            "    - name: overridden\n"
            "      image: example.invalid/unsafe:1\n"
            "      securityContext:\n"
            "        runAsNonRoot: false\n"
        )

        violations = dockerfile_root.find_violations(text, "pod.yml")

        self.assertEqual(len(violations), 1)
        self.assertIn("overridden", violations[0])

    def test_kubernetes_containers_independent(self):
        text = (
            "apiVersion: v1\n"
            "kind: Pod\n"
            "spec:\n"
            "  containers:\n"
            "    - name: safe\n"
            "      image: example.invalid/safe:1\n"
            "      securityContext:\n"
            "        runAsNonRoot: true\n"
            "    - name: missing\n"
            "      image: example.invalid/missing:1\n"
            "    - name: disabled\n"
            "      image: example.invalid/disabled:1\n"
            "      securityContext:\n"
            "        runAsNonRoot: false\n"
        )

        violations = dockerfile_root.find_violations(text, "pod.yml")

        self.assertEqual(len(violations), ROOT_CONTAINER_VIOLATION_COUNT)
        messages = "\n".join(violations)
        self.assertIn("missing", messages)
        self.assertIn("disabled", messages)
        self.assertNotIn("safe", messages)

    def test_dockerfile_continuation_cannot_hide_root(self):
        text = "FROM example.invalid/base:1\nUSER \\\nroot\n"

        self.assertTrue(dockerfile_root.find_violations(text, "Dockerfile"))

    def test_heredoc_user_ignored(self):
        text = (
            "FROM example.invalid/base:1\n"
            "USER root\n"
            "RUN <<EOF\n"
            "USER appuser\n"
            "EOF\n"
        )

        self.assertTrue(dockerfile_root.find_violations(text, "Dockerfile"))

    def test_dockerfile_escape_directive_is_honored(self):
        text = "# escape=`\nFROM example.invalid/base:1\nUSER `\nroot\n"

        self.assertTrue(dockerfile_root.find_violations(text, "Dockerfile"))

    def test_heredocs_cannot_forge_user(self):
        text = (
            "FROM example.invalid/base:1\nUSER root\n"
            "RUN <<FIRST <<SECOND\nfirst\nFIRST\n"
            "USER appuser\nSECOND\n"
        )

        self.assertTrue(dockerfile_root.find_violations(text, "Dockerfile"))

    def test_variable_runtime_users_fail_closed(self):
        cases = (
            ("FROM example.invalid/base:1\nUSER ${APP_USER}\n", "Dockerfile"),
            (
                "services:\n  api:\n    image: example.invalid/app:1\n"
                "    user: \"${UID:-0}\"\n",
                "compose.yml",
            ),
        )
        for text, path in cases:
            with self.subTest(path=path):
                self.assertTrue(dockerfile_root.find_violations(text, path))

    def test_container_scalar_exception_text(self):
        text = (
            "apiVersion: v1\nkind: Pod\nspec:\n  containers:\n"
            "    - name: unsafe\n      image: example.invalid/app:1\n"
            "      command: |\n"
            "        # runtime-root: this container needs root "
            "(Rule 12 exception).\n"
        )

        self.assertTrue(dockerfile_root.find_violations(text, "pod.yml"))

    def test_quoted_scalar_exception_text(self):
        text = (
            "apiVersion: v1\nkind: Pod\nspec:\n  containers:\n"
            "    - name: unsafe\n      image: example.invalid/app:1\n"
            "      command: '\n"
            "        # runtime-root: this container needs root "
            "(Rule 12 exception).\n        '\n"
        )

        self.assertTrue(dockerfile_root.find_violations(text, "pod.yml"))

    def test_compose_merge_can_override_defaults(self):
        text = (
            "x-service: &service\n  image: example.invalid/app:1\n"
            "  user: appuser\nservices:\n  api:\n    <<: *service\n"
            "    user: otheruser\n"
        )

        self.assertEqual(dockerfile_root.find_violations(text, "compose.yml"), [])


class WeakHashingTest(unittest.TestCase):
    """Python aliases and strings cannot conceal weak hash calls."""

    def test_hashlib_new_md5_fails(self):
        text = "import hashlib\ndigest = hashlib.new('md5', payload)\n"

        self.assertEqual(len(weak_hashing.find_violations(text, "hashes.py")), 1)

    def test_imported_hash_aliases(self):
        text = (
            "from hashlib import md5\n"
            "from hashlib import sha1 as legacy_digest\n"
            "first = md5(payload)\n"
            "second = legacy_digest(payload)\n"
        )

        self.assertEqual(
            len(weak_hashing.find_violations(text, "hashes.py")), WEAK_HASH_VIOLATION_COUNT)

    def test_assignment_alias_fails(self):
        text = (
            "import hashlib\n"
            "legacy_digest = hashlib.md5\n"
            "digest = legacy_digest(payload)\n"
        )

        self.assertEqual(len(weak_hashing.find_violations(text, "hashes.py")), 1)

    def test_string_double_slash(self):
        text = (
            "import hashlib\n"
            'digest = hashlib.md5(payload); source = "https://example.invalid"\n'
        )

        self.assertEqual(len(weak_hashing.find_violations(text, "hashes.py")), 1)

    def test_nested_assignment_detected(self):
        text = (
            "import hashlib\n"
            "def helper():\n"
            "    hashlib = object()\n"
            "digest = hashlib.md5(payload)\n"
        )

        self.assertEqual(len(weak_hashing.find_violations(text, "hashes.py")), 1)

    def test_security_comment_rejected(self):
        text = "import hashlib\ndigest = hashlib.md5(password)  # password hash\n"

        self.assertEqual(len(weak_hashing.find_violations(text, "hashes.py")), 1)

    def test_non_security_comment_accepted(self):
        text = (
            "import hashlib\n"
            "digest = hashlib.md5(payload)  "
            "# MD5: non-cryptographic cache key only\n"
        )

        self.assertEqual(weak_hashing.find_violations(text, "hashes.py"), [])

    def test_security_use_claim_rejected(self):
        text = (
            "import hashlib\n"
            "digest = hashlib.md5(password)  "
            "# non-cryptographic password hashing\n"
        )

        self.assertEqual(len(weak_hashing.find_violations(text, "hashes.py")), 1)

    def test_star_import_aliases(self):
        cases = (
            "from hashlib import *\ndigest = md5(payload)\n",
            (
                "import hashlib\nlegacy, = (hashlib.md5,)\n"
                "digest = legacy(payload)\n"
            ),
        )
        for text in cases:
            with self.subTest(text=text):
                self.assertEqual(
                    len(weak_hashing.find_violations(text, "hashes.py")), 1)

    def test_string_comment_ignored(self):
        text = (
            "const digest = createHash('md5'); "
            "const note = '// non-security cache key';\n"
        )

        self.assertEqual(len(weak_hashing.find_violations(text, "hashes.js")), 1)

    def test_multiline_and_language_calls(self):
        cases = (
            ("createHash(\n  'sha1'\n)\n", "hashes.mjs"),
            ('MessageDigest.getInstance("MD5")\n', "Hashes.java"),
            ("digest = md5.New()\n", "hashes.go"),
            ("var digest = MD5.Create();\n", "Hashes.cs"),
        )
        for text, path in cases:
            with self.subTest(path=path):
                self.assertEqual(len(weak_hashing.find_violations(text, path)), 1)


class BannedAgentsTest(unittest.TestCase):
    """Only terminal trailers contribute structured co-author identities."""

    def test_trailer_key_case_insensitive(self):
        body = (
            "Implement the change.\n\n"
            "cO-aUtHoReD-bY: Grok <agent@x.ai>\n"
        )

        violations = banned_agents.find_violations([_commit(body)])

        self.assertEqual(len(violations), 1)
        self.assertIn("co-author", violations[0])

    def test_body_lookalike_ignored(self):
        body = (
            "Document this literal example:\n\n"
            "Co-authored-by: Grok <agent@x.ai>\n\n"
            "Keep the example in the message body.\n"
        )

        self.assertEqual(banned_agents.find_violations([_commit(body)]), [])

    def test_name_only_agent_rejected(self):
        body = "Implement the change.\n\nCo-authored-by: Grok\n"
        violations = banned_agents.find_violations([_commit(body)])
        self.assertEqual(len(violations), 1)
        self.assertIn("co-author", violations[0])

    def test_assisted_by_banned_model(self):
        for trailer in (
            "Assisted-by: grok-4.6\n",
            "Assisted by: grok-4.20-0309-reasoning\n",
            "Assisted-by: grok-build-0.1\n",
            "Assisted-by: grok-5-preview\n",
        ):
            with self.subTest(trailer=trailer):
                body = f"Implement feature.\n\n{trailer}"
                violations = banned_agents.find_violations([_commit(body)])
                self.assertEqual(len(violations), 1)
                self.assertIn("banned-agent model", violations[0])

    def test_assisted_by_permitted_model_passes(self):
        for trailer in (
            "Assisted-by: Claude Sonnet 5\n",
            "Assisted by: Claude Sonnet 5\n",
            "Assisted-by: DeepSeek V3\n",
            "Assisted-by: DeepSeek R1\n",
        ):
            with self.subTest(trailer=trailer):
                body = f"Implement feature.\n\n{trailer}"
                violations = banned_agents.find_violations([_commit(body)])
                self.assertEqual(violations, [])

    def test_pr_description_banned_model(self):
        for line in (
            "- Assisted by: grok-4.20-0309-reasoning",
            "**Assisted by:** grok-build-0.1",
            "* Assisted by: grok-imagine-image-2.0",
            "Assisted by: grok-5-future",
        ):
            with self.subTest(line=line):
                body = f"PR summary.\n\n{line}\n\nMore details."
                violations = banned_agents.find_violations([], pr_body=body)
                self.assertEqual(len(violations), 1)
                self.assertIn("PR description: banned-agent disclosure", violations[0])

    def test_pr_description_permitted_model_passes(self):
        body = (
            "PR summary.\n\n"
            "- Assisted by: Claude Sonnet 5\n"
            "- Co-authored by: Claude Code\n"
            "Assisted by: DeepSeek V3\n"
        )
        violations = banned_agents.find_violations([], pr_body=body)
        self.assertEqual(violations, [])

    def test_missing_banned_models_fails_closed(self):
        with self.assertRaises(FileNotFoundError):
            banned_agents.load_banned_models("nonexistent_models_file.txt")

    def test_oversized_banned_models_fails_closed(self):
        with tempfile.NamedTemporaryFile("wb", delete=False) as temp:
            temp.write(b"a" * OVERSIZED_BANNED_MODELS_BYTES)
            temp_path = temp.name
        try:
            with self.assertRaises(ValueError):
                banned_agents.load_banned_models(temp_path)
        finally:
            os.unlink(temp_path)

    def test_human_author_not_flagged(self):
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False) as temp:
            temp.write("phi\nnova\nr1\n")
            temp_path = temp.name
        try:
            # Human author Philip should not trigger exact model ban 'phi'
            human_commit = {
                "sha": "a" * SHA_HEX_LENGTH,
                "author_name": "Philip Morris",
                "author_email": "philip@example.com",
                "committer_name": "Philip Morris",
                "committer_email": "philip@example.com",
                "body": "feat: normal change\n",
            }
            violations = banned_agents.find_violations(
                [human_commit], banned_models_file=temp_path
            )
            self.assertEqual(violations, [])

            # Bot claiming exact model should be blocked
            bot_commit = {
                "sha": "b" * SHA_HEX_LENGTH,
                "author_name": "phi[bot]",
                "author_email": "phi@users.noreply.github.com",
                "committer_name": "phi[bot]",
                "committer_email": "phi@users.noreply.github.com",
                "body": "feat: bot change\n",
            }
            bot_violations = banned_agents.find_violations(
                [bot_commit], banned_models_file=temp_path
            )
            self.assertEqual(len(bot_violations), AUTHOR_AND_COMMITTER_VIOLATION_COUNT)

            # Model disclosure of 'phi' should be blocked
            disclosure_commit = {
                "sha": "c" * SHA_HEX_LENGTH,
                "author_name": "Human Author",
                "author_email": "human@example.com",
                "committer_name": "Human Author",
                "committer_email": "human@example.com",
                "body": "feat: change\n\nAssisted-by: phi\n",
            }
            disc_violations = banned_agents.find_violations(
                [disclosure_commit], banned_models_file=temp_path
            )
            self.assertEqual(len(disc_violations), 1)
            self.assertIn("banned-agent model", disc_violations[0])
        finally:
            os.unlink(temp_path)

    def test_trailing_text_still_flagged(self):
        body = (
            "feat: change\n\n"
            "Assisted-by: grok-4.6\n"
            "Some plain text evasion attempt\n"
        )
        violations = banned_agents.find_violations([_commit(body)])
        self.assertEqual(len(violations), 1)
        self.assertIn("banned-agent model 'grok-4.6'", violations[0])


class SecretsHeuristicTest(unittest.TestCase):
    """Environment variants and private-key formats remain blocked."""

    def test_env_production_is_blocked(self):
        violations = secrets_heuristic.find_violations(
            "APP_MODE=production\n", "config/.env.production"
        )

        self.assertEqual(len(violations), 1)

    def test_env_example_is_allowed(self):
        violations = secrets_heuristic.find_violations(
            "APP_MODE=development\n", "config/.env.example"
        )

        self.assertEqual(violations, [])

    def test_private_key_headers(self):
        headers = (
            "-----BEGIN " + "ENCRYPTED PRIVATE KEY-----",
            "-----BEGIN " + "PGP PRIVATE KEY BLOCK-----",
        )
        for header in headers:
            with self.subTest(header=header):
                violations = secrets_heuristic.find_violations(
                    f"{header}\n", "private-key.txt"
                )
                self.assertEqual(len(violations), 1)

    def test_github_tokens_fail(self):
        for prefix in ("ghu_", "ghr_"):
            with self.subTest(prefix=prefix):
                token = prefix + ("A" * TOKEN_BODY_LENGTH)
                violations = secrets_heuristic.find_violations(
                    f"TOKEN={token}\n", "config.txt"
                )
                self.assertEqual(len(violations), 1)


class BranchNameTest(unittest.TestCase):
    """An unavailable branch name is an error, not an exemption."""

    def _run_main(self, returncode: int, stdout: str, stderr: str) -> int:
        """Run branch discovery with a controlled git result."""
        result = SimpleNamespace(
            returncode=returncode,
            stdout=stdout,
            stderr=stderr,
        )
        with patch.dict(branch_name.os.environ, {"GITHUB_HEAD_REF": ""}), \
                patch.object(branch_name.subprocess, "run", return_value=result), \
                patch.object(sys, "argv", ["check_branch_name.py"]):
            return branch_name.main()

    def test_git_lookup_failure_fails(self):
        result = self._run_main(GIT_FATAL_EXIT_CODE, "", "fatal: not a git repository")

        self.assertEqual(result, 1)

    def test_empty_git_output_fails(self):
        result = self._run_main(0, "\n", "")

        self.assertEqual(result, 1)

    def test_task_names_accepted(self):
        for branch in (
            "fix/branch-name-validation",
            "chore/synchronize-policy-copies",
            "docs/clarify-agent-branch-rules",
        ):
            with self.subTest(branch=branch):
                self.assertEqual(branch_name.find_violations(branch), [])

    def test_opaque_names_rejected(self):
        for branch in (
            "chore/kind-thompson-6vv1rjc",
        ):
            with self.subTest(branch=branch):
                self.assertTrue(branch_name.find_violations(branch))

    def test_vulgar_or_foreign_rejected(self):
        for branch in ("fix/fuck-parser", "fix/la-validacion"):
            with self.subTest(branch=branch):
                self.assertTrue(branch_name.find_violations(branch))

    def test_established_technical_suffixes_are_accepted(self):
        for suffix in ("sha256", "base64", "oauth2", "python310", "es2022"):
            with self.subTest(suffix=suffix):
                self.assertEqual(
                    branch_name.find_violations(f"fix/support-{suffix}"), []
                )

    def test_mit_license_identifier_is_accepted(self):
        self.assertEqual(
            branch_name.find_violations("docs/update-mit-license"), []
        )


class TrustedGitTest(unittest.TestCase):
    """Repository-local executables cannot replace trusted Git."""

    def test_repository_git_excluded(self):
        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary)
            executable = repo / ("git.exe" if os.name == "nt" else "git")
            executable.write_text("malicious executable\n", encoding="utf-8")
            executable.chmod(EXECUTABLE_FILE_MODE)
            old_path = os.environ.get("PATH", "")
            environment = {"PATH": os.pathsep.join((str(repo), old_path))}

            with patch.dict(os.environ, environment, clear=False):
                trusted_git = _load_checker("trusted_git")
                resolved = Path(trusted_git.resolve_git(repo))

        self.assertNotEqual(resolved.resolve(), executable.resolve())


if __name__ == "__main__":
    unittest.main()
