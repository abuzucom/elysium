"""A piped or chained accepted test or lint form denial names its bare correction."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.test_enforce_branch_name import BLOCKING_EXIT_CODE, HOOK_PATH

TIMEOUT_SECONDS = 15
TEST_FILE = "tests/test_x.py"
DENIAL_RESPONSE = ("Stop. Report this denial to the active human. Do not retry a variant "
                   "or propose a gate change.")
CORRECTION_RESPONSE = ("Run the named command once as its own command without asking. "
                       "If that run is denied, stop and report both denials to the active human. "
                       "Do not propose a gate change.")
CORRECTION_CASES = (
    (f"pytest -q {TEST_FILE} | tail -5", f"pytest -q {TEST_FILE}"),
    (f"python -m pytest -q {TEST_FILE}; echo done", f"python -m pytest -q {TEST_FILE}"),
    ("ruff check scripts | head", "ruff check scripts"),
    ("python -m unittest -q tests.test_x | tail", "python -m unittest -q tests.test_x"),
)
DENIAL_CASES = (
    "pytest --cov tests | tail",
    "pytest -q ../outside.py | tail",
    f"pytest -q {TEST_FILE} | node report.js",
    "ruff check scripts && node script.js",
    f"pytest -q {TEST_FILE} > tests/output.txt; echo done",
    f"env pytest -q {TEST_FILE} | tail",
    f"pytest -q -k 'alpha and beta' {TEST_FILE} | tail",
    "pytest -q 'tests/*.py' | tail",
)
GITHUB_ORIGIN_CONFIG = ('[core]\nbare = false\n[remote "origin"]\n'
                        "\turl = https://github.com/abuzucom/agents.git\n")
UNTRUSTED_ORIGIN_CONFIG = "[core]\nbare = false\n"
# Owner read, write, and execute let PATH lookup find the stub program.
EXECUTABLE_MODE = 0o700


class ChainedToolCorrectionTest(unittest.TestCase):
    """Run the registered branch hook against piped and bare test and lint calls."""

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        admin = self.root / ".git"
        (admin / "objects").mkdir(parents=True)
        (admin / "refs" / "heads").mkdir(parents=True)
        (admin / "HEAD").write_text("ref: refs/heads/fix/example\n", encoding="utf-8")
        (admin / "config").write_text(GITHUB_ORIGIN_CONFIG, encoding="utf-8")
        global_config = self.root / "global.config"
        global_config.write_text("", encoding="utf-8")
        (self.root / "tests").mkdir()
        (self.root / TEST_FILE).write_text("", encoding="utf-8")
        (self.root / "scripts").mkdir()
        self.environment = {key: value for key, value in os.environ.items()
                            if not key.startswith("GIT_")}
        self.environment.update({"CLAUDE_PROJECT_DIR": str(self.root), "GIT_CONFIG_NOSYSTEM": "1",
                                 "GIT_CONFIG_GLOBAL": str(global_config)})

    def run_candidate(self, command: str) -> subprocess.CompletedProcess:
        """Send one command payload to the hook without executing the command."""
        payload = {"hook_event_name": "PreToolUse", "permission_mode": "default",
                   "tool_name": "Bash", "tool_input": {"command": command}}
        return subprocess.run(
            [sys.executable, str(HOOK_PATH), "--client", "claude"], input=json.dumps(payload),
            env=self.environment, capture_output=True, text=True,
            timeout=TIMEOUT_SECONDS, check=False,
        )

    def test_piped_form_names_correction(self) -> None:
        for command, bare in CORRECTION_CASES:
            with self.subTest(command=command):
                result = self.run_candidate(command)
                self.assertEqual(result.returncode, BLOCKING_EXIT_CODE, result.stdout)
                self.assertIn(f"'{bare}'", result.stderr)
                self.assertTrue(result.stderr.strip().endswith(CORRECTION_RESPONSE), result.stderr)
                self.assertNotIn(DENIAL_RESPONSE, result.stderr)

    def test_unaccepted_form_keeps_response(self) -> None:
        for command in DENIAL_CASES:
            with self.subTest(command=command):
                result = self.run_candidate(command)
                self.assertEqual(result.returncode, BLOCKING_EXIT_CODE, result.stdout)
                self.assertTrue(result.stderr.strip().endswith(DENIAL_RESPONSE), result.stderr)
                self.assertNotIn(CORRECTION_RESPONSE, result.stderr)

    def test_untrusted_origin_keeps_response(self) -> None:
        (self.root / ".git" / "config").write_text(UNTRUSTED_ORIGIN_CONFIG, encoding="utf-8")
        result = self.run_candidate(f"pytest -q {TEST_FILE} | tail -5")
        self.assertEqual(result.returncode, BLOCKING_EXIT_CODE, result.stdout)
        self.assertTrue(result.stderr.strip().endswith(DENIAL_RESPONSE), result.stderr)
        self.assertNotIn(CORRECTION_RESPONSE, result.stderr)

    def test_repository_program_keeps_response(self) -> None:
        program_directory = self.root / "bin"
        program_directory.mkdir()
        program = program_directory / "python"
        program.write_text("#!/bin/sh\n", encoding="utf-8")
        program.chmod(EXECUTABLE_MODE)
        # Windows PATH lookup finds only names with a PATHEXT extension such as .bat.
        (program_directory / "python.bat").write_text("@exit /b 0\n", encoding="utf-8")
        self.environment["PATH"] = os.pathsep.join([str(program_directory),
                                                    self.environment.get("PATH", "")])
        result = self.run_candidate(f"python -m pytest -q {TEST_FILE} | tail -5")
        self.assertEqual(result.returncode, BLOCKING_EXIT_CODE, result.stdout)
        self.assertTrue(result.stderr.strip().endswith(DENIAL_RESPONSE), result.stderr)
        self.assertNotIn(CORRECTION_RESPONSE, result.stderr)

    def test_bare_form_stays_accepted(self) -> None:
        result = self.run_candidate(f"pytest -q {TEST_FILE}")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn(DENIAL_RESPONSE, result.stderr)
        self.assertNotIn(CORRECTION_RESPONSE, result.stderr)


if __name__ == "__main__":
    unittest.main()
