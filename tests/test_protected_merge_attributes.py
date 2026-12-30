#!/usr/bin/env python3
"""Test that merges never write conflict markers into protected gate files.

A conflict marker in a hook makes the gate fail to parse. Depending on the
file, the client then either locks every tool or runs without the gate. The
repository .gitattributes unsets the merge attribute for the protected
inventory, so Git keeps the current version in place and records a conflict.
"""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
ATTRIBUTES_PATH = REPOSITORY_ROOT / ".gitattributes"
MARKER_OPENER = "<<<<<<<"
PROTECTED_SAMPLES = (
    "hooks/_gate_core.py",
    "hooks/workflow-scripts.txt",
    ".claude/settings.json",
    ".codex/hooks.json",
    ".gemini/settings.json",
    ".agents/settings.json",
    "scripts/banned_models.txt",
    "integrations/pi/gate.py",
    "integrations/broker/gate.py",
    ".gitattributes",
)
UNPROTECTED_SAMPLE = "docs/notes.md"
OURS_STAGE = "2"
THEIRS_STAGE = "3"
GIT_IDENTITY = ("-c", "user.name=test", "-c", "user.email=test@example.invalid")


def run_git(repository: Path, *arguments: str) -> subprocess.CompletedProcess:
    """Run one Git command in the scratch repository without a shell."""
    return subprocess.run(
        ["git", *GIT_IDENTITY, "-c", "commit.gpgsign=false", *arguments],
        cwd=repository,
        capture_output=True,
        text=True,
        check=False,
    )


def write_text(repository: Path, relative: str, text: str) -> None:
    """Write one file below the scratch repository."""
    target = repository / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8", newline="\n")


def commit_all(repository: Path, message: str) -> None:
    """Stage and commit every change, failing the test on a Git error."""
    for arguments in (("add", "--all"), ("commit", "--quiet", "-m", message)):
        result = run_git(repository, *arguments)
        if result.returncode != 0:
            raise AssertionError(result.stderr)


def conflicting_merge(repository: Path, relative: str) -> subprocess.CompletedProcess:
    """Build divergent edits to one path on two branches and merge them."""
    shutil.copyfile(ATTRIBUTES_PATH, repository / ".gitattributes")
    write_text(repository, relative, "base\n")
    commit_all(repository, "base")
    run_git(repository, "switch", "--quiet", "-c", "incoming")
    write_text(repository, relative, "incoming\n")
    if relative == ".gitattributes":
        # The scratch copy must keep the protected rules on both sides.
        write_text(repository, relative, ATTRIBUTES_PATH.read_text(encoding="utf-8") + "# incoming\n")
    commit_all(repository, "incoming")
    run_git(repository, "switch", "--quiet", "main")
    write_text(repository, relative, "current\n")
    if relative == ".gitattributes":
        write_text(repository, relative, ATTRIBUTES_PATH.read_text(encoding="utf-8") + "# current\n")
    commit_all(repository, "current")
    return run_git(repository, "merge", "--no-edit", "incoming")


def unmerged_stages(repository: Path, relative: str) -> set:
    """Return the index stages Git records for one unmerged path."""
    listing = run_git(repository, "ls-files", "--unmerged", "--", relative).stdout
    return {line.split()[2] for line in listing.splitlines() if line.strip()}


class ProtectedMergeAttributesTest(unittest.TestCase):
    """Conflicting merges leave protected files parseable and unmerged."""

    def make_repository(self) -> Path:
        """Return a fresh scratch repository on branch main."""
        directory = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, directory, True)
        result = run_git(directory, "init", "--quiet", "--initial-branch=main")
        self.assertEqual(result.returncode, 0, result.stderr)
        return directory

    def test_protected_conflict_writes_no_markers(self) -> None:
        for relative in PROTECTED_SAMPLES:
            with self.subTest(path=relative):
                repository = self.make_repository()
                result = conflicting_merge(repository, relative)
                self.assertNotEqual(result.returncode, 0, result.stdout)
                content = (repository / relative).read_text(encoding="utf-8")
                self.assertNotIn(MARKER_OPENER, content)
                self.assertTrue(content.startswith("current") or "# current" in content)
                self.assertTrue({OURS_STAGE, THEIRS_STAGE} <= unmerged_stages(repository, relative))

    def test_unprotected_conflict_keeps_markers(self) -> None:
        repository = self.make_repository()
        result = conflicting_merge(repository, UNPROTECTED_SAMPLE)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        content = (repository / UNPROTECTED_SAMPLE).read_text(encoding="utf-8")
        self.assertIn(MARKER_OPENER, content)


if __name__ == "__main__":
    unittest.main()
