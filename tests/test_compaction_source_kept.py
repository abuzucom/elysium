#!/usr/bin/env python3
"""Pin that no hook deletes the disclosure source file.

A passing Stop check leaves `.scratch/<session id>/compaction-disclosure.txt`
in place. The next blocked Stop overwrites it. A person deletes it by hand.
The write replaces the file through a temporary name in the same folder. A
write that fails partway leaves the previous file content intact.
"""
import io
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.test_compaction_disclosure_divergence import (
    REPO_ROOT, SOURCE_FILE_NAME, DivergenceCase)
from tests.test_compaction_disclosure_mismatch import disclosure_text
from tests.test_compaction_disclosure_stop import (
    BOUNDARY, SUMMARY_TEXT, assistant, load_hook, summary)

PREVIOUS_TEXT = "previous block\n"
NEW_TEXT = "new block that fails partway\n"
# The failing handle writes this many characters before it raises.
PARTIAL_CHARACTERS = 5
TEMPORARY_SUFFIX = ".partial"


class FailingHandle(io.StringIO):
    """A text handle that writes a few characters, then raises OSError."""

    def __init__(self, descriptor: int):
        super().__init__()
        self.descriptor = descriptor

    def write(self, text: str) -> int:
        """Write the first characters through the descriptor, then fail."""
        os.write(self.descriptor, text[:PARTIAL_CHARACTERS].encode("utf-8"))
        raise OSError("simulated full disk")

    def close(self):
        """Close the wrapped descriptor."""
        os.close(self.descriptor)
        super().close()


class SourceKeptTest(DivergenceCase):
    """A passing Stop keeps the source file."""

    def test_passing_stop_keeps_source(self):
        entries = [BOUNDARY, summary(), assistant("resumed")]
        self.blocked_reason(entries)
        written = self.source_text()
        self.assertPasses(self.stop([*entries, assistant(disclosure_text(SUMMARY_TEXT))]))
        self.assertEqual(self.source_text(), written)


class AtomicWriteTest(DivergenceCase):
    """A failed write leaves the previous source file content intact."""

    def test_failed_write_keeps_previous_content(self):
        hook = load_hook()
        hook.write_session_file(REPO_ROOT, self.session_id, SOURCE_FILE_NAME, PREVIOUS_TEXT)
        partial = self.session_path / f"{SOURCE_FILE_NAME}{TEMPORARY_SUFFIX}"
        self.addCleanup(self.remove_if_present, partial)

        def failing_fdopen(descriptor, *args, **kwargs):
            """Return a handle with a write that fails partway."""
            return FailingHandle(descriptor)

        with patch.object(hook.os, "fdopen", failing_fdopen):
            with self.assertRaises(OSError):
                hook.write_session_file(REPO_ROOT, self.session_id, SOURCE_FILE_NAME, NEW_TEXT)
        self.assertEqual(self.source_text(), PREVIOUS_TEXT)

    def test_direct_write_without_rename_support(self):
        hook = load_hook()
        reduced = {function for function in os.supports_dir_fd if function is not os.rename}
        with patch.object(hook.os, "supports_dir_fd", reduced):
            hook.write_session_file(REPO_ROOT, self.session_id, SOURCE_FILE_NAME, PREVIOUS_TEXT)
        self.assertEqual(self.source_text(), PREVIOUS_TEXT)
        partial = self.session_path / f"{SOURCE_FILE_NAME}{TEMPORARY_SUFFIX}"
        self.assertFalse(partial.exists())

    @staticmethod
    def remove_if_present(path: Path):
        """Remove one test fixture file when the test left it behind."""
        if path.is_file():
            path.unlink()


if __name__ == "__main__":
    unittest.main()
