#!/usr/bin/env python3
"""The Codex project config enables the question tool in Default mode.

Codex rejects `request_user_input` in Default mode with "request_user_input
is unavailable in Default mode" unless the
`default_mode_request_user_input` feature is on. Without it the question
gate and the prose Stop hook point the agent at a tool it cannot call.
"""
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / ".codex" / "config.toml"
QUESTION_FEATURE = "default_mode_request_user_input"


class CodexQuestionConfigTest(unittest.TestCase):
    """The question tool stays reachable outside Plan mode."""

    def test_config_enables_default_questions(self) -> None:
        config = tomllib.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        self.assertIs(config.get("features", {}).get(QUESTION_FEATURE), True)

    def test_config_keeps_hooks_enabled(self) -> None:
        config = tomllib.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        self.assertIs(config.get("features", {}).get("hooks"), True)


if __name__ == "__main__":
    unittest.main()
