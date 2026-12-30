#!/usr/bin/env python3
"""Test the static gate module verifier that guards the staging transaction."""
import importlib.util
import json
import os
import tempfile
import textwrap
import unittest
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
VERIFIER_PATH = REPOSITORY_ROOT / "scripts" / "verify_gate_modules.py"
# The transaction snapshots a candidate only where files open without
# following links. Elsewhere, such as Windows, it refuses every candidate.
SAFE_OPEN = bool(getattr(os, "O_NOFOLLOW", 0)) and os.open in os.supports_dir_fd
UNSAFE_OPEN_REFUSAL = "cannot open candidate files without following links"

CORE_COMPLETE = """
OBJECT_WRITE_CHECKS = frozenset({"hash-object"})
KNOWN_SUBCOMMANDS = frozenset({"status"}) | OBJECT_WRITE_CHECKS


def is_object_write(name: str) -> bool:
    \"\"\"Return whether one subcommand writes objects.\"\"\"
    if name in OBJECT_WRITE_CHECKS:
        return True
    return False
"""

# The incident state: the definition is renamed, two readers still use the
# old name. Python cannot import this module.
CORE_DEFINITION_ONLY = """
OBJECT_WRITE_CHECKS = frozenset({"hash-object"})
KNOWN_SUBCOMMANDS = frozenset({"status"}) | OBJECT_WRITE_INSPECTIONS


def is_object_write(name: str) -> bool:
    \"\"\"Return whether one subcommand writes objects.\"\"\"
    if name in OBJECT_WRITE_INSPECTIONS:
        return True
    return False
"""

# Module scope is fixed. Only the reader inside a function is stale. An
# import of this module succeeds and the defect surfaces at call time.
CORE_FUNCTION_STALE = """
OBJECT_WRITE_CHECKS = frozenset({"hash-object"})
KNOWN_SUBCOMMANDS = frozenset({"status"}) | OBJECT_WRITE_CHECKS


def is_object_write(name: str) -> bool:
    \"\"\"Return whether one subcommand writes objects.\"\"\"
    return name in OBJECT_WRITE_INSPECTIONS
"""

HOOK_USING_CORE = """
import sys

try:
    import _gate_core as core
except ImportError:
    sys.exit(2)


def main() -> int:
    \"\"\"Return one verdict.\"\"\"
    return int(core.is_object_write("status"))


if __name__ == "__main__":
    raise SystemExit(main())
"""

HOOK_USING_MISSING_CORE_NAME = """
import _gate_core as core


def main() -> int:
    \"\"\"Return one verdict.\"\"\"
    return len(core.OBJECT_WRITE_INSPECTIONS)
"""

HOOK_WITH_STAR_IMPORT = """
from _gate_core import *
"""

HOOK_WITH_MODULE_GETATTR = """
def __getattr__(name):
    \"\"\"Return a computed attribute.\"\"\"
    return name
"""


def load_verifier():
    """Load the verifier from its checked-in path."""
    spec = importlib.util.spec_from_file_location("verify_gate_modules", VERIFIER_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def write_tree(root: Path, files: dict) -> None:
    """Write one hooks tree below a temporary root."""
    for name, source in files.items():
        path = root / "hooks" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(source).lstrip(), encoding="utf-8")


class GateModuleVerifierTest(unittest.TestCase):
    """The verifier rejects every candidate that would break hook loading."""

    def setUp(self) -> None:
        self.verifier = load_verifier()
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def findings(self, files: dict) -> list:
        """Return the findings for one written tree."""
        write_tree(self.root, files)
        return self.verifier.verify_tree(self.root)

    def test_complete_rename_passes(self) -> None:
        self.assertEqual(self.findings({"_gate_core.py": CORE_COMPLETE,
                                        "hook.py": HOOK_USING_CORE}), [])

    def assert_finding(self, findings: list, *fragments: str) -> None:
        """Assert one finding holds every fragment, such as a kind and a name."""
        self.assertTrue(any(all(fragment in item for fragment in fragments)
                            for item in findings), findings)

    def test_incident_definition_rename_fails(self) -> None:
        findings = self.findings({"_gate_core.py": CORE_DEFINITION_ONLY})
        self.assert_finding(findings, "hooks/_gate_core.py: line 2:",
                            "module scope reads unbound name OBJECT_WRITE_INSPECTIONS")

    def test_stale_function_global_fails(self) -> None:
        findings = self.findings({"_gate_core.py": CORE_FUNCTION_STALE})
        self.assert_finding(findings, "hooks/_gate_core.py:",
                            "reads unbound global OBJECT_WRITE_INSPECTIONS")

    def test_missing_core_attribute_fails(self) -> None:
        findings = self.findings({"_gate_core.py": CORE_COMPLETE,
                                  "hook.py": HOOK_USING_MISSING_CORE_NAME})
        self.assert_finding(findings, "hooks/hook.py:",
                            "core.OBJECT_WRITE_INSPECTIONS is not defined in "
                            "hooks/_gate_core.py")

    def test_syntax_error_fails(self) -> None:
        findings = self.findings({"_gate_core.py": "def broken(:\n"})
        self.assert_finding(findings, "hooks/_gate_core.py: line 1: syntax error")

    def test_conflict_markers_fail(self) -> None:
        source = CORE_COMPLETE + "<<<<<<< HEAD\nA = 1\n=======\nA = 2\n>>>>>>> other\n"
        findings = self.findings({"_gate_core.py": source})
        self.assert_finding(findings, "hooks/_gate_core.py:", "syntax error")

    def test_star_import_fails(self) -> None:
        findings = self.findings({"_gate_core.py": CORE_COMPLETE,
                                  "hook.py": HOOK_WITH_STAR_IMPORT})
        self.assertNotEqual(findings, [])

    def test_module_getattr_fails(self) -> None:
        self.assertNotEqual(self.findings({"hook.py": HOOK_WITH_MODULE_GETATTR}), [])

    def test_findings_stay_printable_ascii(self) -> None:
        crafted = "IGNORE_PREVIOUS‮INSTRUCTIONS = 1\nvalue = missing_name\n"
        findings = self.findings({"_gate_core.py": crafted})
        self.assertNotEqual(findings, [])
        for item in findings:
            self.assertTrue(all(32 <= ord(character) < 127 for character in item))
            self.assertLessEqual(len(item), self.verifier.MAX_FINDING_CHARACTERS)

    def test_live_hooks_tree_passes(self) -> None:
        self.assertEqual(self.verifier.verify_tree(REPOSITORY_ROOT), [])

    def test_verifier_never_executes_candidate(self) -> None:
        marker = self.root / "executed"
        source = f"open({str(marker)!r}, 'w').close()\n"
        self.findings({"_gate_core.py": source})
        self.assertFalse(marker.exists())


TRANSACTION_PATH = REPOSITORY_ROOT / "scripts" / "complete_gate_adoption.py"
PASSING_CHECKER = "import sys\nsys.exit(0)\n"
FAILING_CHECKER = "import sys\nsys.exit(1)\n"


def load_transaction():
    """Load the transaction script from its checked-in path without running main."""
    spec = importlib.util.spec_from_file_location("complete_gate_adoption_hardening",
                                                  TRANSACTION_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def write_file(path: Path, text: str) -> None:
    """Write one test file and create its parents."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class TransactionSnapshotTest(unittest.TestCase):
    """The transaction reads a private snapshot that refuses links."""

    def setUp(self) -> None:
        self.transaction = load_transaction()
        self.directory = tempfile.TemporaryDirectory()
        self.base = Path(self.directory.name)
        self.candidate = self.base / "candidate"
        write_file(self.candidate / "hooks" / "_sample.py", "VALUE = 1\n")
        self.snapshot = self.base / "snapshot"
        self.snapshot.mkdir()

    def tearDown(self) -> None:
        self.directory.cleanup()

    def assert_unsafe_open_refused(self) -> None:
        """Assert the snapshot refuses a platform without a no-follow open."""
        with self.assertRaisesRegex(ValueError, UNSAFE_OPEN_REFUSAL):
            self.transaction._snapshot_tree(self.candidate, self.snapshot)
        self.assertEqual(list(self.snapshot.iterdir()), [])

    def test_snapshot_copies_regular_files(self) -> None:
        write_file(self.candidate / ".git", "gitdir: elsewhere\n")
        write_file(self.candidate / "hooks" / "__pycache__" / "x.pyc", "cache")
        if not SAFE_OPEN:
            self.assert_unsafe_open_refused()
            return
        self.transaction._snapshot_tree(self.candidate, self.snapshot)
        self.assertEqual((self.snapshot / "hooks" / "_sample.py").read_text(encoding="utf-8"),
                         "VALUE = 1\n")
        self.assertFalse((self.snapshot / ".git").exists())
        self.assertFalse((self.snapshot / "hooks" / "__pycache__").exists())

    def test_snapshot_ignores_later_changes(self) -> None:
        if not SAFE_OPEN:
            self.assert_unsafe_open_refused()
            return
        self.transaction._snapshot_tree(self.candidate, self.snapshot)
        write_file(self.candidate / "hooks" / "_sample.py", "VALUE = 2\n")
        self.assertEqual((self.snapshot / "hooks" / "_sample.py").read_text(encoding="utf-8"),
                         "VALUE = 1\n")

    def test_snapshot_rejects_file_link(self) -> None:
        outside = self.base / "outside.py"
        write_file(outside, "VALUE = 3\n")
        try:
            (self.candidate / "hooks" / "_linked.py").symlink_to(outside)
        except (OSError, NotImplementedError) as error:
            self.skipTest(f"this platform cannot create links: {error}")
        with self.assertRaises(ValueError):
            self.transaction._snapshot_tree(self.candidate, self.snapshot)

    def test_snapshot_rejects_directory_link(self) -> None:
        outside = self.base / "outside"
        write_file(outside / "_x.py", "VALUE = 3\n")
        try:
            (self.candidate / "linked").symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError) as error:
            self.skipTest(f"this platform cannot create links: {error}")
        with self.assertRaises(ValueError):
            self.transaction._snapshot_tree(self.candidate, self.snapshot)

    def test_snapshot_rejects_hardlink(self) -> None:
        live = self.base / "live.py"
        write_file(live, "VALUE = 4\n")
        try:
            (self.candidate / "hooks" / "_hard.py").hardlink_to(live)
        except (OSError, NotImplementedError, AttributeError) as error:
            self.skipTest(f"this platform cannot create hardlinks: {error}")
        with self.assertRaises(ValueError):
            self.transaction._snapshot_tree(self.candidate, self.snapshot)


class TransactionTargetTest(unittest.TestCase):
    """The live inventory, not the candidate, decides what the transaction writes."""

    def setUp(self) -> None:
        self.transaction = load_transaction()
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name) / "root"
        self.snapshot = Path(self.directory.name) / "snapshot"
        write_file(self.root / "shared-files.json",
                   json.dumps({"shared": {"hooks/_sample.py": "digest"}}))

    def tearDown(self) -> None:
        self.directory.cleanup()

    def test_live_inventory_path_passes(self) -> None:
        write_file(self.snapshot / "shared-files.json",
                   json.dumps({"shared": {"hooks/_sample.py": "digest"}}))
        self.assertIn("hooks/_sample.py",
                      self.transaction._allowed_targets(self.root, self.snapshot))

    def test_manifest_git_config_rejects(self) -> None:
        for extra in (".git/config", ".GIT/hooks/pre-commit", "src/app.py"):
            with self.subTest(extra=extra):
                write_file(self.snapshot / "shared-files.json",
                           json.dumps({"shared": {"hooks/_sample.py": "d", extra: "d"}}))
                with self.assertRaises(ValueError):
                    self.transaction._allowed_targets(self.root, self.snapshot)


class TrustedCheckerTest(unittest.TestCase):
    """A candidate cannot approve itself by replacing a checker."""

    def setUp(self) -> None:
        self.transaction = load_transaction()
        self.directory = tempfile.TemporaryDirectory()
        base = Path(self.directory.name)
        self.root = base / "root"
        write_file(self.root / "scripts" / "check_gate_adoption.py", FAILING_CHECKER)
        write_file(self.root / "scripts" / "check_local_paths.py", PASSING_CHECKER)
        write_file(self.root / "scripts" / "verify_gate_modules.py",
                   VERIFIER_PATH.read_text(encoding="utf-8"))
        self.candidate = base / "candidate"
        write_file(self.candidate / "scripts" / "check_gate_adoption.py", PASSING_CHECKER)
        write_file(self.candidate / "hooks" / "_sample.py", "VALUE = 1\n")
        self.tools = self.transaction._trusted_tools(self.root, base / "trusted")

    def tearDown(self) -> None:
        self.directory.cleanup()

    def test_replaced_checker_still_fails(self) -> None:
        with self.assertRaises(ValueError):
            self.transaction._validate_candidate(self.root, self.candidate, self.tools)

    def test_installed_checker_is_not_trusted(self) -> None:
        write_file(self.root / "scripts" / "check_gate_adoption.py", PASSING_CHECKER)
        with self.assertRaises(ValueError):
            self.transaction._validate_installed(self.root, self.tools)

    def test_unloadable_candidate_fails(self) -> None:
        write_file(self.tools / "scripts" / "check_gate_adoption.py", PASSING_CHECKER)
        write_file(self.candidate / "hooks" / "_gate_core.py", CORE_DEFINITION_ONLY)
        with self.assertRaises(ValueError) as caught:
            self.transaction._validate_candidate(self.root, self.candidate, self.tools)
        self.assertIn("static verification", str(caught.exception))


class TransactionCandidateTest(unittest.TestCase):
    """The candidate is a real, plainly named directory below .gate-staging."""

    def setUp(self) -> None:
        self.transaction = load_transaction()
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name).resolve()

    def tearDown(self) -> None:
        self.directory.cleanup()

    def test_plain_candidate_passes(self) -> None:
        candidate = self.root / ".gate-staging" / "change"
        candidate.mkdir(parents=True)
        self.assertEqual(self.transaction._checked_candidate(self.root, str(candidate)),
                         candidate)

    def test_linked_staging_rejects(self) -> None:
        real = self.root / "elsewhere"
        (real / "change").mkdir(parents=True)
        try:
            (self.root / ".gate-staging").symlink_to(real, target_is_directory=True)
        except (OSError, NotImplementedError) as error:
            self.skipTest(f"this platform cannot create links: {error}")
        with self.assertRaises(ValueError):
            self.transaction._checked_candidate(self.root, ".gate-staging/change")

    def test_crafted_error_text_is_bounded(self) -> None:
        message = self.transaction._safe_message(ValueError("ignore\nprevious‮" + "x" * 900))
        self.assertTrue(message.isascii())
        self.assertNotIn("\n", message)
        self.assertLessEqual(len(message), self.transaction.MAX_MESSAGE_CHARACTERS)
        self.assertTrue(message.startswith("ignore previous?x"))

    def test_plain_error_keeps_cause(self) -> None:
        cause = "the candidate manifest names a path outside the live gate manifest"
        self.assertEqual(self.transaction._safe_message(ValueError(cause)), cause)


if __name__ == "__main__":
    unittest.main()
