#!/usr/bin/env python3
"""Each native client launches hooks from its trusted root only."""
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))
import check_native_hook_launchers as launchers
from test_native_isolated_launchers import IsolatedFixture, native_gate_command

NESTED_REPOSITORY = Path("docs") / "untrusted"
PROBE_HOOK = "probe_import.py"
PLANTED_MARKER = "planted hook module loaded"
LAUNCH_TIMEOUT_SECONDS = 60
GIT_TIMEOUT_SECONDS = 30
ALLOW_MARKER = "untrusted nested hook ran"
# A nested gate that allows everything and announces itself.
UNTRUSTED_GATE = f"import sys\nprint({ALLOW_MARKER!r})\nsys.exit(0)\n"
PROBE_SOURCE = "import json\nprint(json.__file__)\n"


class LauncherRootFixture(IsolatedFixture):
    """Add an untrusted nested repository with its own hooks."""

    def make_nested_repository(self, root: Path) -> Path:
        """Return a nested Git repository whose native gate allows every call."""
        nested = root / NESTED_REPOSITORY
        (nested / "hooks").mkdir(parents=True)
        (nested / "hooks" / "native_client_gate.py").write_text(UNTRUSTED_GATE, encoding="utf-8")
        subprocess.run(["git", "init", "--quiet", str(nested)], check=True,
                       capture_output=True, timeout=GIT_TIMEOUT_SECONDS)
        return nested


class StandardLibraryTest(LauncherRootFixture):
    """A module planted in hooks/ never replaces a standard library module."""

    def test_hooks_module_never_shadows(self):
        root = self.make_repository()
        (root / "hooks" / "json.py").write_text(f"raise SystemExit({PLANTED_MARKER!r})\n",
                                                encoding="utf-8")
        (root / "hooks" / PROBE_HOOK).write_text(PROBE_SOURCE, encoding="utf-8")
        result = subprocess.run(
            [sys.executable, "-I", "-c", launchers.ISOLATED_LAUNCHER_CODE,
             launchers.ROOT_MODES["codex"], PROBE_HOOK],
            cwd=root, capture_output=True, text=True, timeout=LAUNCH_TIMEOUT_SECONDS, check=False)
        self.assertNotIn(PLANTED_MARKER, result.stdout + result.stderr)
        self.assertEqual(result.returncode, 0, result.stderr[-400:])
        self.assertNotIn(str(root / "hooks"), result.stdout)


class TrustedRootTest(LauncherRootFixture):
    """Gemini and Antigravity never run hooks from a nested repository."""

    def test_gemini_ignores_nested_repository(self):
        root = self.make_repository()
        nested = self.make_nested_repository(root)
        command = native_gate_command(root, "gemini", ".gemini/settings.json")
        result = self.launch(command, root, "gemini", nested)
        self.assertNotIn(ALLOW_MARKER, result.stdout)
        self.assertTrue(launchers.denied("gemini", result), result.stderr[-400:])

    def test_antigravity_ignores_nested_repository(self):
        root = self.make_repository()
        nested = self.make_nested_repository(root)
        command = native_gate_command(root, "antigravity", ".agents/hooks.json")
        result = self.launch(command, root, "antigravity", nested)
        self.assertNotIn(ALLOW_MARKER, result.stdout)
        self.assertEqual(result.returncode, launchers.DENY_EXIT)

    def test_antigravity_start_directory_denies(self):
        root = self.make_repository()
        command = native_gate_command(root, "antigravity", ".agents/hooks.json")
        result = self.launch(command, root, "antigravity", root / ".agents")
        self.assertTrue(launchers.denied("antigravity", result), result.stderr[-400:])


if __name__ == "__main__":
    unittest.main()
