#!/usr/bin/env python3
"""Every assembled policy input checks out with LF line endings.

A CRLF checkout adds one byte per line. The assembled policy sits close to
its byte limit, so a CRLF input pushes it over the limit on Windows and the
policy loader then refuses to load.
"""
import importlib.util
import subprocess
import unittest
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
SYNC_SCRIPT = REPOSITORY_ROOT / "scripts" / "sync.py"
CANONICAL_POLICY = "AGENTS.md"
LF_VALUE = "lf"
# A binary or -text rule turns off line ending conversion even while eol
# still resolves to lf.
TEXT_UNSET_VALUE = "unset"
CRLF = b"\r\n"
CHECK_ATTR_FIELDS = 3


def load_sync_module():
    """Load scripts/sync.py for its policy input lists."""
    spec = importlib.util.spec_from_file_location("sync_policy_inputs", SYNC_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def policy_inputs() -> list:
    """Return AGENTS.md and every file the policy assembly reads."""
    sync = load_sync_module()
    return [CANONICAL_POLICY, *sync.ADOPTER_POLICY_FILES, *sync.SOURCE_ONLY_POLICY_FILES]


def attribute_values(attribute: str, paths: list) -> dict:
    """Return the value Git resolves for one attribute on each path."""
    result = subprocess.run(
        ["git", "check-attr", "-z", attribute, "--", *paths],
        cwd=REPOSITORY_ROOT, capture_output=True, check=False)
    if result.returncode != 0:
        raise AssertionError(result.stderr.decode("utf-8", errors="replace"))
    fields = result.stdout.decode("utf-8").split("\0")
    values = {}
    for index in range(0, len(fields) - CHECK_ATTR_FIELDS + 1, CHECK_ATTR_FIELDS):
        path, _attribute, value = fields[index:index + CHECK_ATTR_FIELDS]
        values[path] = value
    return values


class PolicyInputLineEndingTest(unittest.TestCase):
    """Each file the policy assembly reads resolves to eol=lf."""

    def test_policy_inputs_use_lf(self) -> None:
        inputs = policy_inputs()
        values = attribute_values("eol", inputs)
        not_lf = [path for path in inputs if values.get(path) != LF_VALUE]
        self.assertEqual(not_lf, [])

    def test_policy_inputs_stay_text(self) -> None:
        inputs = policy_inputs()
        values = attribute_values("text", inputs)
        unset = [path for path in inputs if values.get(path) == TEXT_UNSET_VALUE]
        self.assertEqual(unset, [])

    def test_checked_out_inputs_lack_crlf(self) -> None:
        crlf = [path for path in policy_inputs()
                if (REPOSITORY_ROOT / path).is_file() and CRLF in (REPOSITORY_ROOT / path).read_bytes()]
        self.assertEqual(crlf, [])


if __name__ == "__main__":
    unittest.main()
