"""Integer values of `remote.<name>.mirror` with a unit suffix.

Git reads a config boolean that is not a boolean word as an integer. The
integer may end in one `k`, `m`, or `g` unit letter. A nonzero integer reads
as true. The push gate in `hooks/_gate_core.py` reads the value the same way.
"""
import os
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

# discover -s tests puts this directory on the path; a direct
# `unittest tests.<module>` run does not, and CI uses both.
TESTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS_DIR))
sys.path.insert(0, str(TESTS_DIR.parent / "hooks"))
import _gate_core
from test_configured_push_refspec import isolated_environment, run_git

MIRROR_KEY = "remote.origin.mirror"
NONZERO_SUFFIXED_VALUES = ("1k", "2M", "1g")
ZERO_SUFFIXED_VALUES = ("0k", "0m", "0G")


class PushMirrorIntegerValueTest(unittest.TestCase):
    """A suffixed integer decides the mirror verdict by its value."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        run_git(self.root, "init", "-q", "-b", "feat/x")
        run_git(self.root, "remote", "add", "origin", "https://github.com/example/repo")
        patcher = unittest.mock.patch.dict(os.environ, isolated_environment(), clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def verdict_for(self, value: str) -> tuple:
        """Return the plain push verdict with the mirror key set to `value`."""
        run_git(self.root, "config", MIRROR_KEY, value)
        return _gate_core.git_verdict(["push"], str(self.root), [])

    def test_nonzero_suffixed_integer_denies(self):
        for value in NONZERO_SUFFIXED_VALUES:
            with self.subTest(value=value):
                self.assertEqual(self.verdict_for(value),
                                 ("deny", _gate_core.FORCED_EVERY_BRANCH_REASON))

    def test_zero_suffixed_integer_passes(self):
        for value in ZERO_SUFFIXED_VALUES:
            with self.subTest(value=value):
                self.assertEqual(self.verdict_for(value), ("", ""))


if __name__ == "__main__":
    unittest.main()
