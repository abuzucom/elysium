#!/usr/bin/env python3
"""The reader check judges the directory where PATH found the program.

Distributions place links in system directories, such as Rust coreutils
links in /usr/bin that point into /usr/lib. Only root writes a system
directory, so a link there counts. A link elsewhere does not, even when it
points into a system directory. Each case points the trusted directory
set at a scratch stand-in. That configures the unit and does not replace it.
"""
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.test_staged_gate_edits import REPOSITORY_ROOT, load_core

EXECUTABLE_MODE = stat.S_IRWXU
PROGRAM = "cat.exe" if os.name == "nt" else "cat"


class SystemLinkTest(unittest.TestCase):
    """A link counts by the directory that holds it."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.core = load_core()

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name).resolve()
        self.system = base / "system"
        self.library = base / "library"
        self.user = base / "user"
        for directory in (self.system, self.library, self.user):
            directory.mkdir()
        self.target = self.library / PROGRAM
        self.target.write_text("#!/bin/sh\n", encoding="utf-8")
        self.target.chmod(EXECUTABLE_MODE)

    def link(self, directory: Path, target: Path) -> None:
        """Create one link named like the reader, or skip where links fail."""
        try:
            os.symlink(target, directory / PROGRAM)
        except (OSError, NotImplementedError) as error:
            self.skipTest(f"this platform cannot create links: {error}")

    def trusted(self, path_entry: Path) -> bool:
        """Return the reader verdict with one PATH entry and the stand-in system set."""
        with patch.object(self.core, "POSIX_READER_DIRECTORIES", (str(self.system),)), \
                patch.dict(os.environ, {"PATH": str(path_entry)}):
            return self.core.trusted_reader_program("cat", str(REPOSITORY_ROOT))

    def test_system_link_to_library_trusted(self) -> None:
        self.link(self.system, self.target)
        self.assertIs(self.trusted(self.system), True)

    def test_user_link_into_system_untrusted(self) -> None:
        real = self.system / PROGRAM
        real.write_text("#!/bin/sh\n", encoding="utf-8")
        real.chmod(EXECUTABLE_MODE)
        self.link(self.user, real)
        self.assertIs(self.trusted(self.user), False)


class SuperuserDirectoryTest(unittest.TestCase):
    """The superuser binary directories count as system directories."""

    def test_sbin_directories_listed(self) -> None:
        directories = load_core().POSIX_READER_DIRECTORIES
        self.assertIn("/sbin", directories)
        self.assertIn("/usr/sbin", directories)


if __name__ == "__main__":
    unittest.main()
