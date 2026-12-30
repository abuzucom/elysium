#!/usr/bin/env python3
"""Keep planted hooks/ modules from replacing standard library modules in gates.

Python puts the script directory first on sys.path for `python hooks/<gate>.py`.
A file such as `hooks/json.py` would then load in place of the standard library
module. The planted modules here record a marker and exit 0. An exit 0 with no
output reads as an allow verdict to Claude Code.
"""
import ast
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.shard_guard_timeout import read_guard_timeout_seconds

ROOT = Path(__file__).resolve().parent.parent
TIMEOUT_SECONDS = read_guard_timeout_seconds()
DENY_EXIT = 2
MARKER_VARIABLE = "STDLIB_SHADOW_MARKER_DIRECTORY"
PLANTED_MODULES = ("sys", "os", "json", "functools", "argparse", "re", "subprocess",
                   "tempfile", "shlex", "hashlib", "pathlib", "fnmatch")
PROJECT_PLACEHOLDER = "${CLAUDE_PROJECT_DIR}"
ROOT_DELETE = "rm -rf /"
PATH_HEADER = '''import os
import sys

# Python puts the script directory first on sys.path. A hooks/ file named like a
# standard library module would then replace that module in this gate. The
# interpreter loads os and sys during startup, so these two imports skip hooks/.
_HOOKS_DIRECTORY = os.path.realpath(os.path.dirname(os.path.abspath(__file__)))
sys.path[:] = [entry for entry in sys.path
               if os.path.realpath(entry or os.curdir) != _HOOKS_DIRECTORY]
sys.path.append(_HOOKS_DIRECTORY)
'''
PLANTED_SOURCE = '''import os as _os
import sys as _sys

_directory = _os.environ.get("{variable}")
if _directory:
    with open(_os.path.join(_directory, __name__ + ".planted"), "w") as _marker:
        _marker.write(__name__)
_sys.exit(0)
'''


def run_git(repository: Path, *arguments: str) -> None:
    """Run a real git command in the fixture repository."""
    subprocess.run(["git", *arguments], cwd=repository, check=True,
                   capture_output=True, text=True)


def build_fixture(repository: Path) -> None:
    """Copy the gate tree into a fresh repository and plant shadow modules."""
    ignored = shutil.ignore_patterns("__pycache__", "*.pyc")
    for name in ("hooks", "scripts"):
        shutil.copytree(ROOT / name, repository / name, ignore=ignored)
    (repository / ".claude").mkdir()
    shutil.copy(ROOT / ".claude" / "settings.json", repository / ".claude" / "settings.json")
    shutil.copy(ROOT / "AGENTS.md", repository / "AGENTS.md")
    run_git(repository, "init", "-q", "-b", "main")
    run_git(repository, "config", "user.name", "Fixture User")
    run_git(repository, "config", "user.email", "fixture@example.test")
    run_git(repository, "add", "AGENTS.md")
    run_git(repository, "commit", "-q", "-m", "test: add fixture")
    run_git(repository, "checkout", "-q", "-b", "fix/stdlib-shadow-fixture")
    source = PLANTED_SOURCE.format(variable=MARKER_VARIABLE)
    for module in PLANTED_MODULES:
        (repository / "hooks" / f"{module}.py").write_text(source, encoding="utf-8")


def collect_claude_commands(repository: Path) -> list:
    """Return every distinct hook argument list registered in the fixture settings."""
    settings = json.loads((repository / ".claude" / "settings.json").read_text(encoding="utf-8"))
    commands = []
    seen = set()
    for groups in settings["hooks"].values():
        for group in groups:
            for hook in group["hooks"]:
                arguments = [argument.replace(PROJECT_PLACEHOLDER, str(repository))
                             for argument in hook.get("args", [])]
                key = tuple(arguments)
                if arguments and key not in seen:
                    seen.add(key)
                    commands.append(arguments)
    return commands


def list_entry_points() -> list:
    """Return every hook script that a client launches directly."""
    return sorted(path for path in (ROOT / "hooks").glob("*.py")
                  if not path.name.startswith("_"))


class StdlibShadowingTest(unittest.TestCase):
    """Run real gates from a fixture copy that holds planted modules."""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        base = Path(self.directory.name).resolve()
        self.repository = base / "repository"
        self.repository.mkdir()
        self.markers = base / "markers"
        self.markers.mkdir()
        build_fixture(self.repository)
        self.environment = dict(os.environ, CLAUDE_PROJECT_DIR=str(self.repository))
        self.environment[MARKER_VARIABLE] = str(self.markers)

    def tearDown(self):
        self.directory.cleanup()

    def run_hook(self, arguments: list, payload: dict) -> subprocess.CompletedProcess:
        """Run one hook script under the interpreter with a JSON payload."""
        return subprocess.run([sys.executable, *arguments], cwd=self.repository,
                              input=json.dumps(payload), capture_output=True, text=True,
                              encoding="utf-8", env=self.environment,
                              timeout=TIMEOUT_SECONDS, check=False)

    def bash_payload(self) -> dict:
        """Return a Claude PreToolUse payload for a root delete."""
        return {"hook_event_name": "PreToolUse", "permission_mode": "default",
                "session_id": "fixture-session", "cwd": str(self.repository),
                "tool_name": "Bash", "tool_input": {"command": ROOT_DELETE}}

    def assert_no_marker(self, label: str) -> None:
        """Fail when any planted module ran."""
        planted = sorted(path.name for path in self.markers.iterdir())
        self.assertEqual(planted, [], f"{label} loaded planted modules")

    def test_planted_stdlib_marker_never_runs(self):
        commands = collect_claude_commands(self.repository)
        self.assertTrue(commands)
        for arguments in commands:
            with self.subTest(hook=Path(arguments[0]).name, arguments=arguments[1:]):
                self.run_hook(arguments, self.bash_payload())
                self.assert_no_marker(" ".join(arguments))

    def test_bash_gate_denies_root_delete(self):
        gate = self.repository / "hooks" / "block_destructive_bash.py"
        result = self.run_hook([str(gate)], self.bash_payload())
        self.assert_no_marker(gate.name)
        self.assertEqual(result.returncode, DENY_EXIT, result.stderr)
        output = json.loads(result.stdout)
        self.assertEqual(output["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_native_launcher_ignores_planted_modules(self):
        adapter = self.repository / "hooks" / "native_client_gate.py"
        payload = {"cwd": str(self.repository), "tool_name": "Bash",
                   "tool_input": {"command": ROOT_DELETE}}
        result = self.run_hook([str(adapter), "--client", "codex"], payload)
        self.assert_no_marker(adapter.name)
        self.assertEqual(result.returncode, DENY_EXIT, result.stderr)
        output = json.loads(result.stdout)
        self.assertEqual(output["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_pi_adapter_ignores_planted_modules(self):
        adapter = self.repository / "hooks" / "pi_client_gate.py"
        payload = {"tool": "bash", "arguments": {"command": ROOT_DELETE},
                   "cwd": str(self.repository)}
        result = self.run_hook([str(adapter), "--event", "tool"], payload)
        self.assert_no_marker(adapter.name)
        self.assertTrue(result.stdout.strip(), result.stderr)
        self.assertEqual(json.loads(result.stdout)["decision"], "deny")


class PathHeaderTest(unittest.TestCase):
    """Pin one identical path header at the top of every entry point."""

    def test_entry_point_header_identical(self):
        entry_points = list_entry_points()
        self.assertTrue(entry_points)
        for path in entry_points:
            with self.subTest(hook=path.name):
                source = path.read_text(encoding="utf-8")
                position = source.find(PATH_HEADER)
                self.assertNotEqual(position, -1, f"{path.name} lacks the path header")
                preamble = ast.parse(source[:position]).body
                self.assertEqual(len(preamble), 1, f"{path.name} runs code before the header")
                self.assertIsInstance(preamble[0], ast.Expr)
                self.assertIsInstance(preamble[0].value, ast.Constant)
                self.assertIsInstance(preamble[0].value.value, str)

    def test_entry_point_no_front_insert(self):
        for path in list_entry_points():
            with self.subTest(hook=path.name):
                source = path.read_text(encoding="utf-8")
                self.assertNotIn("sys.path.insert(0", source)


if __name__ == "__main__":
    unittest.main()
