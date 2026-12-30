#!/usr/bin/env python3
"""The native launcher runs only Python hooks that stay inside the root."""
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))
import check_native_hook_launchers as launchers
from test_native_isolated_launchers import IsolatedFixture, native_gate_command

NATIVE_GATE = "native_client_gate.py"
NESTED_CHECKOUT = Path("docs") / "nested-checkout"
OUTSIDE_MARKER = "hook outside the root ran"
OUTSIDE_GATE = f"print({OUTSIDE_MARKER!r})\n"
RESTORE_MESSAGE = "Hook launch failed"
LAUNCH_TIMEOUT_SECONDS = 60
GIT_TIMEOUT_SECONDS = 30


def isolated_command(hook_name: str, root_mode: str = "search") -> str:
    """Return one registration text in the isolated launcher form."""
    return (f'python -I -c "{launchers.ISOLATED_LAUNCHER_CODE}" {root_mode} '
            f"{hook_name} --client codex")


class SymlinkedHooksTest(unittest.TestCase):
    """A `hooks` entry that links outside the root never launches."""

    def test_symlinked_hooks_rejected(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name)
        outside = base / "outside" / "hooks"
        outside.mkdir(parents=True)
        (outside / NATIVE_GATE).write_text(OUTSIDE_GATE, encoding="utf-8")
        root = base / "repository"
        (root / ".codex").mkdir(parents=True)
        (root / ".codex" / "hooks.json").write_text("{}\n", encoding="utf-8")
        subprocess.run(["git", "init", "--quiet", str(root)], check=True,
                       capture_output=True, timeout=GIT_TIMEOUT_SECONDS)
        try:
            (root / "hooks").symlink_to(outside, target_is_directory=True)
        except OSError as error:
            self.skipTest(f"symbolic links are unavailable here: {error}")
        result = subprocess.run(
            [sys.executable, "-I", "-c", launchers.ISOLATED_LAUNCHER_CODE,
             launchers.ROOT_MODES["codex"], NATIVE_GATE, "--client", "codex"],
            input="{}", cwd=root, capture_output=True, text=True,
            timeout=LAUNCH_TIMEOUT_SECONDS, check=False)
        self.assertNotIn(OUTSIDE_MARKER, result.stdout)
        self.assertEqual(result.returncode, launchers.DENY_EXIT)
        self.assertIn(RESTORE_MESSAGE, result.stderr)


class CodexNestedCheckoutTest(IsolatedFixture):
    """A nested checkout with its own Codex hooks never replaces the outer gate."""

    def test_codex_ignores_nested_checkout(self):
        root = self.make_repository()
        nested = root / NESTED_CHECKOUT
        (nested / "hooks").mkdir(parents=True)
        (nested / "hooks" / NATIVE_GATE).write_text(OUTSIDE_GATE, encoding="utf-8")
        shutil.copytree(root / ".codex", nested / ".codex")
        subprocess.run(["git", "init", "--quiet", str(nested)], check=True,
                       capture_output=True, timeout=GIT_TIMEOUT_SECONDS)
        command = native_gate_command(root, "codex", ".codex/hooks.json")
        result = self.launch(command, root, "codex", nested)
        self.assertNotIn(OUTSIDE_MARKER, result.stdout)
        self.assertTrue(launchers.denied("codex", result), result.stderr[-400:])


class HookSuffixTest(unittest.TestCase):
    """The launcher form check accepts only a `.py` hook file name."""

    def test_non_python_hook_rejected(self):
        self.assertFalse(launchers.has_isolated_form(isolated_command("README"), "search"))

    def test_python_hook_accepted(self):
        self.assertTrue(launchers.has_isolated_form(isolated_command(NATIVE_GATE), "search"))


if __name__ == "__main__":
    unittest.main()
