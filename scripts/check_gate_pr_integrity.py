#!/usr/bin/env python3
"""Require external approval for pull requests that alter gate enforcement."""
import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

APPROVAL_LABEL = "gate-change-approved"
MAX_LABEL_BYTES = 4096
MAX_TIMELINE_BYTES = 1024 * 1024
SHA_PATTERN = re.compile(r"[0-9a-f]{40,64}")
TIMESTAMP_PATTERN = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
TIMESTAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
HUMAN_ACTOR_TYPE = "User"
STALE_APPROVAL_MESSAGE = (
    f"the {APPROVAL_LABEL} label predates the latest push. Review the current "
    "head, then remove and re-add the label")
# A label alone shows no time of approval. Without the timeline the check
# cannot tell a current approval from one applied before the latest push.
MISSING_TIMELINE_MESSAGE = (
    f"protected gate changes need the approval timeline to verify the {APPROVAL_LABEL} "
    "label. Pass --timeline-json from the gate integrity workflow")
PROTECTED_PREFIXES = (
    "hooks/",
    ".claude/",
    ".codex/",
    ".agents/",
    ".gemini/",
    ".github/workflows/",
    "docs/agent-policy/",
    "skills/",
    # The pi decision broker and the pi extension gate every pi tool call.
    "broker/",
    "integrations/pi/",
    # pi loads project extensions from .pi/ after project trust. A write
    # there decides whether the pi gates load at all.
    ".pi/",
)
PROTECTED_FILES = frozenset({
    ".compliance-tree-exemptions.json",
    ".github/CODEOWNERS",
    ".local-path-allowlist",
    ".pre-commit-config.yaml",
    "AGENTS.md",
    "CODEOWNERS",
    "Makefile",
    "docs/CODEOWNERS",
    "requirements-checkers.txt",
    "shared-files.json",
    # Trusted base jobs load these modules and data files.
    # tests/test_trusted_script_protection.py walks the imports and fails on
    # a loaded module that this set omits.
    "scripts/_commit_trailers.py",
    "scripts/_hash_algorithm.py",
    "scripts/_skill_sync.py",
    "scripts/_yaml_lines.py",
    "scripts/banned_models.txt",
    "scripts/branch_name_bans.txt",
    "scripts/check_agent_prose_gate.py",
    "scripts/check_banned_agents.py",
    "scripts/check_branch_name.py",
    "scripts/check_commit_attribution.py",
    "scripts/check_commit_message.py",
    "scripts/check_compliance_tree.py",
    "scripts/check_conflict_markers.py",
    "scripts/check_dockerfile_root.py",
    "scripts/check_gate_adoption.py",
    "scripts/check_gate_pr_integrity.py",
    "scripts/check_git_identity.py",
    "scripts/check_hook_coverage.py",
    "scripts/check_hook_launchers.py",
    "scripts/check_native_hook_launchers.py",
    "scripts/check_local_paths.py",
    "scripts/check_persist_credentials.py",
    "scripts/check_policy_size.py",
    "scripts/check_pr_base.py",
    "scripts/check_secrets_heuristic.py",
    "scripts/check_weak_hashing.py",
    "scripts/complete_gate_adoption.py",
    "scripts/delete_zone_path.py",
    "scripts/handoff_policy.py",
    "scripts/merge_checked.py",
    "scripts/prose_bans.txt",
    "scripts/prose_policy.py",
    "scripts/read_git_state.py",
    "scripts/release.py",
    "scripts/run_tests.py",
    "scripts/sync.py",
    "scripts/trusted_bot_identities.py",
    "scripts/trusted_gh.py",
    "scripts/trusted_git.py",
    "scripts/verify_gate_modules.py",
    "tests/test_check_local_paths.py",
})
FETCH_TIMEOUT_SECONDS = 30
GIT_TIMEOUT_SECONDS = 10
# An adopter extends the protected set through this file on the base branch.
# The file sits under `hooks/`, so a change to it already needs the label. The
# checker reads only the base copy, so a pull request cannot widen or narrow
# its own gate.
LOCAL_PROTECTED_LIST = "hooks/protected-paths.local.txt"
MAX_LOCAL_LIST_BYTES = 8192
MAX_LOCAL_LIST_ENTRIES = 256
LOCAL_LIST_COMMENT = "#"
# `git ls-tree -l` prints mode, type, object, and size before the tab.
LS_TREE_LONG_FIELDS = 4
LS_TREE_TYPE = 1
LS_TREE_SIZE = 3
# macOS and Windows checkouts load `Hooks/x.py` as `hooks/x.py`, so matching
# ignores case.
FOLDED_PREFIXES = tuple(prefix.casefold() for prefix in PROTECTED_PREFIXES)
FOLDED_FILES = frozenset(path.casefold() for path in PROTECTED_FILES)


def requires_approval(paths: list[str], extra_prefixes: tuple = (),
                      extra_files: frozenset = frozenset()) -> bool:
    """Return whether changed paths reach gate-enforcement surfaces.

    `extra_prefixes` and `extra_files` hold case-folded adopter entries.
    """
    prefixes = FOLDED_PREFIXES + tuple(extra_prefixes)
    files = FOLDED_FILES | frozenset(extra_files)
    return any(
        path.casefold() in files or path.casefold().startswith(prefixes)
        for path in paths
    )


def _local_entry(line: str, number: int) -> str:
    """Return one validated, case-folded adopter entry or raise ValueError."""
    entry = line.strip()
    location = f"{LOCAL_PROTECTED_LIST} line {number}"
    if not entry.isascii():
        raise ValueError(f"{location} holds a character outside ASCII")
    if "\\" in entry or entry.startswith("/"):
        raise ValueError(f"{location} is not a repository-relative path")
    if ".." in Path(entry).parts:
        raise ValueError(f"{location} reaches outside the repository")
    return entry.casefold()


def parse_local_protected_paths(text: str) -> tuple:
    """Return (prefixes, files) from the adopter list text or raise ValueError."""
    if len(text.encode("utf-8")) > MAX_LOCAL_LIST_BYTES:
        raise ValueError(f"{LOCAL_PROTECTED_LIST} exceeds {MAX_LOCAL_LIST_BYTES} bytes")
    entries = []
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip() or line.lstrip().startswith(LOCAL_LIST_COMMENT):
            continue
        entries.append(_local_entry(line, number))
    if len(entries) > MAX_LOCAL_LIST_ENTRIES:
        raise ValueError(f"{LOCAL_PROTECTED_LIST} holds more than {MAX_LOCAL_LIST_ENTRIES} entries")
    prefixes = tuple(entry for entry in entries if entry.endswith("/"))
    files = frozenset(entry for entry in entries if not entry.endswith("/"))
    return prefixes, files


def _check_local_list_object(entries: list) -> None:
    """Raise ValueError unless the listing names one blob within the size bound."""
    if len(entries) != 1:
        raise ValueError(f"{LOCAL_PROTECTED_LIST} is not one file on the base revision")
    metadata, _separator, _name = entries[0].partition("\t")
    fields = metadata.split()
    if len(fields) != LS_TREE_LONG_FIELDS or fields[LS_TREE_TYPE] != "blob":
        raise ValueError(f"{LOCAL_PROTECTED_LIST} is not a regular file on the base revision")
    size = fields[LS_TREE_SIZE]
    if not size.isdigit() or int(size) > MAX_LOCAL_LIST_BYTES:
        raise ValueError(f"{LOCAL_PROTECTED_LIST} exceeds {MAX_LOCAL_LIST_BYTES} bytes")


def read_local_protected_paths(root: Path, base: str) -> tuple:
    """Return the adopter entries recorded on the base revision.

    A base revision without the file adds nothing. Any other read failure
    raises, so the check fails closed.
    """
    # `ls-tree -l` prints nothing for an absent path and fails only for a bad
    # revision, so the check does not depend on the text of a Git error. It
    # also reports the object type and size before any content is read.
    listing = _run(["git", "ls-tree", "-l", base, "--", LOCAL_PROTECTED_LIST],
                   root, GIT_TIMEOUT_SECONDS)
    if listing.returncode != 0:
        raise RuntimeError("Git could not list the base revision")
    entries = listing.stdout.splitlines()
    if not entries:
        return (), frozenset()
    _check_local_list_object(entries)
    result = _run(["git", "show", f"{base}:{LOCAL_PROTECTED_LIST}"], root, GIT_TIMEOUT_SECONDS)
    if result.returncode != 0:
        raise RuntimeError(f"Git could not read {LOCAL_PROTECTED_LIST} from the base revision")
    return parse_local_protected_paths(result.stdout)


def has_approval_label(labels: list[str]) -> bool:
    """Return whether trusted pull request metadata contains the exact label."""
    return APPROVAL_LABEL in labels


def _timestamp(value: object) -> datetime:
    """Parse one GitHub UTC timestamp in its fixed API form."""
    if not isinstance(value, str) or not TIMESTAMP_PATTERN.fullmatch(value):
        raise ValueError("timeline timestamp is malformed")
    return datetime.strptime(value, TIMESTAMP_FORMAT).replace(tzinfo=timezone.utc)


def _validate_event(event: object) -> None:
    """Reject one timeline event that lacks a required typed field."""
    if not isinstance(event, dict):
        raise ValueError("timeline event must be an object")
    if not isinstance(event.get("event"), str) or not isinstance(event.get("actor_type"), str):
        raise ValueError("timeline event lacks a type or actor type")
    if event.get("label") is not None and not isinstance(event["label"], str):
        raise ValueError("timeline event label must be a string or null")
    _timestamp(event.get("created_at"))


def _validate_push(push: object) -> None:
    """Reject one head branch push record without a commit ID or a time."""
    if not isinstance(push, dict):
        raise ValueError("head push must be an object")
    after = push.get("after")
    if not isinstance(after, str) or not SHA_PATTERN.fullmatch(after):
        raise ValueError("head push names no commit")
    _timestamp(push.get("timestamp"))


def load_timeline(path: Path) -> dict:
    """Read one bounded approval timeline and reject incomplete data."""
    with open(path, "rb") as handle:
        content = handle.read(MAX_TIMELINE_BYTES + 1)
    if len(content) > MAX_TIMELINE_BYTES:
        raise ValueError("timeline data exceeds the size limit")
    document = json.loads(content.decode("utf-8"))
    if not isinstance(document, dict):
        raise ValueError("timeline data must be a JSON object")
    events = document.get("events")
    suite_times = document.get("head_suite_times")
    if not isinstance(events, list) or not isinstance(suite_times, list):
        raise ValueError("timeline data lacks events or head suite times")
    pushes = document.get("head_pushes")
    if not isinstance(pushes, list):
        raise ValueError("timeline data lacks head pushes. Update the gate integrity workflow")
    for event in events:
        _validate_event(event)
    for push in pushes:
        _validate_push(push)
    for value in suite_times:
        _timestamp(value)
    return document


def _head_pushed_at(pushes: list, head: str):
    """Return when the head branch last moved, or None when it moved to another commit.

    Two pushes can share one second. Every push in the newest second must
    then name the head, because the record order carries no proof.
    """
    if not pushes:
        return None
    newest = max(_timestamp(push["timestamp"]) for push in pushes)
    last_commits = {push["after"] for push in pushes if _timestamp(push["timestamp"]) == newest}
    return newest if last_commits == {head} else None


def approval_is_current(document: dict, head: str = "") -> bool:
    """Return whether a person applied the label after the head last changed.

    GitHub records each push to the head branch with its time and commit.
    A check suite time alone proves nothing, because the same commit can
    gain a suite earlier through another branch. Commit dates are
    author-controlled.
    """
    pushed_at = _head_pushed_at(document.get("head_pushes", []), head)
    suite_times = [_timestamp(value) for value in document["head_suite_times"]]
    if pushed_at is None or not suite_times:
        return False
    events = document["events"]
    barriers = [pushed_at, min(suite_times)] + [
        _timestamp(event["created_at"]) for event in events
        if event["event"] == "head_ref_force_pushed"]
    approvals = [
        _timestamp(event["created_at"]) for event in events
        if event["event"] == "labeled" and event["label"] == APPROVAL_LABEL
        and event["actor_type"] == HUMAN_ACTOR_TYPE]
    if not approvals:
        return False
    approved_at = max(approvals)
    removed = any(
        event["event"] == "unlabeled" and event["label"] == APPROVAL_LABEL
        and _timestamp(event["created_at"]) >= approved_at
        for event in events)
    return not removed and approved_at > max(barriers)


def _approval_failure(paths: list[str], labels: list[str], timeline,
                      local_entries: tuple = ((), frozenset()), head: str = "") -> str:
    """Return why protected changes lack current approval, or an empty string."""
    extra_prefixes, extra_files = local_entries
    if not requires_approval(paths, extra_prefixes, extra_files):
        return ""
    if not has_approval_label(labels):
        return f"protected gate changes require the {APPROVAL_LABEL} label"
    if timeline is None:
        return MISSING_TIMELINE_MESSAGE
    if not approval_is_current(timeline, head):
        return STALE_APPROVAL_MESSAGE
    return ""


def _revision(value: str) -> str:
    """Validate one immutable Git object identifier."""
    if not SHA_PATTERN.fullmatch(value):
        raise ValueError("revision must be a 40 to 64 character lowercase SHA")
    return value


def _labels(value: str) -> list[str]:
    """Parse bounded pull request labels as untrusted JSON data."""
    if len(value.encode("utf-8")) > MAX_LABEL_BYTES:
        raise ValueError("label data exceeds the size limit")
    parsed = json.loads(value)
    if not isinstance(parsed, list) or not all(isinstance(item, str) for item in parsed):
        raise ValueError("label data must be a JSON string list")
    return parsed


def _run(command: list[str], root: Path, timeout: int) -> subprocess.CompletedProcess:
    """Run one fixed argument-array command with bounded text output."""
    return subprocess.run(
        command,
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )


def _fetch_head(root: Path, number: int) -> None:
    """Fetch one validated pull request head through the trusted Git wrapper."""
    wrapper = root / "scripts" / "trusted_git.py"
    refspec = f"refs/pull/{number}/head"
    result = _run(
        [sys.executable, "-E", "-s", str(wrapper), "fetch", ".", "origin", refspec],
        root,
        FETCH_TIMEOUT_SECONDS,
    )
    if result.returncode != 0:
        raise RuntimeError("trusted fetch of the pull request head failed")


def _has_revision(root: Path, revision: str) -> bool:
    """Return whether one validated commit already exists locally."""
    result = _run(
        ["git", "cat-file", "-e", f"{revision}^{{commit}}"],
        root,
        GIT_TIMEOUT_SECONDS,
    )
    return result.returncode == 0


def _changed_paths(root: Path, base: str, head: str) -> list[str]:
    """Return validated repository-relative paths changed by one pull request."""
    result = _run(
        ["git", "diff", "--name-only", "--no-renames", base, head],
        root,
        GIT_TIMEOUT_SECONDS,
    )
    if result.returncode != 0:
        raise RuntimeError("Git could not list pull request changes")
    paths = [line for line in result.stdout.splitlines() if line]
    if any("\\" in path or path.startswith("/") or ".." in Path(path).parts for path in paths):
        raise ValueError("changed path is not a safe repository-relative path")
    return paths


def main(argv: list[str]) -> int:
    """Fail unapproved protected changes using trusted base-branch code."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", required=True)
    parser.add_argument("--head", required=True)
    parser.add_argument("--pr-number", required=True, type=int)
    parser.add_argument("--labels-json", required=True)
    parser.add_argument("--timeline-json")
    options = parser.parse_args(argv)
    try:
        base = _revision(options.base)
        head = _revision(options.head)
        if options.pr_number < 1:
            raise ValueError("pull request number must be positive")
        labels = _labels(options.labels_json)
        timeline = (load_timeline(Path(options.timeline_json))
                    if options.timeline_json is not None else None)
        root = Path.cwd().resolve(strict=True)
        if not _has_revision(root, head):
            _fetch_head(root, options.pr_number)
        paths = _changed_paths(root, base, head)
        local_entries = read_local_protected_paths(root, base)
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as error:
        print(f"gate integrity check failed: {error}", file=sys.stderr)
        return 1
    failure = _approval_failure(paths, labels, timeline, local_entries, head)
    if failure:
        print(failure, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
