#!/usr/bin/env python3
"""Require immutable commit pins for external workflow actions."""
import sys
from pathlib import Path

import yaml

try:
    from scripts._hash_algorithm import (
        HEX_DIGITS, HashAlgorithmReader, find_long_pin_problem, is_long_commit_id)
except ImportError:
    from _hash_algorithm import (
        HEX_DIGITS, HashAlgorithmReader, find_long_pin_problem, is_long_commit_id)

FULL_SHA_LENGTH = 40
FULL_SHA256_LENGTH = 64
# A full commit ID holds 40 hexadecimal characters in a SHA-1 repository
# and 64 in a SHA-256 repository.
FULL_COMMIT_ID_LENGTHS = frozenset((FULL_SHA_LENGTH, FULL_SHA256_LENGTH))
CONTAINER_DIGEST_LENGTH = 64


def _workflow_paths(root: Path) -> list[Path]:
    """Return workflow files beneath the configured directory."""
    workflow_root = root / ".github" / "workflows"
    return sorted((*workflow_root.glob("*.yml"), *workflow_root.glob("*.yaml")))


def _child_entries(value: object, path: str) -> list[tuple[object, str]]:
    """Return the containers and `uses` strings directly below `value`."""
    if isinstance(value, dict):
        entries = []
        for key, child in value.items():
            child_path = f"{path}.{key}" if path else str(key)
            if isinstance(child, (dict, list)) or (
                    key == "uses" and isinstance(child, str)):
                entries.append((child, child_path))
        return entries
    if isinstance(value, list):
        return [(child, f"{path}[{index}]") for index, child in enumerate(value)
                if isinstance(child, (dict, list))]
    return []


def _references(value: object, path: str = "") -> list[tuple[str, str]]:
    """Collect uses values from nested YAML data in document order.

    An explicit stack with a visited set walks recursive YAML aliases once
    instead of recursing without bound.
    """
    found = []
    stack = [(value, path)]
    visited: set[int] = set()
    while stack:
        current, current_path = stack.pop()
        if isinstance(current, str):
            found.append((current_path, current))
            continue
        if id(current) in visited:
            continue
        visited.add(id(current))
        stack.extend(reversed(_child_entries(current, current_path)))
    return found


def _find_pin_problem(reference: str, reader: HashAlgorithmReader) -> str:
    """Return the pin defect of one external reference, or an empty string.

    A 64-character commit pin passes only when GitHub reports SHA-256 for
    its repository. In a SHA-1 repository that text can name a mutable ref.
    """
    revision = reference.rsplit("@", 1)[-1] if "@" in reference else ""
    if reference.startswith("docker://"):
        digest = revision.removeprefix("sha256:")
        if len(digest) != CONTAINER_DIGEST_LENGTH or not set(digest) <= HEX_DIGITS:
            return "must use a full image digest"
        return ""
    if len(revision) not in FULL_COMMIT_ID_LENGTHS or not set(revision) <= HEX_DIGITS:
        return "must use a full commit SHA"
    if is_long_commit_id(revision):
        return find_long_pin_problem(reference, reader)
    return ""


def find_violations(text: str, path: str,
                    reader: HashAlgorithmReader | None = None) -> list[str]:
    """Return violations for external actions without full SHA pins.

    `reader` answers the hash algorithm lookup for 64-character pins. The
    default reader asks the GitHub REST API.
    """
    try:
        documents = list(yaml.safe_load_all(text))
    except yaml.YAMLError as error:
        return [f"{path}: invalid YAML ({error})"]

    reader = reader or HashAlgorithmReader()
    violations = []
    for document in documents:
        for location, reference in _references(document):
            if reference.startswith("./"):
                continue
            problem = _find_pin_problem(reference, reader)
            if problem:
                violations.append(f"{path}: {location} {problem}")
    return violations


def main() -> int:
    """Check all workflow files and return a blocking status."""
    root = Path.cwd()
    reader = HashAlgorithmReader()
    violations = []
    for path in _workflow_paths(root):
        violations.extend(
            find_violations(path.read_text(encoding="utf-8"), str(path), reader))
    for violation in violations:
        print(violation, file=sys.stderr)
    return 1 if violations else 0


if __name__ == "__main__":
    sys.exit(main())
