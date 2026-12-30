#!/usr/bin/env python3
"""Native client hooks launch isolated and anchored at the Git root."""
import json
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import check_native_hook_launchers as launchers

COPIED_PATHS = ("hooks", "scripts", ".codex", ".gemini", ".agents")
NESTED_DIRECTORY = Path("docs") / "nested"
NATIVE_GATE = "native_client_gate.py"
RESTORE_MESSAGE = "Hook launch failed"
PLANTED_MARKER = "planted module loaded"
LAUNCH_TIMEOUT_SECONDS = 60
GIT_TIMEOUT_SECONDS = 30


def configured_commands(root: Path) -> list:
    """Return every configured (client, command) pair of the three native clients."""
    commands = []
    for client, relative, _start in launchers.CONFIGS:
        document = json.loads((root / relative).read_text(encoding="utf-8"))
        pending = [document]
        while pending:
            current = pending.pop()
            if isinstance(current, dict):
                for key, child in current.items():
                    if key in ("command", "commandWindows") and isinstance(child, str):
                        commands.append((client, child))
                    else:
                        pending.append(child)
            elif isinstance(current, list):
                pending.extend(current)
    return commands


def native_gate_command(root: Path, client: str, relative: str) -> str:
    """Return the registered native gate command of one client."""
    return launchers.native_commands(client, root / relative)[0]


class IsolatedFixture(unittest.TestCase):
    """Copy the gate set into a temporary Git repository."""

    def make_repository(self, with_git: bool = True) -> Path:
        """Return a temporary root holding the gate set and a nested directory."""
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name) / "repository"
        root.mkdir()
        for relative in COPIED_PATHS:
            shutil.copytree(ROOT / relative, root / relative)
        (root / NESTED_DIRECTORY).mkdir(parents=True)
        if with_git:
            subprocess.run(["git", "init", "--quiet", str(root)], check=True,
                           capture_output=True, timeout=GIT_TIMEOUT_SECONDS)
        return root

    def launch(self, command: str, root: Path, client: str, cwd: Path) -> subprocess.CompletedProcess:
        """Run one configured command with a destructive payload."""
        return subprocess.run(
            launchers.launch_arguments(command, root),
            input=launchers.destructive_payload(client, root), cwd=cwd,
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=LAUNCH_TIMEOUT_SECONDS, check=False)


class IsolatedFormTest(unittest.TestCase):
    """Every native registration uses the one isolated launcher text."""

    def test_registrations_use_isolated_form(self):
        for client, command in configured_commands(ROOT):
            with self.subTest(client=client, command=command[-60:]):
                expected_prefix = ["python", "-I", "-c", launchers.ISOLATED_LAUNCHER_CODE,
                                   launchers.ROOT_MODES[client]]
                arguments = shlex.split(command, posix=True)
                self.assertEqual(arguments[:5], expected_prefix)
                hook_name = arguments[5]
                self.assertEqual(Path(hook_name).name, hook_name)
                self.assertTrue(hook_name.endswith(".py"))

    def test_launcher_code_names_no_hook(self):
        self.assertNotIn(".py", launchers.ISOLATED_LAUNCHER_CODE)


class NestedLaunchTest(IsolatedFixture):
    """A launch from a nested directory still reaches the real gate."""

    def test_nested_launch_denies(self):
        root = self.make_repository()
        for client, relative, _start in launchers.CONFIGS:
            # Antigravity starts every hook in `.agents/`. A nested start fails closed
            # and tests/test_native_launcher_roots.py covers it.
            if client not in launchers.NESTED_LAUNCH_CLIENTS:
                continue
            with self.subTest(client=client):
                command = native_gate_command(root, client, relative)
                result = self.launch(command, root, client, root / NESTED_DIRECTORY)
                self.assertTrue(launchers.denied(client, result), result.stderr[-400:])

    def test_planted_module_ignored(self):
        root = self.make_repository()
        nested = root / NESTED_DIRECTORY
        (nested / "json.py").write_text(f"raise SystemExit({PLANTED_MARKER!r})\n", encoding="utf-8")
        command = native_gate_command(root, "codex", ".codex/hooks.json")
        result = self.launch(command, root, "codex", nested)
        self.assertNotIn(PLANTED_MARKER, result.stdout + result.stderr)
        self.assertTrue(launchers.denied("codex", result), result.stderr[-400:])


class LaunchFailureTest(IsolatedFixture):
    """A launch that cannot find its gate fails closed."""

    def run_code(self, hook_name: str, cwd: Path) -> subprocess.CompletedProcess:
        """Run the launcher code directly for one hook name."""
        return subprocess.run(
            [sys.executable, "-I", "-c", launchers.ISOLATED_LAUNCHER_CODE,
             launchers.ROOT_MODES["codex"], hook_name, "--client", "codex"],
            input="{}", cwd=cwd, capture_output=True, text=True,
            timeout=LAUNCH_TIMEOUT_SECONDS, check=False)

    def test_launch_outside_repository_exits(self):
        root = self.make_repository(with_git=False)
        result = self.run_code(NATIVE_GATE, root / NESTED_DIRECTORY)
        self.assertEqual(result.returncode, launchers.DENY_EXIT)
        self.assertIn(RESTORE_MESSAGE, result.stderr)

    def test_path_hook_name_rejected(self):
        root = self.make_repository()
        result = self.run_code(f"../scripts/{NATIVE_GATE}", root)
        self.assertEqual(result.returncode, launchers.DENY_EXIT)
        self.assertIn(RESTORE_MESSAGE, result.stderr)


class CheckerFormTest(IsolatedFixture):
    """The native launcher check rejects a registration outside the isolated form."""

    def test_checker_rejects_plain_launcher(self):
        root = self.make_repository()
        path = root / ".codex" / "hooks.json"
        document = json.loads(path.read_text(encoding="utf-8"))
        document["hooks"]["PreToolUse"][0]["hooks"][0]["command"] = (
            f"python hooks/{NATIVE_GATE} --client codex")
        path.write_text(json.dumps(document), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "isolated"):
            launchers.check_native_launchers(root)


if __name__ == "__main__":
    unittest.main()
