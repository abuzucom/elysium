"""A chained accepted repository script denial names its standalone correction."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.test_enforce_branch_name import BLOCKING_EXIT_CODE, HOOK_PATH, REPO_ROOT

TIMEOUT_SECONDS = 15
PREFLIGHT_SCRIPT = "scripts/check_branch_name.py"
STANDALONE_FORM = f"python {PREFLIGHT_SCRIPT} --strict-agent-preflight"
CHAINED_FORM = f'{STANDALONE_FORM}; echo "exit=$?"'
DENIAL_RESPONSE = ("Stop. Report this denial to the active human. Do not retry a variant "
                   "or propose a gate change.")
CORRECTION_RESPONSE = ("Run the named command once as its own command without asking. "
                       "If that run is denied, stop and report both denials to the active human. "
                       "Do not propose a gate change.")
AND_JOIN_HINT = "join accepted forms with &&"


class ChainedScriptCorrectionTest(unittest.TestCase):
    """Run the registered branch hook against chained and standalone script calls."""

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        admin = self.root / ".git"
        (admin / "objects").mkdir(parents=True)
        (admin / "refs" / "heads").mkdir(parents=True)
        (admin / "HEAD").write_text("ref: refs/heads/fix/example\n", encoding="utf-8")
        (admin / "config").write_text("[core]\nbare = false\n", encoding="utf-8")
        global_config = self.root / "global.config"
        global_config.write_text("", encoding="utf-8")
        self.environment = {key: value for key, value in os.environ.items()
                            if not key.startswith("GIT_")}
        self.environment.update({"CLAUDE_PROJECT_DIR": str(self.root), "GIT_CONFIG_NOSYSTEM": "1",
                                 "GIT_CONFIG_GLOBAL": str(global_config)})
        (self.root / "scripts").mkdir()
        (self.root / PREFLIGHT_SCRIPT).write_bytes((REPO_ROOT / PREFLIGHT_SCRIPT).read_bytes())

    def run_candidate(self, command: str) -> subprocess.CompletedProcess:
        """Send one command payload to the hook without executing the command."""
        payload = {"hook_event_name": "PreToolUse", "permission_mode": "default",
                   "tool_name": "Bash", "tool_input": {"command": command}}
        return subprocess.run(
            [sys.executable, str(HOOK_PATH), "--client", "claude"], input=json.dumps(payload),
            env=self.environment, capture_output=True, text=True,
            timeout=TIMEOUT_SECONDS, check=False,
        )

    def test_chained_script_names_correction(self) -> None:
        result = self.run_candidate(CHAINED_FORM)
        self.assertEqual(result.returncode, BLOCKING_EXIT_CODE, result.stdout)
        self.assertIn(f"'{STANDALONE_FORM}'", result.stderr)
        self.assertTrue(result.stderr.strip().endswith(CORRECTION_RESPONSE), result.stderr)
        self.assertNotIn(DENIAL_RESPONSE, result.stderr)

    def test_interpreter_option_stays_in_correction(self) -> None:
        result = self.run_candidate(f"python -B {PREFLIGHT_SCRIPT} --strict-agent-preflight; echo done")
        self.assertEqual(result.returncode, BLOCKING_EXIT_CODE, result.stdout)
        self.assertIn(f"'python -B {PREFLIGHT_SCRIPT} --strict-agent-preflight'", result.stderr)
        self.assertTrue(result.stderr.strip().endswith(CORRECTION_RESPONSE), result.stderr)

    def test_bare_interpreter_keeps_response(self) -> None:
        result = self.run_candidate("python -B; echo done")
        self.assertEqual(result.returncode, BLOCKING_EXIT_CODE, result.stdout)
        self.assertTrue(result.stderr.strip().endswith(DENIAL_RESPONSE), result.stderr)

    def test_parent_path_keeps_response(self) -> None:
        for script in (f"../{PREFLIGHT_SCRIPT}", f"/{PREFLIGHT_SCRIPT}"):
            with self.subTest(script=script):
                result = self.run_candidate(f"python {script} --strict-agent-preflight; echo done")
                self.assertEqual(result.returncode, BLOCKING_EXIT_CODE, result.stdout)
                self.assertTrue(result.stderr.strip().endswith(DENIAL_RESPONSE), result.stderr)
                self.assertNotIn(CORRECTION_RESPONSE, result.stderr)

    def test_script_hint_omits_and_join(self) -> None:
        result = self.run_candidate(f"python {PREFLIGHT_SCRIPT} --unlisted-option; echo done")
        self.assertEqual(result.returncode, BLOCKING_EXIT_CODE, result.stdout)
        self.assertIn("workflow-scripts.txt", result.stderr)
        self.assertNotIn(AND_JOIN_HINT, result.stderr)
        self.assertTrue(result.stderr.strip().endswith(DENIAL_RESPONSE), result.stderr)

    def test_unrelated_deny_keeps_response(self) -> None:
        result = self.run_candidate("node script.js")
        self.assertEqual(result.returncode, BLOCKING_EXIT_CODE, result.stdout)
        self.assertTrue(result.stderr.strip().endswith(DENIAL_RESPONSE), result.stderr)
        self.assertNotIn(CORRECTION_RESPONSE, result.stderr)

    def test_standalone_script_stays_allowed(self) -> None:
        result = self.run_candidate(STANDALONE_FORM)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn(DENIAL_RESPONSE, result.stderr)
        self.assertNotIn(CORRECTION_RESPONSE, result.stderr)


if __name__ == "__main__":
    unittest.main()
