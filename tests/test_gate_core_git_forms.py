#!/usr/bin/env python3
"""Exercise the Git gate forms of the shared core through real calls.

Each case calls the checked-in core with a scratch repository or a scratch
patch. The revision cases build one repository whose branches change gate
files in distinct ways. The local inventory case points `policy_root` at a
scratch root, as tests/test_staged_gate_coverage.py does.
"""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.test_staged_gate_edits import BROKEN_MODULE, VALID_MODULE, load_core, run_git

ONLY_WAY = "The only allowed way"
GATE_MODULE = "hooks/_sample.py"
NOTES_FILE = "docs/readme.md"
GATE_PATCH = "--- a/hooks/x.py\n+++ b/hooks/x.py\n@@ -1 +1 @@\n-A\n+B\n"
QUOTED_PATCH = ('diff --git "a/hooks/x.py" "b/hooks/x.py"\n--- "a/hooks/x.py"\n'
                '+++ "b/hooks/x.py"\n@@ -1 +1 @@\n-A\n+B\n')
NOTES_PATCH = "--- a/docs/readme.md\n+++ b/docs/readme.md\n@@ -1 +1 @@\n-one\n+two\n"
PATCH_CHANGES_GATE = "would change live gate files"
PATCH_PATHS_REWRITTEN = "rewrites patch paths"
PATCH_FROM_STDIN = "reads a patch from standard input"
UPDATING_READ_TREE = "-u writes the live tree"
EVERY_INDEXED_FILE = "writes every indexed file"
GATE_PATHSPEC = "names a pathspec that can reach live gate files"
PATHSPEC_FILE = "reads pathspecs from a file"
COMBINED_GATE_CHANGE = "would combine commits that change live gate files"
FAILED_VERIFICATION = "fail static verification"
MERGING_CHECKOUT = "with --merge or --conflict merges local changes"
ORPHAN_SWITCH = "--orphan empties the live tree"
GATE_PREFIX_WRITE = "direct changes to live gate path hooks/ are denied."
LOCAL_INVENTORY = "hooks/protected-paths.local.txt"
NON_UTF8_BYTES = b"\xff\xfe\xfd\n"
NO_VERDICT = ("", "")


def write_text(path: Path, text: str) -> Path:
    """Create the parent directories and write one text file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def commit_branch(repository: Path, branch: str, files: dict) -> None:
    """Commit `files` on a new branch from main, then return to main."""
    run_git(repository, "switch", "-q", "-c", branch, "main")
    for relative, text in files.items():
        write_text(repository / relative, text)
    run_git(repository, "commit", "-q", "-am", branch)
    run_git(repository, "switch", "-q", "main")


def build_form_repository(repository: Path) -> None:
    """Build branches with a notes change, a broken gate, and a valid gate change.

    The stash list holds one entry that changes the gate module.
    """
    run_git(repository, "init", "-q", "-b", "main")
    write_text(repository / GATE_MODULE, VALID_MODULE)
    write_text(repository / NOTES_FILE, "one\n")
    run_git(repository, "add", "-A")
    run_git(repository, "commit", "-q", "-m", "base")
    commit_branch(repository, "notes-change", {NOTES_FILE: "two\n"})
    commit_branch(repository, "broken", {GATE_MODULE: BROKEN_MODULE})
    commit_branch(repository, "gate-valid", {GATE_MODULE: VALID_MODULE + "\nOTHER = 2\n"})
    write_text(repository / GATE_MODULE, VALID_MODULE + "\nSTASHED = 3\n")
    run_git(repository, "stash", "push", "-q", "-m", "gate change")


class GateFormCase(unittest.TestCase):
    """Shared assertions for one core verdict."""

    def assert_denied(self, verdict: tuple, reason: str) -> None:
        """Assert a deny whose reason holds `reason`."""
        self.assertEqual(verdict[0], "deny", verdict[1])
        self.assertIn(reason, verdict[1])

    def assert_staging_denied(self, verdict: tuple, reason: str) -> None:
        """Assert a deny that names `reason` and the staging route."""
        self.assert_denied(verdict, reason)
        self.assertIn(ONLY_WAY, verdict[1])


class ApplyFormTest(GateFormCase):
    """git apply passes report modes and denies every gate patch form."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.core = load_core()
        cls.directory = tempfile.TemporaryDirectory()
        base = Path(cls.directory.name).resolve()
        cls.repository = base / "repository"
        cls.repository.mkdir()
        cls.gate_patch = str(write_text(base / "gate.patch", GATE_PATCH))
        cls.quoted_patch = str(write_text(base / "quoted.patch", QUOTED_PATCH))
        cls.notes_patch = str(write_text(base / "notes.patch", NOTES_PATCH))

    @classmethod
    def tearDownClass(cls) -> None:
        cls.directory.cleanup()

    def verdict(self, *rest: str) -> tuple:
        """Return the core verdict for one git apply argument list."""
        return self.core.gate_revision_verdict("apply", list(rest), ["apply", *rest],
                                               str(self.repository))

    def test_apply_report_modes_pass(self) -> None:
        for option in ("--check", "--stat", "--numstat", "--summary"):
            with self.subTest(option=option):
                self.assertEqual(self.verdict(option, self.gate_patch), NO_VERDICT)

    def test_apply_gate_patch_forms_deny(self) -> None:
        cases = (("--check", "--apply", self.gate_patch), (self.gate_patch,),
                 (self.quoted_patch,))
        for arguments in cases:
            with self.subTest(arguments=arguments):
                self.assert_staging_denied(self.verdict(*arguments), PATCH_CHANGES_GATE)

    def test_apply_notes_patch_passes(self) -> None:
        self.assertEqual(self.verdict(self.notes_patch), NO_VERDICT)

    def test_apply_stdin_operand_denies(self) -> None:
        self.assert_staging_denied(self.verdict("-"), PATCH_FROM_STDIN)

    def test_apply_strip_options_deny(self) -> None:
        for arguments in (("-p2", self.notes_patch), ("-p", "2", self.notes_patch)):
            with self.subTest(arguments=arguments):
                self.assert_staging_denied(self.verdict(*arguments), PATCH_PATHS_REWRITTEN)

    def test_apply_directory_option_denies(self) -> None:
        for arguments in (("--directory", "sub", self.notes_patch),
                          ("--directory=sub", self.notes_patch)):
            with self.subTest(arguments=arguments):
                self.assert_staging_denied(self.verdict(*arguments), PATCH_PATHS_REWRITTEN)

    def test_apply_filter_options_deny(self) -> None:
        for option in ("--exclude=hooks/*", "--include=hooks/*"):
            with self.subTest(option=option):
                self.assert_staging_denied(self.verdict(option, self.gate_patch),
                                           PATCH_CHANGES_GATE)


class PlumbingFormTest(GateFormCase):
    """checkout-index and read-tree deny broad live tree writes."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.core = load_core()
        cls.directory = tempfile.TemporaryDirectory()
        cls.repository = Path(cls.directory.name).resolve()
        build_form_repository(cls.repository)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.directory.cleanup()

    def verdict(self, subcommand: str, *rest: str) -> tuple:
        """Return the core gate file verdict for one plumbing command."""
        return self.core.gate_revision_verdict(subcommand, list(rest), [subcommand, *rest],
                                               str(self.repository))

    def test_plumbing_tree_writers_deny(self) -> None:
        cases = ((("read-tree", "-u", "HEAD"), UPDATING_READ_TREE),
                 (("checkout-index", "--stdin"), EVERY_INDEXED_FILE),
                 (("checkout-index", "-a"), EVERY_INDEXED_FILE),
                 (("checkout-index", "--prefix=out/", "-a"), EVERY_INDEXED_FILE),
                 (("checkout-index", "--prefix=out/", GATE_MODULE), GATE_PATHSPEC),
                 (("checkout-index", "--stage=2", GATE_MODULE), GATE_PATHSPEC))
        for arguments, reason in cases:
            with self.subTest(arguments=arguments):
                self.assert_staging_denied(self.verdict(*arguments), reason)

    def test_plumbing_scoped_forms_pass(self) -> None:
        cases = (("checkout-index", "--prefix=out/", NOTES_FILE),
                 ("checkout-index", "--stage=2", NOTES_FILE),
                 ("read-tree", "--index-output=other.index", "HEAD"),
                 ("read-tree", "--prefix=sub/", "HEAD"))
        for arguments in cases:
            with self.subTest(arguments=arguments):
                self.assertEqual(self.verdict(*arguments), NO_VERDICT)

    def test_plumbing_gate_destinations_deny(self) -> None:
        # The shell write check reads option values that name a gate path.
        for args in (["checkout-index", "--prefix=hooks/", NOTES_FILE],
                     ["read-tree", "--index-output=hooks/x.index", "HEAD"]):
            with self.subTest(args=args):
                verdict = self.core.protected_write_verdict("git", args, [],
                                                            str(self.repository))
                self.assert_staging_denied(verdict, GATE_PREFIX_WRITE)


class RevisionFormTest(GateFormCase):
    """Revision-moving Git forms deny when they reach unverified gate files."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.core = load_core()
        cls.directory = tempfile.TemporaryDirectory()
        cls.repository = Path(cls.directory.name).resolve()
        build_form_repository(cls.repository)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.directory.cleanup()

    def verdict(self, subcommand: str, *rest: str) -> tuple:
        """Return the core gate file verdict for one Git command."""
        return self.core.gate_revision_verdict(subcommand, list(rest), [subcommand, *rest],
                                               str(self.repository))

    def preview(self, subcommand: str, *rest: str) -> tuple:
        """Return the core conflict preview verdict for one Git command."""
        return self.core.conflict_preview_verdict(subcommand, list(rest),
                                                  [subcommand, *rest], str(self.repository))

    def test_stash_applying_verbs_deny(self) -> None:
        for rest in (("pop",), ("apply",), ("branch", "from-stash"),
                     ("branch", "from-stash", "stash@{0}")):
            with self.subTest(rest=rest):
                self.assert_staging_denied(self.verdict("stash", *rest), COMBINED_GATE_CHANGE)

    def test_stash_push_forms_match(self) -> None:
        module = self.repository / GATE_MODULE
        original = module.read_text(encoding="utf-8")
        self.addCleanup(module.write_text, original, encoding="utf-8")
        module.write_text(original + "\nUNSTAGED = 4\n", encoding="utf-8")
        plain = self.verdict("stash", "push")
        self.assertEqual(self.verdict("stash", "push", "-m", "msg"), plain)
        self.assertEqual(plain, NO_VERDICT)

    def test_conflict_checkouts_deny(self) -> None:
        for subcommand, rest in (("switch", ("--conflict=diff3", "notes-change")),
                                 ("checkout", ("--conflict=merge", "broken"))):
            with self.subTest(subcommand=subcommand):
                self.assert_denied(self.preview(subcommand, *rest), MERGING_CHECKOUT)
        self.assert_staging_denied(self.verdict("checkout", "--conflict=merge", "broken"),
                                   FAILED_VERIFICATION)

    def test_pathspec_file_forms_deny(self) -> None:
        for subcommand in ("restore", "rm"):
            with self.subTest(subcommand=subcommand):
                self.assert_staging_denied(
                    self.verdict(subcommand, "--pathspec-from-file=list.txt"), PATHSPEC_FILE)

    def test_rebase_onto_gate_base(self) -> None:
        self.assert_staging_denied(self.verdict("rebase", "--onto", "broken", "notes-change"),
                                   COMBINED_GATE_CHANGE)
        self.assertEqual(self.verdict("rebase", "--onto", "notes-change", "main"), NO_VERDICT)

    def test_reset_tree_modes_follow_gates(self) -> None:
        for mode in ("--merge", "--keep"):
            with self.subTest(mode=mode):
                self.assert_staging_denied(self.verdict("reset", mode, "broken"),
                                           FAILED_VERIFICATION)
                self.assertEqual(self.verdict("reset", mode, "gate-valid"), NO_VERDICT)

    def test_previous_branch_follows_gates(self) -> None:
        run_git(self.repository, "switch", "-q", "broken")
        run_git(self.repository, "switch", "-q", "main")
        self.assert_staging_denied(self.verdict("checkout", "-"), FAILED_VERIFICATION)
        run_git(self.repository, "switch", "-q", "notes-change")
        run_git(self.repository, "switch", "-q", "main")
        self.assertEqual(self.verdict("checkout", "-"), NO_VERDICT)

    def test_single_commit_picks_deny(self) -> None:
        for subcommand in ("cherry-pick", "revert"):
            with self.subTest(subcommand=subcommand):
                self.assert_staging_denied(self.verdict(subcommand, "broken"),
                                           COMBINED_GATE_CHANGE)
                self.assertEqual(self.verdict(subcommand, "notes-change"), NO_VERDICT)

    def test_gate_path_moves_deny(self) -> None:
        cases = (("rm", "hooks/_gate_core.py"), ("mv", "hooks/_gate_core.py", "docs/x.py"),
                 ("restore", "--source", "broken", "hooks/_gate_core.py"),
                 ("restore", "--source=broken", "hooks/_gate_core.py"))
        for arguments in cases:
            with self.subTest(arguments=arguments):
                self.assert_staging_denied(self.verdict(*arguments), GATE_PATHSPEC)
        self.assertEqual(self.verdict("rm", NOTES_FILE), NO_VERDICT)

    def test_orphan_switch_denies(self) -> None:
        self.assert_staging_denied(self.verdict("switch", "--orphan", "fresh"), ORPHAN_SWITCH)

    def test_create_forms_match_plain(self) -> None:
        for target in ("broken", "notes-change", "gate-valid"):
            with self.subTest(target=target):
                plain_switch = self.verdict("switch", target)
                plain_checkout = self.verdict("checkout", target)
                self.assertEqual(self.verdict("switch", "-c", "created", target), plain_switch)
                self.assertEqual(self.verdict("checkout", "-B", "created", target),
                                 plain_checkout)
        self.assert_staging_denied(self.verdict("switch", "-c", "created", "broken"),
                                   FAILED_VERIFICATION)


class LocalInventoryVerdictTest(GateFormCase):
    """An unreadable local inventory makes every shell write check deny."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.core = load_core()

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.local = self.root / LOCAL_INVENTORY
        root_patch = patch.object(self.core, "policy_root", return_value=str(self.root))
        root_patch.start()
        self.addCleanup(root_patch.stop)

    def test_unreadable_inventory_denies_writes(self) -> None:
        cases = (NON_UTF8_BYTES,
                 b"x" * (self.core.MAX_LOCAL_GATE_INVENTORY_BYTES + 1))
        for content in cases:
            with self.subTest(size=len(content)):
                self.local.parent.mkdir(parents=True, exist_ok=True)
                self.local.write_bytes(content)
                verdict = self.core.protected_write_verdict("touch", ["docs/x"], [],
                                                            str(self.root))
                self.assert_staging_denied(verdict, LOCAL_INVENTORY)


if __name__ == "__main__":
    unittest.main()
