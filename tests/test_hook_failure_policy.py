#!/usr/bin/env python3
"""Both Claude settings files fail closed and gate skill-injected shell commands.

A PreToolUse handler that crashes, cannot launch, or times out lets the tool
call run unless it sets `"onFailure": "block"`. Skill-injected shell commands
skip PreToolUse entirely, so only a PreSkillShellCommand registration sends
them through the shell gates. These assertions read the settings files that
Claude Code loads, so a dropped key or event fails here.
"""
import json
import unittest
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
SETTINGS_FILES = (REPOSITORY_ROOT / ".claude" / "settings.json",
                  REPOSITORY_ROOT / "hooks" / "claude-code-settings.example.json")
BLOCKING_EVENTS = ("PreToolUse", "PreSkillShellCommand")
SKILL_EVENT = "PreSkillShellCommand"
ON_FAILURE_KEY = "onFailure"
ON_FAILURE_BLOCK = "block"
# Each skill matcher maps to the hook scripts it runs, in order. The scripts
# are the PreToolUse shell gates that read tool_name and tool_input.command.
EXPECTED_SKILL_GROUPS = {
    "Bash|PowerShell": ("enforce_gate_adoption.py", "enforce_branch_name.py"),
    "Bash": ("block_destructive_bash.py", "enforce_git_identity.py"),
    "PowerShell": ("block_destructive_powershell.py",),
}


def load_settings(path: Path) -> dict:
    """Return one parsed settings file."""
    return json.loads(path.read_text(encoding="utf-8"))


def event_handlers(settings: dict, event: str) -> list:
    """Return (matcher, handler) pairs registered under one event."""
    return [(group.get("matcher", ""), handler)
            for group in settings.get("hooks", {}).get(event, [])
            for handler in group.get("hooks", [])]


def script_name(handler: dict) -> str:
    """Return the hook script basename a handler launches, or ""."""
    for part in handler.get("args", []):
        if part.endswith(".py"):
            return part.rsplit("/", 1)[-1]
    return ""


def launch_form(handler: dict) -> tuple:
    """Return the fields that decide what process a handler starts."""
    return handler.get("type"), handler.get("command"), tuple(handler.get("args", []))


class HookFailurePolicyTest(unittest.TestCase):
    """Policy hooks block on failure and cover skill-injected commands."""

    def test_blocking_handlers_fail_closed(self) -> None:
        for path in SETTINGS_FILES:
            settings = load_settings(path)
            for event in BLOCKING_EVENTS:
                for matcher, handler in event_handlers(settings, event):
                    with self.subTest(path=path.name, event=event, matcher=matcher,
                                      script=script_name(handler)):
                        self.assertEqual(handler.get(ON_FAILURE_KEY), ON_FAILURE_BLOCK)

    def test_skill_groups_registered(self) -> None:
        for path in SETTINGS_FILES:
            groups = load_settings(path).get("hooks", {}).get(SKILL_EVENT, [])
            registered = {group.get("matcher", ""): tuple(script_name(handler)
                                                          for handler in group.get("hooks", []))
                          for group in groups}
            with self.subTest(path=path.name):
                self.assertEqual(len(groups), len(registered))
                self.assertEqual(registered, EXPECTED_SKILL_GROUPS)

    def test_skill_launch_matches_tool_gates(self) -> None:
        for path in SETTINGS_FILES:
            settings = load_settings(path)
            pre_tool_use = {script_name(handler): launch_form(handler)
                            for _matcher, handler in event_handlers(settings, "PreToolUse")}
            for matcher, handler in event_handlers(settings, SKILL_EVENT):
                name = script_name(handler)
                with self.subTest(path=path.name, matcher=matcher, script=name):
                    self.assertIn(name, pre_tool_use)
                    self.assertEqual(launch_form(handler), pre_tool_use[name])
                    self.assertEqual(handler.get("timeout"),
                                     self._pre_tool_use_timeout(settings, name))

    def test_settings_files_agree(self) -> None:
        live, example = (load_settings(path) for path in SETTINGS_FILES)
        for event in BLOCKING_EVENTS:
            with self.subTest(event=event):
                self.assertEqual(live.get("hooks", {}).get(event),
                                 example.get("hooks", {}).get(event))

    @staticmethod
    def _pre_tool_use_timeout(settings: dict, name: str):
        """Return the PreToolUse timeout of the handler that runs `name`."""
        for _matcher, handler in event_handlers(settings, "PreToolUse"):
            if script_name(handler) == name:
                return handler.get("timeout")
        return None


if __name__ == "__main__":
    unittest.main()
