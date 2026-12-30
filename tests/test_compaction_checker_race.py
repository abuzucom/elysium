#!/usr/bin/env python3
"""Pin the link-safe open of the disclosure checker.

The checker validates each path before it reads the file. A process can
swap the session folder for a link between that validation and the open.
The checker opens each path component without following a link, so the
swapped folder fails the open and the planted file stays unread.
"""
import contextlib
import importlib.util
import io
import os
import tempfile
import unittest
from pathlib import Path

from tests.test_compaction_disclosure_divergence import (
    CHECKER_PATH, SOURCE_FILE_NAME, DivergenceCase)
from tests.test_compaction_disclosure_stop import BOUNDARY, assistant, summary

DRAFT_NAME = "race-draft.txt"
# The planted files hold this marker. The checker must never print it.
PLANTED_TEXT = "PLANTED-OUTSIDE-SCRATCH-9137"
PLANTED_BLOCK = f"```\nCOMPACTION TEXT DISCLOSURE\n{PLANTED_TEXT}\n```\n"


def load_checker():
    """Load the checker script by path under a private module name."""
    spec = importlib.util.spec_from_file_location("disclosure_checker_race", CHECKER_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@unittest.skipUnless(hasattr(os, "symlink") and hasattr(os, "O_NOFOLLOW")
                     and os.open in os.supports_dir_fd,
                     "links, O_NOFOLLOW, and dir_fd opens are required")
class ParentSwapTest(DivergenceCase):
    """A session folder swapped for a link after validation fails the open."""

    def plant_outside_folder(self) -> Path:
        """Create a folder outside `.scratch/` that holds planted files."""
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        outside = Path(holder.name)
        for name in (SOURCE_FILE_NAME, DRAFT_NAME):
            (outside / name).write_text(PLANTED_BLOCK, encoding="utf-8")
        return outside

    def swap_session_folder(self, outside: Path) -> None:
        """Move the session folder aside and link its name to `outside`."""
        moved = self.session_path.with_name(f"{self.session_id}-moved")
        os.rename(self.session_path, moved)
        os.symlink(outside, self.session_path, target_is_directory=True)
        self.addCleanup(os.rename, moved, self.session_path)
        self.addCleanup(os.unlink, self.session_path)

    def test_swapped_parent_folder_refused(self):
        self.blocked_reason([BOUNDARY, summary(), assistant("resumed")])
        draft = self.session_path / DRAFT_NAME
        draft.write_text("draft", encoding="utf-8")
        self.addCleanup(draft.unlink)
        outside = self.plant_outside_folder()
        checker = load_checker()
        validate_scope = checker.check_scope

        def swap_then_validate(expected_path, draft_path, hook):
            """Run the scope check, then swap the folder before the read."""
            validate_scope(expected_path, draft_path, hook)
            self.swap_session_folder(outside)

        checker.check_scope = swap_then_validate
        captured = io.StringIO()
        relative = f".scratch/{self.session_id}"
        with contextlib.redirect_stdout(captured):
            with self.assertRaises(OSError):
                checker.check_disclosure(f"{relative}/{SOURCE_FILE_NAME}",
                                         f"{relative}/{DRAFT_NAME}")
        self.assertNotIn(PLANTED_TEXT, captured.getvalue())


if __name__ == "__main__":
    unittest.main()
