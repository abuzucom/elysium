#!/usr/bin/env python3
"""Keep planted modules from replacing the standard library in helper scripts.

Five scripts add a repository directory to sys.path before they import shared
code. A directory at the front of sys.path wins over the standard library for
every later import. A planted file such as `hooks/shlex.py` would then run in
place of the real module. The planted modules here record a marker and exit 0.
"""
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
MARKER_VARIABLE = "SCRIPT_SHADOW_MARKER_DIRECTORY"
# Each name is a standard library module that the shared gate modules or a
# later caller import after the path change.
PLANTED_MODULES = ("base64", "binascii", "fnmatch", "shlex", "threading", "tempfile",
                   "ntpath", "dataclasses", "typing", "csv", "decimal", "difflib")
PLANTED_SOURCE = '''import os as _os
import sys as _sys

_directory = _os.environ.get("{variable}")
if _directory:
    with open(_os.path.join(_directory, __name__ + ".planted"), "w") as _marker:
        _marker.write(__name__)
_sys.exit(0)
'''
# The program loads one script by path, calls its loader, and then imports
# each planted name the way a later caller would. Under `python scripts/x.py`
# the scripts directory sits first on sys.path. The `front` mode reproduces
# that launch.
LOADER_PROGRAM = '''import importlib
import importlib.util
import sys
from pathlib import Path

script, function, mode, planted = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
if mode == "front":
    sys.path.insert(0, str(Path(script).parent))
spec = importlib.util.spec_from_file_location("script_under_test", script)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
if function != "-":
    getattr(module, function)(*[Path(argument) for argument in sys.argv[5:]])
for name in planted.split(","):
    importlib.import_module(name)
'''
HOOKS = "hooks"
SCRIPTS = "scripts"


def build_fixture(repository: Path, planted_directory: str) -> None:
    """Copy hooks/ and scripts/ into a fresh tree and plant shadow modules."""
    ignored = shutil.ignore_patterns("__pycache__", "*.pyc")
    for name in (HOOKS, SCRIPTS):
        shutil.copytree(ROOT / name, repository / name, ignore=ignored)
    source = PLANTED_SOURCE.format(variable=MARKER_VARIABLE)
    for module in PLANTED_MODULES:
        (repository / planted_directory / f"{module}.py").write_text(source, encoding="utf-8")


class ScriptStdlibShadowingTest(unittest.TestCase):
    """Run each script's real path change from a fixture with planted modules."""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        base = Path(self.directory.name).resolve()
        self.repository = base / "repository"
        self.repository.mkdir()
        self.markers = base / "markers"
        self.markers.mkdir()
        self.working = base / "working"
        self.working.mkdir()
        self.environment = {key: value for key, value in os.environ.items()
                            if not key.startswith("PYTHON")}
        self.environment[MARKER_VARIABLE] = str(self.markers)

    def tearDown(self):
        self.directory.cleanup()

    def run_loader(self, script: str, function: str, mode: str, *arguments: str):
        """Run the loader program in an isolated interpreter and return the result."""
        command = [sys.executable, "-I", "-c", LOADER_PROGRAM,
                   str(self.repository / SCRIPTS / script), function, mode,
                   ",".join(PLANTED_MODULES), *arguments]
        return subprocess.run(command, cwd=self.working, env=self.environment,
                              capture_output=True, text=True, encoding="utf-8",
                              timeout=TIMEOUT_SECONDS, check=False)

    def assert_no_marker(self, label: str) -> None:
        """Fail when any planted module ran."""
        planted = sorted(path.name for path in self.markers.iterdir())
        self.assertEqual(planted, [], f"{label} loaded planted modules")

    def test_hook_loaders_keep_stdlib_first(self):
        build_fixture(self.repository, HOOKS)
        cases = (
            ("trusted_gh.py", "_load_gate_core", ()),
            ("merge_checked.py", "_load_gate_core", ()),
            ("delete_zone_path.py", "_zone_modules", ()),
            ("check_pr_base.py", "load_gate_core", (str(self.repository),)),
        )
        for script, function, arguments in cases:
            with self.subTest(script=script):
                result = self.run_loader(script, function, "front", *arguments)
                self.assert_no_marker(script)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_launcher_import_keeps_stdlib_first(self):
        build_fixture(self.repository, SCRIPTS)
        result = self.run_loader("check_hook_launchers.py", "-", "none")
        self.assert_no_marker("check_hook_launchers.py")
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
