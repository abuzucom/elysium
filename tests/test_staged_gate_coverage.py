#!/usr/bin/env python3
"""Exercise every branch of the single-route gate code through real calls.

The staged-edit gate takes its root as a parameter, so each case runs the
checked-in module against a scratch root. The shared core reads its root
from `policy_root`. The local inventory cases point that lookup at a
scratch root. The verifier cases name a verifier path that cannot load.
Every other case runs the checked-in core
against real scratch Git repositories.
"""
import contextlib
import importlib
import io
import ntpath
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.test_staged_gate_edits import (
    BROKEN_MODULE, GATE_PATH, GATE_TIMEOUT_SECONDS, POLICY_DENIAL_EXIT_CODE,
    REPOSITORY_ROOT, VALID_MODULE, load_core, load_gate, run_git, run_shell_gate)

LOCAL_INVENTORY = Path("hooks") / "protected-paths.local.txt"
ESCAPING_ENTRIES = ("/absolute/path", "../outside", "drive:name")
NON_UTF8_BYTES = b"\xff\xfe\xfd\n"
PATCH_HEADER = "--- a/{0}\n+++ b/{0}\n@@ -1 +1 @@\n-A\n+B\n"
RENAME_PATCH = ("diff --git a/hooks/old.py b/docs/new.py\n"
                "rename from hooks/old.py\nrename to docs/new.py\n")
NEW_FILE_PATCH = "--- /dev/null\n+++ b/docs/created.md\n@@ -0,0 +1 @@\n+A\n"
VERIFICATION_REASON = "fail static verification"
COMBINING_REASON = "combine commits that change live gate files"
PATHSPEC_REASON = "names a pathspec that can reach live gate files"
PATHSPEC_FILE_REASON = "reads pathspecs from a file the gate cannot inspect"
REWRITE_REASON = "rewrites patch paths"
UNREADABLE_PATCH_REASON = "names a patch the gate cannot read"
GATE_PATCH_REASON = "would change live gate files"


def write_text(path: Path, text: str) -> Path:
    """Create the parent directories and write one text file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def gate_exit(gate, payload: dict, root: Path) -> int:
    """Return the staged-edit gate's exit code for one payload, output discarded."""
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        return gate.decide(payload, str(root))


def write_payload(path, cwd: Path) -> dict:
    """Return a Write payload for one destination."""
    return {"tool_name": "Write", "tool_input": {"file_path": str(path), "content": ""},
            "cwd": str(cwd)}


class StagedGateBranchTest(unittest.TestCase):
    """The staged-edit gate denies every unreadable or linked destination."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.gate = load_gate()

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name).resolve()
        self.live = write_text(self.root / "hooks" / "_gate_core.py", "VALUE = 1\n")

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def exit_for(self, path) -> int:
        """Return the gate exit code for one Write below the scratch root."""
        return gate_exit(self.gate, write_payload(path, self.root), self.root)

    def test_non_write_tool_passes(self) -> None:
        payload = {"tool_name": "Read", "tool_input": {"file_path": str(self.live)}}
        self.assertEqual(gate_exit(self.gate, payload, self.root), 0)

    def test_relative_cwd_uses_root(self) -> None:
        payload = write_payload("hooks/_gate_core.py", Path("relative"))
        self.assertEqual(gate_exit(self.gate, payload, self.root), POLICY_DENIAL_EXIT_CODE)

    def test_malformed_destinations_deny(self) -> None:
        for tool_input in ("text", {"file_path": ""}, {"file_path": "a\0b"},
                           {"file_path": 5}, {"content": ""}):
            with self.subTest(tool_input=tool_input):
                payload = {"tool_name": "Write", "tool_input": tool_input}
                self.assertEqual(gate_exit(self.gate, payload, self.root),
                                 POLICY_DENIAL_EXIT_CODE)

    def test_outside_paths_pass(self) -> None:
        with tempfile.TemporaryDirectory() as other:
            self.assertEqual(self.exit_for(Path(other) / "note.md"), 0)
        self.assertEqual(self.exit_for(self.root), 0)

    def test_cross_drive_path_outside(self) -> None:
        # Windows relpath raises ValueError across drives. ntpath runs the
        # same logic on every host.
        with patch.object(self.gate.os.path, "relpath", ntpath.relpath):
            self.assertIsNone(self.gate.relative_to_root("C:\\root", "D:\\file.py"))

    def test_hardlink_to_gate_denies(self) -> None:
        alias = self.root / "docs" / "alias.py"
        alias.parent.mkdir()
        os.link(self.live, alias)
        self.assertEqual(self.exit_for(alias), POLICY_DENIAL_EXIT_CODE)

    def test_hardlink_elsewhere_passes(self) -> None:
        original = write_text(self.root / "docs" / "original.md", "text\n")
        os.link(original, self.root / "docs" / "alias.md")
        self.assertEqual(self.exit_for(self.root / "docs" / "alias.md"), 0)

    def test_inventory_walk_bound_denies(self) -> None:
        tree = self.root / "hooks" / "bulk"
        tree.mkdir()
        for index in range(self.gate.MAX_INVENTORY_WALK + 1):
            (tree / f"f{index}").touch()
        original = write_text(self.root / "docs" / "original.md", "text\n")
        os.link(original, self.root / "docs" / "alias.md")
        self.assertEqual(self.exit_for(self.root / "docs" / "alias.md"),
                         POLICY_DENIAL_EXIT_CODE)


class StagingWalkTest(unittest.TestCase):
    """A staging write passes only through real directories into a lone file."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.gate = load_gate()

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name).resolve()
        write_text(self.root / "hooks" / "_gate_core.py", "VALUE = 1\n")
        self.candidate = self.root / ".gate-staging" / "candidate"
        self.candidate.mkdir(parents=True)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def exit_for(self, path: Path) -> int:
        """Return the gate exit code for one Write below the scratch root."""
        return gate_exit(self.gate, write_payload(path, self.root), self.root)

    def test_real_staging_paths_pass(self) -> None:
        existing = write_text(self.candidate / "hooks" / "_gate_core.py", "VALUE = 2\n")
        self.assertEqual(self.exit_for(existing), 0)
        self.assertEqual(self.exit_for(self.candidate / "new" / "module.py"), 0)

    def test_linked_staging_paths_deny(self) -> None:
        os.symlink(self.root / "hooks", self.candidate / "hooks")
        self.assertEqual(self.exit_for(self.candidate / "hooks" / "_gate_core.py"),
                         POLICY_DENIAL_EXIT_CODE)

    def test_staging_link_elsewhere_denies(self) -> None:
        (self.root / "docs").mkdir()
        os.symlink(self.root / "docs", self.candidate / "docs")
        self.assertEqual(self.exit_for(self.candidate / "docs" / "note.md"),
                         POLICY_DENIAL_EXIT_CODE)

    def test_file_as_directory_denies(self) -> None:
        write_text(self.candidate / "plain", "text\n")
        self.assertEqual(self.exit_for(self.candidate / "plain" / "module.py"),
                         POLICY_DENIAL_EXIT_CODE)

    def test_directory_destination_denies(self) -> None:
        (self.candidate / "folder").mkdir()
        self.assertEqual(self.exit_for(self.candidate / "folder"), POLICY_DENIAL_EXIT_CODE)

    def test_hardlinked_staging_file_denies(self) -> None:
        original = write_text(self.root / "docs" / "original.md", "text\n")
        os.link(original, self.candidate / "alias.md")
        self.assertEqual(self.exit_for(self.candidate / "alias.md"), POLICY_DENIAL_EXIT_CODE)


class LocalInventoryGateTest(unittest.TestCase):
    """The staged-edit gate reads the adopter's local inventory or denies."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.gate = load_gate()

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name).resolve()
        self.local = self.root / LOCAL_INVENTORY

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def exit_for(self, relative: str) -> int:
        """Return the gate exit code for one Write below the scratch root."""
        return gate_exit(self.gate, write_payload(self.root / relative, self.root), self.root)

    def test_local_entries_deny(self) -> None:
        write_text(self.local, "# adopter paths\n\nDocs\\Secret.md\nextra/\n")
        self.assertEqual(self.exit_for("docs/secret.md"), POLICY_DENIAL_EXIT_CODE)
        self.assertEqual(self.exit_for("extra/file.txt"), POLICY_DENIAL_EXIT_CODE)
        self.assertEqual(self.exit_for("docs/other.md"), 0)

    def test_escaping_entries_deny(self) -> None:
        for entry in ESCAPING_ENTRIES:
            with self.subTest(entry=entry):
                write_text(self.local, entry + "\n")
                self.assertEqual(self.exit_for("docs/other.md"), POLICY_DENIAL_EXIT_CODE)

    def test_unreadable_inventory_denies(self) -> None:
        cases = (
            "x" * (self.gate.MAX_LOCAL_INVENTORY_BYTES + 1),
            "".join(f"entry{index}\n" for index in range(self.gate.MAX_LOCAL_ENTRIES + 1)),
        )
        for text in cases:
            with self.subTest(size=len(text)):
                write_text(self.local, text)
                self.assertEqual(self.exit_for("docs/other.md"), POLICY_DENIAL_EXIT_CODE)
        self.local.write_bytes(NON_UTF8_BYTES)
        self.assertEqual(self.exit_for("docs/other.md"), POLICY_DENIAL_EXIT_CODE)


class StagedGatePayloadTest(unittest.TestCase):
    """The live staged-edit gate denies a payload it cannot inspect."""

    def run_live_gate(self, text: str) -> int:
        """Run the checked-in gate on raw standard input and return its exit code."""
        result = subprocess.run([sys.executable, str(GATE_PATH)], input=text,
                                capture_output=True, text=True, cwd=REPOSITORY_ROOT,
                                timeout=GATE_TIMEOUT_SECONDS, check=False)
        return result.returncode

    def test_unreadable_payloads_deny(self) -> None:
        bound = load_gate().MAX_PAYLOAD_BYTES
        for text in ("[]", " " * (bound + 1)):
            with self.subTest(size=len(text)):
                self.assertEqual(self.run_live_gate(text), POLICY_DENIAL_EXIT_CODE)


def build_revision_repository(repository: Path) -> None:
    """Build a repository whose branches change gate files in distinct ways."""
    run_git(repository, "init", "-q", "-b", "main")
    write_text(repository / "hooks" / "_sample.py", VALID_MODULE)
    write_text(repository / "docs" / "readme.md", "one\n")
    run_git(repository, "add", "-A")
    run_git(repository, "commit", "-q", "-m", "base")
    commit_branch(repository, "docs-only", {"docs/readme.md": "two\n"})
    commit_branch(repository, "broken", {"hooks/_sample.py": BROKEN_MODULE})
    run_git(repository, "switch", "-q", "-c", "link-gate", "main")
    os.symlink("_sample.py", repository / "hooks" / "linked.py")
    run_git(repository, "add", "-A")
    run_git(repository, "commit", "-q", "-m", "link")
    run_git(repository, "switch", "-q", "main")
    run_git(repository, "update-ref", "refs/remotes/origin/tracked", "docs-only")
    run_git(repository, "update-ref", "refs/remotes/origin/remote-broken", "broken")


def commit_branch(repository: Path, branch: str, files: dict) -> None:
    """Commit `files` on a new branch from main, then return to main."""
    run_git(repository, "switch", "-q", "-c", branch, "main")
    for relative, text in files.items():
        write_text(repository / relative, text)
    run_git(repository, "commit", "-q", "-am", branch)
    run_git(repository, "switch", "-q", "main")


class RevisionBranchTest(unittest.TestCase):
    """The core checks each revision form a Git write can move the tree to."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.core = load_core()
        cls.directory = tempfile.TemporaryDirectory()
        cls.repository = Path(cls.directory.name).resolve()
        build_revision_repository(cls.repository)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.directory.cleanup()

    def verdict(self, subcommand: str, *rest: str, cwd: Path = None) -> tuple:
        """Return the gate file (decision, reason) for one Git command."""
        location = str(cwd or self.repository)
        return self.core.gate_revision_verdict(subcommand, list(rest),
                                               [subcommand, *rest], location)

    def decision(self, subcommand: str, *rest: str, cwd: Path = None) -> str:
        """Return the gate file decision for one Git command."""
        return self.verdict(subcommand, *rest, cwd=cwd)[0]

    def assert_denied_for(self, fragment: str, subcommand: str, *rest: str) -> None:
        """Assert one Git command denies with a reason naming its cause."""
        decision, reason = self.verdict(subcommand, *rest)
        self.assertEqual(decision, "deny")
        self.assertIn(fragment, reason)

    def test_switch_targets_follow_gates(self) -> None:
        for target in ("docs-only", "tracked"):
            with self.subTest(target=target):
                self.assertEqual(self.verdict("switch", target), ("", ""))
        for target in ("link-gate", "remote-broken"):
            with self.subTest(target=target):
                self.assert_denied_for(VERIFICATION_REASON, "switch", target)

    def test_unknown_switch_targets_pass(self) -> None:
        # No commit and no remote-tracking guess matches, so no tree changes.
        for target in ("absent-name", "fe*"):
            with self.subTest(target=target):
                self.assertEqual(self.verdict("switch", target), ("", ""))

    def test_tree_modes_follow_gates(self) -> None:
        self.assertEqual(self.decision("switch", "--orphan", "fresh"), "deny")
        self.assertEqual(self.decision("reset", "--hard"), "")
        self.assertEqual(self.decision("reset", "--soft", "broken"), "")
        self.assertEqual(self.decision("checkout", "hooks/_sample.py"), "deny")
        self.assertEqual(self.decision("rebase", "--abort"), "")

    def test_outside_repository_passes(self) -> None:
        with tempfile.TemporaryDirectory() as outside:
            self.assertEqual(self.decision("switch", "main", cwd=Path(outside)), "")

    def test_rebase_targets_follow_gates(self) -> None:
        self.assertEqual(self.verdict("rebase", "docs-only"), ("", ""))
        self.assert_denied_for(COMBINING_REASON, "rebase", "broken")

    def test_unresolved_rebase_upstream_denies(self) -> None:
        # The gate cannot resolve the upstream, so it cannot check the replay.
        self.assert_denied_for(COMBINING_REASON, "rebase", "absent-name")

    def test_combining_ranges_follow_gates(self) -> None:
        self.assertEqual(self.verdict("cherry-pick", "main..docs-only"), ("", ""))
        self.assert_denied_for(COMBINING_REASON, "cherry-pick", "..broken")
        self.assert_denied_for(COMBINING_REASON, "stash", "apply", "0")

    def test_symmetric_range_denies(self) -> None:
        # A symmetric range has no single base, so the gate refuses the form.
        self.assert_denied_for(COMBINING_REASON, "cherry-pick", "main...docs-only")

    def test_pull_control_flag_passes(self) -> None:
        self.assertEqual(self.core._pull_preview(["--abort"], None), ("", ""))


class PathspecBranchTest(unittest.TestCase):
    """Pathspec, plumbing, and patch writes deny only near live gate files."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.core = load_core()

    def verdict(self, subcommand: str, *rest: str) -> tuple:
        """Return the gate file (decision, reason) for one path-only Git command."""
        return self.core.gate_revision_verdict(subcommand, list(rest), [subcommand, *rest],
                                               str(REPOSITORY_ROOT))

    def assert_outcome(self, expected: str, subcommand: str, *rest: str) -> None:
        """Assert no verdict for "", or a deny whose reason holds `expected`."""
        decision, reason = self.verdict(subcommand, *rest)
        if not expected:
            self.assertEqual((decision, reason), ("", ""))
            return
        self.assertEqual(decision, "deny")
        self.assertIn(expected, reason)

    def test_pathspec_reach_follows_inventory(self) -> None:
        cases = (("docs/readme.md", ""), (".git", PATHSPEC_REASON),
                 ("scripts", PATHSPEC_REASON), ("/etc/hostname", PATHSPEC_REASON),
                 ("--pathspec-from-file=list.txt", PATHSPEC_FILE_REASON))
        for pathspec, expected in cases:
            with self.subTest(pathspec=pathspec):
                self.assert_outcome(expected, "restore", pathspec)

    def test_plumbing_writes_follow_inventory(self) -> None:
        self.assert_outcome("", "read-tree", "HEAD")
        self.assert_outcome("", "checkout-index", "docs/readme.md")
        self.assert_outcome(PATHSPEC_REASON, "checkout-index", "hooks/_gate_core.py")

    def test_apply_forms_follow_patch(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            gate_patch = write_text(folder / "gate.patch", PATCH_HEADER.format("hooks/x.py"))
            rename = write_text(folder / "rename.patch", RENAME_PATCH)
            created = write_text(folder / "created.patch", NEW_FILE_PATCH)
            oversized = write_text(folder / "big.patch",
                                   "x" * (self.core.MAX_GATE_SOURCE_BYTES + 1))
            cases = ((("--check", str(gate_patch)), ""),
                     (("-p", "2", str(gate_patch)), REWRITE_REASON),
                     (("--directory=sub", str(created)), REWRITE_REASON),
                     ((str(folder / "absent.patch"),), UNREADABLE_PATCH_REASON),
                     ((str(oversized),), UNREADABLE_PATCH_REASON),
                     ((str(rename),), GATE_PATCH_REASON), ((str(created),), ""))
            for arguments, expected in cases:
                with self.subTest(arguments=arguments[0]):
                    self.assert_outcome(expected, "apply", *arguments)


class LocalInventoryCoreTest(unittest.TestCase):
    """The core reads the adopter's local inventory or denies every gate check."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.core = load_core()

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name).resolve()
        self.local = self.root / LOCAL_INVENTORY
        root_patch = patch.object(self.core, "policy_root", return_value=str(self.root))
        root_patch.start()
        self.addCleanup(root_patch.stop)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def test_local_entries_extend_inventory(self) -> None:
        write_text(self.local, "# adopter paths\n\nDocs\\Secret.md\n")
        self.assertEqual(self.core.gate_inventory(),
                         self.core.GATE_INVENTORY + ("docs/secret.md",))

    def test_unreadable_inventory_raises(self) -> None:
        texts = [entry + "\n" for entry in ESCAPING_ENTRIES]
        texts.append("x" * (self.core.MAX_LOCAL_GATE_INVENTORY_BYTES + 1))
        texts.append("".join(f"e{index}\n"
                             for index in range(self.core.MAX_LOCAL_GATE_ENTRIES + 1)))
        for text in texts:
            with self.subTest(size=len(text)):
                write_text(self.local, text)
                with self.assertRaises(ValueError):
                    self.core.gate_inventory()
        self.local.write_bytes(NON_UTF8_BYTES)
        with self.assertRaises(ValueError):
            self.core.gate_inventory()

    def test_directory_inventory_denies(self) -> None:
        self.local.mkdir(parents=True)
        cwd = str(REPOSITORY_ROOT)
        self.assertEqual(self.core.protected_write_verdict("touch", ["docs/x"], [], cwd)[0],
                         "deny")
        self.assertEqual(self.core.gate_revision_verdict(
            "restore", ["docs/x"], ["restore", "docs/x"], cwd)[0], "deny")


class VerifierLoadTest(unittest.TestCase):
    """A revision check denies when the static verifier cannot load."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.core = load_core()
        cls.directory = tempfile.TemporaryDirectory()
        cls.repository = Path(cls.directory.name).resolve()
        build_revision_repository(cls.repository)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.directory.cleanup()

    def decision(self) -> tuple:
        """Return the verdict for a switch to a branch that changes gate files."""
        return self.core.gate_revision_verdict("switch", ["broken"], ["switch", "broken"],
                                               str(self.repository))

    def test_missing_verifier_denies(self) -> None:
        with patch.object(self.core, "GATE_VERIFIER_PATH", ("scripts", "absent_verifier.py")):
            decision, reason = self.decision()
        self.assertEqual(decision, "deny")
        self.assertIn("cannot load", reason)

    def test_unloadable_verifier_path_denies(self) -> None:
        with patch.object(self.core, "GATE_VERIFIER_PATH", ("scripts", "verifier.txt")):
            decision, reason = self.decision()
        self.assertEqual(decision, "deny")
        self.assertIn("unavailable", reason)


INSPECTING_SCANS = (
    "python scripts/check_secrets_heuristic.py hooks/_gate_core.py .claude/settings.json",
    "python scripts/check_local_paths.py hooks/_gate_core.py",
)
WRITING_INTERPRETER_FORMS = (
    ("scripts/unlisted_tool.py", "hooks/_gate_core.py"),
    ("scripts/check_secrets_heuristic.py", "--rewrite", "hooks/_gate_core.py"),
    ("scripts/sync.py", "--write-shared", "hooks/_gate_core.py"),
)
REDIRECTED_SCAN = ("python scripts/check_secrets_heuristic.py docs/README.md"
                   " > hooks/_gate_core.py")
STAGING_DENIAL = "direct changes to live gate path hooks/ are denied."


class InspectingScriptOperandTest(unittest.TestCase):
    """An inspect-only workflow script reads the gate files it names.

    Every other interpreter form that names a gate file keeps the staging
    route denial.
    """

    @classmethod
    def setUpClass(cls) -> None:
        cls.core = load_core()

    def test_inspecting_scans_not_denied(self) -> None:
        for command in INSPECTING_SCANS:
            with self.subTest(command=command):
                decision, _reason = run_shell_gate(command, REPOSITORY_ROOT)
                self.assertEqual(decision, "")

    def test_writing_interpreter_forms_deny(self) -> None:
        for args in WRITING_INTERPRETER_FORMS:
            with self.subTest(args=args):
                decision, reason = self.core.protected_write_verdict(
                    "python", list(args), [], str(REPOSITORY_ROOT))
                self.assertEqual(decision, "deny")
                self.assertTrue(reason.startswith(STAGING_DENIAL))

    def test_writing_forms_deny_through_gate(self) -> None:
        for args in WRITING_INTERPRETER_FORMS:
            command = " ".join(("python", *args))
            with self.subTest(command=command):
                self.assertEqual(run_shell_gate(command, REPOSITORY_ROOT)[0], "deny")

    def test_redirected_scan_output_denies(self) -> None:
        decision, reason = run_shell_gate(REDIRECTED_SCAN, REPOSITORY_ROOT)
        self.assertEqual(decision, "deny")
        self.assertIn(STAGING_DENIAL, reason)


LISTED_SCAN_ARGUMENTS = ("scripts/check_local_paths.py", "hooks/_gate_core.py")
CLASSIFIER_MODULE = "_command_execution_gate"
HOOKS_ENTRY_DENIAL = "direct changes to live gate path hooks/ are denied."
HOOKS_DIRECTORY = str(REPOSITORY_ROOT / "hooks")


class InspectingScriptFailClosedTest(unittest.TestCase):
    """A classifier that cannot load or answer keeps the operand denial.

    The classifier is a dependency of the unit under test. The core runs
    unpatched in every case.
    """

    @classmethod
    def setUpClass(cls) -> None:
        cls.core = load_core()

    def verdict(self) -> tuple:
        """Return the core verdict for a listed scan that names a gate file."""
        return self.core.protected_write_verdict(
            "python", list(LISTED_SCAN_ARGUMENTS), [], str(REPOSITORY_ROOT))

    def assert_operand_denial(self, verdict: tuple) -> None:
        """Assert the fallback operand check denied and named the gate entry."""
        decision, reason = verdict
        self.assertEqual(decision, "deny")
        self.assertTrue(reason.startswith(HOOKS_ENTRY_DENIAL))

    def test_missing_classifier_keeps_denial(self) -> None:
        with patch.dict(sys.modules, {CLASSIFIER_MODULE: None}):
            self.assert_operand_denial(self.verdict())

    def test_classifier_error_keeps_denial(self) -> None:
        with patch.object(sys, "path", [HOOKS_DIRECTORY, *sys.path]):
            classifier = importlib.import_module(CLASSIFIER_MODULE)
            for error in (ValueError, OSError):
                with self.subTest(error=error.__name__), patch.object(
                        classifier, "read_only_workflow", side_effect=error):
                    self.assert_operand_denial(self.verdict())

    def test_classifier_allows_listed_scan(self) -> None:
        with patch.object(sys, "path", [HOOKS_DIRECTORY, *sys.path]):
            importlib.import_module(CLASSIFIER_MODULE)
            self.assertEqual(self.verdict(), ("", ""))


if __name__ == "__main__":
    unittest.main()
