#!/usr/bin/env python3
"""Behavior the gate security review of the staging route requires.

Each class covers one review finding through the real gate code. The core
and the workflow classifier run unpatched.
"""
import importlib.util
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
HOOKS_DIRECTORY = str(REPOSITORY_ROOT / "hooks")
CORE_PATH = REPOSITORY_ROOT / "hooks" / "_gate_core.py"
STAGED_GATE = REPOSITORY_ROOT / "hooks" / "enforce_staged_gate_edits.py"
REINJECT_PATH = REPOSITORY_ROOT / "hooks" / "reinject_agents_policy.py"
VERIFIER_PATH = REPOSITORY_ROOT / "scripts" / "verify_gate_modules.py"
GATE_FILE = "hooks/_gate_core.py"
POLICY_DENIAL_EXIT_CODE = 2
GATE_TIMEOUT_SECONDS = 60
SESSION_ID = "0f6c2d9e-review-fixes"
EXECUTABLE_MODE = stat.S_IRWXU


def load_module(name: str, path: Path):
    """Load one module from its checked-in path with hooks/ importable."""
    with patch.object(sys, "path", [HOOKS_DIRECTORY, *sys.path]):
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)
    return module


class CoreVerdictCase(unittest.TestCase):
    """Shared access to the live core and its workflow classifier."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.core = load_module("gate_core_review_fixes", CORE_PATH)

    def verdict(self, program: str, args: list) -> tuple:
        """Return the core shell write verdict with the classifier importable."""
        with patch.object(sys, "path", [HOOKS_DIRECTORY, *sys.path]):
            return self.core.protected_write_verdict(program, args, [],
                                                     str(REPOSITORY_ROOT))


class ReaderProgramTest(CoreVerdictCase):
    """Only a trusted reader program may name a gate file."""

    def test_source_gate_file_denies(self) -> None:
        for program in ("source", "."):
            with self.subTest(program=program):
                self.assertEqual(self.verdict(program, [GATE_FILE])[0], "deny")

    def test_path_qualified_reader_denies(self) -> None:
        for program in ("bin/cat", "./cat", "tools/head"):
            with self.subTest(program=program):
                self.assertEqual(self.verdict(program, [GATE_FILE])[0], "deny")

    def test_bare_reader_passes(self) -> None:
        # Each program sits in /bin or /usr/bin on every CI host.
        for program in ("cat", "grep", "head", "echo"):
            with self.subTest(program=program):
                self.assertEqual(self.verdict(program, [GATE_FILE]), ("", ""))

    def test_repository_program_not_reader(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            tools = root / "bin"
            tools.mkdir()
            # Windows PATH lookup finds only names with a PATHEXT suffix.
            shadow = tools / ("cat.exe" if os.name == "nt" else "cat")
            shadow.write_text("#!/bin/sh\n", encoding="utf-8")
            shadow.chmod(EXECUTABLE_MODE)
            with patch.dict(os.environ, {"PATH": str(tools)}):
                self.assertFalse(self.core.trusted_reader_program("cat", str(root)))
                # Outside the repository but not a system directory: a writer.
                self.assertFalse(self.core.trusted_reader_program("cat",
                                                                  str(REPOSITORY_ROOT)))

    def test_builtin_reader_ignores_path(self) -> None:
        with patch.dict(os.environ, {"PATH": ""}):
            self.assertTrue(self.core.trusted_reader_program("echo", str(REPOSITORY_ROOT)))
            self.assertFalse(self.core.trusted_reader_program("cat", str(REPOSITORY_ROOT)))
        # A same-named executable inside the repository cannot replace a builtin.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            tools = root / "bin"
            tools.mkdir()
            shadow = tools / ("echo.exe" if os.name == "nt" else "echo")
            shadow.write_text("#!/bin/sh\n", encoding="utf-8")
            shadow.chmod(EXECUTABLE_MODE)
            with patch.dict(os.environ, {"PATH": str(tools)}):
                self.assertTrue(self.core.trusted_reader_program("echo", str(root)))


class GitOperandTest(CoreVerdictCase):
    """A Git subcommand outside the checked sets cannot name a gate file."""

    def test_unchecked_subcommand_denies(self) -> None:
        cases = (["update-index", "--chmod=+x", GATE_FILE],
                 ["hash-object", "-w", GATE_FILE],
                 ["notes", "add", "-F", GATE_FILE])
        for args in cases:
            with self.subTest(args=args):
                self.assertEqual(self.verdict("git", args)[0], "deny")

    def test_read_and_index_pass(self) -> None:
        cases = (["diff", GATE_FILE], ["log", "--", GATE_FILE], ["show", GATE_FILE],
                 ["add", GATE_FILE], ["ls-files", GATE_FILE])
        for args in cases:
            with self.subTest(args=args):
                self.assertNotEqual(self.verdict("git", args)[0], "deny")


class InterpreterOperandTest(CoreVerdictCase):
    """An interpreter cannot run or embed a gate file outside a declared workflow."""

    def test_gate_script_denies(self) -> None:
        for program in ("python", "python3", "bash", "node"):
            with self.subTest(program=program):
                self.assertEqual(self.verdict(program, [GATE_FILE])[0], "deny")

    def test_inline_gate_path_denies(self) -> None:
        cases = (("python", ["-c", "open('hooks/_gate_core.py', 'w')"]),
                 ("bash", ["-c", "echo x > HOOKS/_gate_core.py"]),
                 ("node", ["-e", "require('fs').writeFileSync('.claude/settings.json', '')"]),
                 ("node", ["--eval=require('fs').rmSync('hooks', {recursive: true})"]))
        for program, args in cases:
            with self.subTest(program=program, args=args):
                self.assertEqual(self.verdict(program, args)[0], "deny")

    def test_declared_gate_scripts_pass(self) -> None:
        cases = (["scripts/check_gate_adoption.py"],
                 ["scripts/verify_gate_modules.py", "--root", ".gate-staging/candidate"],
                 ["scripts/complete_gate_adoption.py", "--candidate",
                  ".gate-staging/candidate"])
        for args in cases:
            with self.subTest(args=args):
                self.assertNotEqual(self.verdict("python", args)[0], "deny")

    def test_quoted_chain_keeps_denial(self) -> None:
        args = ["scripts/check_local_paths.py", GATE_FILE, "&&", "tee", GATE_FILE]
        self.assertEqual(self.verdict("python", args)[0], "deny")


def run_staged_gate(gate: Path, root: Path, path: Path) -> tuple:
    """Run one staged-edit gate copy for a Write and return exit code and decision."""
    payload = {"hook_event_name": "PreToolUse", "tool_name": "Write",
               "tool_input": {"file_path": str(path), "content": ""}, "cwd": str(root)}
    result = subprocess.run([sys.executable, str(gate)], input=json.dumps(payload),
                            capture_output=True, text=True, cwd=root,
                            timeout=GATE_TIMEOUT_SECONDS, check=False)
    if not result.stdout.strip():
        return result.returncode, None
    return result.returncode, json.loads(result.stdout)["hookSpecificOutput"][
        "permissionDecision"]


class StagedGateLinkTest(unittest.TestCase):
    """The staged-edit gate judges the resolved path as well as the lexical one."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        (self.root / "hooks").mkdir()
        self.gate = self.root / "hooks" / STAGED_GATE.name
        shutil.copyfile(STAGED_GATE, self.gate)
        (self.root / "hooks" / "_gate_core.py").write_text("VALUE = 1\n", encoding="utf-8")
        (self.root / "docs").mkdir()

    def test_link_into_staging_denies(self) -> None:
        candidate = self.root / ".gate-staging" / "candidate"
        candidate.mkdir(parents=True)
        os.symlink(candidate, self.root / "docs" / "link")
        outcome = run_staged_gate(self.gate, self.root, self.root / "docs" / "link" / "x.py")
        self.assertEqual(outcome, (POLICY_DENIAL_EXIT_CODE, "deny"))

    def test_gate_hardlink_in_repository_denies(self) -> None:
        alias = self.root / "docs" / "alias.py"
        os.link(self.root / "hooks" / "_gate_core.py", alias)
        outcome = run_staged_gate(self.gate, self.root, alias)
        self.assertEqual(outcome, (POLICY_DENIAL_EXIT_CODE, "deny"))

    def test_single_link_file_passes(self) -> None:
        target = self.root / "docs" / "plain.txt"
        target.write_text("text\n", encoding="utf-8")
        self.assertEqual(run_staged_gate(self.gate, self.root, target), (0, None))


@unittest.skipUnless(hasattr(os, "O_NOFOLLOW"), "the marker needs O_NOFOLLOW")
class GeminiMarkerTest(unittest.TestCase):
    """An unknown marker state reads as pending."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.policy = load_module("reinject_review_fixes", REINJECT_PATH)

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()

    def marker_state(self, text: str) -> str:
        """Write one raw marker value and return the state read back."""
        with patch.object(sys, "path", [HOOKS_DIRECTORY, *sys.path]):
            self.policy.write_gemini_marker(self.root, SESSION_ID, text)
            return self.policy.read_gemini_marker(self.root, SESSION_ID)

    def test_unknown_marker_reads_pending(self) -> None:
        for text in ("garbage", "pending\n", "DISCLOSED"):
            with self.subTest(text=text):
                self.assertEqual(self.marker_state(text), self.policy.GEMINI_PENDING)

    def test_known_marker_reads_back(self) -> None:
        self.assertEqual(self.marker_state(self.policy.GEMINI_DISCLOSED),
                         self.policy.GEMINI_DISCLOSED)


class VerifierSiblingTest(unittest.TestCase):
    """The static verifier resolves package-qualified sibling imports."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.verifier = load_module("verify_review_fixes", VERIFIER_PATH)

    def findings(self, source: str) -> list:
        """Return verifier findings for one importer of a sibling module."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "hooks").mkdir()
            (root / "hooks" / "_base.py").write_text("VALUE = 1\n", encoding="utf-8")
            (root / "hooks" / "_user.py").write_text(source, encoding="utf-8")
            return self.verifier.verify_tree(root)

    def test_package_imports_resolve(self) -> None:
        cases = (("from hooks import _base\n\nREAD = _base.MISSING\n", "_base"),
                 ("from hooks import _base as base\n\nREAD = base.MISSING\n", "base"),
                 ("import hooks._base as base\n\nREAD = base.MISSING\n", "base"),
                 ("import hooks._base\n\nREAD = hooks._base.MISSING\n", "hooks._base"))
        for source, prefix in cases:
            with self.subTest(source=source):
                self.assertEqual(self.findings(source),
                                 [f"hooks/_user.py: line 3: {prefix}.MISSING is not "
                                  "defined in hooks/_base.py"])

    def test_package_import_defined_passes(self) -> None:
        sources = ("from hooks import _base\n\nREAD = _base.VALUE\n",
                   "import hooks._base\n\nREAD = hooks._base.VALUE\n")
        for source in sources:
            with self.subTest(source=source):
                self.assertEqual(self.findings(source), [])


if __name__ == "__main__":
    unittest.main()
