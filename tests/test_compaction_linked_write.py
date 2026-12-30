#!/usr/bin/env python3
"""Pin that the session file write refuses a name linked to another file.

`O_NOFOLLOW` stops a symbolic link but not a hard link. A name planted as
a hard link to another file would let the write overwrite that file. The
hook refuses a file with more than one link before it truncates anything.
The planted file keeps its content.
"""
import os
import unittest

from tests.test_compaction_disclosure_divergence import (
    REPO_ROOT, SOURCE_FILE_NAME, DivergenceCase)
from tests.test_compaction_disclosure_stop import load_hook
from unittest.mock import patch

VICTIM_TEXT = "content that must survive\n"
NEW_TEXT = "new disclosure block\n"
TEMPORARY_SUFFIX = ".partial"


@unittest.skipUnless(hasattr(os, "link") and hasattr(os, "O_NOFOLLOW")
                     and os.open in os.supports_dir_fd,
                     "hard links, O_NOFOLLOW, and dir_fd opens are required")
class LinkedWriteTest(DivergenceCase):
    """A name linked to another file fails the write and keeps that file intact."""

    def plant_link(self, name: str):
        """Link `name` in the session folder to a victim file and return the victim."""
        self.session_path.mkdir(parents=True, exist_ok=True)
        victim = REPO_ROOT / ".scratch" / f"{self.session_id}-victim.txt"
        victim.write_text(VICTIM_TEXT, encoding="utf-8")
        self.addCleanup(victim.unlink)
        planted = self.session_path / name
        os.link(victim, planted)
        self.addCleanup(planted.unlink)
        return victim

    def test_linked_temporary_name_refused(self):
        victim = self.plant_link(f"{SOURCE_FILE_NAME}{TEMPORARY_SUFFIX}")
        hook = load_hook()
        with self.assertRaises(OSError):
            hook.write_session_file(REPO_ROOT, self.session_id, SOURCE_FILE_NAME, NEW_TEXT)
        self.assertEqual(victim.read_text(encoding="utf-8"), VICTIM_TEXT)

    def test_linked_direct_target_refused(self):
        victim = self.plant_link(SOURCE_FILE_NAME)
        hook = load_hook()
        reduced = {function for function in os.supports_dir_fd if function is not os.rename}
        with patch.object(hook.os, "supports_dir_fd", reduced):
            with self.assertRaises(OSError):
                hook.write_session_file(REPO_ROOT, self.session_id, SOURCE_FILE_NAME, NEW_TEXT)
        self.assertEqual(victim.read_text(encoding="utf-8"), VICTIM_TEXT)


if __name__ == "__main__":
    unittest.main()
