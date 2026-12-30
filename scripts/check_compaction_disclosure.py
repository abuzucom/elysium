#!/usr/bin/env python3
"""Compare a draft compaction disclosure with the expected disclosure block.

The Claude reinjection hook writes the exact expected block to
`.scratch/<session id>/compaction-disclosure.txt`. This checker reads that
file and a saved draft below `.scratch/`. It prints the same divergence class
and offset as the Stop check, plus short excerpts at the divergence. Both
files must sit directly inside one `.scratch/<session id>/` folder. The
expected file must carry the hook's file name. No path component may be a
link, and each file opens without following a link. The checker cannot
tell which session runs it. The scope limits each read to the hook file and
a draft beside it.

Exit codes: 0 when the draft holds the exact block, 1 on a divergence, and 2
on a usage, path, or file error.
"""
import argparse
import importlib.util
import os
import sys
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
HOOK_PATH = REPOSITORY_ROOT / "hooks" / "reinject_agents_policy.py"
SCRATCH_ROOT = REPOSITORY_ROOT / ".scratch"
PASS_EXIT = 0
MISMATCH_EXIT = 1
USAGE_EXIT = 2
EXCERPT_CHARS = 120
# A disclosure stays far below this size. The cap bounds each read.
MAX_INPUT_BYTES = 16 * 1024 * 1024
FILE_OPEN_FLAGS = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
FOLDER_OPEN_FLAGS = FILE_OPEN_FLAGS | getattr(os, "O_DIRECTORY", 0)
ROOT_OPEN_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
PASS_MESSAGE = "PASS: the draft holds the exact expected disclosure block."


def load_hook():
    """Load the reinjection hook by path under a private module name."""
    spec = importlib.util.spec_from_file_location("reinject_disclosure_check", HOOK_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def resolve_scratch_path(value: str) -> Path:
    """Return one repository-relative path to a file directly inside a session folder."""
    if not value or Path(value).is_absolute():
        raise ValueError(f"{value!r} must be a repository-relative path below .scratch/")
    # The component walk runs before `resolve()`. The containment check then
    # sees only a path with no link and no parent step.
    reject_unsafe_components(value)
    resolved = (REPOSITORY_ROOT / value).resolve()
    if not resolved.is_relative_to(SCRATCH_ROOT.resolve()):
        raise ValueError(f"{value!r} resolves outside .scratch/")
    if not resolved.is_file():
        raise ValueError(f"{value!r} is not a regular file")
    if resolved.parent.parent != SCRATCH_ROOT.resolve():
        raise ValueError(f"{value!r} must name a file directly inside one "
                         ".scratch/<session id>/ folder")
    return resolved


def reject_unsafe_components(value: str) -> None:
    """Reject a parent step or a link in any component of one relative path."""
    parts = Path(value).parts
    if ".." in parts:
        raise ValueError(f"{value!r} holds a parent step")
    current = REPOSITORY_ROOT
    for part in parts:
        current = current / part
        if current.is_symlink():
            raise ValueError(describe_link(value, current))


def describe_link(value: str, link: Path) -> str:
    """Return the rejection message for one link component of `value`."""
    if not link.resolve().is_relative_to(SCRATCH_ROOT.resolve()):
        return f"{value!r} resolves outside .scratch/ through a link"
    return f"{value!r} passes through a link"


def read_bounded_text(path: Path) -> str:
    """Return the UTF-8 text of one file no larger than MAX_INPUT_BYTES.

    The open refuses a link where the platform offers `O_NOFOLLOW`.
    """
    return read_descriptor_text(os.open(path, FILE_OPEN_FLAGS), path.name)


def open_scratch_file(value: str) -> int:
    """Open one validated relative path one component at a time.

    A process can swap a folder for a link after the path checks. Each
    component opens relative to the folder before it and refuses a link, so
    a swapped folder fails the open. A platform without `dir_fd` opens or
    without `O_NOFOLLOW` cannot do that, so the checker refuses to read.
    The hook writes no source file on such a platform.
    """
    if os.open not in os.supports_dir_fd or not hasattr(os, "O_NOFOLLOW"):
        raise ValueError("this platform cannot open the file without following a link")
    *folders, name = Path(value).parts
    current = os.open(REPOSITORY_ROOT, ROOT_OPEN_FLAGS)
    try:
        for folder in folders:
            parent = current
            # A failed close of the parent still leaves the child owned below.
            current = os.open(folder, FOLDER_OPEN_FLAGS, dir_fd=parent)
            os.close(parent)
        return os.open(name, FILE_OPEN_FLAGS, dir_fd=current)
    finally:
        os.close(current)


def read_descriptor_text(descriptor: int, name: str) -> str:
    """Return the UTF-8 text of one open file no larger than MAX_INPUT_BYTES.

    The size check reads the opened file. A file can grow after that check.
    The read takes one byte past the cap, and a read past the cap fails the
    same way.
    """
    with os.fdopen(descriptor, "rb") as handle:
        if os.fstat(handle.fileno()).st_size > MAX_INPUT_BYTES:
            raise ValueError(f"{name} exceeds {MAX_INPUT_BYTES} bytes")
        data = handle.read(MAX_INPUT_BYTES + 1)
    if len(data) > MAX_INPUT_BYTES:
        raise ValueError(f"{name} exceeds {MAX_INPUT_BYTES} bytes")
    return data.decode("utf-8").replace("\r\n", "\n")


def check_scope(expected_path: Path, draft_path: Path, hook) -> None:
    """Require the hook's file name and one shared session folder for both files."""
    if expected_path.name != hook.DISCLOSURE_SOURCE_NAME:
        raise ValueError(f"the expected file must be the hook's {hook.DISCLOSURE_SOURCE_NAME}")
    if draft_path.parent != expected_path.parent:
        raise ValueError("the draft must sit in the same session folder as the expected file")


def format_report(hook, draft: str, expected: str) -> str:
    """Return the divergence note and excerpts for one failing draft."""
    kind, offset = hook.classify_divergence([draft], expected)
    _found, body = hook.latest_disclosure_body([draft])
    copied = (body or "").strip("\n")
    target = expected.strip("\n")
    actual_start = 0 if kind == hook.DIVERGENCE_MISSING_HEAD else min(offset, len(copied))
    return "\n".join((
        hook.DIVERGENCE_NOTE.format(kind=kind, offset=offset),
        f"Expected: {target[offset:offset + EXCERPT_CHARS]!r}",
        f"Actual: {copied[actual_start:actual_start + EXCERPT_CHARS]!r}",
        "Copy the block again from the expected file. Report this output.",
    ))


def check_disclosure(expected_value: str, draft_value: str) -> int:
    """Compare one draft with the expected block file and print the result."""
    hook = load_hook()
    expected_path = resolve_scratch_path(expected_value)
    draft_path = resolve_scratch_path(draft_value)
    check_scope(expected_path, draft_path, hook)
    expected_text = read_descriptor_text(open_scratch_file(expected_value), expected_path.name)
    expected = hook.block_body(expected_text)
    if expected is None:
        raise ValueError("the expected file holds no closed disclosure block")
    draft = read_descriptor_text(open_scratch_file(draft_value), draft_path.name)
    if hook.has_disclosure_block(draft, expected):
        print(PASS_MESSAGE)
        return PASS_EXIT
    print(format_report(hook, draft, expected))
    return MISMATCH_EXIT


def main() -> int:
    """Parse arguments and run one disclosure comparison."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--expected", required=True,
                        help="expected block file below .scratch/")
    parser.add_argument("--disclosure", required=True,
                        help="saved draft reply below .scratch/")
    args = parser.parse_args()
    try:
        return check_disclosure(args.expected, args.disclosure)
    except (OSError, UnicodeDecodeError, ValueError) as error:
        print(f"check_compaction_disclosure: {error}. Pass two files below .scratch/. "
              "The expected file comes from the reinjection hook.", file=sys.stderr)
        return USAGE_EXIT


if __name__ == "__main__":
    sys.exit(main())
