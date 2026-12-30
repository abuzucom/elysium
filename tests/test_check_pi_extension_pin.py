#!/usr/bin/env python3
"""The pinned pi extension copy matches its manifest byte for byte.

`integrations/pi/pin.json` names the harness commit and the SHA-256 digest
of every extension file. The checker hashes each regular file below
`integrations/pi/` except the manifest. An extra, missing, or changed file
fails. The manifest stays out of the comparison because a file cannot hold
its own digest.
"""
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CHECKER = REPO_ROOT / "scripts" / "check_pi_extension_pin.py"
EXTENSION_DIRECTORY = Path("integrations") / "pi"
MANIFEST_NAME = "pin.json"
SOURCE_REPOSITORY = "abuzucom/pi-neapple-pizza"
SOURCE_COMMIT = "65f441a5f3f872fddaee7dd72d06fe15bdcfc17b"
CHECKER_TIMEOUT_SECONDS = 60
FIXTURE_FILES = {"agents-gate.ts": b"export {};\n", "README.md": b"# pi\n"}


def sha256_hex(data: bytes) -> str:
    """Return the SHA-256 hex digest of `data`."""
    return hashlib.sha256(data).hexdigest()


def build_manifest(files: dict, commit: str = SOURCE_COMMIT) -> dict:
    """Return a pin manifest for the named file contents."""
    return {"source": {"repository": SOURCE_REPOSITORY, "commit": commit},
            "files": {name: sha256_hex(data) for name, data in files.items()}}


def run_checker(root: Path) -> subprocess.CompletedProcess:
    """Run the checker against one repository root."""
    return subprocess.run([sys.executable, str(CHECKER), "--root", str(root)],
                          capture_output=True, text=True,
                          timeout=CHECKER_TIMEOUT_SECONDS, check=False)


class PinFixtureTest(unittest.TestCase):
    """The checker compares a temp extension tree with its manifest."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.directory = self.root / EXTENSION_DIRECTORY
        self.directory.mkdir(parents=True)
        for name, data in FIXTURE_FILES.items():
            (self.directory / name).write_bytes(data)
        self.write_manifest(build_manifest(FIXTURE_FILES))

    def write_manifest(self, document: object) -> None:
        """Write one manifest document into the fixture tree."""
        (self.directory / MANIFEST_NAME).write_text(json.dumps(document), encoding="utf-8")

    def test_exact_copy_passes(self) -> None:
        result = run_checker(self.root)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_changed_byte_fails(self) -> None:
        (self.directory / "agents-gate.ts").write_bytes(b"export {};\r\n")
        result = run_checker(self.root)
        self.assertEqual(result.returncode, 1)
        self.assertIn("agents-gate.ts", result.stdout + result.stderr)

    def test_extra_file_fails(self) -> None:
        (self.directory / "extra.ts").write_bytes(b"export {};\n")
        result = run_checker(self.root)
        self.assertEqual(result.returncode, 1)
        self.assertIn("extra.ts", result.stdout + result.stderr)

    def test_missing_file_fails(self) -> None:
        (self.directory / "README.md").unlink()
        result = run_checker(self.root)
        self.assertEqual(result.returncode, 1)
        self.assertIn("README.md", result.stdout + result.stderr)

    def test_manifest_stays_unhashed(self) -> None:
        document = build_manifest(FIXTURE_FILES)
        document["note"] = "a manifest change alone keeps the copy valid"
        self.write_manifest(document)
        result = run_checker(self.root)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_short_commit_fails(self) -> None:
        self.write_manifest(build_manifest(FIXTURE_FILES, commit=SOURCE_COMMIT[:12]))
        result = run_checker(self.root)
        self.assertEqual(result.returncode, 1)

    def test_other_repository_fails(self) -> None:
        document = build_manifest(FIXTURE_FILES)
        document["source"]["repository"] = "example/other-extension"
        self.write_manifest(document)
        result = run_checker(self.root)
        self.assertEqual(result.returncode, 1)
        self.assertIn("example/other-extension", result.stdout + result.stderr)

    def test_malformed_manifest_fails(self) -> None:
        (self.directory / MANIFEST_NAME).write_text("{", encoding="utf-8")
        result = run_checker(self.root)
        self.assertEqual(result.returncode, 1)


class LivePinTest(unittest.TestCase):
    """The committed extension copy matches the committed manifest."""

    def test_live_copy_matches(self) -> None:
        result = run_checker(REPO_ROOT)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_live_manifest_names_pin(self) -> None:
        manifest = REPO_ROOT / EXTENSION_DIRECTORY / MANIFEST_NAME
        document = json.loads(manifest.read_text(encoding="utf-8"))
        self.assertEqual(document["source"],
                         {"repository": SOURCE_REPOSITORY, "commit": SOURCE_COMMIT})


if __name__ == "__main__":
    unittest.main()
