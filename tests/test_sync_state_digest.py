"""The sync.py file state carries the SHA-256 digest of the file bytes."""
import hashlib
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import sync

CONTENT = b"policy text\n"


class StateDigestTest(unittest.TestCase):
    """The last state field equals an independent SHA-256 of the content."""

    def test_digest_matches_content(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "policy.md"
            path.write_bytes(CONTENT)
            state = sync._regular_state(path)
        self.assertEqual(state[-1], hashlib.sha256(CONTENT).hexdigest())


if __name__ == "__main__":
    unittest.main()
