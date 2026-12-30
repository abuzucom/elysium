#!/usr/bin/env python3
"""Reach gate branches that depend on the host layout through set-up state.

Hook coverage runs on hosts with different file systems and environments.
Each case builds the state its branch needs, so the branch runs on every
host that can hold that state.
"""
import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.test_staged_gate_edits import POLICY_DENIAL_EXIT_CODE, load_core, load_gate

DEVICE_CANDIDATES = ("/dev/shm", tempfile.gettempdir())


def decide_exit(gate, path: Path, root: Path) -> int:
    """Return the staged-edit gate exit code for one Write, output discarded."""
    payload = {"tool_name": "Write", "tool_input": {"file_path": str(path), "content": ""},
               "cwd": str(root)}
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        return gate.decide(payload, str(root))


def separate_device_parents() -> tuple:
    """Return two existing directories on different devices, or an empty tuple."""
    present = [Path(entry) for entry in DEVICE_CANDIDATES if os.path.isdir(entry)]
    for first in present:
        for second in present:
            if os.stat(first).st_dev != os.stat(second).st_dev:
                return first, second
    return ()


class StagingInnerLinkTest(unittest.TestCase):
    """A link that stays inside staging still denies."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.gate = load_gate()

    def test_link_within_staging_denies(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            (root / "hooks").mkdir()
            staging = root / ".gate-staging"
            (staging / "first").mkdir(parents=True)
            (staging / "second").mkdir()
            os.symlink(staging / "second", staging / "first" / "link")
            target = staging / "first" / "link" / "module.py"
            self.assertEqual(decide_exit(self.gate, target, root), POLICY_DENIAL_EXIT_CODE)


class OtherDeviceLinkTest(unittest.TestCase):
    """A multi-link target on another device skips the inventory walk."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.gate = load_gate()

    def test_other_device_hardlink_passes(self) -> None:
        parents = separate_device_parents()
        if not parents:
            self.skipTest("the host offers no second file system")
        root_parent, target_parent = parents
        with tempfile.TemporaryDirectory(dir=root_parent) as root_directory, \
                tempfile.TemporaryDirectory(dir=target_parent) as target_directory:
            root = Path(root_directory).resolve()
            (root / "hooks").mkdir()
            original = Path(target_directory) / "original.md"
            original.write_text("text\n", encoding="utf-8")
            alias = Path(target_directory) / "alias.md"
            os.link(original, alias)
            self.assertFalse(self.gate.shares_gate_inode(str(root), str(alias),
                                                         self.gate.GATE_INVENTORY))


class GitCheckerEnvironmentTest(unittest.TestCase):
    """The Git checker environment replaces inherited config pairs."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.core = load_core()

    def test_settings_replace_inherited_pairs(self) -> None:
        inherited = {"GIT_CONFIG_COUNT": "2", "GIT_CONFIG_KEY_0": "core.pager",
                     "GIT_CONFIG_VALUE_0": "less", "GIT_CONFIG_KEY_1": "core.editor",
                     "GIT_CONFIG_VALUE_1": "vi"}
        context = {"assignments": [("GIT_PAGER", "cat"), ("UNRELATED", "value")],
                   "git_dir": "/repository/.git", "common_dir": "", "work_tree": "",
                   "settings": [("core.hookspath", "/dev/null")]}
        with patch.dict(os.environ, inherited):
            environment = self.core.git_checker_environment(context)
        self.assertEqual(environment["GIT_CONFIG_COUNT"], "1")
        self.assertEqual(environment["GIT_CONFIG_KEY_0"], "core.hookspath")
        self.assertEqual(environment["GIT_CONFIG_VALUE_0"], "/dev/null")
        self.assertNotIn("GIT_CONFIG_KEY_1", environment)
        self.assertEqual(environment["GIT_PAGER"], "cat")
        self.assertEqual(environment["GIT_DIR"], "/repository/.git")
        self.assertNotEqual(environment.get("UNRELATED"), "value")


if __name__ == "__main__":
    unittest.main()
