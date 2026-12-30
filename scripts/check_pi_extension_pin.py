#!/usr/bin/env python3
"""Check that the pi extension copy matches its pin manifest byte for byte.

`integrations/pi/pin.json` names the harness repository, the full harness
commit, and the SHA-256 digest of every extension file. The check hashes
each regular file below `integrations/pi/` except the manifest. The
manifest stays out because a file cannot hold its own digest. An extra,
missing, changed, or symlinked file fails the check. A manifest that names
another source repository fails too.

Exit 0 when the copy matches. Exit 1 on any finding. Exit 2 on a usage
error.
"""
import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

EXTENSION_DIRECTORY = Path("integrations") / "pi"
MANIFEST_NAME = "pin.json"
# The extension lives in this repository and in its source repository. A
# pin may name only that source.
SOURCE_REPOSITORY = "abuzucom/pi-neapple-pizza"
# A full Git commit ID. A short ID can name a different commit later.
COMMIT_PATTERN = re.compile(r"[0-9a-f]{40}")
DIGEST_PATTERN = re.compile(r"[0-9a-f]{64}")
READ_CHUNK_BYTES = 65536


def sha256_file(path: Path) -> str:
    """Return the SHA-256 hex digest of one file."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(READ_CHUNK_BYTES), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_manifest(directory: Path) -> tuple:
    """Return (file digests, problems) read from the pin manifest."""
    path = directory / MANIFEST_NAME
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as error:
        return {}, [f"{path.as_posix()} holds no readable JSON ({error}). Restore it "
                    "from the pinned commit"]
    if not isinstance(document, dict):
        return {}, [f"{path.as_posix()} holds no JSON object. Restore it from the pinned commit"]
    return validate_manifest(document, path)


def validate_manifest(document: dict, path: Path) -> tuple:
    """Return (file digests, problems) for one parsed manifest."""
    problems = []
    source = document.get("source")
    repository = source.get("repository") if isinstance(source, dict) else None
    if repository != SOURCE_REPOSITORY:
        problems.append(f"{path.as_posix()} names source repository {repository!r}. "
                        f"Pin a commit of {SOURCE_REPOSITORY}")
    commit = source.get("commit") if isinstance(source, dict) else None
    if not isinstance(commit, str) or not COMMIT_PATTERN.fullmatch(commit):
        problems.append(f"{path.as_posix()} names no full 40-digit source commit")
    files = document.get("files")
    if not isinstance(files, dict) or not files:
        return {}, problems + [f"{path.as_posix()} lists no extension files"]
    for name, digest in sorted(files.items()):
        if not isinstance(digest, str) or not DIGEST_PATTERN.fullmatch(digest):
            problems.append(f"{path.as_posix()} holds no SHA-256 digest for {name}")
    return files, problems


def list_copy(directory: Path) -> tuple:
    """Return (relative names of regular files, problems) below the directory."""
    names = set()
    problems = []
    for path in sorted(directory.rglob("*")):
        relative = path.relative_to(directory).as_posix()
        if path.is_symlink():
            problems.append(f"{relative} is a symlink. Replace it with the pinned file")
        elif path.is_file() and relative != MANIFEST_NAME:
            names.add(relative)
    return names, problems


def compare_copy(directory: Path, pinned: dict, present: set) -> list:
    """Return one problem per extra, missing, or changed extension file."""
    pinned_names = set(pinned)
    problems = [f"{name} is not in {MANIFEST_NAME}. Remove it or update the pin"
                for name in sorted(present.difference(pinned_names))]
    problems.extend(f"{name} is missing. Restore it from the pinned commit"
                    for name in sorted(pinned_names.difference(present)))
    for name in sorted(present.intersection(pinned_names)):
        if sha256_file(directory / name) != pinned[name]:
            problems.append(f"{name} differs from the pinned commit. Restore the pinned bytes")
    return problems


def find_pin_problems(root: Path) -> list:
    """Return every pin problem for the extension copy below `root`."""
    directory = root / EXTENSION_DIRECTORY
    if directory.is_symlink() or not directory.is_dir():
        return [f"{EXTENSION_DIRECTORY.as_posix()} is not a directory"]
    pinned, problems = read_manifest(directory)
    present, listing_problems = list_copy(directory)
    problems.extend(listing_problems)
    if pinned:
        problems.extend(compare_copy(directory, pinned, present))
    return problems


def parse_arguments(argv: list) -> argparse.Namespace:
    """Parse the optional repository root argument."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", default=str(Path(__file__).resolve().parent.parent),
                        help="repository root that holds integrations/pi/")
    return parser.parse_args(argv)


def main(argv: list) -> int:
    """Print each pin problem and return the exit code."""
    arguments = parse_arguments(argv)
    problems = find_pin_problems(Path(arguments.root))
    for problem in problems:
        print(f"pi extension pin: {problem}")
    if problems:
        return 1
    print("pi extension copy matches the pin")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
