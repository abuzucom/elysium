#!/usr/bin/env python3
"""Verify that CI runs the native tests of the app."""
import unittest
import xml.etree.ElementTree as ElementTree
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
APP_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "app.yml"
SCHEME = REPO_ROOT / "app/ios/Runner.xcodeproj/xcshareddata/xcschemes/Runner.xcscheme"
BUILD_COMMAND = "flutter build ios --simulator"
TEST_COMMAND = "xcodebuild test"


def ios_commands() -> list[str]:
    """Return the commands of the iOS job in order."""
    document = yaml.safe_load(APP_WORKFLOW.read_text(encoding="utf-8"))
    return [step["run"] for step in document["jobs"]["ios"]["steps"] if "run" in step]


class AppNativeTestsTest(unittest.TestCase):
    """The device key has no other automatic test on iOS."""

    def test_simulator_tests_follow_build(self):
        commands = ios_commands()
        builds = [i for i, command in enumerate(commands) if BUILD_COMMAND in command]
        tests = [i for i, command in enumerate(commands) if TEST_COMMAND in command]
        self.assertEqual((len(builds), len(tests)), (1, 1))
        self.assertLess(builds[0], tests[0])

    def test_test_command_keeps_signing(self):
        command = next(command for command in ios_commands() if TEST_COMMAND in command)
        self.assertIn("-scheme Runner", command)
        self.assertNotIn("CODE_SIGNING_ALLOWED", command)
        self.assertNotIn("|| true", command)

    def test_scheme_runs_native_tests(self):
        root = ElementTree.parse(SCHEME).getroot()
        testables = {
            testable.find("BuildableReference").get("BlueprintName"): testable.get("skipped")
            for testable in root.iter("TestableReference")
        }
        self.assertEqual(testables, {"RunnerTests": "NO"})


if __name__ == "__main__":
    unittest.main()
