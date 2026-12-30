#!/usr/bin/env python3
"""Test the merge helper that moves the branch only by compare and swap."""
import difflib
import importlib.util
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPOSITORY_ROOT / "scripts" / "merge_checked.py"
BASE_BRANCH = "feat/base"
OTHER_BRANCH = "feat/other"
GIT_TIMEOUT_SECONDS = 60
SHORT_ID_LENGTH = 12
FAILURE_EXIT_CODE = 1
MERGE_SUBJECT = "chore: merge the clean branch"
ISOLATED_ENVIRONMENT = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "Test Author",
    "GIT_AUTHOR_EMAIL": "author@example.invalid",
    "GIT_COMMITTER_NAME": "Test Author",
    "GIT_COMMITTER_EMAIL": "author@example.invalid",
}
REFUSING_HOOK = "#!/bin/sh\necho refused by the fixture hook >&2\nexit 1\n"
# The hook passes only when the index it sees holds the merged file. It
# writes its marker path first, so the test can prove that the hook ran.
HOOK_MARKER = "pre-commit-ran.txt"
MERGE_AWARE_HOOK = ("#!/bin/sh\n"
                    f'echo ran > "$HOOK_MARKER_DIRECTORY/{HOOK_MARKER}"\n'
                    "git diff --cached --name-only HEAD | grep -qx added.txt\n")


def load_script():
    """Load the merge helper from its checked-in path."""
    spec = importlib.util.spec_from_file_location("merge_checked", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def run_git(root: Path, *args: str, check: bool = True) -> str:
    """Run one isolated Git command and return stdout."""
    result = subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env={**os.environ, **ISOLATED_ENVIRONMENT},
        timeout=GIT_TIMEOUT_SECONDS,
        check=check,
    )
    return result.stdout.strip()


def commit_file(root: Path, relative: str, content: str) -> str:
    """Write one file, commit it, and return the new commit ID."""
    (root / relative).write_text(content, encoding="utf-8")
    run_git(root, "add", relative)
    run_git(root, "commit", "--quiet", "-m", relative)
    return run_git(root, "rev-parse", "HEAD")


def branch_with(root: Path, branch: str, relative: str, content: str) -> str:
    """Create one branch from the base and return its single commit ID."""
    run_git(root, "switch", "--quiet", "-c", branch, BASE_BRANCH)
    commit_id = commit_file(root, relative, content)
    run_git(root, "switch", "--quiet", BASE_BRANCH)
    return commit_id


def build_template(root: Path) -> dict:
    """Build the shared fixture repository once and return its commit IDs."""
    run_git(root, "init", "--quiet", f"--initial-branch={BASE_BRANCH}")
    ids = {"base": commit_file(root, "shared-files.json", '{"a": "1"}\n')}
    commit_file(root, "notes.txt", "one\n")
    ids["manifest"] = branch_with(root, "feat/manifest", "shared-files.json", '{"a": "2"}\n')
    ids["notes"] = branch_with(root, "feat/notes", "notes.txt", "two\n")
    ids["clean"] = branch_with(root, "feat/clean", "added.txt", "new\n")
    branch_with(root, OTHER_BRANCH, "other.txt", "other\n")
    commit_file(root, "shared-files.json", '{"a": "3"}\n')
    ids["head"] = commit_file(root, "notes.txt", "three\n")
    return ids


class MergeCheckedTest(unittest.TestCase):
    """The helper commits the checked merge and swaps the branch atomically."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.script = load_script()
        cls.template_directory = tempfile.TemporaryDirectory()
        cls.template = Path(cls.template_directory.name) / "template"
        cls.template.mkdir()
        cls.ids = build_template(cls.template)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.template_directory.cleanup()

    def setUp(self) -> None:
        # The helper inherits this environment. A runner without a global
        # identity would otherwise refuse the merge commit.
        identity = mock.patch.dict(os.environ, ISOLATED_ENVIRONMENT)
        identity.start()
        self.addCleanup(identity.stop)
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name) / "repository"
        shutil.copytree(self.template, self.root)
        self.message = self.root / ".scratch" / "merge-message.txt"
        self.message.parent.mkdir()
        self.message.write_text(f"{MERGE_SUBJECT}\n", encoding="utf-8")

    def merge(self, target: str, **hooks) -> tuple[int, str]:
        """Run the helper against the fixture copy with the default message."""
        return self.script.merge_checked(self.root, target, self.message, **hooks)

    def branch_tip(self, branch: str = BASE_BRANCH) -> str:
        """Return the commit ID that one fixture branch names."""
        return run_git(self.root, "rev-parse", f"refs/heads/{branch}")

    def install_hook(self, name: str, body: str) -> None:
        """Install one fixture hook through core.hooksPath."""
        hooks = Path(self.directory.name) / "fixture-hooks"
        hooks.mkdir(exist_ok=True)
        script = hooks / name
        script.write_text(body, encoding="utf-8", newline="\n")
        script.chmod(0o755)
        run_git(self.root, "config", "core.hooksPath", str(hooks))

    def assert_untouched(self) -> None:
        """Assert that the branch, the index, and the working tree kept HEAD."""
        self.assertEqual(self.branch_tip(), self.ids["head"])
        self.assertEqual(run_git(self.root, "status", "--porcelain", "--untracked-files=no"), "")
        self.assertFalse((self.root / "added.txt").exists())

    def test_clean_target_merges_atomically(self) -> None:
        code, message = self.merge(self.ids["clean"])
        self.assertEqual(code, 0, message)
        parents = run_git(self.root, "rev-list", "--parents", "--max-count=1", "HEAD").split()
        self.assertEqual(parents[1:], [self.ids["head"], self.ids["clean"]])
        self.assertEqual(run_git(self.root, "symbolic-ref", "HEAD"), f"refs/heads/{BASE_BRANCH}")
        self.assertEqual(run_git(self.root, "status", "--porcelain", "--untracked-files=no"), "")
        self.assertTrue((self.root / "added.txt").exists())
        self.assertEqual(run_git(self.root, "log", "-1", "--format=%s"), MERGE_SUBJECT)

    def test_ordinary_conflict_refuses_merge(self) -> None:
        code, message = self.merge(self.ids["notes"])
        self.assertEqual(code, FAILURE_EXIT_CODE)
        self.assertIn("notes.txt", message)
        self.assertIn("--resolution-file", message)
        self.assert_untouched()

    def write_resolution(self, target: str, path: str, content: str) -> Path:
        """Write a patch against the merge tree in the fixture scratch directory."""
        head = run_git(self.root, "rev-parse", "HEAD")
        preview = subprocess.run(
            ["git", "-C", str(self.root), "merge-tree", "--write-tree", head, target],
            capture_output=True, env={**os.environ, **ISOLATED_ENVIRONMENT},
            timeout=GIT_TIMEOUT_SECONDS, check=False,
        )
        self.assertEqual(preview.returncode, FAILURE_EXIT_CODE)
        tree = preview.stdout.splitlines()[0].decode("ascii")
        self.assertRegex(tree, r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
        original = subprocess.run(
            ["git", "-C", str(self.root), "show", f"{tree}:{path}"],
            capture_output=True, env={**os.environ, **ISOLATED_ENVIRONMENT},
            timeout=GIT_TIMEOUT_SECONDS, check=True,
        ).stdout
        patch = difflib.diff_bytes(difflib.unified_diff, original.splitlines(keepends=True),
                                   content.encode("utf-8").splitlines(keepends=True),
                                   fromfile=f"a/{path}".encode(), tofile=f"b/{path}".encode())
        resolution = self.message.with_name("resolution.patch")
        resolution.write_bytes(f"Resolution-Tree: {tree}\n".encode("ascii") + b"".join(patch))
        return resolution

    def test_ordinary_conflict_accepts_resolution(self) -> None:
        target = self.ids["notes"]
        resolution = self.write_resolution(target, "notes.txt", "resolved\n")
        arguments = [target, "--message-file", str(self.message),
                     "--resolution-file", str(resolution), "--root", str(self.root)]
        self.assertEqual(self.script.main(arguments), 0)
        self.assertEqual(run_git(self.root, "show", "HEAD:notes.txt"), "resolved")
        parents = run_git(self.root, "rev-list", "--parents", "--max-count=1", "HEAD").split()
        self.assertEqual(parents[1:], [self.ids["head"], target])

    def test_resolution_cannot_edit_other_paths(self) -> None:
        target = self.ids["notes"]
        resolution = self.write_resolution(target, "shared-files.json", "{}\n")
        code, message = self.merge(target, resolution_file=resolution)
        self.assertEqual(code, FAILURE_EXIT_CODE, message)
        self.assertIn("conflicting paths", message)
        self.assert_untouched()

    def test_resolution_refuses_conflict_markers(self) -> None:
        target = self.ids["notes"]
        content = "<<<<<<< left\nleft\n=======\nright\n>>>>>>> right\n"
        resolution = self.write_resolution(target, "notes.txt", content)
        code, message = self.merge(target, resolution_file=resolution)
        self.assertEqual(code, FAILURE_EXIT_CODE, message)
        self.assertIn("conflict markers", message)
        self.assertIn("notes.txt", message)
        self.assert_untouched()

    def test_manifest_conflict_refuses_merge(self) -> None:
        code, message = self.merge(self.ids["manifest"])
        self.assertEqual(code, FAILURE_EXIT_CODE)
        self.assertIn("shared-files.json", message)
        self.assert_untouched()

    def test_gate_conflict_refuses_resolution(self) -> None:
        target = self.ids["manifest"]
        resolution = self.write_resolution(target, "shared-files.json", "{}\n")
        code, message = self.merge(target, resolution_file=resolution)
        self.assertEqual(code, FAILURE_EXIT_CODE, message)
        self.assertIn("critical gate", message)
        self.assertIn("shared-files.json", message)
        self.assert_untouched()

    def test_mutable_target_refuses_merge(self) -> None:
        for target in ("feat/clean", self.ids["clean"][:SHORT_ID_LENGTH]):
            with self.subTest(target=target):
                code, message = self.merge(target)
                self.assertEqual(code, FAILURE_EXIT_CODE)
                self.assertIn("full commit ID", message)
                self.assert_untouched()

    def test_dirty_tree_refuses_merge(self) -> None:
        (self.root / "notes.txt").write_text("local edit\n", encoding="utf-8")
        code, message = self.merge(self.ids["clean"])
        self.assertEqual(code, FAILURE_EXIT_CODE)
        self.assertIn("uncommitted", message)
        self.assertEqual(self.branch_tip(), self.ids["head"])
        self.assertEqual((self.root / "notes.txt").read_text(encoding="utf-8"), "local edit\n")

    def test_detached_head_refuses_merge(self) -> None:
        run_git(self.root, "switch", "--quiet", "--detach", self.ids["head"])
        code, message = self.merge(self.ids["clean"])
        self.assertEqual(code, FAILURE_EXIT_CODE)
        self.assertIn("detached", message)
        self.assertEqual(run_git(self.root, "rev-parse", "HEAD"), self.ids["head"])

    def test_moved_branch_refuses_update(self) -> None:
        moved = {}

        def commit_late() -> None:
            moved["tip"] = commit_file(self.root, "late.txt", "late\n")

        code, message = self.merge(self.ids["clean"], before_update=commit_late)
        self.assertEqual(code, FAILURE_EXIT_CODE)
        self.assertIn("moved", message)
        self.assertEqual(self.branch_tip(), moved["tip"])
        self.assertFalse((self.root / "added.txt").exists())

    def test_switched_head_refuses_update(self) -> None:
        def switch_branch() -> None:
            run_git(self.root, "switch", "--quiet", OTHER_BRANCH)

        code, message = self.merge(self.ids["clean"], after_check=switch_branch)
        self.assertEqual(code, FAILURE_EXIT_CODE)
        self.assertIn("HEAD moved", message)
        self.assertEqual(self.branch_tip(), self.ids["head"])
        self.assertEqual(run_git(self.root, "symbolic-ref", "HEAD"), f"refs/heads/{OTHER_BRANCH}")
        self.assertFalse((self.root / "added.txt").exists())

    def test_open_merge_refuses_merge(self) -> None:
        run_git(self.root, "merge", "--no-ff", "--no-commit", self.ids["notes"], check=False)
        code, message = self.merge(self.ids["clean"])
        self.assertEqual(code, FAILURE_EXIT_CODE)
        self.assertIn("in progress", message)
        merge_head = run_git(self.root, "rev-parse", "--verify", "--quiet", "MERGE_HEAD", check=False)
        self.assertEqual(merge_head, self.ids["notes"])

    def test_ancestor_target_skips_merge(self) -> None:
        code, message = self.merge(self.ids["base"])
        self.assertEqual(code, 0, message)
        self.assertIn("up to date", message)
        self.assertEqual(run_git(self.root, "rev-parse", "HEAD"), self.ids["head"])

    def test_outside_message_refuses_merge(self) -> None:
        outside = Path(self.directory.name) / "outside-message.txt"
        outside.write_text(f"{MERGE_SUBJECT}\n", encoding="utf-8")
        code, message = self.script.merge_checked(self.root, self.ids["clean"], outside)
        self.assertEqual(code, FAILURE_EXIT_CODE)
        self.assertIn("message file", message)
        self.assert_untouched()

    def test_failing_hook_refuses_merge(self) -> None:
        self.install_hook("commit-msg", REFUSING_HOOK)
        code, message = self.merge(self.ids["clean"])
        self.assertEqual(code, FAILURE_EXIT_CODE)
        self.assertIn("commit-msg", message)
        self.assert_untouched()
        worktrees = run_git(self.root, "worktree", "list", "--porcelain").count("worktree ")
        self.assertEqual(worktrees, 1)

    def test_pre_commit_sees_merge(self) -> None:
        self.install_hook("pre-commit", MERGE_AWARE_HOOK)
        markers = Path(self.directory.name)
        with mock.patch.dict(os.environ, {"HOOK_MARKER_DIRECTORY": str(markers)}):
            code, message = self.merge(self.ids["clean"])
        self.assertEqual(code, 0, message)
        self.assertTrue((markers / HOOK_MARKER).exists())
        self.assertTrue((self.root / "added.txt").exists())

    def test_cli_uses_message_file(self) -> None:
        code = self.script.main([self.ids["clean"], "--message-file", str(self.message),
                                 "--root", str(self.root)])
        self.assertEqual(code, 0)
        self.assertEqual(run_git(self.root, "log", "-1", "--format=%s"), MERGE_SUBJECT)

    def test_cli_reports_refusal(self) -> None:
        code = self.script.main([self.ids["manifest"], "--message-file", str(self.message),
                                 "--root", str(self.root)])
        self.assertEqual(code, FAILURE_EXIT_CODE)
        self.assert_untouched()


if __name__ == "__main__":
    unittest.main()
