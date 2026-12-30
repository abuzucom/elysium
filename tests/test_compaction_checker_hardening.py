#!/usr/bin/env python3
"""Pin the checker's path refusals, link errors, and descriptor handling.

The checker refuses to read on a platform without opens relative to a
folder descriptor or without `O_NOFOLLOW`. On such a platform the hook
writes no source file, so the refusal costs nothing. A session folder
swapped for a link fails the component open with ELOOP or ENOTDIR. A close
that fails during the component walk leaks no descriptor. A path outside
`.scratch/` without any link and a file directly inside `.scratch/` are
both refused.
"""
import errno
import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.test_compaction_disclosure_divergence import (
    CHECKER_PATH, CHECKER_USAGE_EXIT, HOOK_TIMEOUT_SECONDS, REPO_ROOT, SOURCE_FILE_NAME,
    DivergenceCase)
from tests.test_compaction_disclosure_stop import BOUNDARY, assistant, summary

LINK_ERRNOS = frozenset({errno.ELOOP, errno.ENOTDIR})
DRAFT_NAME = "hardening-draft.txt"


def load_checker():
    """Load the checker script by path under a private module name."""
    spec = importlib.util.spec_from_file_location("disclosure_checker_hardening", CHECKER_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


PROCESS_DESCRIPTORS = Path("/proc/self/fd")


def open_descriptors() -> set:
    """Return the descriptor numbers open in this process."""
    return {int(entry.name) for entry in PROCESS_DESCRIPTORS.iterdir()}


class PlatformRefusalTest(unittest.TestCase):
    """The checker refuses to read without link-safe component opens."""

    def test_missing_dir_fd_refuses_read(self):
        checker = load_checker()
        reduced = {function for function in os.supports_dir_fd if function is not os.open}
        with patch.object(checker.os, "supports_dir_fd", reduced):
            with self.assertRaisesRegex(ValueError, "without following a link"):
                checker.open_scratch_file(".scratch/any-session/compaction-disclosure.txt")


@unittest.skipUnless(hasattr(os, "symlink") and hasattr(os, "O_NOFOLLOW")
                     and os.open in os.supports_dir_fd,
                     "links, O_NOFOLLOW, and dir_fd opens are required")
class ComponentOpenTest(DivergenceCase):
    """The component open fails on a link and leaks no descriptor."""

    def test_linked_folder_raises_link_errno(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        (Path(holder.name) / SOURCE_FILE_NAME).write_text("outside", encoding="utf-8")
        link = REPO_ROOT / ".scratch" / f"{self.session_id}-link"
        # A fresh checkout holds no .scratch/ folder until something creates it.
        link.parent.mkdir(exist_ok=True)
        link.symlink_to(holder.name, target_is_directory=True)
        self.addCleanup(link.unlink)
        with self.assertRaises(OSError) as raised:
            load_checker().open_scratch_file(f".scratch/{link.name}/{SOURCE_FILE_NAME}")
        self.assertIn(raised.exception.errno, LINK_ERRNOS)

    @unittest.skipUnless(PROCESS_DESCRIPTORS.is_dir(), "/proc/self/fd is required")
    def test_failed_close_leaks_nothing(self):
        self.blocked_reason([BOUNDARY, summary(), assistant("resumed")])
        checker = load_checker()
        real_close = os.close
        state = {"closes": 0}

        def failing_close(descriptor):
            """Close the descriptor, then raise on the first call."""
            real_close(descriptor)
            state["closes"] += 1
            if state["closes"] == 1:
                raise OSError("simulated close failure")

        before = open_descriptors()
        with patch.object(checker.os, "close", failing_close):
            with self.assertRaises(OSError):
                checker.open_scratch_file(f".scratch/{self.session_id}/{SOURCE_FILE_NAME}")
        leaked = open_descriptors() - before
        for descriptor in leaked:
            real_close(descriptor)
        self.assertEqual(leaked, set())


class ContainmentTest(DivergenceCase):
    """The checker refuses paths outside a session folder below `.scratch/`."""

    def run_checker_paths(self, expected: str, disclosure: str):
        """Run the checker on two raw path arguments and return the result."""
        return subprocess.run(
            [sys.executable, str(CHECKER_PATH), "--expected", expected,
             "--disclosure", disclosure],
            capture_output=True, text=True, cwd=str(REPO_ROOT), check=False,
            timeout=HOOK_TIMEOUT_SECONDS)

    def test_plain_outside_path_rejected(self):
        self.blocked_reason([BOUNDARY, summary(), assistant("resumed")])
        result = self.run_checker_paths("AGENTS.md", f".scratch/{self.session_id}/{SOURCE_FILE_NAME}")
        self.assertEqual(result.returncode, CHECKER_USAGE_EXIT, result.stdout)
        self.assertIn("resolves outside .scratch/", result.stderr)

    def test_file_directly_in_scratch_rejected(self):
        self.blocked_reason([BOUNDARY, summary(), assistant("resumed")])
        direct = REPO_ROOT / ".scratch" / f"{self.session_id}-direct.txt"
        direct.write_text("draft", encoding="utf-8")
        self.addCleanup(direct.unlink)
        result = self.run_checker_paths(f".scratch/{self.session_id}/{SOURCE_FILE_NAME}",
                                        f".scratch/{direct.name}")
        self.assertEqual(result.returncode, CHECKER_USAGE_EXIT, result.stdout)
        self.assertIn("directly inside one .scratch/<session id>/ folder", result.stderr)


if __name__ == "__main__":
    unittest.main()
