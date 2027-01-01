#!/usr/bin/env python3
"""Verify that CI tests the LiveKit entrance against a real server."""
import unittest
from pathlib import Path

import yaml

WORKFLOWS = Path(__file__).resolve().parent.parent / ".github" / "workflows"
JOB = "livekit-integration"


def load_job(workflow: str) -> dict:
    """Return the integration job of one workflow."""
    document = yaml.safe_load((WORKFLOWS / workflow).read_text(encoding="utf-8"))
    return document["jobs"][JOB]


class EventServiceLiveKitJobTest(unittest.TestCase):
    """Only this job proves that a revoked phone cannot return."""

    def test_job_runs_tagged_tests(self):
        commands = [step["run"] for step in load_job("eventsvc.yml")["steps"] if "run" in step]
        tests = [command for command in commands if "go test" in command]
        self.assertEqual(len(tests), 1)
        for part in ("LIVEKIT_SERVER_BIN=", "-tags livekit", "./cmd/eventsvc/"):
            self.assertIn(part, tests[0])
        self.assertNotIn("|| true", tests[0])

    def test_job_uses_approved_server(self):
        module = "LIVEKIT_SERVER_MODULE"
        self.assertEqual(load_job("eventsvc.yml")["env"][module], load_job("gateway.yml")["env"][module])


if __name__ == "__main__":
    unittest.main()
