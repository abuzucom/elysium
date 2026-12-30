#!/usr/bin/env python3
"""Shared decision logic for the shell gates.

Not part of AGENTS.md. AGENTS.md stays independent of any one tool.
Synchronization copies it unchanged to non-Claude tools. This module holds everything the Bash, PowerShell, and CMD gates
decide identically, so the gates cannot drift: payload reading and field-type
validation, the deny and ask emission, the ask-to-deny downgrade for an
unattended session, root-target detection, and the whole git classification.

Each gate keeps only what its shell spells differently:
- how a command splits into tokens
- where one statement ends
- the wrappers and redirections that lead a command
- how a delete's flags are written

All gates call this module for shared decisions.

Each hook entry point removes `hooks/` from the front of `sys.path` and
appends it at the end, so `import _gate_core` resolves with no packaging and
the standard library keeps precedence over any file in `hooks/`. A gate that cannot import
this module must fail closed instead of crashing. Claude Code treats a
non-zero exit other than 2 as a non-blocking error. That error lets the
command proceed.
"""
import ast
import base64
import binascii
import fnmatch
import importlib.util
import json
import ntpath
import os
import posixpath
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from functools import lru_cache
from pathlib import Path

INTERACTIVE_MODES = frozenset({"default", "plan", "acceptEdits", "auto"})
AMBIGUOUS_MARKERS = ("$", "`")
FILESYSTEM_ROOTS = frozenset({"//", "/*"})
# A UNC share root is \\\\server\\share, so at most two components; a drive
# root includes a separator, such as C:\\. Both name a whole volume.
UNC_SHARE_ROOT_PARTS = 2
DRIVE_ROOT_LENGTH = 2
MAX_GIT_CONFIG_COUNT = 1000
MAX_GIT_ALIAS_DEPTH = 10
# The longest command text the shell parsers read. Both parsers import it.
MAX_COMMAND_CHARACTERS = 65536
# A worktree .git file holds "gitdir: <path>". PATH_MAX on Linux is 4096,
# so a longer pointer cannot name a real directory.
MAX_GITDIR_POINTER_CHARACTERS = 4096
GITHUB_DOMAINS = frozenset({"github.com", "githubusercontent.com"})
CONFIG_READ_TIMEOUT_SECONDS = 5
CONFIG_READ_ENVIRONMENT = frozenset({
    "PATH", "SYSTEMROOT", "WINDIR", "HOME", "USERPROFILE", "HOMEDRIVE", "HOMEPATH",
    "XDG_CONFIG_HOME", "LANG", "LC_ALL", "GIT_CONFIG_NOSYSTEM", "GIT_CONFIG_SYSTEM",
    "GIT_CONFIG_GLOBAL", "GIT_CONFIG_COUNT", "GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE",
    "GIT_CEILING_DIRECTORIES", "GIT_DISCOVERY_ACROSS_FILESYSTEM",
})
GIT_SHORT_OPTION_VALUE_INDEX = 2
# section.subsection.key is the shortest shape a driver name takes.
GIT_CONFIG_SUBSECTION_PARTS = 3
# Latin-1 renders as \\xNN; everything above it needs \\uNNNN.
MAX_LATIN1_CODEPOINT = 0xFF
# A forge delete reads as "<noun> delete <target>", so two words minimum.
FORGE_DELETE_MIN_WORDS = 2
# Only the leading words of a forge command can name the delete action.
FORGE_DELETE_SEARCH_WORDS = 3
POLICY_DENIAL_EXIT_CODE = 2
# An option and its separate value occupy two argument tokens.
OPTION_WITH_VALUE_TOKEN_COUNT = 2
# A short option is a dash and one letter, such as -R.
SHORT_OPTION_LENGTH = 2
# The deployment path follows the "pages deploy" words.
PAGES_DEPLOY_PATH_INDEX = 2
SLASH_DRIVE_PREFIX_LENGTH = len("/c:")
WINDOWS_DRIVE_PREFIX_LENGTH = len("c:/")
UTF16_CODE_UNIT_BYTES = 2
DOUBLE_QUOTE = '"'
# Each pair holds a parameter name and its shortest unambiguous prefix length.
INVOKE_COMMAND_REMOTE_PARAMETERS = (("computername", 3), ("session", 4),
                                    ("connectionuri", 4), ("hostname", 2))
TRANSFERTYPE_MIN_PREFIX_LENGTH = 9
# A denylist family line reads "family <name>".
DENYLIST_FAMILY_FIELD_COUNT = 2
# A GitHub CLI command path is a noun and an action.
GH_COMMAND_PATH_WORDS = 2
# A repository target reads owner/name, optionally after a host segment.
REPOSITORY_SEGMENT_COUNT = 2
HOSTED_REPOSITORY_SEGMENT_COUNT = 3
# The gh arguments follow the wrapper script path and the "run" word.
TRUSTED_GH_ARGUMENT_OFFSET = 2
# Directories that take the machine with them on removal. These deny instead
# of asking: putting "delete /etc?" in front of a person is not consent, it
# is an invitation to a mistake nobody can undo.
SYSTEM_ROOTS = frozenset({
    "/", "/bin", "/boot", "/dev", "/etc", "/home", "/lib", "/lib32",
    "/lib64", "/libx32", "/media", "/mnt", "/opt", "/proc", "/root",
    "/run", "/sbin", "/srv", "/sys", "/temp", "/tmp", "/usr", "/var",
    "/system", "/library", "/applications", "/volumes", "/users",
    "/private", "/cores",
})

HOME_PREFIXES = ("~", "$HOME", "${HOME}", "$env:USERPROFILE",
                 "$Env:USERPROFILE", "%USERPROFILE%", "%HOMEPATH%")
GIT_VALUE_OPTIONS = frozenset({
    "-C", "-c", "--exec-path", "--git-dir", "--work-tree", "--namespace",
    "--config-env", "--super-prefix",
})
HISTORY_SUBCOMMANDS = {
    "rebase": "git rebase: this rewrites history",
    "filter-branch": "git filter-branch: this rewrites history",
    "filter-repo": "git filter-repo: this rewrites history",
}
STRENGTH = {"": 0, "ask": 1, "deny": 2}


def require_str(value):
    """Return `value` when it is a string, otherwise None.

    A gate that reads a field without checking its type crashes on a number
    or a list, and a crash is an exit code Claude Code ignores.
    """
    return value if isinstance(value, str) else None


def is_ambiguous(token: str) -> bool:
    """Return True if the token hides its value behind shell expansion."""
    return any(marker in token for marker in AMBIGUOUS_MARKERS)


def is_short_group(token: str) -> bool:
    """Return True if the token is a bundle of short flags such as -Rf."""
    return token.startswith("-") and not token.startswith("--") and len(token) > 1


def long_option_matches(token: str, option: str) -> bool:
    """Return True if `token` names `option` or a prefix git or getopt accepts.

    git parse-options and GNU getopt_long accept any unique prefix of a long
    option, so `--forc` is `--force`. An ambiguous prefix makes the tool
    exit with an error, so reading it as the gated option only over-asks.
    """
    name = token.split("=", 1)[0]
    return (name.startswith("--") and len(name) > len("--")
            and option.startswith(name))


def _is_drive_root(token: str) -> bool:
    """Return True for the root of any drive or share.

    C:\\, D:/, and \\\\server\\share name a whole volume. A bare C: names
    the current directory on that drive and is not a volume root.
    """
    candidate = token.strip().strip('"').strip("'")
    if candidate.startswith("\\\\") or candidate.startswith("//"):
        parts = [part for part in candidate.replace("\\", "/").split("/") if part]
        return len(parts) <= UNC_SHARE_ROOT_PARTS
    normalized = ntpath.normpath(candidate.replace("/", "\\"))
    return (len(normalized) == DRIVE_ROOT_LENGTH + 1
            and normalized[0].isalpha()
            and normalized[1:] == ":\\")


def _is_system_root(token: str) -> bool:
    """Return True if the token names a system directory itself.

    A path inside one is an ordinary recursive delete and still asks. The
    directory itself is not a target any workflow has.
    """
    candidate = token.strip().strip('"').strip("'").replace("\\", "/")
    if not candidate:
        return False
    # posixpath, not os.path: on Windows os.path.normpath("/etc") returns
    # "\\etc", so a check anchored on a leading slash rejects every POSIX
    # system root on the platform where a Windows agent runs.
    normalized = posixpath.normpath(candidate).lower()
    if not normalized.startswith("/"):
        return False
    return normalized in SYSTEM_ROOTS


def is_root_target(token: str) -> bool:
    """Return True if the token names the filesystem root or a home directory."""
    if _is_system_root(token) or _is_drive_root(token):
        return True
    return token in FILESYSTEM_ROOTS or token.startswith(HOME_PREFIXES)


def strongest(first: tuple, second: tuple) -> tuple:
    """Return whichever (decision, reason) pair carries the stronger decision."""
    return second if STRENGTH[second[0]] > STRENGTH[first[0]] else first


def delete_verdict(recursive: bool, operands: list, noun: str) -> tuple:
    """Return (decision, reason) for a recursive delete over `operands`.

    Each shell parses its own flags and hands the result here, so `rm -Rf`
    and `Remove-Item -Recurse -Force` reach the same answer. `noun` carries
    the caller's own wording, so each gate names the command its user typed.
    """
    if not recursive:
        return "", ""
    if any(is_root_target(operand) for operand in operands):
        return "deny", f"{noun} targeting / or the home directory"
    return "ask", f"{noun}: Rule 2 gates every target, including one this session created"


def git_subcommand(args: list) -> tuple:
    """Return (subcommand, remaining args) after skipping git's global options."""
    index = 0
    while index < len(args):
        token = args[index]
        if not token.startswith("-"):
            return token, args[index + 1:]
        if token.split("=", 1)[0] in GIT_VALUE_OPTIONS and "=" not in token:
            index += OPTION_WITH_VALUE_TOKEN_COUNT
        else:
            index += 1
    return "", []


def _push_flag_reason(token: str, name: str) -> str:
    """Return why a git push flag needs consent, or an empty string."""
    if name.startswith("--force") or long_option_matches(name, "--force-with-lease"):
        return "git push with a --force variant: a lease is not consent to rewrite pushed history"
    # forced_push_destination_verdict denies every --mirror push before this runs.
    if long_option_matches(name, "--delete") or (is_short_group(token) and "d" in token):
        return "git push --delete: this removes a published ref"
    if long_option_matches(name, "--prune"):
        return "git push --prune: this deletes every remote ref with no local counterpart"
    return ""


def _push_operand_reason(token: str) -> str:
    """Return why a git push refspec needs consent, or an empty string.

    A refspec deletes or rewrites without carrying any flag: `+HEAD:main`
    forces. `:main` pushes an empty source that deletes the remote ref.
    """
    if token.startswith("+"):
        return "git push with a forced refspec: this rewrites pushed history"
    if token.startswith(":"):
        return "git push with an empty-source refspec: this deletes the remote ref"
    return ""


def push_ask_reason(token: str, name: str) -> str:
    """Return why a single git push argument needs consent, or an empty string."""
    if token.startswith("-"):
        return _push_flag_reason(token, name)
    return _push_operand_reason(token)


TAG_PUSH_REASON = ("git push sending a tag: agents never create, push, move, "
                   "or delete Git tags. The repository owner pushes release tags")
TAG_REF_PREFIX = "refs/tags/"
ASCII_DIGITS = "0123456789"


def _names_version_tag(side: str) -> bool:
    """Return True for one refspec side shaped like a vX release tag.

    Release tags take the vX.Y.Z form. Ref names compare without case
    because macOS and Windows ref storage ignores case. The tag namespace
    check runs first and covers refs/tags/ and tags/ sides.
    """
    folded = side.casefold()
    return folded[:1] == "v" and folded[1:2] != "" and folded[1:2] in ASCII_DIGITS


TAG_SHORTHAND_PREFIX = "tags/"
BRANCH_REF_PREFIX = "refs/heads/"
PACKED_REFS_NAME = "packed-refs"
REFTABLE_DIRECTORY = "reftable"
MAX_PACKED_REFS_BYTES = 4 * 1024 * 1024
UNRESOLVED_REF_REASON = ("git push names a ref the gate cannot resolve "
                         "safely, so it cannot rule out a tag push")
# git push options with a value that can arrive as the next token.
PUSH_VALUE_OPTIONS = ("--push-option", "--receive-pack", "--exec", "--repo")


def _push_flag_sends_tag(name: str) -> bool:
    """Return True for a git push flag that sends tags."""
    return (long_option_matches(name, "--tags")
            or long_option_matches(name, "--follow-tags"))


def _names_tag_namespace(side: str) -> bool:
    """Return True for one refspec side spelled inside the tag namespace."""
    folded = side.casefold()
    return folded.startswith(TAG_REF_PREFIX) or folded.startswith(TAG_SHORTHAND_PREFIX)


def _push_operands(args: list) -> tuple:
    """Return the non-option operands of a git push and the `--repo` value.

    The `--repo` value is None when the option is absent.
    """
    operands, index, repository = [], 0, None
    while index < len(args):
        token = args[index]
        name, separator, attached = token.partition("=")
        named_option = any(long_option_matches(name, option) for option in PUSH_VALUE_OPTIONS)
        if long_option_matches(name, "--repo"):
            following = args[index + 1] if index + 1 < len(args) else ""
            repository = attached if separator else following
        if token == "-o" or (named_option and not separator):
            index += 1
        elif not token.startswith("-"):
            operands.append(token)
        index += 1
    return operands, repository


def _push_refspecs(args: list) -> list:
    """Return the refspec operands of a git push, without the remote."""
    operands, repository = _push_operands(args)
    return operands if repository is not None else operands[1:]


def _push_remote_operand(args: list) -> str:
    """Return the remote a git push names, or '' when it names none."""
    operands, repository = _push_operands(args)
    if repository is not None:
        return repository
    return operands[0] if operands else ""


def _is_unsafe_ref_name(name: str) -> bool:
    """Return True for a name that could leave the refs directory."""
    return (name.startswith(("/", "\\")) or ":" in name
            or ".." in name.replace("\\", "/").split("/"))


def _read_packed_ref_names(common_dir: str):
    """Return the ref names in packed-refs, or None when unreadable."""
    path = os.path.join(common_dir, PACKED_REFS_NAME)
    try:
        with open(path, "rb") as handle:
            raw = handle.read(MAX_PACKED_REFS_BYTES + 1)
    except FileNotFoundError:
        return frozenset()
    except OSError:
        return None
    if len(raw) > MAX_PACKED_REFS_BYTES:
        return None
    try:
        lines = raw.decode("utf-8").splitlines()
    except UnicodeDecodeError:
        return None
    return frozenset(line.split(" ", 1)[1] for line in lines
                     if " " in line and not line.startswith(("#", "^")))


def _push_ref_store(args: list, cwd: str, environment: list) -> tuple:
    """Return (common_dir, packed ref names) for a push, or (None, reason)."""
    state, reason = _git_global_state(args, cwd, _git_environment(environment or []))
    if state is None:
        return None, reason
    paths, reason = _repo_config_paths(state)
    if paths is None:
        return None, reason
    common_dir = os.path.dirname(paths[0][0])
    if os.path.exists(os.path.join(common_dir, REFTABLE_DIRECTORY)):
        return None, "the repository uses a reftable ref store the gate cannot read"
    packed = _read_packed_ref_names(common_dir)
    if packed is None:
        return None, "the repository packed-refs file could not be read"
    return (common_dir, packed), ""


def _ref_exists(store: tuple, ref: str) -> bool:
    """Return True when a loose or packed ref with this name exists."""
    common_dir, packed = store
    return ref in packed or os.path.isfile(os.path.join(common_dir, *ref.split("/")))


def _source_tag_verdict(source: str, store: tuple) -> str:
    """Return deny, ask, or an empty verdict for one refspec source."""
    if _is_unsafe_ref_name(source):
        return "ask"
    if _ref_exists(store, TAG_REF_PREFIX + source):
        return "deny"
    shaped = _names_version_tag(source)
    return "deny" if shaped and not _ref_exists(store, BRANCH_REF_PREFIX + source) else ""


def _refspec_tag_verdict(refspecs: list, store_reader) -> tuple:
    """Return the strictest tag verdict across refspecs, reading refs once."""
    store, ask = None, ""
    for refspec in refspecs:
        source, _separator, destination = refspec.removeprefix("+").partition(":")
        if _names_tag_namespace(source) or _names_tag_namespace(destination):
            return "deny", TAG_PUSH_REASON
        if _names_version_tag(destination):
            return "deny", TAG_PUSH_REASON
        if not source:
            continue
        if store is None:
            store, reason = store_reader()
        if store is None:
            return "ask", reason
        verdict = _source_tag_verdict(source, store)
        if verdict == "deny":
            return "deny", TAG_PUSH_REASON
        ask = ask or (UNRESOLVED_REF_REASON if verdict else "")
    return ("ask", ask) if ask else ("", "")


PUSH_FORCE_OPTIONS = ("--force", "--force-with-lease", "--force-if-includes")
PUSH_EVERY_BRANCH_OPTIONS = ("--all", "--branches")
PUSH_BRANCH_SHORTHAND_PREFIX = "heads/"
PUSH_UNNAMED_DESTINATIONS = frozenset({"", "head", "@"})
FORCED_STABLE_PUSH_REASON = ("a forced git push to the stable branch `{}` rewrites "
                             "shared history. Rule 2 consent covers feature branches only")
FORCED_UNNAMED_PUSH_REASON = ("a forced git push without a named feature branch "
                              "destination can reach a stable branch. Name the "
                              "destination, for example `git push --force-with-lease "
                              "origin <feature-branch>`")
# A colon cannot appear in a branch name, so this marker never matches a real destination.
CURRENT_BRANCH_DESTINATION = ":current-branch"
CURRENT_BRANCH_SOURCES = frozenset({"head", "@"})
HEAD_BRANCH_PREFIX = "ref: refs/heads/"
MAX_HEAD_FILE_BYTES = 4096
PRIMARY_BRANCH_RECOVERY_STEP = ("Fix hooks/primary-branch.txt, then name a feature "
                                "branch destination")
REPOSITORY_LOCATION_RECOVERY_STEP = ("Fix the repository location, then name a "
                                     "feature branch destination")
FORCED_EVERY_BRANCH_REASON = ("a forced git push of every branch includes the stable "
                              "branches. Push one named feature branch instead")
# Git pushes to origin when no operand or config names another remote.
DEFAULT_PUSH_REMOTE = "origin"
CONFIGURED_PUSH_KEY = "remote.{}.push"
CONFIGURED_PUSH_DENY_REASON = "`{}` in Git config holds a forced refspec, and {}"
CONFIGURED_PUSH_ASK_REASON = ("`{}` in Git config holds a forced refspec. The push "
                              "rewrites published history on the configured feature branch")
CONFIGURED_PUSH_UNREADABLE_REASON = ("a git push with no refspec reads `remote.<name>.push` "
                                     "from Git config, and the gate could not read it ({}). "
                                     "Fix the config, then name the refspec on the command line")
CONFIGURED_MIRROR_UNREADABLE_REASON = ("a git push with no refspec reads `remote.<name>.mirror` "
                                       "from Git config, and the gate could not read it ({}). "
                                       "Fix the value, then push again")
CONFIGURED_MIRROR_KEY = "remote.{}.mirror"
CONFIGURED_MIRROR_INVALID_DETAIL = "`{}` holds a value Git rejects as a boolean"
CONFIGURED_MIRROR_READ_FAILED_REASON = ("a git push with no refspec reads `remote.<name>.mirror` "
                                        "from Git config, and Git could not read it ({}). "
                                        "Check that Git runs and the config files are readable, "
                                        "then push again")
CONFIGURED_MIRROR_READ_FAILED_DETAIL = "`{}`: {}"
# Git exits 128 when it dies on a fatal error. After a successful config
# listing, that exit on the boolean read means Git rejected the value.
GIT_FATAL_EXIT_CODE = 128
# `git config --type=bool` prints `true` or this canonical false word.
GIT_BOOL_FALSE = "false"
GIT_TRUE_WORDS = frozenset({"true", "yes", "on"})
GIT_FALSE_WORDS = frozenset({"false", "no", "off"})
# Git scales a config integer by one trailing unit letter.
GIT_INTEGER_UNIT_SUFFIXES = "kmg"


def _push_flag_tokens(args: list) -> list:
    """Return the option tokens of a git push, without option values."""
    flags, index = [], 0
    while index < len(args):
        token = args[index]
        name = token.split("=", 1)[0]
        takes_value = any(long_option_matches(name, option) for option in PUSH_VALUE_OPTIONS)
        if token.startswith("-"):
            flags.append(token)
        if token == "-o" or (takes_value and "=" not in token):
            index += 1
        index += 1
    return flags


def _push_flags_force(flags: list) -> bool:
    """Return True when a push option forces every refspec."""
    for token in flags:
        name = token.split("=", 1)[0]
        if any(long_option_matches(name, option) for option in PUSH_FORCE_OPTIONS):
            return True
        if is_short_group(token) and "f" in token:
            return True
    return False


def _push_destination_name(refspec: str) -> str:
    """Return the casefolded branch name a refspec writes on the remote.

    A `HEAD` or `@` with no colon pushes the checked-out branch to the remote
    branch of the same name. It maps to a marker that the caller resolves.
    """
    source, separator, destination = refspec.removeprefix("+").partition(":")
    if not separator and source.casefold() in CURRENT_BRANCH_SOURCES:
        return CURRENT_BRANCH_DESTINATION
    name = (destination if separator else source).casefold()
    for prefix in (BRANCH_REF_PREFIX, PUSH_BRANCH_SHORTHAND_PREFIX):
        name = name.removeprefix(prefix)
    return name


def _head_git_dir(state: dict) -> str:
    """Return the git directory that holds the target repository HEAD, or ''."""
    if state["git_dir"]:
        return state["git_dir"]
    dot_git, _reason = _discover_dot_git(state["cwd"])
    if not dot_git or os.path.isdir(dot_git):
        return dot_git or ""
    pointer = _read_gitdir_pointer(dot_git, "gitdir")
    return os.path.realpath(os.path.join(os.path.dirname(dot_git), pointer)) if pointer else ""


def _current_branch_name(state: dict) -> str:
    """Return the casefolded branch the target HEAD names, or '' for none."""
    return _current_branch_ref(state).casefold()


def _current_branch_ref(state: dict) -> str:
    """Return the branch the target repository HEAD names with its case, or ''."""
    git_dir = _head_git_dir(state)
    if not git_dir:
        return ""
    try:
        with open(os.path.join(git_dir, "HEAD"), "rb") as handle:
            raw = handle.read(MAX_HEAD_FILE_BYTES + 1)
    except OSError:
        # An unreadable HEAD names no branch, so the push stays unnamed and denies.
        return ""
    text = raw.decode("utf-8", errors="replace").strip()
    if len(raw) > MAX_HEAD_FILE_BYTES or not text.startswith(HEAD_BRANCH_PREFIX):
        return ""
    return text[len(HEAD_BRANCH_PREFIX):]


def _forced_destination_reason(destinations: list, cwd: str, global_args: list,
                               environment: list) -> str:
    """Return why forced destinations deny, or an empty string."""
    if any(name in PUSH_UNNAMED_DESTINATIONS or "*" in name for name in destinations):
        return FORCED_UNNAMED_PUSH_REASON
    state, reason = _git_global_state(global_args or [], cwd,
                                      _git_environment(environment or []))
    if state is None:
        return f"{reason}. {REPOSITORY_LOCATION_RECOVERY_STEP}"
    if CURRENT_BRANCH_DESTINATION in destinations:
        branch = _current_branch_name(state)
        if not branch:
            return FORCED_UNNAMED_PUSH_REASON
        destinations = [branch if name == CURRENT_BRANCH_DESTINATION else name
                        for name in destinations]
    try:
        stable = stable_branches(state["work_tree"] or state["cwd"])
    except ValueError as error:
        return f"{error}. {PRIMARY_BRANCH_RECOVERY_STEP}"
    protected = {name.casefold() for name in stable} | {"master"}
    for name in destinations:
        if name in protected:
            return FORCED_STABLE_PUSH_REASON.format(name)
    return ""


def _config_values(pairs: list, section: str, subsection: str, variable: str) -> list:
    """Return every config value for one key, in Git's read order.

    Git matches section and variable names without case. A subsection, such
    as a branch or remote name, matches only with its exact case.
    """
    matches = []
    for key, value in pairs:
        head, _dot, tail = key.partition(".")
        middle, _dot, name = tail.rpartition(".")
        if (head.casefold() == section and name.casefold() == variable
                and middle == subsection):
            matches.append(value)
    return matches


def _config_value(pairs: list, section: str, subsection: str, variable: str) -> str:
    """Return the last config value for one key, or '' for none."""
    values = _config_values(pairs, section, subsection, variable)
    return values[-1] if values else ""


def _push_remote_name(args: list, pairs: list, state: dict) -> str:
    """Return the remote a git push writes, resolved the way Git resolves it."""
    explicit = _push_remote_operand(args)
    if explicit:
        return explicit
    branch = _current_branch_ref(state)
    lookups = ((("branch", branch, "pushremote"), ("remote", "", "pushdefault"),
                ("branch", branch, "remote"))
               if branch else (("remote", "", "pushdefault"),))
    for section, subsection, variable in lookups:
        value = _config_value(pairs, section, subsection, variable)
        if value:
            return value
    return DEFAULT_PUSH_REMOTE


def _push_config_environment(environment: list) -> dict:
    """Return the process environment with the command's own assignments applied."""
    config_environment = dict(os.environ)
    config_environment.update(_assignment_map(environment or []))
    return config_environment


def _configured_push_pairs(cwd: str, global_args: list, environment: list,
                           unreadable_reason: str = CONFIGURED_PUSH_UNREADABLE_REASON) -> tuple:
    """Return (pairs, state, reason) for the config a plain git push reads.

    `unreadable_reason` names the config key the caller reads when the config
    read fails.
    """
    config_environment = _push_config_environment(environment)
    state, reason = _git_global_state(global_args or [], cwd,
                                      _git_environment(environment or []))
    if state is None:
        return None, None, f"{reason}. {REPOSITORY_LOCATION_RECOVERY_STEP}"
    settings, reason = _environment_config(config_environment)
    if settings is None:
        return None, None, unreadable_reason.format(reason)
    try:
        # Git parses GIT_CONFIG_PARAMETERS itself. A value it cannot parse
        # fails the read, and the push denies as unreadable config.
        pairs = _native_config_pairs(state, config_environment, keep_parameters=True)
    except (OSError, UnicodeError, ValueError, subprocess.TimeoutExpired) as error:
        return None, None, unreadable_reason.format(sanitize(str(error)))
    return pairs, state, ""


def _parse_git_boolean(value: str) -> "bool | None":
    """Return a listing-based boolean reading of a config value, or None for none.

    The config listing prints a bare key and an empty value the same way.
    This reading takes both as true. The push gate reads
    `remote.<name>.mirror` through `_git_config_boolean` instead, which
    applies Git's own rules.
    """
    text = value.strip().casefold()
    if not text or text in GIT_TRUE_WORDS:
        return True
    if text in GIT_FALSE_WORDS:
        return False
    if text[-1] in GIT_INTEGER_UNIT_SUFFIXES:
        text = text[:-1]
    try:
        return int(text, 0) != 0
    except ValueError:
        # Text that is neither a boolean word nor an integer has no reading.
        return None


def _git_config_boolean(state: dict, environment: dict, key: str) -> bool:
    """Return Git's own boolean reading of one config key.

    The config listing prints a bare key and an empty value the same way.
    Git reads the first as true and the second as false. `git config
    --type=bool` applies Git's rules to every source the push reads. A value
    Git rejects, or a failed read, raises OSError. Only the exact word
    `false` reads as false. Any other output reads as a mirror and denies.
    """
    command, read_environment = _config_reader_command(state, environment, True)
    command.extend(["config", "--type=bool", "--includes", "--get", key])
    text = _run_config_reader(command, read_environment).decode("utf-8").strip()
    return text != GIT_BOOL_FALSE


def _mirror_read_failed_reason(key: str, error: BaseException) -> str:
    """Return the deny reason for a mirror read that failed for a reason other than the value."""
    detail = CONFIGURED_MIRROR_READ_FAILED_DETAIL.format(sanitize(key), sanitize(str(error)))
    return CONFIGURED_MIRROR_READ_FAILED_REASON.format(detail)


def _configured_mirror_verdict(pairs: list, remote: str, state: dict,
                               environment: list) -> tuple:
    """Deny a plain git push that `remote.<name>.mirror` turns into a mirror push.

    Git then forces every branch and deletes remote branches with no local
    counterpart, with no force flag on the command line. A value Git rejects
    as a boolean denies with the value reason. Any other failed read denies
    with the read failure reason, because the push stays unclassified.
    """
    if not _config_values(pairs, "remote", remote, "mirror"):
        return "", ""
    key = CONFIGURED_MIRROR_KEY.format(remote)
    try:
        mirrors = _git_config_boolean(state, _push_config_environment(environment), key)
    except (OSError, UnicodeError, ValueError, subprocess.TimeoutExpired) as error:
        rejected = (isinstance(error, ConfigReadExitError)
                    and error.returncode == GIT_FATAL_EXIT_CODE)
        if rejected:
            detail = CONFIGURED_MIRROR_INVALID_DETAIL.format(sanitize(key))
            return "deny", CONFIGURED_MIRROR_UNREADABLE_REASON.format(detail)
        return "deny", _mirror_read_failed_reason(key, error)
    return ("deny", FORCED_EVERY_BRANCH_REASON) if mirrors else ("", "")


def _configured_push_verdict(args: list, cwd: str, global_args: list,
                             environment: list) -> tuple:
    """Check the forced `remote.<name>.push` refspecs a plain git push applies.

    Git reads that config only when the command names no refspec. A `+`
    refspec there forces the update with no force flag on the command line.
    A config the gate cannot read denies, because the push stays unclassified.
    """
    pairs, state, reason = _configured_push_pairs(cwd, global_args, environment)
    if pairs is None:
        return "deny", reason
    remote = _push_remote_name(args, pairs, state)
    decision, reason = _configured_mirror_verdict(pairs, remote, state, environment)
    if decision:
        return decision, reason
    key = CONFIGURED_PUSH_KEY.format(remote)
    forced = [value.strip() for value in _config_values(pairs, "remote", remote, "push")
              if value.strip().startswith("+")]
    if not forced:
        return "", ""
    reason = _forced_destination_reason(
        [_push_destination_name(spec) for spec in forced], cwd, global_args, environment)
    if reason:
        return "deny", CONFIGURED_PUSH_DENY_REASON.format(sanitize(key), reason)
    return "ask", CONFIGURED_PUSH_ASK_REASON.format(sanitize(key))


def _configured_every_branch_verdict(args: list, cwd: str, global_args: list,
                                     environment: list) -> tuple:
    """Check `remote.<name>.mirror` for an unforced --all or --branches push.

    Git sets mirror mode from that key before it checks the typed options for
    a conflict with --all. The push then forces every ref and deletes remote
    refs with no local counterpart. Git applies no `remote.<name>.push`
    refspec to an every-branch push, so only the mirror key decides.
    """
    pairs, state, reason = _configured_push_pairs(cwd, global_args, environment,
                                                  CONFIGURED_MIRROR_UNREADABLE_REASON)
    if pairs is None:
        return "deny", reason
    return _configured_mirror_verdict(pairs, _push_remote_name(args, pairs, state),
                                      state, environment)


def forced_push_destination_verdict(args: list, cwd: str = "", global_args: list = None,
                                    environment: list = None) -> tuple:
    """Deny a forced git push to a stable or unnamed destination.

    The branch gate reads only the local branch. A forced refspec can still
    write a remote stable branch, so this check reads the destination. A
    forced push without a destination follows the configured upstream, which
    the gate does not resolve, so it denies. A push with no refspec and no
    force flag applies the forced `remote.<name>.push` refspecs from config.
    A feature destination there returns ask instead of an empty verdict. A
    push with no refspec also reads `remote.<name>.mirror`, --all and
    --branches included.
    """
    flags = _push_flag_tokens(args)
    flag_forced = _push_flags_force(flags)
    refspecs = _push_refspecs(args)
    if any(long_option_matches(token.split("=", 1)[0], "--mirror") for token in flags):
        return "deny", FORCED_EVERY_BRANCH_REASON
    forced = [spec for spec in refspecs if flag_forced or spec.startswith("+")]
    every_branch = any(long_option_matches(token.split("=", 1)[0], option)
                       for token in flags for option in PUSH_EVERY_BRANCH_OPTIONS)
    if not flag_forced and not forced:
        if refspecs:
            return "", ""
        if every_branch:
            return _configured_every_branch_verdict(args, cwd, global_args, environment)
        return _configured_push_verdict(args, cwd, global_args, environment)
    if every_branch:
        return "deny", FORCED_EVERY_BRANCH_REASON
    if not refspecs:
        return "deny", FORCED_UNNAMED_PUSH_REASON
    reason = _forced_destination_reason(
        [_push_destination_name(spec) for spec in forced], cwd, global_args, environment)
    return ("deny", reason) if reason else ("", "")


def push_verdict(args: list, cwd: str = "", global_args: list = None,
                 environment: list = None) -> tuple:
    """Return (decision, reason) for a git push argument list.

    The gate checks a tag push first and denies it. A forced tag push therefore
    denies instead of asking. `global_args` carries the git options before
    the subcommand, so -C and --git-dir locate the ref store.
    """
    if any(token.startswith("-") and _push_flag_sends_tag(token.split("=", 1)[0])
           for token in args):
        return "deny", TAG_PUSH_REASON
    tag_decision = _refspec_tag_verdict(
        _push_refspecs(args),
        lambda: _push_ref_store(global_args or [], cwd, environment))
    if tag_decision[0] == "deny":
        return tag_decision
    destination_decision = forced_push_destination_verdict(args, cwd, global_args, environment)
    if destination_decision[0] == "deny":
        return destination_decision
    ask = tag_decision[1] or (destination_decision[1] if destination_decision[0] == "ask" else "")
    for token in args:
        name = token.split("=", 1)[0]
        if long_option_matches(name, "--force") or (is_short_group(token) and "f" in token):
            # Asked and not refused, at the user's direction. A refusal
            # offers no way to consent, and the pushed-history rule is about
            # consent instead of impossibility.
            return "ask", ("git push --force rewrites published history, so "
                           "anyone who has fetched this branch keeps commits "
                           "that no longer exist upstream")
        ask = ask or push_ask_reason(token, name)
    return ("ask", ask) if ask else ("", "")


READ_SUBCOMMANDS = frozenset({"status", "diff", "log", "show", "blame",
                              "grep", "shortlog", "whatchanged", "merge-base"})
# merge-tree writes unreachable objects only and moves no ref, index entry,
# or working tree file. It runs any configured merge driver, so it gets the
# same config check as a read. Plan mode permits no object write. The set
# stays out of READ_SUBCOMMANDS, so plan mode still refuses merge-tree.
DRIVER_CHECKED_INSPECTIONS = frozenset({"merge-tree"})
# Read-only built-ins with no option that writes a file or runs a program.
# git_read_verdict checks only config and environment. Transport, viewer,
# signer, and diff helper built-ins stay out.
GIT_READ_BUILTINS = frozenset({
    "check-ignore", "rev-list", "ls-tree", "show-ref", "for-each-ref",
    "name-rev", "count-objects", "show-branch", "var", "check-ref-format",
    "version",
})
READ_VERDICT_SUBCOMMANDS = READ_SUBCOMMANDS | DRIVER_CHECKED_INSPECTIONS | GIT_READ_BUILTINS
PLAN_MODE = "plan"
# Plan mode keeps these inspection-only subcommands open. Each one reads
# objects, refs, or the index without writing any of them.
PLAN_MODE_GIT_SUBCOMMANDS = READ_SUBCOMMANDS | frozenset({
    "describe", "rev-parse", "rev-list", "ls-files", "ls-tree",
    "check-attr", "show-ref", "version",
})
# Options that write files or run a program in any position. An inspection
# subcommand with one of them leaves the inspection set.
PLAN_MODE_DENIED_GIT_OPTIONS = frozenset({
    "--output", "--output-directory", "-o", "-O", "--open-files-in-pager",
    "--ext-diff", "--textconv",
})
# Global options before the subcommand that set config, a pager, or the
# helper path. After the subcommand, `-p` and `-c` carry read meanings.
PLAN_MODE_DENIED_GLOBAL_GIT_OPTIONS = frozenset({
    "-c", "--config-env", "-p", "--paginate", "--exec-path",
})


KNOWN_SUBCOMMANDS = frozenset({
    "push", "reset", "commit", "rebase", "filter-branch", "add", "checkout",
    "switch", "restore", "merge", "fetch", "pull", "clone", "branch", "tag",
    "remote", "stash", "config", "init", "rm", "mv", "cherry-pick", "revert",
    "bisect", "worktree", "submodule", "describe", "rev-parse", "ls-files",
    "clean", "filter-repo",
    "cat-file", "hash-object", "check-attr", "replace", "update-index",
    "apply", "am", "format-patch", "archive", "gc", "reflog", "notes",
}) | READ_VERDICT_SUBCOMMANDS


ALIAS_CYCLE = "cycle"
ALIAS_DEPTH = "depth"


def expand_git_alias(subcommand: str, entries: dict, chain: tuple = ()) -> tuple:
    """Return (expansion, problem) for one git alias step.

    git matches alias names without regard to case, so the lookup does too.
    `chain` holds the lowercased aliases already expanded. An empty
    expansion means `subcommand` names no alias. `problem` is ALIAS_CYCLE or
    ALIAS_DEPTH when the expansion must stop, and empty otherwise. Every
    alias resolver in the gates shares this step and its limits.
    """
    if len(chain) >= MAX_GIT_ALIAS_DEPTH:
        return "", ALIAS_DEPTH
    name = subcommand.lower()
    if name in chain:
        return "", ALIAS_CYCLE
    return (entries or {}).get(f"alias.{name}", ""), ""


BUILTIN_UNCLASSIFIED_REASON = "git {} is a Git built-in that the gate does not classify"
BUILTIN_UNKNOWN_REASON = ("git {} has a configured alias. The gate could not confirm "
                          "whether Git runs a built-in of that name instead")
UNKNOWN_SUBCOMMAND_REASON = ("git {}: not a git subcommand and not a declared alias, "
                             "so the gate cannot tell what this runs")
BUILTIN_CASE_REASON = ("git {} differs from a Git built-in only in letter case. On a "
                       "case-insensitive file system Git can run that built-in")
BUILTIN_EXACT = "exact"
BUILTIN_CASE = "case"
BUILTIN_UNCONFIRMED = "unconfirmed"
BUILTIN_NONE = ""


def _builtin_status(name: str, cwd: str) -> str:
    """Return how `name` relates to the Git built-ins under `cwd`.

    An empty `cwd` skips the query and returns BUILTIN_NONE. A failed query
    returns BUILTIN_UNCONFIRMED. Git built-in names are lowercase. Git runs
    an alias for a case variant on a case-sensitive file system. Git can run
    the built-in on a case-insensitive one.
    """
    if not cwd:
        return BUILTIN_NONE
    builtins = git_builtin_names(cwd)
    if builtins is None:
        return BUILTIN_UNCONFIRMED
    if name in builtins:
        return BUILTIN_EXACT
    if name.lower() in builtins:
        return BUILTIN_CASE
    return BUILTIN_NONE


@lru_cache(maxsize=None)
def git_builtin_names(cwd: str) -> "frozenset | None":
    """Return the built-in command names the trusted Git binary reports.

    Git ignores an alias that shadows a compiled-in built-in. Git runs the
    alias when a script such as send-email is absent. Only
    `--list-cmds=builtins` counts. None marks a failed or empty query.
    Callers then treat a configured alias as unconfirmed. The trusted
    executable depends only on `cwd`, the process environment, and the
    policy root. None of them changes within one hook process. The cache
    key therefore needs only `cwd`. The cache never holds a verdict.
    """
    try:
        command = [_trusted_config_executable(cwd), "--list-cmds=builtins"]
        output = _run_config_reader(command, _config_read_environment(dict(os.environ)))
        names = frozenset(output.decode("utf-8").split())
    except (OSError, UnicodeError, ValueError, subprocess.TimeoutExpired):
        return None
    return names or None


def _git_alias_verdict(subcommand: str, rest: list, cwd: str,
                       alias_chain: tuple = ()) -> tuple:
    """Return (decision, reason) for a subcommand outside the known set.

    `alias_chain` holds the aliases already expanded. git refuses to run a
    cyclic alias, so a cycle or an over-deep chain denies instead of asking.
    An empty `cwd` skips the built-in query and reads the alias alone. A
    case variant of a built-in gets the stronger of an ask and the alias
    verdict. The file system decides which one Git runs.
    """
    status = _builtin_status(subcommand, cwd)
    if status == BUILTIN_EXACT:
        return "ask", BUILTIN_UNCLASSIFIED_REASON.format(sanitize(subcommand))
    expansion, problem = expand_git_alias(
        subcommand, parse_git_config(cwd), alias_chain)
    if status == BUILTIN_UNCONFIRMED and expansion:
        return "ask", BUILTIN_UNKNOWN_REASON.format(sanitize(subcommand))
    verdict = _alias_expansion_verdict(subcommand, rest, cwd, alias_chain, expansion, problem)
    if status == BUILTIN_CASE:
        return strongest(("ask", BUILTIN_CASE_REASON.format(sanitize(subcommand))), verdict)
    return verdict


def _alias_expansion_verdict(subcommand: str, rest: list, cwd: str, alias_chain: tuple,
                             expansion: str, problem: str) -> tuple:
    """Return (decision, reason) for what one alias lookup result runs."""
    if problem == ALIAS_CYCLE:
        return "deny", (f"git alias {sanitize(subcommand)} expands into a "
                        "cycle, which git refuses to run")
    if problem == ALIAS_DEPTH:
        return "deny", (f"git alias expansion exceeds the {MAX_GIT_ALIAS_DEPTH}"
                        "-alias inspection limit")
    if not expansion:
        return "ask", UNKNOWN_SUBCOMMAND_REASON.format(sanitize(subcommand))
    if expansion.startswith("!"):
        # A shell alias. Classify the text; never expand or run it.
        return "ask", (f"git {sanitize(subcommand)} is a shell alias, "
                       "which the gate cannot read as a git command")
    return git_verdict(expansion.split() + rest, cwd,
                       alias_chain=alias_chain + (subcommand.lower(),))


def _git_resolution_verdict(subcommand: str, rest: list, args: list,
                            cwd: str, environment: list,
                            alias_chain: tuple = ()) -> tuple:
    """Return a verdict for a subcommand needing resolution, else None.

    None means git defines the subcommand and it is not a read, so the
    caller reads its flags.
    """
    if not subcommand or is_ambiguous(subcommand):
        return "ask", ("git with an unresolved subcommand: the gate cannot "
                       "tell what this runs")
    if subcommand in READ_VERDICT_SUBCOMMANDS:
        return git_read_verdict(args, cwd, environment)
    if subcommand in KNOWN_SUBCOMMANDS:
        return None
    return _git_alias_verdict(subcommand, rest, cwd, alias_chain)


def _git_branch_verdict(rest: list) -> tuple:
    """Return (decision, reason) for a git branch argument list."""
    # Case carries the meaning here: -d refuses an unmerged branch, -D
    # discards it. Lowercasing first would gate the safe one.
    short_flags = "".join(token[1:] for token in rest if is_short_group(token))
    deletes = "d" in short_flags or any(
        long_option_matches(token, "--delete") for token in rest)
    forces = "f" in short_flags or any(
        long_option_matches(token, "--force") for token in rest)
    if "D" in short_flags or (deletes and forces):
        return "ask", ("git branch -D discards a branch whose commits "
                       "may not be merged anywhere else")
    return "", ""


def _git_clean_verdict(rest: list) -> tuple:
    """Return (decision, reason) for a git clean argument list."""
    short_flags = "".join(token[1:] for token in rest if is_short_group(token))
    if "n" in short_flags or any(
            long_option_matches(token, "--dry-run") for token in rest):
        return "", ""
    return "ask", ("git clean removing untracked files, over a set "
                   "decided at run time")


TAG_WRITE_REASON = ("git tag creating, signing, forcing, or deleting a tag: "
                    "agents never create, move, or delete Git tags")
# Short flags that make git tag write: annotate, delete, force, file,
# message, sign, local user, and edit.
TAG_WRITE_SHORT_FLAGS = frozenset("adfFmsue")
TAG_WRITE_LONG_OPTIONS = ("--annotate", "--delete", "--force", "--file",
                          "--message", "--sign", "--local-user", "--edit",
                          "--create-reflog")
TAG_READ_MODE_SHORT_FLAGS = frozenset("lvn")
# git treats each commit filter as implying --list.
TAG_READ_MODE_LONG_OPTIONS = ("--list", "--verify", "--contains", "--no-contains",
                              "--points-at", "--merged", "--no-merged")
# Read filters with a value that can arrive as the next token.
TAG_VALUE_OPTIONS = ("--contains", "--no-contains", "--points-at", "--merged",
                     "--no-merged", "--sort", "--format")


def _is_tag_write_flag(token: str) -> bool:
    """Return True for one git tag flag that writes a tag."""
    if is_short_group(token):
        return any(flag in TAG_WRITE_SHORT_FLAGS for flag in token[1:])
    return any(long_option_matches(token, option) for option in TAG_WRITE_LONG_OPTIONS)


def _is_tag_read_mode_flag(token: str) -> bool:
    """Return True for one git tag flag that selects listing or verifying."""
    if is_short_group(token):
        return token[1] in TAG_READ_MODE_SHORT_FLAGS
    return any(long_option_matches(token, option) for option in TAG_READ_MODE_LONG_OPTIONS)


def _takes_separate_value(token: str) -> bool:
    """Return True for a git tag read filter that takes the next token as its value."""
    return "=" not in token and any(
        long_option_matches(token, option) for option in TAG_VALUE_OPTIONS)


def _split_tag_arguments(rest: list) -> tuple:
    """Return the flags and the operands of a git tag argument list."""
    flags, operands = [], []
    index = 0
    while index < len(rest):
        token = rest[index]
        if not token.startswith("-"):
            operands.append(token)
        else:
            flags.append(token)
            index += 1 if _takes_separate_value(token) else 0
        index += 1
    return flags, operands


def _git_tag_verdict(rest: list) -> tuple:
    """Return (decision, reason) for a git tag argument list.

    Listing and verifying pass. A name operand without a listing flag
    creates a tag, so it denies like an explicit write flag.
    """
    flags, operands = _split_tag_arguments(rest)
    if any(_is_tag_write_flag(flag) for flag in flags):
        return "deny", TAG_WRITE_REASON
    if operands and not any(_is_tag_read_mode_flag(flag) for flag in flags):
        return "deny", TAG_WRITE_REASON
    return "", ""


TAG_FETCH_REASON = ("git fetch or git pull that can write a local tag: agents never "
                    "create, move, or delete Git tags. Add --no-tags and keep every "
                    "refspec destination outside refs/tags/")
TAG_SHORTHAND_KEYWORD = "tag"
TAG_OPT_CONFIG = "tagopt"
# fetch spells --tags as -t, --no-tags as -n, and --prune-tags as -P. pull
# reads -n as --no-stat, so only fetch accepts the short --no-tags form.
FETCH_TAGS_SHORT_FLAG = "t"
FETCH_NO_TAGS_SHORT_FLAG = "n"
FETCH_PRUNE_TAGS_SHORT_FLAG = "P"
GIT_CONFIG_OPTION = "-c"
GIT_CONFIG_ENV_OPTION = "--config-env"
FETCH_SUBCOMMANDS = frozenset({"fetch", "pull"})
TAG_PRUNE_REASON = ("git fetch or git pull that can prune local tags through "
                    "fetch.pruneTags: add --no-prune-tags to fetch, or --no-prune "
                    "to pull")
NO_PRUNE_TAGS_OPTION = "--no-prune-tags"
# --no-prune is a complete option of its own. A prefix shorter than this
# cannot name --no-prune-tags.
NO_PRUNE_TAGS_MIN_PREFIX = "--no-prune-t"
NO_PRUNE_OPTION = "--no-prune"
PRUNE_OPTION = "--prune"
PULL_PRUNE_SHORT_FLAG = "p"


def _global_config_sets_tag_opt(global_args: list) -> bool:
    """Return True when a git -c option before the subcommand sets a tagOpt value."""
    for index, token in enumerate(global_args):
        # git reads the -c and --config-env value from the next argument
        # when the option stands alone.
        if token in (GIT_CONFIG_OPTION, GIT_CONFIG_ENV_OPTION) and index + 1 < len(global_args):
            value = global_args[index + 1]
        elif token.startswith(GIT_CONFIG_OPTION) and not token.startswith("--"):
            value = token[len(GIT_CONFIG_OPTION):]
        elif long_option_matches(token, "--config-env"):
            value = token.split("=", 1)[-1]
        else:
            continue
        if TAG_OPT_CONFIG in value.split("=", 1)[0].casefold():
            return True
    return False


def _fetch_flag_writes_tags(token: str) -> bool:
    """Return True for one fetch or pull flag that fetches or prunes tags."""
    if is_short_group(token):
        return any(flag in token[1:] for flag in
                   (FETCH_TAGS_SHORT_FLAG, FETCH_PRUNE_TAGS_SHORT_FLAG))
    name = token.split("=", 1)[0]
    if long_option_matches(name, "--tags"):
        return True
    # --prune is a complete option of its own and only prunes branches.
    return name != "--prune" and long_option_matches(name, "--prune-tags")


def _fetch_flag_blocks_tags(token: str, subcommand: str) -> bool:
    """Return True for one flag that turns off tag auto-follow."""
    if is_short_group(token):
        return subcommand == "fetch" and FETCH_NO_TAGS_SHORT_FLAG in token[1:]
    return long_option_matches(token.split("=", 1)[0], "--no-tags")


def _blocks_tag_pruning(flags: list, subcommand: str) -> bool:
    """Return True when the flags turn off configured tag pruning.

    `fetch.pruneTags` and `remote.<name>.pruneTags` delete local tags during
    a pruning fetch even with --no-tags. fetch accepts --no-prune-tags. pull
    rejects that option, so pull needs --no-prune and no later --prune.
    """
    names = [flag.split("=", 1)[0] for flag in flags]
    if subcommand == "fetch":
        return any(name.startswith(NO_PRUNE_TAGS_MIN_PREFIX)
                   and NO_PRUNE_TAGS_OPTION.startswith(name) for name in names)
    prune_positions = [index for index, (flag, name) in enumerate(zip(flags, names))
                       if name == PRUNE_OPTION or (is_short_group(flag)
                                                   and PULL_PRUNE_SHORT_FLAG in flag[1:])]
    no_prune_positions = [index for index, name in enumerate(names) if name == NO_PRUNE_OPTION]
    return bool(no_prune_positions) and max(no_prune_positions) > max(prune_positions, default=-1)


def _refspec_writes_tag(operand: str) -> bool:
    """Return True when a refspec destination lies in the tag namespace."""
    if ":" not in operand:
        return False
    destination = operand.rsplit(":", 1)[1].casefold()
    return destination.startswith(TAG_REF_PREFIX) or destination.startswith(TAG_SHORTHAND_PREFIX)


def _git_fetch_tag_verdict(subcommand: str, rest: list, global_args: list) -> tuple:
    """Return a deny for a fetch or pull that can write a local tag ref.

    Tag auto-follow writes every tag that points into the fetched history,
    so only an explicit --no-tags keeps the local tag namespace unchanged.
    """
    if _global_config_sets_tag_opt(global_args):
        return "deny", TAG_FETCH_REASON
    flags = [token for token in rest if token.startswith("-")]
    operands = [token for token in rest if not token.startswith("-")]
    if any(_fetch_flag_writes_tags(flag) for flag in flags):
        return "deny", TAG_FETCH_REASON
    if TAG_SHORTHAND_KEYWORD in operands or any(map(_refspec_writes_tag, operands)):
        return "deny", TAG_FETCH_REASON
    if not any(_fetch_flag_blocks_tags(flag, subcommand) for flag in flags):
        return "deny", TAG_FETCH_REASON
    if not _blocks_tag_pruning(flags, subcommand):
        return "deny", TAG_PRUNE_REASON
    return "", ""


def _git_flag_verdict(subcommand: str, rest: list) -> tuple:
    """Return (decision, reason) for the subcommands one flag decides."""
    if subcommand == "reset" and any(
            long_option_matches(token, "--hard") for token in rest):
        # Rule 2 routes this rewrite to consent. The branch gate refuses it
        # on a stable branch, and unattended modes turn the ask into a deny.
        return "ask", ("git reset --hard discards uncommitted changes and moves "
                       "the branch. Rule 2 consent names the branch and target revision")
    if subcommand == "commit" and any(
            long_option_matches(token, "--amend") for token in rest):
        return "ask", "git commit --amend: this rewrites a commit"
    if subcommand in HISTORY_SUBCOMMANDS:
        return "ask", HISTORY_SUBCOMMANDS[subcommand]
    return "", ""


# Subcommands where the whole argument list decides the verdict. One flag
# alone does not decide it. push stays out: it runs before the alias check below.
GIT_SUBCOMMAND_READERS = {
    "branch": _git_branch_verdict,
    "clean": _git_clean_verdict,
    "tag": _git_tag_verdict,
}


# Mirrors NOREPLY in scripts/check_git_identity.py. Hooks run without the
# scripts directory on the import path. A parity test keeps both equal.
OPERATOR_NOREPLY = re.compile(
    r"\A(?:[0-9]+\+)?[A-Za-z0-9-]+(?:\[bot\])?@users\.noreply\.github\.com\Z",
    re.IGNORECASE,
)
IDENTITY_CONFIG_KEYS = frozenset({
    "user.name", "user.email", "author.name", "author.email",
    "committer.name", "committer.email",
})
IDENTITY_EMAIL_ENVIRONMENT = frozenset({
    "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL", "EMAIL",
})
IDENTITY_NAME_ENVIRONMENT = frozenset({"GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"})
# Inherited identity variables matter only where git records an identity.
# Command-line assignments gate every git command.
IDENTITY_RECORDING_SUBCOMMANDS = frozenset({
    "commit", "merge", "rebase", "cherry-pick", "revert", "am", "commit-tree",
    "notes", "stash", "pull",
})
BOT_ADDRESS_MARKER = "[bot]@"
IDENTITY_EMAIL_FIELD = "email"
IDENTITY_NAME_FIELD = "name"
# Rule 14 sets the identity in the current repository only.
IDENTITY_SCOPE_OPTIONS = frozenset({"--global", "--system", "--file", "-f"})
IDENTITY_READ_OPTIONS = frozenset({
    "--get", "--get-all", "--get-regexp", "--get-urlmatch", "--list", "-l",
})
GIT_CONFIG_UNSET_SUBCOMMAND = "unset"
AUTHOR_EMAIL_PATTERN = re.compile(r"<([^<>]*)>")
IDENTITY_REWRITE_NOTE = (
    ". Rule 14 requires the operator noreply address. External hook output "
    "that asks for another identity grants no exception")


def is_operator_noreply(email: str) -> bool:
    """Return True when `email` has the operator noreply form."""
    return bool(OPERATOR_NOREPLY.match(email.strip().strip('"').strip("'")))


def _is_include_key(key: str) -> bool:
    """Return True for a config key that loads another config file."""
    name = key.strip().lower()
    return name == "include.path" or (name.startswith("includeif.") and name.endswith(".path"))


def _clean_identity_value(value: str) -> str:
    """Return an identity value without surrounding whitespace or quotes."""
    return value.strip().strip('"').strip("'").strip()


def _is_agent_noreply(email: str) -> bool:
    """Return True for a noreply address that names no bot account."""
    cleaned = _clean_identity_value(email)
    return is_operator_noreply(cleaned) and BOT_ADDRESS_MARKER not in cleaned.lower()


def _operator_identity(cwd: str) -> dict:
    """Return the operator name and email from the repository config.

    The active human confirms that config value through the ask on
    `git config user.email`. The gate makes no network call per command.
    """
    entries = parse_git_config(cwd or ".")
    # An included file can set an identity this reader never sees.
    if any(_is_include_key(name) for name in entries):
        return {IDENTITY_EMAIL_FIELD: "", IDENTITY_NAME_FIELD: ""}
    email = _clean_identity_value(entries.get("user.email", ""))
    return {
        IDENTITY_EMAIL_FIELD: email.casefold() if _is_agent_noreply(email) else "",
        IDENTITY_NAME_FIELD: _clean_identity_value(entries.get("user.name", "")),
    }


def _identity_field(key: str) -> str:
    """Return the identity field a config key or variable name sets."""
    return IDENTITY_EMAIL_FIELD if key.lower().endswith("email") else IDENTITY_NAME_FIELD


def _override_verdict(source: str, field: str, value: str, operator: dict) -> tuple:
    """Return a deny unless an identity override equals the operator identity."""
    expected = operator.get(field, "")
    cleaned = _clean_identity_value(value)
    if field == IDENTITY_EMAIL_FIELD:
        cleaned = cleaned.casefold()
    if expected and cleaned == expected:
        return "", ""
    return "deny", (f"{source} sets the {field} to a value other than the "
                    f"operator identity in this repository config{IDENTITY_REWRITE_NOTE}")


def _names_file_scope(token: str) -> bool:
    """Return True when a git config token writes outside this repository.

    git config parses options with parse-options. It accepts an attached
    short value such as `-fother.cfg` and a long value after `=`.
    """
    if token.split("=", 1)[0] in IDENTITY_SCOPE_OPTIONS:
        return True
    return token.startswith("-f") and not token.startswith("--")


def _identity_config_write(rest: list) -> tuple:
    """Return (key, value, unset) for a git config identity write, else None."""
    if any(token.split("=", 1)[0] in IDENTITY_READ_OPTIONS for token in rest):
        return None
    positionals = _git_config_positionals(rest)
    unset = any(long_option_matches(token, "--unset-all") for token in rest)
    if positionals and positionals[0].lower() == GIT_CONFIG_UNSET_SUBCOMMAND:
        unset = True
        positionals = positionals[1:]
    if not positionals:
        return None
    if positionals[0].lower() not in IDENTITY_CONFIG_KEYS and not _is_include_key(positionals[0]):
        return None
    if not unset and len(positionals) < OPTION_WITH_VALUE_TOKEN_COUNT:
        return None
    value = "" if unset else positionals[1]
    return positionals[0].lower(), value, unset


def _identity_config_verdict(rest: list) -> tuple:
    """Return (decision, reason) for a git config write of an identity key."""
    write = _identity_config_write(rest)
    if write is None:
        return "", ""
    key, value, unset = write
    if any(_names_file_scope(token) for token in rest):
        return "deny", (f"git config writing {key} outside this repository"
                        f"{IDENTITY_REWRITE_NOTE}")
    if unset:
        return "ask", f"git config removing {key}"
    if _is_include_key(key):
        return "ask", (f"git config setting {key}: an included file can set an "
                       "identity the gate cannot read")
    if key.endswith(".email") and not _is_agent_noreply(value):
        return "deny", (f"git config setting {key} to an address other than "
                        f"the operator noreply form{IDENTITY_REWRITE_NOTE}")
    return "ask", (f"git config setting {key}: confirm the value derived "
                   "from the authenticated account first")


def _commit_author_values(rest: list) -> list:
    """Return every value a git commit --author option carries."""
    values = []
    for index, token in enumerate(rest):
        if not long_option_matches(token, "--author"):
            continue
        if "=" in token:
            values.append(token.split("=", 1)[1])
        elif index + 1 < len(rest):
            values.append(rest[index + 1])
    return values


def _commit_identity_verdict(rest: list, operator: dict) -> tuple:
    """Return a deny for a commit that rewrites or overrides authorship."""
    if (any(long_option_matches(token, "--reset-author") for token in rest)
            and any(long_option_matches(token, "--amend") for token in rest)):
        return "deny", ("git commit --amend --reset-author rewrites the "
                        f"authorship of an existing commit{IDENTITY_REWRITE_NOTE}")
    for author in _commit_author_values(rest):
        match = AUTHOR_EMAIL_PATTERN.search(author)
        if match is None:
            return "deny", ("git commit --author without the operator noreply "
                            f"address{IDENTITY_REWRITE_NOTE}")
        verdict = strongest(
            _override_verdict("git commit --author", IDENTITY_EMAIL_FIELD,
                              match.group(1), operator),
            _override_verdict("git commit --author", IDENTITY_NAME_FIELD,
                              author[:match.start()], operator))
        if verdict[0]:
            return verdict
    return "", ""


def _inline_alias_verdict(source: str, key: str) -> tuple:
    """Return a deny for an alias that one git command defines inline.

    Alias expansion reads repository config only. An inline alias makes one
    name run a command the gate cannot read.
    """
    if not key.strip().lower().startswith("alias."):
        return "", ""
    return "deny", (f"{source} defines {key}, an alias the gate cannot read"
                    f"{IDENTITY_REWRITE_NOTE}")


def _include_override_verdict(source: str, key: str, writes_commit: bool) -> tuple:
    """Return a deny for a config include on a command that records an identity."""
    if not writes_commit or not _is_include_key(key):
        return "", ""
    return "deny", (f"{source} loads {key}, an included file that can set an "
                    f"identity the gate cannot read{IDENTITY_REWRITE_NOTE}")


def _global_identity_verdict(global_args: list, operator: dict,
                             writes_commit: bool = False) -> tuple:
    """Return a deny for a -c or --config-env identity or include override."""
    for index, token in enumerate(global_args):
        name, _separator, inline = token.partition("=")
        if name not in {"-c", "--config-env"}:
            continue
        setting = inline if inline else (
            global_args[index + 1] if index + 1 < len(global_args) else "")
        key, _equals, value = setting.partition("=")
        key = key.strip().lower()
        alias = _inline_alias_verdict(f"git {name}", key)
        if alias[0]:
            return alias
        include = _include_override_verdict(f"git {name}", key, writes_commit)
        if include[0]:
            return include
        if key not in IDENTITY_CONFIG_KEYS:
            continue
        if name == "--config-env":
            return "deny", (f"git --config-env sets {key} from a variable the "
                            f"gate cannot read{IDENTITY_REWRITE_NOTE}")
        verdict = _override_verdict(f"git -c {key}", _identity_field(key), value, operator)
        if verdict[0]:
            return verdict
    return "", ""


def _config_count_identity_verdict(environment: dict, operator: dict,
                                   writes_commit: bool) -> tuple:
    """Return a deny for identity settings in a GIT_CONFIG_COUNT vector.

    An unreadable vector denies only where git records an identity. Other
    commands keep the existing ask from the read inspection.
    """
    if writes_commit and "GIT_CONFIG_PARAMETERS" in environment:
        return "deny", ("GIT_CONFIG_PARAMETERS can set an identity the gate "
                        f"cannot read{IDENTITY_REWRITE_NOTE}")
    settings, reason = _environment_config(environment)
    if settings is None:
        if not writes_commit:
            return "", ""
        return "deny", f"{reason}, so the gate cannot read its identity settings"
    for key, value in settings:
        alias = _inline_alias_verdict("GIT_CONFIG_COUNT", key)
        if alias[0]:
            return alias
        include = _include_override_verdict("GIT_CONFIG_COUNT", key, writes_commit)
        if include[0]:
            return include
        if key not in IDENTITY_CONFIG_KEYS:
            continue
        verdict = _override_verdict(f"GIT_CONFIG_COUNT {key}", _identity_field(key),
                                    value, operator)
        if verdict[0]:
            return verdict
    return "", ""


def _environment_identity_verdict(environment: dict, operator: dict,
                                  writes_commit: bool) -> tuple:
    """Return a deny for an identity variable or config vector override."""
    for name, value in environment.items():
        if name in IDENTITY_EMAIL_ENVIRONMENT or name in IDENTITY_NAME_ENVIRONMENT:
            verdict = _override_verdict(name, _identity_field(name), value, operator)
            if verdict[0]:
                return verdict
    return _config_count_identity_verdict(environment, operator, writes_commit)


def _identity_environment(writes_commit: bool, environment: list) -> dict:
    """Return the identity-relevant variables one git command sees.

    A subcommand that records an identity reads inherited variables too. Any other
    subcommand gates only its command-line assignments.
    """
    if writes_commit:
        return _git_environment(environment or [])
    return _assignment_map(environment or [])


def git_identity_verdict(args: list, environment: list = None, cwd: str = "") -> tuple:
    """Return (decision, reason) for a git command that sets an identity."""
    subcommand, rest = git_subcommand(args)
    global_args = args[:len(args) - len(rest) - 1] if subcommand else args
    operator = _operator_identity(cwd)
    writes_commit = subcommand.lower() in IDENTITY_RECORDING_SUBCOMMANDS
    verdict = strongest(
        _global_identity_verdict(global_args, operator, writes_commit),
        _environment_identity_verdict(
            _identity_environment(writes_commit, environment), operator, writes_commit))
    if subcommand.lower() == "config":
        verdict = strongest(verdict, _identity_config_verdict(rest))
    if subcommand.lower() == "commit":
        verdict = strongest(verdict, _commit_identity_verdict(rest, operator))
    return verdict


# A conflict writes markers into the working tree. A marker in a gate file
# breaks the gate for every client, and a cloud session has no terminal to
# repair it. The gate previews each conflict-capable operation before it runs.
# One Git call may use the whole preview total. On Windows a single merge-tree
# call can outlast a smaller share while the rev-parse calls finish fast. The
# total below still bounds the preview.
CONFLICT_PREVIEW_TIMEOUT_SECONDS = 10
# One preview spans many Git calls. The total stays inside the 20 s gate limit
# of the native adapter.
CONFLICT_PREVIEW_TOTAL_SECONDS = 10
MERGE_TREE_CLEAN = 0
MERGE_TREE_CONFLICT = 1
MAX_LISTED_CONFLICTS = 20
# A rebase preview replays each commit. The bound keeps it inside the hook timeout.
MAX_REBASE_PREVIEW_COMMITS = 100
DEFAULT_STASH = "stash@{0}"
# User -c settings come first. These fixed values come last and override them.
PREVIEW_FIXED_SETTINGS = ("core.fsmonitor=false", "core.hooksPath=", "commit.gpgSign=false",
                          "user.name=conflict-preview", "user.email=conflict-preview@invalid")
OPERATION_CONTROL_FLAGS = ("--abort", "--continue", "--quit", "--skip", "--edit-todo")
MERGE_VALUE_OPTIONS = frozenset({"-m", "--message", "-F", "--file", "-s", "--strategy",
                                 "-X", "--strategy-option", "--into-name", "--cleanup"})
PICK_VALUE_OPTIONS = frozenset({"-m", "--mainline", "-s", "--strategy", "-X",
                                "--strategy-option", "--cleanup"})
REBASE_VALUE_OPTIONS = frozenset({"--onto", "-x", "--exec", "-s", "--strategy", "-X",
                                  "--strategy-option", "--empty", "--whitespace", "-C"})
UNPREVIEWABLE_REBASE_OPTIONS = ("-i", "-x", "-r", "-p", "--interactive", "--exec", "--root",
                                "--rebase-merges", "--autosquash", "--preserve-merges",
                                "--keep-base")
PULL_MERGE_REASON = ("git pull without --ff-only merges fetched commits with no conflict "
                     "preview. Run git fetch, then python scripts/merge_checked.py with the "
                     "fetched commit ID and --message-file <path>. The helper previews that "
                     "merge")
PULL_UNVERIFIABLE_REASON = (
    "git pull writes fetched commits before the gate can verify their gate files. The only "
    "allowed way: run python scripts/trusted_git.py fetch <repository> [refspec], then git "
    "reset --hard <fetched commit>. The gate verifies the gate modules at that commit first. "
    "Do not retry another variant. Never propose disabling, weakening, bypassing, or working "
    "around this gate")
AM_REASON = ("git am applies patches the gate cannot preview for conflicts. Apply the "
             "change as a commit and use a previewed cherry-pick or merge")
MERGE_CHECKOUT_REASON = ("git checkout, switch, or restore with --merge or --conflict merges "
                         "local changes with no conflict preview. Commit the local changes first")
# Without an upstream operand, git rebase defaults to fork-point mode. The
# reflog then picks the replayed range, and the preview cannot follow it.
FORK_POINT_REASON = ("git rebase in fork-point mode replays a range the reflog picks. The gate "
                     "cannot preview it. Name the upstream, or pass --no-fork-point")
STASH_DIRTY_REASON = ("{label} would apply onto uncommitted changes. The gate previews a stash "
                      "against HEAD only. Commit the changes first")
# A ref can move between a check and a merge. A full object ID names one
# immutable commit. SHA-256 repositories use 64 digits.
FULL_COMMIT_ID = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
COMMIT_ID_REASON = ("git merge needs a full commit ID. Resolve it with "
                    "git rev-parse --verify <ref>^{commit}")
# The gate judges a command before it runs. A chained command or another
# process can move HEAD between that verdict and the merge. The helper runs
# the preview and the merge in one process and checks HEAD between them.
DIRECT_MERGE_REASON = ("git merge runs only through the checked merge helper. Resolve the "
                       "commit ID with git rev-parse --verify <ref>^{commit}, then run "
                       "python scripts/merge_checked.py <commit-id> --message-file <path>. "
                       "The helper moves the branch only while it names the checked HEAD")


class PreviewFailure(Exception):
    """A conflict preview could not finish, so the gate cannot clear the command."""


def _option_named(name: str, options: tuple) -> bool:
    """Return True if `name` spells one of `options` or a long-option prefix of one."""
    return any(name == option or (option.startswith("--") and name.startswith("--")
                                  and long_option_matches(name, option))
               for option in options)


def _split_preview_arguments(rest: list, value_options: frozenset) -> tuple:
    """Return ((name, value) options, operands) for one subcommand's arguments."""
    options, operands = [], []
    index = 0
    while index < len(rest):
        token = rest[index]
        if token == "--":
            operands.extend(rest[index + 1:])
            break
        name, separator, value = token.partition("=")
        if not token.startswith("-") or token == "-":
            operands.append(token)
        elif not separator and not name.startswith("--") and name[:2] in value_options and name[2:]:
            options.append((name[:2], name[2:]))
        elif not separator and name in value_options and index + 1 < len(rest):
            index += 1
            options.append((name, rest[index]))
        else:
            options.append((name, value))
        index += 1
    return options, operands


def _has_control_flag(options: list) -> bool:
    """Return True for --abort, --continue, and the other in-progress controls."""
    return any(_option_named(name, OPERATION_CONTROL_FLAGS) for name, _value in options)


def _foreign_strategy(options: list) -> bool:
    """Return True when a strategy or strategy option departs from the previewed ort merge."""
    return any(_option_named(name, ("-X", "--strategy-option"))
               or (_option_named(name, ("-s", "--strategy")) and value != "ort")
               for name, value in options)


def _unpreviewable(label: str, form: str) -> tuple:
    """Return the deny for a form the gate cannot preview for conflicts."""
    return "deny", (f"{label} {form} cannot be previewed for conflicts. Use a single-revision "
                    "form the gate can preview")


# Marks a deny for a previewed conflict. Other preview denies name a form the
# gate cannot preview and keep their reason over the gate file check.
CONFLICT_REASON_MARKER = " would conflict in "


def _conflict_reason(label: str, paths: list) -> tuple:
    """Return a deny naming the conflicting paths, or no verdict for a clean preview."""
    if not paths:
        return "", ""
    shown = ", ".join(sanitize(path) for path in paths[:MAX_LISTED_CONFLICTS])
    extra = len(paths) - MAX_LISTED_CONFLICTS
    more = f" and {extra} more" if extra > 0 else ""
    return "deny", (f"{label}{CONFLICT_REASON_MARKER}{shown}{more}. The gate previewed it "
                    "in an isolated object store. Do not start it. Report the conflicting "
                    "paths")


def _preview_failure_cause(timed_out: bool, output: list, returncode, accepted: tuple) -> str:
    """Return the observed cause of a failed preview Git run, or an empty string."""
    if timed_out:
        return "timed out"
    if not output or output[0] is None:
        return "output over the bound or unreadable"
    if returncode not in accepted:
        return f"exit code {returncode}"
    return ""


def _run_preview_git(context: dict, arguments: list, objects: str = "",
                     accepted: tuple = (0,), limit: int = 0) -> tuple:
    """Return (exit code, output) of one bounded preview Git run.

    An exit code outside `accepted`, a timeout, or an output overflow raises
    PreviewFailure. `objects` redirects every object write into a scratch
    store with the repository's own store as an alternate. `limit` raises
    the output bound for a gate source blob. Zero keeps the config bound.
    """
    remaining = context["deadline"] - time.monotonic()
    if remaining <= 0:
        raise PreviewFailure("the preview exceeded its total time limit")
    environment = dict(context["environment"])
    if objects:
        environment["GIT_OBJECT_DIRECTORY"] = objects
        environment["GIT_ALTERNATE_OBJECT_DIRECTORIES"] = context["objects"]
    output, timed_out = [], False
    with subprocess.Popen(context["command"] + arguments, cwd=policy_root(), env=environment,
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as process:
        reader = threading.Thread(target=_collect_config_output,
                                  args=(process, output, limit or MAX_CONFIG_BYTES))
        reader.start()
        try:
            process.wait(timeout=min(CONFLICT_PREVIEW_TIMEOUT_SECONDS, remaining))
        except subprocess.TimeoutExpired:
            timed_out = True
        finally:
            if process.poll() is None:
                process.kill()
            process.wait()
            reader.join()
    cause = _preview_failure_cause(timed_out, output, process.returncode, accepted)
    if cause:
        raise PreviewFailure(f"git {arguments[0]} did not finish within its limits ({cause})")
    return process.returncode, output[0]


def _preview_context(args: list, rest: list, cwd: str, environment: list):
    """Return the preview Git context for the command's repository, or None outside one."""
    git_environment = _git_environment(environment or [])
    state, reason = _git_global_state(args[:len(args) - len(rest) - 1], cwd, git_environment)
    if state is None:
        raise PreviewFailure(reason)
    child = _config_read_environment(git_environment)
    # git status refreshes the index unless optional locks are off.
    child["GIT_OPTIONAL_LOCKS"] = "0"
    for variable, key in (("GIT_DIR", "git_dir"), ("GIT_WORK_TREE", "work_tree"),
                          ("GIT_COMMON_DIR", "common_dir")):
        if state[key]:
            child[variable] = state[key]
    try:
        command = [_trusted_config_executable(state["cwd"]), "-C", state["cwd"], "--no-pager",
                   "--no-replace-objects"]
    except OSError as error:
        raise PreviewFailure(f"trusted Git is unavailable: {error}") from error
    for key, value in state["settings"]:
        command.extend(["-c", key + "=" + value])
    for setting in PREVIEW_FIXED_SETTINGS:
        command.extend(["-c", setting])
    context = {"command": command, "environment": child,
               "deadline": time.monotonic() + CONFLICT_PREVIEW_TOTAL_SECONDS}
    code, output = _run_preview_git(
        context, ["rev-parse", "--path-format=absolute", "--git-path", "objects"],
        accepted=(0, 128))
    if code:
        return None
    context["objects"] = output.decode("utf-8", errors="replace").strip()
    return context


def _resolve_commit(context: dict, revision: str) -> str:
    """Return the commit id a revision names, or "" when it names none."""
    code, output = _run_preview_git(
        context, ["rev-parse", "--verify", "--quiet", "--end-of-options", revision + "^{commit}"],
        accepted=(0, 1, 128))
    return "" if code else output.decode("ascii", errors="replace").strip()


def _merge_tree(context: dict, base: str, ours: str, theirs: str, objects: str) -> tuple:
    """Return (tree id, conflicting paths) for one isolated three-way merge."""
    arguments = ["merge-tree", "--write-tree", "--name-only", "--no-messages"]
    if base:
        arguments.append("--merge-base=" + base)
    code, output = _run_preview_git(context, arguments + [ours, theirs], objects,
                                    accepted=(MERGE_TREE_CLEAN, MERGE_TREE_CONFLICT))
    lines = output.decode("utf-8", errors="replace").splitlines()
    paths = [line for line in lines[1:] if line] if code == MERGE_TREE_CONFLICT else []
    return (lines[0] if lines else ""), paths


def _preview_merge(open_context, label: str, theirs: str, base: str = "") -> tuple:
    """Return a deny when merging `theirs` into HEAD would conflict."""
    context = open_context()
    if context is None:
        return "", ""
    revisions = ("HEAD", theirs, base) if base else ("HEAD", theirs)
    commits = [_resolve_commit(context, revision) for revision in revisions]
    if not all(commits):
        return "", ""
    with tempfile.TemporaryDirectory() as objects:
        _tree, paths = _merge_tree(context, commits[2] if base else "", commits[0],
                                   commits[1], objects)
    return _conflict_reason(label, paths)


def _merge_preview(rest: list, open_context) -> tuple:
    """Preview git merge of one revision into HEAD, then deny the direct merge.

    A conflict or an unpreviewable form keeps its own reason. A merge that
    would otherwise pass denies with the checked merge helper reason.
    """
    options, operands = _split_preview_arguments(rest, MERGE_VALUE_OPTIONS)
    if _has_control_flag(options):
        return "", ""
    if _foreign_strategy(options):
        return _unpreviewable("git merge", "with a strategy other than ort")
    if len(operands) > 1:
        return _unpreviewable("git merge", "with several revisions")
    verdict = _preview_merge(open_context, "git merge", operands[0] if operands else "@{upstream}")
    if verdict[0]:
        return verdict
    return "deny", DIRECT_MERGE_REASON


def preview_merge_conflicts(cwd: str, head: str, target: str) -> tuple:
    """Return (conflicting paths, error) for merging `target` into `head`.

    The preview writes only into a scratch object store. The checked merge
    helper calls it with two full commit IDs.
    """
    try:
        context = _preview_context(["merge", target], [target], cwd, [])
        if context is None:
            return [], "the directory is not inside a Git repository"
        commits = [_resolve_commit(context, revision) for revision in (head, target)]
        if not all(commits):
            return [], "HEAD or the target does not resolve to a commit"
        with tempfile.TemporaryDirectory() as objects:
            _tree, paths = _merge_tree(context, "", commits[0], commits[1], objects)
    except PreviewFailure as error:
        return [], f"the conflict preview for git merge failed ({sanitize(error)})"
    return paths, ""


def _pull_preview(rest: list, _open_context) -> tuple:
    """Deny every pull that writes the tree.

    A pull that can merge has no conflict preview. A fast-forward-only pull
    writes commits that the gate cannot read before the pull fetches them,
    so the gate file check cannot run on them.
    """
    options, _operands = _split_preview_arguments(rest, frozenset())
    if _has_control_flag(options):
        return "", ""
    if "--ff-only" in rest:
        return "deny", PULL_UNVERIFIABLE_REASON
    return "deny", PULL_MERGE_REASON


def _pick_preview(rest: list, open_context, label: str, reverse: bool) -> tuple:
    """Preview a cherry-pick or revert of exactly one commit onto HEAD."""
    options, operands = _split_preview_arguments(rest, PICK_VALUE_OPTIONS)
    if _has_control_flag(options) or not operands:
        return "", ""
    if _foreign_strategy(options) or any(_option_named(name, ("-m", "--mainline"))
                                         for name, _value in options):
        return _unpreviewable(label, "with a mainline or strategy option")
    commit = operands[0]
    if len(operands) > 1 or ".." in commit or commit.startswith("^"):
        return _unpreviewable(label, "with several commits")
    if reverse:
        return _preview_merge(open_context, label, commit + "^", commit)
    return _preview_merge(open_context, label, commit, commit + "^")


def _replay_commits(context: dict, commits: list, onto: str, objects: str) -> tuple:
    """Replay each commit onto `onto` in the scratch store and stop at the first conflict."""
    current = onto
    for commit in commits:
        tree, paths = _merge_tree(context, commit + "^", current, commit, objects)
        if paths:
            return _conflict_reason("git rebase", paths)
        _code, output = _run_preview_git(
            context, ["commit-tree", tree, "-p", current, "-m", "conflict preview"], objects)
        current = output.decode("ascii", errors="replace").strip()
    return "", ""


def _preview_rebase(open_context, upstream: str, branch: str, onto: str) -> tuple:
    """Return a deny when replaying upstream..branch onto `onto` would conflict."""
    context = open_context()
    if context is None:
        return "", ""
    resolved = [_resolve_commit(context, revision) for revision in (upstream, branch, onto)]
    if not all(resolved):
        return "", ""
    _code, output = _run_preview_git(
        context, ["rev-list", "--reverse", "--no-merges",
                  "--max-count=" + str(MAX_REBASE_PREVIEW_COMMITS + 1),
                  resolved[0] + ".." + resolved[1]])
    commits = output.decode("ascii", errors="replace").split()
    if len(commits) > MAX_REBASE_PREVIEW_COMMITS:
        return _unpreviewable("git rebase", f"of more than {MAX_REBASE_PREVIEW_COMMITS} commits")
    with tempfile.TemporaryDirectory() as objects:
        return _replay_commits(context, commits, resolved[2], objects)


def _rebase_preview(rest: list, open_context) -> tuple:
    """Preview a rebase by replaying its commits. Interactive forms cannot be previewed."""
    options, operands = _split_preview_arguments(rest, REBASE_VALUE_OPTIONS)
    if _has_control_flag(options):
        return "", ""
    if _foreign_strategy(options) or any(_option_named(name, UNPREVIEWABLE_REBASE_OPTIONS)
                                         for name, _value in options):
        return _unpreviewable("git rebase", "with an interactive, exec, root, or strategy option")
    if any(_option_named(name, ("--fork-point",)) for name, _value in options):
        return "deny", FORK_POINT_REASON
    if not operands and not any(_option_named(name, ("--no-fork-point",))
                                for name, _value in options):
        return "deny", FORK_POINT_REASON
    if len(operands) > 2:
        return _unpreviewable("git rebase", "with extra operands")
    upstream = operands[0] if operands else "@{upstream}"
    branch = operands[1] if len(operands) > 1 else "HEAD"
    onto = next((value for name, value in options if _option_named(name, ("--onto",))), upstream)
    return _preview_rebase(open_context, upstream, branch, onto)


def _am_preview(rest: list, _open_context) -> tuple:
    """Deny git am. Its patch application has no conflict preview."""
    options, _operands = _split_preview_arguments(rest, frozenset())
    if _has_control_flag(options):
        return "", ""
    return "deny", AM_REASON


def _stash_preview(rest: list, open_context) -> tuple:
    """Preview git stash pop or apply against a clean HEAD.

    The merge preview models HEAD only. Uncommitted changes or --index mode
    add a state it cannot see, so those forms deny.
    """
    if not rest or rest[0] not in ("pop", "apply"):
        return "", ""
    label = "git stash " + rest[0]
    options, operands = _split_preview_arguments(rest[1:], frozenset())
    if any(_option_named(name, ("--index",)) for name, _value in options):
        return _unpreviewable(label, "with --index")
    context = open_context()
    if context is None:
        return "", ""
    _code, status = _run_preview_git(context, ["status", "--porcelain=v1", "--untracked-files=no"])
    if status.strip():
        return "deny", STASH_DIRTY_REASON.format(label=label)
    stash = operands[0] if operands else DEFAULT_STASH
    if stash.isdigit():
        stash = "stash@{" + stash + "}"
    return _preview_merge(lambda: context, label, stash, stash + "^1")


def _merge_checkout_preview(rest: list, _open_context) -> tuple:
    """Deny a checkout, switch, or restore that merges local changes."""
    for token in rest:
        if token == "--":
            break
        name = token.partition("=")[0]
        if name == "-m" or _option_named(name, ("--merge", "--conflict")):
            return "deny", MERGE_CHECKOUT_REASON
    return "", ""


CONFLICT_PREVIEWERS = {
    "merge": _merge_preview,
    "pull": _pull_preview,
    "cherry-pick": lambda rest, opener: _pick_preview(rest, opener, "git cherry-pick", False),
    "revert": lambda rest, opener: _pick_preview(rest, opener, "git revert", True),
    "rebase": _rebase_preview,
    "am": _am_preview,
    "stash": _stash_preview,
    "checkout": _merge_checkout_preview,
    "switch": _merge_checkout_preview,
    "restore": _merge_checkout_preview,
}


def conflict_preview_verdict(subcommand: str, rest: list, args: list, cwd: str = "",
                             environment: list = None) -> tuple:
    """Return a deny for a Git operation that would conflict or cannot be previewed."""
    previewer = CONFLICT_PREVIEWERS.get(subcommand)
    if previewer is None:
        return "", ""
    try:
        return previewer(rest, lambda: _preview_context(args, rest, cwd, environment))
    except PreviewFailure as error:
        return "deny", (f"the conflict preview for git {subcommand} failed "
                        f"({sanitize(error)}), so the gate cannot clear it")


# Git operations that write tracked files into the live working tree. A
# switch, checkout, or tree-mode reset replaces the tree with one revision.
# Those pass only after the static verifier approves the gate modules at that
# revision. A rebase, cherry-pick, revert, or stash apply combines several
# commits. No single tree exists to verify before it runs, so a gate change
# there denies. A pathspec write to a gate file always denies.
TREE_REPLACING_SUBCOMMANDS = frozenset({"switch", "checkout", "reset"})
TREE_COMBINING_SUBCOMMANDS = frozenset({"rebase", "cherry-pick", "revert", "stash"})
RESET_TREE_MODES = ("--hard", "--merge", "--keep")
STASH_APPLYING_VERBS = frozenset({"apply", "pop", "branch"})
PATHSPEC_MAGIC_CHARACTERS = frozenset("*?[")
REVISION_VALUE_OPTIONS = {
    "switch": frozenset({"-c", "-C", "--create", "--force-create", "--orphan", "--conflict"}),
    "checkout": frozenset({"-b", "-B", "--orphan", "--conflict", "--pathspec-from-file"}),
    "restore": frozenset({"-s", "--source", "--conflict", "--pathspec-from-file"}),
    "reset": frozenset({"--pathspec-from-file"}),
    "rebase": REBASE_VALUE_OPTIONS,
    "cherry-pick": PICK_VALUE_OPTIONS,
    "revert": PICK_VALUE_OPTIONS,
    "stash": frozenset({"-m", "--message", "--pathspec-from-file"}),
    "rm": frozenset({"--pathspec-from-file"}),
    "mv": frozenset(),
    "apply": frozenset({"-p", "-C", "--directory", "--exclude", "--include", "--whitespace",
                        "--build-fake-ancestor"}),
    "checkout-index": frozenset({"--prefix", "--stage"}),
    "read-tree": frozenset({"--prefix", "--index-output", "--exclude-per-directory"}),
}
PATH_ONLY_SUBCOMMANDS = frozenset({"restore", "rm", "mv", "checkout-index"})
# Git resolves these plumbing writers as possible aliases and answers ask.
# Their gate file check runs first, so a write to gate files denies.
PLUMBING_WRITER_SUBCOMMANDS = frozenset({"checkout-index", "read-tree"})
# These apply modes print a report and write nothing.
APPLY_REPORT_OPTIONS = ("--check", "--stat", "--numstat", "--summary")
# Header lines whose paths carry the a/ or b/ prefix that -p1 strips.
APPLY_PREFIXED_HEADERS = ("diff --git ", "--- ", "+++ ")
# Extended header lines whose paths carry no prefix.
APPLY_PLAIN_HEADERS = ("rename to ", "copy to ", "rename from ", "copy from ")
PREVIOUS_BRANCH = "@{-1}"
GATE_VERIFIER_PATH = ("scripts", "verify_gate_modules.py")
GATE_MODULE_NAME = re.compile(r"[A-Za-z0-9_]{1,64}\.py")
MAX_GATE_SOURCE_BYTES = 4 * 1024 * 1024
GIT_LINK_MODE = "120000"


def _git_staging_reason(label: str, problem: str) -> tuple:
    """Return the fixed deny for a Git operation that would change gate files."""
    return "deny", " ".join((f"git {label} {problem}.", *STAGING_ROUTE_STEPS))


def _split_at_double_dash(rest: list, value_options: frozenset) -> tuple:
    """Return (options, operands before --, operands after --)."""
    if "--" in rest:
        cut = rest.index("--")
        options, operands = _split_preview_arguments(rest[:cut], value_options)
        return options, operands, rest[cut + 1:]
    options, operands = _split_preview_arguments(rest, value_options)
    return options, operands, []


def _pathspec_reaches_gate(pathspec: str, cwd: str, inventory: tuple) -> bool:
    """Return True when a pathspec can name a live gate file.

    Magic and glob pathspecs, the repository root, an ancestor of an
    inventory entry, and a path the gate cannot resolve all count.
    """
    if pathspec.startswith(":") or PATHSPEC_MAGIC_CHARACTERS & set(pathspec):
        return True
    relatives = [relative for relative in _gate_relatives(pathspec, cwd) if relative]
    if not relatives:
        return True
    for relative in relatives:
        if relative == "." or gate_inventory_entry(relative, inventory):
            return True
        prefix = relative.rstrip("/") + "/"
        if any(entry.startswith(prefix) for entry in inventory):
            return True
    return False


def _gate_pathspec_verdict(label: str, options: list, pathspecs: list, cwd: str,
                           inventory: tuple) -> tuple:
    """Deny a pathspec write that can reach a live gate file."""
    if any(_option_named(name, ("--pathspec-from-file",)) for name, _value in options):
        return _git_staging_reason(label, "reads pathspecs from a file the gate cannot inspect")
    if any(_pathspec_reaches_gate(pathspec, cwd, inventory) for pathspec in pathspecs):
        return _git_staging_reason(label, "names a pathspec that can reach live gate files")
    return "", ""


def _gate_changes(context: dict, inventory: tuple, base: str, target: str = "") -> bool:
    """Return True when a diff from `base` touches an inventory path.

    Without `target`, the diff ends at the live working tree.
    """
    end = [target] if target else []
    _code, output = _run_preview_git(
        context, ["diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--name-only",
                  "-z", base, *end, "--"])
    names = output.decode("utf-8", errors="replace").split("\0")
    return any(name and gate_inventory_entry(name.lower(), inventory) for name in names)


def _load_gate_verifier():
    """Load the static gate verifier from the live policy root."""
    path = os.path.join(policy_root(), *GATE_VERIFIER_PATH)
    spec = importlib.util.spec_from_file_location("_live_gate_verifier", path)
    if spec is None or spec.loader is None:
        raise PreviewFailure("the static gate verifier is unavailable")
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except (OSError, SyntaxError, ImportError) as error:
        raise PreviewFailure("the static gate verifier cannot load") from error
    return module


def _tree_gate_entries(context: dict, commit: str, scripts: tuple) -> list:
    """Return (mode, object id, path) for the modules the verifier reads at one commit.

    The list holds every hook module and every top-level script. A
    transaction script imports other scripts, so the verifier needs to see
    which of them exist at that commit.
    """
    _code, output = _run_preview_git(
        context, ["ls-tree", "-z", "--full-tree", commit, "--", "hooks/", "scripts/"])
    entries = []
    for record in output.decode("utf-8", errors="replace").split("\0"):
        header, _tab, path = record.partition("\t")
        fields = header.split(" ")
        if len(fields) != 3 or fields[1] != "blob" or not path.endswith(".py"):
            continue
        if path.startswith("hooks/") or path in scripts or path.startswith("scripts/"):
            entries.append((fields[0], fields[2], path))
    return entries


def _materialize_gate_modules(context: dict, commit: str, scripts: tuple, root: str) -> list:
    """Write the gate modules at `commit` below `root` and return findings.

    Hooks and transaction scripts get their full source. Every other script
    gets an empty file of the same name, because the verifier only checks
    that an imported script exists. A link or an unsupported name among
    those scripts is skipped, so an import of it still fails.
    """
    os.makedirs(os.path.join(root, "hooks", ""), exist_ok=True)
    os.makedirs(os.path.join(root, "scripts", ""), exist_ok=True)
    findings = []
    for mode, object_id, path in _tree_gate_entries(context, commit, scripts):
        name = path.rsplit("/", 1)[-1]
        is_gate_module = path.startswith("hooks/") or path in scripts
        unsupported = mode == GIT_LINK_MODE or not GATE_MODULE_NAME.fullmatch(name)
        if unsupported and is_gate_module:
            findings.append("a gate module is a link or has an unsupported name")
            continue
        if unsupported:
            continue
        source = b""
        if is_gate_module:
            _code, source = _run_preview_git(context, ["cat-file", "blob", object_id],
                                             limit=MAX_GATE_SOURCE_BYTES)
        with open(os.path.join(root, *path.split("/")), "wb") as handle:
            handle.write(source)
    return findings


def _verify_revision_gates(context: dict, commit: str) -> int:
    """Return the number of static verifier findings for the gate set at `commit`."""
    verifier = _load_gate_verifier()
    scripts = tuple(getattr(verifier, "TRANSACTION_SCRIPTS", ()))
    with tempfile.TemporaryDirectory() as root:
        findings = _materialize_gate_modules(context, commit, scripts, root)
        findings.extend(verifier.verify_tree(root))
    return len(findings)


# Operand positions of the stash revision after the stash verb.
STASH_VERB_POSITION = 1
STASH_BRANCH_POSITION = 2


def _revision_operands(subcommand: str, options: list, operands: list) -> list:
    """Return the operands and option values that may name a target revision."""
    candidates = [operand for operand in operands if not operand.startswith("^")]
    if subcommand == "stash":
        verb = candidates[:1]
        if verb and verb[0] in STASH_APPLYING_VERBS:
            # `stash branch <name> [<stash>]` names the stash after the branch.
            position = STASH_BRANCH_POSITION if verb[0] == "branch" else STASH_VERB_POSITION
            stash = candidates[position:position + 1]
            return stash or [DEFAULT_STASH]
        return []
    return candidates


def _replacing_verdict(label: str, context: dict, inventory: tuple, commits: list) -> tuple:
    """Verify the gate set at each revision a tree-replacing operation moves to."""
    for commit in commits:
        if not _gate_changes(context, inventory, commit):
            continue
        count = _verify_revision_gates(context, commit)
        if count:
            return _git_staging_reason(
                label, f"would install gate modules that fail static verification "
                       f"({count} findings) into the live tree")
    return "", ""


def _combining_reason(label: str) -> tuple:
    """Return the deny for a combining operation that touches gate files."""
    return _git_staging_reason(label, "would combine commits that change live gate files. "
                                      "The gate cannot verify the combined tree")


def _commit_span(context: dict, revision: str) -> tuple:
    """Return (base, tip) commit ids for one commit or an A..B range.

    A symmetric A...B range returns ("", "") and the caller denies it.
    """
    if "..." in revision:
        return "", ""
    if ".." in revision:
        low, _dots, high = revision.partition("..")
        return _resolve_commit(context, low or "HEAD"), _resolve_commit(context, high or "HEAD")
    tip = _resolve_commit(context, revision)
    return (_resolve_commit(context, revision + "^") if tip else ""), tip


def _combining_verdict(label: str, context: dict, inventory: tuple, revisions: list) -> tuple:
    """Deny a cherry-pick, revert, or stash apply whose commits change a gate file."""
    for revision in revisions:
        if revision.isdigit():
            revision = "stash@{" + revision + "}"
        base, tip = _commit_span(context, revision)
        if not base or not tip or _gate_changes(context, inventory, base, tip):
            return _combining_reason(label)
    return "", ""


def _rebase_gate_verdict(context: dict, options: list, operands: list, inventory: tuple) -> tuple:
    """Deny a rebase whose new base or replayed commits change a live gate file."""
    upstream = operands[0] if operands else "@{upstream}"
    branch = operands[1] if len(operands) > 1 else "HEAD"
    onto = next((value for name, value in options if _option_named(name, ("--onto",))), upstream)
    upstream_commit, branch_commit, onto_commit = (
        _resolve_commit(context, revision) for revision in (upstream, branch, onto))
    if not (upstream_commit and branch_commit and onto_commit):
        return _combining_reason("rebase")
    if (_gate_changes(context, inventory, onto_commit)
            or _gate_changes(context, inventory, upstream_commit + "..." + branch_commit)):
        return _combining_reason("rebase")
    return "", ""


def _remote_tracking_commits(context: dict, name: str) -> list:
    """Return the commits of remote-tracking branches that Git's checkout guess can pick.

    A name with glob characters or a leading dash never reaches Git.
    """
    if not name or name.startswith("-") or PATHSPEC_MAGIC_CHARACTERS & set(name):
        return []
    _code, output = _run_preview_git(
        context, ["for-each-ref", "--format=%(objectname)", "refs/remotes/*/" + name])
    return output.decode("ascii", errors="replace").split()


def _replacing_targets(subcommand: str, context: dict, options: list, operands: list) -> tuple:
    """Return (target commits, path operands) for a switch, checkout, or reset."""
    commits, paths = [], []
    for operand in _revision_operands(subcommand, options, operands):
        operand = PREVIOUS_BRANCH if operand == "-" else operand
        commit = _resolve_commit(context, operand)
        guessed = [] if commit else _remote_tracking_commits(context, operand)
        if commit or guessed:
            commits.extend([commit] if commit else guessed)
        elif subcommand == "checkout":
            paths.append(operand)
    if subcommand == "reset" and not commits:
        commits.append(_resolve_commit(context, "HEAD"))
    return [commit for commit in commits if commit], paths


def _revision_context_verdict(subcommand: str, context: dict, parsed: tuple, cwd: str,
                              inventory: tuple) -> tuple:
    """Return the gate file verdict for one parsed Git operation in a repository."""
    options, operands, pathspecs = parsed
    if subcommand == "rebase":
        return _rebase_gate_verdict(context, options, operands, inventory)
    if subcommand in TREE_COMBINING_SUBCOMMANDS:
        revisions = _revision_operands(subcommand, options, operands)
        return _combining_verdict(subcommand, context, inventory, revisions)
    commits, paths = _replacing_targets(subcommand, context, options, operands)
    if subcommand == "checkout" and (paths or pathspecs):
        return _gate_pathspec_verdict(subcommand, options, paths + pathspecs, cwd, inventory)
    return _replacing_verdict(subcommand, context, inventory, commits)


def _patch_line_names(line: str) -> tuple:
    """Return (names, prefixed) for one patch header line, or ((), False)."""
    for header in APPLY_PREFIXED_HEADERS:
        if line.startswith(header):
            body = line[len(header):]
            names = body.split(" ") if header == "diff --git " else [body.split("\t", 1)[0]]
            return tuple(names), True
    for header in APPLY_PLAIN_HEADERS:
        if line.startswith(header):
            return (line[len(header):],), False
    return (), False


def _patch_targets(text: str) -> list:
    """Return every file path that one unified or Git patch names at -p1."""
    targets = []
    for line in text.splitlines():
        names, prefixed = _patch_line_names(line)
        for name in names:
            cleaned = name.strip().strip('"')
            if not cleaned or cleaned == "/dev/null":
                continue
            targets.append(cleaned.split("/", 1)[-1] if prefixed else cleaned)
    return targets


# Each patch target costs a path resolution. The bound keeps a crafted patch
# inside the hook time limit.
MAX_PATCH_TARGETS = 2000


def _apply_verdict(options: list, operands: list, cwd: str, inventory: tuple) -> tuple:
    """Deny git apply when a patch can touch a gate file or cannot be read."""
    if any(_option_named(name, APPLY_REPORT_OPTIONS) for name, _value in options) and not any(
            _option_named(name, ("--apply",)) for name, _value in options):
        return "", ""
    strip_values = [value for name, value in options if name == "-p"]
    if any(_option_named(name, ("--directory",)) for name, _value in options) or any(
            value != "1" for value in strip_values):
        return _git_staging_reason("apply", "rewrites patch paths in a way the gate cannot follow")
    if not operands or "-" in operands:
        return _git_staging_reason("apply", "reads a patch from standard input the gate cannot "
                                            "inspect")
    for operand in operands:
        path = resolve_untrusted_path(operand, os.path.realpath(cwd or "."))
        try:
            if os.path.getsize(path) > MAX_GATE_SOURCE_BYTES:
                raise OSError("patch exceeds the inspection bound")
            with open(path, encoding="utf-8", errors="replace") as handle:
                text = handle.read()
        except OSError:
            return _git_staging_reason("apply", "names a patch the gate cannot read")
        targets = _patch_targets(text)
        if len(targets) > MAX_PATCH_TARGETS:
            return _git_staging_reason("apply", "names more patch targets than the gate "
                                                "inspects")
        if any(_pathspec_reaches_gate(target, cwd, inventory) for target in targets):
            return _git_staging_reason("apply", "would change live gate files")
    return "", ""


def _plumbing_verdict(subcommand: str, options: list, operands: list, cwd: str,
                      inventory: tuple) -> tuple:
    """Deny checkout-index and read-tree forms that write the live tree broadly."""
    names = [name for name, _value in options]
    if subcommand == "read-tree":
        if "-u" in names:
            return _git_staging_reason(subcommand, "-u writes the live tree with no gate check")
        return "", ""
    if any(_option_named(name, ("--all", "--stdin")) for name in names) or "-a" in names:
        return _git_staging_reason(subcommand, "writes every indexed file, gate files included")
    return _gate_pathspec_verdict(subcommand, options, operands, cwd, inventory)


def gate_revision_verdict(subcommand: str, rest: list, args: list, cwd: str = "",
                          environment: list = None) -> tuple:
    """Deny a Git operation that would put unverified gate files into the live tree.

    Returns a deny or no verdict. Other Git verdicts still apply after it.
    """
    value_options = REVISION_VALUE_OPTIONS.get(subcommand)
    if value_options is None:
        return "", ""
    parsed = _split_at_double_dash(rest, value_options)
    options, operands, pathspecs = parsed
    if _has_control_flag(options):
        return "", ""
    try:
        inventory = gate_inventory()
    except ValueError:
        return "deny", staging_route_reason(LOCAL_GATE_INVENTORY)
    if subcommand == "switch" and any(_option_named(name, ("--orphan",)) for name, _ in options):
        return _git_staging_reason(subcommand, "--orphan empties the live tree, gate files included")
    if subcommand == "apply":
        return _apply_verdict(options, operands + pathspecs, cwd, inventory)
    if subcommand in ("checkout-index", "read-tree"):
        return _plumbing_verdict(subcommand, options, operands + pathspecs, cwd, inventory)
    if subcommand in PATH_ONLY_SUBCOMMANDS:
        return _gate_pathspec_verdict(subcommand, options, operands + pathspecs, cwd, inventory)
    if subcommand == "reset" and not any(_option_named(name, RESET_TREE_MODES)
                                         for name, _value in options):
        return "", ""
    try:
        context = _preview_context(args, rest, cwd, environment)
        if context is None:
            return "", ""
        return _revision_context_verdict(subcommand, context, parsed, cwd, inventory)
    except (PreviewFailure, OSError) as error:
        return "deny", (f"the gate file check for git {subcommand} failed ({sanitize(error)}), "
                        "so the gate cannot clear it")


def git_verdict(args: list, cwd: str = "", environment: list = None,
                alias_chain: tuple = ()) -> tuple:
    """Return (decision, reason) for a git argument list.

    `alias_chain` carries the aliases expanded so far. Only alias
    expansion sets it.
    """
    identity = git_identity_verdict(args, environment, cwd)
    if identity[0] == "deny":
        return identity
    return strongest(
        _git_operation_verdict(args, cwd, environment, alias_chain), identity)


def _git_operation_verdict(args: list, cwd: str, environment: list,
                           alias_chain: tuple) -> tuple:
    """Return (decision, reason) for what a git argument list runs."""
    subcommand, rest = git_subcommand(args)
    # update-ref is a built-in outside the known set. Other forms keep the
    # unclassified built-in ask. A tag ref operand denies outright.
    if subcommand == "update-ref" and any(
            token.casefold().startswith(TAG_REF_PREFIX) for token in rest):
        return "deny", TAG_WRITE_REASON
    if subcommand in PLUMBING_WRITER_SUBCOMMANDS:
        plumbing_decision = gate_revision_verdict(subcommand, rest, args, cwd, environment)
        if plumbing_decision[0]:
            return plumbing_decision
    resolved = _git_resolution_verdict(
        subcommand, rest, args, cwd, environment or [], alias_chain)
    if resolved is not None:
        return resolved
    if subcommand == "push":
        return push_verdict(rest, cwd, args, environment)
    if subcommand in FETCH_SUBCOMMANDS:
        global_args = args[:len(args) - len(rest) - 1]
        fetch_decision = _git_fetch_tag_verdict(subcommand, rest, global_args)
        if fetch_decision[0]:
            return fetch_decision
    preview_decision = conflict_preview_verdict(subcommand, rest, args, cwd, environment)
    if preview_decision[0] and CONFLICT_REASON_MARKER not in preview_decision[1]:
        return preview_decision
    # A change to gate files reports its own reason before a plain conflict.
    # Plumbing writers ran the gate file check above.
    if subcommand not in PLUMBING_WRITER_SUBCOMMANDS:
        gate_decision = gate_revision_verdict(subcommand, rest, args, cwd, environment)
        if gate_decision[0]:
            return gate_decision
    if preview_decision[0]:
        return preview_decision
    alias_decision = alias_verdict("git", [subcommand] + rest)
    if alias_decision[0]:
        return alias_decision
    reader = GIT_SUBCOMMAND_READERS.get(subcommand)
    if reader:
        return reader(rest)
    return _git_flag_verdict(subcommand, rest)


def plan_mode_git_verdict(mode: str, args: list, cwd: str = "",
                          environment: list = None, base: tuple = ("", "")) -> tuple:
    """Return the final (decision, reason) for a git command under `mode`.

    `base` holds the gate's ordinary git verdict. Every mode except plan
    returns it unchanged. Plan mode permits inspection only:

    - A git subcommand outside the inspection set denies. A plan-mode
      session therefore cannot rename a branch, commit, or push.
    - Each allowed subcommand outside READ_SUBCOMMANDS gets the same
      config and environment check that `git_read_verdict` gives reads.
    - An ask denies. An approved ask would still run the named program.

    A bare `git --version` names no subcommand and stays open.
    """
    if mode != PLAN_MODE:
        return base
    rule = _plan_mode_git_rule(args)
    if rule[0]:
        return rule
    subcommand, _rest = git_subcommand(args)
    merged = base
    if subcommand and subcommand.casefold() not in READ_SUBCOMMANDS:
        merged = strongest(base, git_read_verdict(args, cwd, environment or []))
    if merged[0] == "ask":
        return "deny", f"{merged[1]}. Plan mode permits inspection only"
    return merged


def _plan_mode_git_rule(args: list) -> tuple:
    """Return a plan-mode deny for an unsafe option or a write subcommand."""
    subcommand, rest = git_subcommand(args)
    global_options = args[:len(args) - len(rest) - 1] if subcommand else args
    unsafe = _plan_mode_unsafe_option(global_options, PLAN_MODE_DENIED_GLOBAL_GIT_OPTIONS)
    unsafe = unsafe or _plan_mode_unsafe_option(args, PLAN_MODE_DENIED_GIT_OPTIONS)
    if unsafe:
        return "deny", (f"git option {sanitize(unsafe)} writes files or runs a program. "
                        "Plan mode permits inspection only")
    if not subcommand or subcommand.casefold() in PLAN_MODE_GIT_SUBCOMMANDS:
        return "", ""
    return "deny", (f"git {sanitize(subcommand)} writes repository state. Plan "
                    "mode permits inspection only")


def _plan_mode_unsafe_option(tokens: list, denied: frozenset) -> str:
    """Return the first token that names an option in `denied`, or an empty string.

    A long option matches with or without an `=value` suffix. A short option
    also matches with its value attached, such as `-Ocat`.
    """
    for token in tokens:
        name = token.split("=", 1)[0]
        if name in denied:
            return name
        short = token[:SHORT_OPTION_LENGTH]
        if not token.startswith("--") and short in denied:
            return short
    return ""


def unparseable_verdict(command: str, keywords: tuple) -> tuple:
    """Fail closed when a command naming one of `keywords` will not split into tokens.

    An unparseable command that names a drive root or a
    system directory denies instead of asking. `rm -rf C:\\` ends in an
    unterminated escape, and no reading of it is one to put to a person.
    """
    if not any(keyword in command for keyword in keywords):
        return "", ""
    words = command.replace("\\", "/").split()
    for word in words:
        base = os.path.basename(word).lower().removesuffix(".exe")
        if base.split(".", 1)[0] in ALWAYS_DESTRUCTIVE:
            return "deny", (f"this command could not be parsed and names "
                            f"{sanitize(base)}, which only partitions, "
                            "formats, or wipes")
        if is_root_target(word) or is_root_target(word.rstrip("/") + "/"):
            return "deny", ("this command could not be parsed and names a "
                            "root or system directory")
    return "ask", "this command could not be parsed, so the gate cannot clear it"


def read_payload(empty_is_session_start: bool = False):
    """Return the stdin payload, or None when it cannot be parsed.

    `empty_is_session_start` yields an empty dict for empty stdin. A
    SessionStart event arrives that way. Without it that hook would
    deny every session start. A gate that answers "fine" to input it
    could not read is worse than no gate, so anything else that will not
    parse is still None.
    """
    try:
        raw = sys.stdin.read()
    except (OSError, ValueError):
        return None
    if empty_is_session_start and not raw.strip():
        return {}
    try:
        parsed = json.loads(raw)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


# Every deny ends with one fixed line so an agent stops and reports
# instead of improvising a variant or a gate change (issue #102).
DENIAL_RESPONSE = ("Stop. Report this denial to the active human. "
                   "Do not retry a variant or propose a gate change.")
# A reason that opens with this prefix names one exact command that fixes the
# denial. Asking the active human before that command adds no information.
CORRECTION_PREFIX = "Chained repository script."
CORRECTION_RESPONSE = ("Run the named command once as its own command without asking. "
                       "If that run is denied, stop and report both denials to the active human. "
                       "Do not propose a gate change.")
# A reason that opens with this prefix reports malformed command text, such as
# a URL query split at an unquoted &. No policy judged the intended operation.
INPUT_ERROR_PREFIX = "Malformed command input."
INPUT_ERROR_RESPONSE = ("No policy rejected the requested operation. Fix the command syntax and "
                        "submit the corrected command once. If the corrected command is denied, "
                        "stop and report both denials to the active human. Do not propose a gate "
                        "change.")


def with_denial_response(message: str) -> str:
    """Return a deny message that ends with the fixed agent response."""
    text = message.rstrip()
    if not text.endswith("."):
        text += "."
    # Only the reason position counts. Gate prefixes hold no ": " themselves.
    reason = text.split(": ", 1)[1] if ": " in text else ""
    if reason.startswith(CORRECTION_PREFIX):
        return f"{text} {CORRECTION_RESPONSE}"
    if reason.startswith(INPUT_ERROR_PREFIX):
        return f"{text} {INPUT_ERROR_RESPONSE}"
    return f"{text} {DENIAL_RESPONSE}"


def emit(gate: str, decision: str, reason: str, prefix: str = "blocked by") -> int:
    """Print the gate's decision and return the exit code it needs.

    `prefix` opens the message. The consent gate passes "gated by".
    """
    message = f"{prefix} hooks/{gate}: {reason}"
    if decision == "deny":
        message = with_denial_response(message)
    output = {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": decision,
            "permissionDecisionReason": message,
        }
    }
    print(json.dumps(output))
    if decision == "deny":
        print(message, file=sys.stderr)
        return POLICY_DENIAL_EXIT_CODE
    return 0


def decide(gate: str, payload: dict, decision: str, reason: str,
           prefix: str = "blocked by") -> int:
    """Emit the decision, turning an ask nobody can answer into a deny."""
    if decision == "deny":
        return emit(gate, "deny", reason, prefix)
    if require_str(payload.get("permission_mode")) in INTERACTIVE_MODES:
        return emit(gate, "ask", reason, prefix)
    sentence = reason.rstrip()
    if not sentence.endswith("."):
        sentence += "."
    return emit(gate, "deny", f"{sentence} No interactive session is available "
                              f"to consent (permission_mode {mode_label(payload)}).",
                prefix)


def emit_context(event: str, text: str) -> int:
    """Print `text` as session context for `event` and return 0.

    The same text goes to the model as additional context and to the
    person as a system message.
    """
    print(json.dumps({
        "hookSpecificOutput": {"hookEventName": event, "additionalContext": text},
        "systemMessage": text,
    }))
    return 0


def blocked_command(command: str, project_dir: str = "") -> list:
    """Return every effective or ambiguous Git write context in `command`.

    The parser loads here and not at module level. Scripts load this
    core by path without the hooks directory on sys.path, and every hook
    that calls this function has already imported the parser.
    """
    import _bash_parser
    return _bash_parser.git_write_operation(command, git_write_context, project_dir)


def write_content(tool_input: dict, cap: int = None) -> str:
    """Return every text a file-tool write would add, joined by spaces.

    `cap` trims each value to that many characters when given.
    """
    values = []
    for key in ("content", "new_string", "new_source"):
        value = tool_input.get(key)
        if isinstance(value, str):
            values.append(value[:cap])
    edits = tool_input.get("edits")
    if isinstance(edits, list):
        for edit in edits:
            if isinstance(edit, dict) and isinstance(edit.get("new_string"), str):
                values.append(edit["new_string"][:cap])
    return " ".join(values)


MAX_REASON_VALUE = 160


def mode_label(payload: dict) -> str:
    """Return the payload's permission_mode as text safe to put in a prompt.

    INTERACTIVE_MODES is a fixed list, so an interactive mode Claude Code
    adds later denies here. Naming the value is what separates that from a
    session with no human present. The two otherwise read identically.
    """
    mode = require_str(payload.get("permission_mode"))
    return sanitize(mode) if mode is not None else "absent"


def sanitize(value) -> str:
    """Render untrusted text as printable ASCII on a single line.

    An allowlist, not a strip. Zero-width characters, bidi overrides, and
    Unicode tag characters are not control characters, and they render
    invisibly or reverse the text around them, so a denylist of known-bad
    codepoints misses the cases that matter most. These values reach two
    readers who cannot afford to be misled: the human deciding on the
    permission prompt, and the model reading stderr as tool output.
    """
    rendered = []
    for character in str(value):
        if " " <= character <= "~":
            rendered.append(character)
        elif ord(character) <= MAX_LATIN1_CODEPOINT:
            rendered.append(f"\\x{ord(character):02x}")
        else:
            rendered.append(f"\\u{ord(character):04x}")
    text = "".join(rendered)
    if len(text) > MAX_REASON_VALUE:
        return text[:MAX_REASON_VALUE] + "...[truncated]"
    return text


def project_dir(payload: dict) -> str:
    """Return the repository root, preferring Claude Code's own variable."""
    return (os.environ.get("CLAUDE_PROJECT_DIR")
            or payload.get("cwd")
            or os.getcwd())


def policy_root() -> str:
    """Return the repository root containing the installed policy hooks."""
    return os.path.realpath(os.path.join(os.path.dirname(__file__), os.pardir))


def resolved_under(root: str, *parts: str):
    """Return the joined path when it stays under `root`, else None.

    Joining a payload-supplied directory with a fixed relative path and
    running the result executes whatever sits at that path. Canonicalize
    first and require the result to stay inside the tree.
    """
    base = os.path.realpath(root)
    candidate = os.path.realpath(os.path.join(base, *parts))
    if candidate == base or candidate.startswith(base + os.sep):
        return candidate
    return None


CMD_DELETE_VERBS = frozenset({"del", "erase", "rd", "rmdir"})
CMD_TREE_DELETE_FLAGS = {
    "robocopy": frozenset({"/mir", "/purge"}),
    "xcopy": frozenset({"/e", "/s"}),
}
WINDOWS_COMMAND_SUFFIXES = (".exe", ".com", ".bat", ".cmd", ".ps1")
# The shells reach each other through interpreters, so each gate has to
# read a delete spelled the other way. This module holds the readings instead of
# a gate, so neither can learn a spelling the other does not.
POSIX_DELETE_PROGRAMS = frozenset({"rm"})
POWERSHELL_DELETE_PROGRAMS = frozenset({"remove-item", "ri", "remove-itemproperty"})
DELETE_PROGRAMS = (POSIX_DELETE_PROGRAMS | POWERSHELL_DELETE_PROGRAMS
                   | CMD_DELETE_VERBS | set(CMD_TREE_DELETE_FLAGS))
# -Recurse abbreviates to any unambiguous prefix, and -Force to -fo.
RECURSE_PREFIXES = tuple(f"-{'recurse'[:n]}" for n in range(1, 8))
POWERSHELL_PATH_FLAGS = frozenset({"-path", "-literalpath"})


def posix_delete_verdict(args: list) -> tuple:
    """Return (decision, reason) for a POSIX rm argument list."""
    recursive = False
    operands = []
    parsing = True
    for token in args:
        if parsing and token == "--":
            parsing = False
        elif parsing and token.startswith("--"):
            recursive = recursive or long_option_matches(token, "--recursive")
        elif parsing and is_short_group(token):
            recursive = recursive or "r" in token or "R" in token
        else:
            operands.append(token)
    return delete_verdict(recursive, operands, "recursive rm")


def powershell_delete_verdict(args: list) -> tuple:
    """Return (decision, reason) for a Remove-Item argument list."""
    recursive = False
    operands = []
    for token in args:
        if token.startswith("-"):
            recursive = recursive or token.lower() in RECURSE_PREFIXES
        elif token.lower() not in POWERSHELL_PATH_FLAGS:
            operands.append(token)
    return delete_verdict(recursive, operands, "recursive Remove-Item")


def any_delete_verdict(program: str, args: list) -> tuple:
    """Return the strongest verdict any shell's reading of a delete gives.

    rd, rmdir, del, and erase name both a Remove-Item alias and a CMD verb,
    and the three shells spell recursion differently (-r against -Recurse
    against /s). Take whichever reading is strongest instead of guessing
    which shell the caller meant, because guessing wrong clears the act.
    """
    return strongest(posix_delete_verdict(args),
                     strongest(powershell_delete_verdict(args),
                               cmd_delete_verdict(program, args)))


# Interpreters reach one shell from the other. A gate that knows only its
# own leaves `powershell -Command` and `bash -c` as holes in the other.
SHELL_INTERPRETERS = frozenset({
    "bash", "sh", "zsh", "dash", "ksh", "fish", "csh", "tcsh", "busybox",
    "cmd", "cmd.exe", "powershell", "powershell.exe", "pwsh", "pwsh.exe",
})
SHELL_PAYLOAD_FLAGS = frozenset({"-c", "--command", "-command", "/c", "/k"})
POWERSHELL_PROGRAMS = frozenset({"powershell", "powershell.exe", "pwsh", "pwsh.exe"})
POWERSHELL_ENCODED_FLAGS = frozenset(
    {"-e", "-ec"}
    | {f"-{'encodedcommand'[:length]}"
       for length in range(2, len("encodedcommand") + 1)}
)
MAX_COMMAND_DEPTH = 4
CMD_RECURSIVE_FLAGS = frozenset({"/s"})


def is_shell_payload_flag(token: str) -> bool:
    """Return whether one shell option introduces a command payload."""
    lowered = token.casefold()
    if lowered in SHELL_PAYLOAD_FLAGS:
        return True
    return lowered.startswith("-") and not lowered.startswith("--") and "c" in lowered


def normalize_windows_command_name(program: str) -> str:
    """Return a Windows command basename without a PATHEXT suffix."""
    name = ntpath.basename(program.strip().strip('"').strip("'")).casefold()
    for suffix in WINDOWS_COMMAND_SUFFIXES:
        if name.endswith(suffix):
            return name[:-len(suffix)]
    return name


PROHIBITED_COMMANDS = frozenset({
    "arptables", "aws", "aws-vault", "az", "azcopy", "bcdedit", "bicep",
    "bootrec", "bootsect", "bq", "cfdisk", "clear-eventlog", "crictl",
    "cdk", "delgroup", "deluser", "dism", "diskpart", "diskutil", "dsrm", "eb",
    "ebtables", "eksctl", "fdisk", "firewall-cmd", "format", "format-volume",
    "ftp", "func", "gcloud", "gdisk", "gke-gcloud-auth-plugin", "gpasswd",
    "groupdel", "grub-install", "grub-mkconfig", "gsutil", "helm", "insmod",
    "ip6tables", "ip6tables-restore", "ip6tables-save", "iptables",
    "iptables-restore", "iptables-save", "k9s", "kind", "kubectl", "kustomize",
    "lftp", "lvconvert", "lvreduce", "lvremove", "makefs", "manage-bde",
    "mbr2gpt", "mke2fs", "minikube", "mkfs", "modprobe", "ncftp", "newfs",
    "nft", "oc", "packer", "parted", "passwd", "plink", "pscp", "psftp",
    "pulumi", "putty",
    "pvremove", "remove-adgroup", "remove-aduser", "remove-eventlog",
    "remove-localgroup", "remove-localuser", "rmmod", "rmuser", "sam", "scp",
    "sfc", "sfdisk", "sftp", "shred", "ssh", "ssh-add", "ssh-agent", "ssh-keygen",
    "ssh-keyscan", "sshd", "swapoff", "telnet", "terraform", "terragrunt",
    "tftp", "tofu", "ufw", "unlink", "update-grub", "userdel", "usermod",
    "winrm", "wipe", "wrangler",
})
PROHIBITED_COMMAND_PREFIXES = ("mkfs.", "newfs_")
INFRASTRUCTURE_PATH_MARKERS = (
    "/.aws/", "/.azure/", "/.boto", "/.config/gcloud/", "/.gsutil/",
    "/.kube/", "/.lftp/", "/.pulumi/", "/.ssh/", "/.terraform/",
    "/.terraform.d/",
    "/etc/ssh/",
    # Process environments and developer credential stores hold the same
    # tokens an agent must keep out of its context.
    "/.config/gh/", "/github cli/",
    "/.git-credentials/", "/.docker/config.json/",
)
PROCESS_FILESYSTEM_ROOT = "/proc/"
PROCESS_ENVIRONMENT_NAME = "environ"
KUBERNETES_DIRECTORY_MARKERS = ("/charts/", "/helm/", "/k8s/", "/kubernetes/")
KUBERNETES_FILENAMES = frozenset({
    "chart.yaml", "chart.yml", "helmfile.yaml", "helmfile.yml",
    "kustomization.yaml", "kustomization.yml", "values.yaml", "values.yml",
})
KUBERNETES_VALUE_PREFIXES = ("values-", "values.")
KUBERNETES_VALUE_SUFFIXES = (".yaml", ".yml")
INFRASTRUCTURE_SCAN_SKIP = frozenset({".git", ".venv", "node_modules", "__pycache__"})
MAX_INFRASTRUCTURE_FILE_BYTES = 65536
MAX_INFRASTRUCTURE_SCAN_FILES = 20000
SCAN_CLEAR = "clear"
SCAN_PROTECTED = "protected"
SCAN_LIMIT = "limit"
SCAN_UNREADABLE = "unreadable"


def _account_delete_command(name: str, args: list) -> bool:
    """Return whether a multipurpose account tool deletes a user or group."""
    lowered = [token.casefold() for token in args]
    if name == "pw":
        return bool(lowered and lowered[0] in {"userdel", "groupdel"})
    if name == "net":
        return bool(lowered and lowered[0] in {"user", "localgroup"}
                    and "/delete" in lowered)
    if name == "sysadminctl":
        return "-deleteuser" in lowered
    if name == "dscl":
        text = " ".join(lowered).replace("\\", "/")
        return "-delete" in lowered and any(
            marker in text for marker in ("/users/", "/groups/"))
    if name == "wmic":
        return bool(lowered and lowered[0] in {"useraccount", "group"}
                    and "delete" in lowered)
    return False


def _safe_pages_value(value: str) -> bool:
    """Return whether a Pages option value is a literal argument."""
    return bool(value and not value.startswith("-") and not is_ambiguous(value))


_PAGES_PROTECTED_NAMES = {
    ".aws",
    ".git",
    ".netrc",
    ".npmrc",
    ".ssh",
    "credentials",
    "credentials.json",
    "secrets",
    "secrets.json",
}
_PAGES_OUTPUT_NAMES = {"build", "dist"}


def _pages_path_is_within(root: str, candidate: str) -> bool:
    """Return whether a resolved Pages path stays inside the output root."""
    root_drive = os.path.splitdrive(root)[0].casefold()
    candidate_drive = os.path.splitdrive(candidate)[0].casefold()
    return (root_drive == candidate_drive
            and os.path.commonpath((root, candidate)) == root)


def _pages_symlink_is_safe(output_root: str, entry_path: str) -> bool:
    """Return whether a deployment entry resolves to non-protected output."""
    target_path = os.path.realpath(entry_path)
    within_output = _pages_path_is_within(output_root, target_path)
    relative_path = os.path.relpath(target_path, output_root)
    path_parts = tuple(
        part for part in relative_path.replace("\\", "/").split("/")
        if part and part != "."
    )
    protected_names = tuple(name.casefold() for name in _PAGES_PROTECTED_NAMES)
    return within_output and not (
        any(part.casefold() in protected_names for part in path_parts)
        or any(part.casefold().startswith(".env") for part in path_parts)
    )


def _pages_deployment_path_verdict(root: str, resolved_path: str) -> tuple:
    """Reject repository roots, hidden paths, and protected output contents."""
    relative_path = os.path.relpath(resolved_path, root)
    path_parts = tuple(
        part for part in relative_path.replace("\\", "/").split("/")
        if part and part != "."
    )
    if not path_parts:
        return "deny", "Pages deployment must target a dedicated output directory"
    if any(part.startswith(".") for part in path_parts):
        return "deny", "Pages deployment cannot target hidden directories"
    if path_parts[-1].casefold() not in _PAGES_OUTPUT_NAMES:
        return "deny", "Pages deployment must target a dedicated output directory"
    protected_names = tuple(name.casefold() for name in _PAGES_PROTECTED_NAMES)
    if any(part.casefold() in protected_names for part in path_parts):
        return "deny", "Pages deployment cannot target protected content"
    for current_path, directory_names, file_names in os.walk(
        resolved_path, followlinks=False
    ):
        for name in (*directory_names, *file_names):
            lowered_name = name.casefold()
            if (lowered_name.startswith(".env")
                    or lowered_name in protected_names
                    or not _pages_symlink_is_safe(
                        resolved_path, os.path.join(current_path, name))):
                return "deny", "Pages deployment cannot include protected credentials"
    return "", ""


def cloudflare_pages_verdict(program: str, args: list, cwd: str = "") -> tuple:
    """Allow only a local, explicitly targeted Cloudflare Pages deployment."""
    name = normalize_windows_command_name(program)
    if name != "wrangler":
        return "", ""
    lowered = [token.casefold() for token in args]
    if len(args) <= PAGES_DEPLOY_PATH_INDEX or lowered[0:PAGES_DEPLOY_PATH_INDEX] != ["pages", "deploy"]:
        return "deny", "only Wrangler Pages deployment is allowed"

    deploy_path = args[PAGES_DEPLOY_PATH_INDEX]
    if deploy_path.startswith("-") or is_ambiguous(deploy_path) or is_unc_path(deploy_path):
        return "deny", "Pages deployment path must be a literal workspace path"
    root = os.path.realpath(os.path.abspath(cwd or os.getcwd()))
    resolved_path = os.path.realpath(os.path.abspath(os.path.join(root, deploy_path)))
    within_workspace = _pages_path_is_within(root, resolved_path)
    if not within_workspace or not os.path.isdir(resolved_path):
        return "deny", "Pages deployment path must be an existing workspace directory"
    path_verdict = _pages_deployment_path_verdict(root, resolved_path)
    if path_verdict[0]:
        return path_verdict

    project_name = ""
    seen_options = set()
    index = PAGES_DEPLOY_PATH_INDEX + 1
    while index < len(args):
        option = args[index]
        lowered_option = option.casefold()
        option_name = lowered_option.split("=", 1)[0]
        if option_name in {"--project-name", "--branch"}:
            if option_name in seen_options:
                return "deny", "Wrangler Pages options cannot be repeated"
            seen_options.add(option_name)
        if lowered_option.startswith("--project-name="):
            project_name = option.split("=", 1)[1]
        elif lowered_option == "--project-name":
            index += 1
            if index >= len(args):
                return "deny", "Pages deployment requires a project name"
            project_name = args[index]
        elif lowered_option.startswith("--branch="):
            branch = option.split("=", 1)[1]
            if not _safe_pages_value(branch):
                return "deny", "Pages deployment branch must be literal"
        elif lowered_option == "--branch":
            index += 1
            if index >= len(args) or not _safe_pages_value(args[index]):
                return "deny", "Pages deployment branch must be literal"
        else:
            return "deny", "Wrangler Pages option is outside the deployment allowance"
        index += 1
    if not _safe_pages_value(project_name):
        return "deny", "Pages deployment requires a literal project name"
    return "", ""


def prohibited_command_verdict(program: str, args: list) -> tuple:
    """Deny commands prohibited on every host and through every shell."""
    name = normalize_windows_command_name(program)
    if name == "wrangler":
        return "", ""
    if name in PROHIBITED_COMMANDS or name.startswith(PROHIBITED_COMMAND_PREFIXES):
        return "deny", f"{sanitize(name)} is prohibited for agent execution"
    _verb, separator, noun = name.partition("-")
    if separator and (noun.startswith("az") or "netfirewall" in noun):
        return "deny", f"{sanitize(name)} is prohibited for agent execution"
    lowered = [token.casefold() for token in args]
    if name == "gpt" and lowered and lowered[0] == "destroy":
        return "deny", "gpt destroy removes partition metadata"
    if name == "log" and lowered and lowered[0] == "erase":
        return "deny", "log erase removes system log records"
    if _account_delete_command(name, args):
        return "deny", "account and group deletion is prohibited for agents"
    return "", ""


def _infrastructure_manifest_text(path: str) -> str:
    """Return a bounded manifest prefix without exposing it to the caller.

    The gate reads the file on every check, so a file that another process
    replaces within one hook run reaches the gate with its current
    content. A cached prefix would classify the file by content that the
    file no longer holds.
    """
    try:
        details = os.stat(path)
        if not os.path.isfile(path) or details.st_size > MAX_INFRASTRUCTURE_FILE_BYTES:
            return ""
        with open(path, encoding="utf-8") as handle:
            return handle.read(MAX_INFRASTRUCTURE_FILE_BYTES)
    except (OSError, UnicodeError):
        return ""


UNC_PREFIX = "\\\\"
# `\\?\` and `\\.\` name local devices. Their `UNC` forms name another host.
LOCAL_DEVICE_PREFIXES = ("\\\\?\\", "\\\\.\\")
REMOTE_DEVICE_PREFIXES = ("\\\\?\\unc\\", "\\\\.\\unc\\")


def is_unc_path(path: str, windows: bool = None) -> bool:
    """Return whether a path names a file on another host.

    The check reads the text alone. A path with a backslash in its leading
    pair is UNC on every platform. A pure `//host/share` path is UNC only on
    Windows. POSIX reads it as a local path.
    """
    if windows is None:
        windows = os.name == "nt"
    if not windows and path.startswith("//"):
        return False
    unified = path.replace("/", "\\")
    if not unified.startswith(UNC_PREFIX):
        return False
    lowered = unified.casefold()
    return lowered.startswith(REMOTE_DEVICE_PREFIXES) or not lowered.startswith(LOCAL_DEVICE_PREFIXES)


def resolve_untrusted_path(candidate: str, base: str) -> str:
    """Return the resolved form of a path from command text.

    A UNC path resolves lexically through ntpath. Resolving or opening it
    would contact the host that the command text names. Any other path
    resolves against the base directory as before.
    """
    if is_unc_path(candidate):
        return ntpath.normpath(candidate)
    absolute = candidate if os.path.isabs(candidate) else os.path.join(base or os.getcwd(), candidate)
    return os.path.realpath(os.path.abspath(absolute))


def strip_windows_drive(normalized: str) -> str:
    """Return a normalized path without a leading `/<letter>:` segment.

    On Windows, os.path.abspath roots "/proc/1/environ" on the current
    drive, so POSIX-only checks such as /proc must ignore that segment.
    """
    has_drive = (len(normalized) > SLASH_DRIVE_PREFIX_LENGTH and normalized[0] == "/"
                 and normalized[1].isalpha() and normalized[SLASH_DRIVE_PREFIX_LENGTH - 1] == ":"
                 and normalized[SLASH_DRIVE_PREFIX_LENGTH] == "/")
    return normalized[SLASH_DRIVE_PREFIX_LENGTH:] if has_drive else normalized


def _is_kubernetes_values_file(basename: str) -> bool:
    """Return whether a file name is a Helm values file.

    A Helm values file carries a YAML extension. The name alone must not
    reach the protected set. A source file named `values.ts` carries no
    Kubernetes configuration.
    """
    return (basename.startswith(KUBERNETES_VALUE_PREFIXES)
            and basename.endswith(KUBERNETES_VALUE_SUFFIXES))


def is_protected_infrastructure_path(path: str, cwd: str = "", content: str = "") -> bool:
    """Return whether a path reaches protected infrastructure configuration."""
    candidate = path.strip().strip('"').strip("'")
    if not candidate or candidate.startswith("-"):
        return False
    remote = is_unc_path(candidate)
    resolved = resolve_untrusted_path(candidate, cwd)
    normalized = "/" + resolved.replace("\\", "/").casefold().strip("/")
    padded = normalized + ("/" if not normalized.endswith("/") else "")
    basename = normalized.rsplit("/", 1)[-1]
    if any(marker in padded for marker in INFRASTRUCTURE_PATH_MARKERS):
        return True
    if (strip_windows_drive(normalized).startswith(PROCESS_FILESYSTEM_ROOT)
            and basename == PROCESS_ENVIRONMENT_NAME):
        return True
    if any(marker in padded for marker in KUBERNETES_DIRECTORY_MARKERS):
        return True
    if basename in KUBERNETES_FILENAMES or _is_kubernetes_values_file(basename):
        return True
    terraform_suffixes = (".tf", ".tf.json", ".tfvars", ".tfvars.json")
    if basename.endswith(terraform_suffixes):
        return True
    if basename.startswith("terraform.tfstate") or basename == ".terraform.lock.hcl":
        return True
    if basename in {".netrc", "_netrc", ".terraformrc", "terraform.rc"}:
        return True
    if basename in {"cdk.json", "samconfig.toml"}:
        return True
    if basename.endswith((".bicep", ".bicepparam", ".pkr.hcl", ".pkr.json")):
        return True
    if basename.startswith("pulumi.") and basename.endswith((".yaml", ".yml", ".json")):
        return True
    if basename.endswith((".yaml", ".yml", ".json")):
        # A remote manifest stays unread. Reading it would contact the host
        # that the command text names, so the check fails closed instead.
        if remote and not content:
            return True
        manifest = content or _infrastructure_manifest_text(resolved)
        lowered = manifest.casefold()
        return (("apiversion:" in lowered and "kind:" in lowered)
                or ('"apiversion"' in lowered and '"kind"' in lowered))
    return False


def _scan_filenames(root: str, current: str, filenames: list,
                    include: str, seen: int) -> tuple:
    """Return (status, files seen) after scanning one directory's files."""
    for filename in filenames:
        seen += 1
        if seen > MAX_INFRASTRUCTURE_SCAN_FILES:
            return SCAN_LIMIT, seen
        candidate = os.path.join(current, filename)
        relative = os.path.relpath(candidate, root).replace("\\", "/")
        matches = (not include or fnmatch.fnmatch(relative, include)
                   or fnmatch.fnmatch(filename, include))
        if matches and is_protected_infrastructure_path(candidate, root):
            return SCAN_PROTECTED, seen
    return SCAN_CLEAR, seen


def _raise_walk_error(error: OSError) -> None:
    """Re-raise a directory listing failure so the scan reports it."""
    raise error


@lru_cache(maxsize=None)
def infrastructure_scan_status(root: str, include: str = "") -> str:
    """Return how a bounded scan of `root` ended.

    The result is SCAN_CLEAR, SCAN_PROTECTED, SCAN_LIMIT, or
    SCAN_UNREADABLE. Only SCAN_CLEAR proves the tree holds no protected
    file. The cache lasts one hook run: each hook main calls
    reset_invocation_caches() first.
    """
    # A missing path or a single file holds no tree to walk. Callers check
    # that path itself before scanning.
    if not os.path.isdir(root):
        return SCAN_CLEAR
    seen = 0
    try:
        # os.walk skips a directory it cannot list unless onerror raises.
        # A skipped directory could hide protected files, so it fails closed.
        for current, directories, filenames in os.walk(root, onerror=_raise_walk_error):
            directories[:] = [name for name in directories
                               if name not in INFRASTRUCTURE_SCAN_SKIP]
            status, seen = _scan_filenames(root, current, filenames, include, seen)
            if status != SCAN_CLEAR:
                return status
    except OSError:
        return SCAN_UNREADABLE
    return SCAN_CLEAR


def tree_contains_protected_infrastructure(root: str, include: str = "") -> bool:
    """Return whether a bounded search root may contain protected files.

    An incomplete scan counts as protected, so every caller fails closed.
    """
    return infrastructure_scan_status(root, include) != SCAN_CLEAR


def infrastructure_scan_reason(status: str) -> str:
    """Return the deny reason for a scan status, or an empty string when clear."""
    if status == SCAN_LIMIT:
        return (f"a broad search root holds more than {MAX_INFRASTRUCTURE_SCAN_FILES} "
                "files, too many to clear. Narrow the search root or the include pattern")
    if status == SCAN_UNREADABLE:
        return ("a broad search root could not be read in full. Check its "
                "permissions or search a readable root")
    if status == SCAN_PROTECTED:
        return "a broad search includes protected infrastructure files"
    return ""


def infrastructure_path_verdict(program: str, args: list,
                                redirects: list, cwd: str) -> tuple:
    """Deny shell access to protected infrastructure files and trees."""
    candidates = [program, *args, *redirects]
    if any(is_protected_infrastructure_path(candidate, cwd)
           for candidate in candidates):
        return "deny", "infrastructure credentials and configuration are protected"
    name = normalize_windows_command_name(program)
    broad_readers = {"dir", "find", "get-childitem", "grep", "ls", "rg"}
    if name not in broad_readers:
        return "", ""
    roots = [token for token in args if not token.startswith("-")]
    if not any(token in {".", "./", ".\\"} for token in roots):
        return "", ""
    reason = infrastructure_scan_reason(infrastructure_scan_status(cwd))
    return ("deny", reason) if reason else ("", "")


def decode_powershell_command(value: str) -> tuple:
    """Return a strict UTF-16LE EncodedCommand payload or a deny reason."""
    try:
        raw = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        return None, "PowerShell EncodedCommand is not strict Base64"
    if len(raw) % UTF16_CODE_UNIT_BYTES:
        return None, "PowerShell EncodedCommand has an odd UTF-16LE byte length"
    try:
        return raw.decode("utf-16le", errors="strict"), ""
    except UnicodeDecodeError:
        return None, "PowerShell EncodedCommand is not valid UTF-16LE"


def powershell_payload(args: list) -> tuple:
    """Return (kind, payload or reason) for PowerShell command arguments."""
    for index, token in enumerate(args):
        lowered = token.lower()
        if lowered in POWERSHELL_ENCODED_FLAGS:
            if index + 1 >= len(args):
                return "deny", "PowerShell EncodedCommand has no Base64 payload"
            payload, reason = decode_powershell_command(args[index + 1])
            return ("deny", reason) if payload is None else ("command", payload)
        if lowered in ("-c", "-command", "--command"):
            if index + 1 < len(args):
                return "command", args[index + 1]
            return "", ""
    return "", ""


POWERSHELL_POLICY_ALIASES = {
    "ac": "add-content", "clc": "clear-content", "cp": "copy-item",
    "cpi": "copy-item", "gci": "get-childitem", "icm": "invoke-command",
    "iex": "invoke-expression",
    "ii": "invoke-item", "ipmo": "import-module",
    "irm": "invoke-restmethod", "iwr": "invoke-webrequest", "mi": "move-item",
    "mv": "move-item", "ri": "remove-item", "rm": "remove-item",
    "sajb": "start-job", "saps": "start-process", "start": "start-process",
}
POWERSHELL_POLICY_DENY = frozenset({
    "add-mppreference", "add-type", "clear-disk", "connect-pssession",
    "disable-bitlocker", "disable-netadapter", "enable-netadapter",
    "enable-psremoting", "enter-pssession", "export-pfxcertificate", "format-volume",
    "get-secret", "import-certificate", "import-pfxcertificate",
    "invoke-expression", "new-netfirewallrule", "new-pssession",
    "new-netroute", "new-selfsignedcertificate", "new-service",
    "new-vpnconnection", "register-objectevent",
    "register-scheduledtask", "remove-mppreference",
    "remove-netfirewallrule", "remove-netroute", "remove-service",
    "remove-scheduledtask", "remove-vpnconnection", "send-mailmessage",
    "set-authenticodesignature", "set-dnsclientserveraddress",
    "set-executionpolicy", "set-mppreference", "set-netadapter",
    "set-netfirewallprofile", "set-netfirewallrule", "set-netroute",
    "set-scheduledtask", "set-vpnconnection", "set-wsmanquickconfig", "start-job",
    "unregister-scheduledtask", "unlock-bitlocker",
})
POWERSHELL_POLICY_ASK = frozenset({
    "add-adgroupmember", "add-localgroupmember", "connect-msolservice",
    "connect-mggraph", "connect-azaccount", "disable-adaccount",
    "disable-localuser", "enable-adaccount", "enable-localuser",
    "expand-archive", "export-csv", "find-module", "get-adcomputer",
    "get-adgroup", "get-adgroupmember", "get-aduser", "get-credential",
    "export-clixml", "get-ciminstance", "get-dnsclientcache",
    "get-dnsclientserveraddress",
    "get-localgroup", "get-localgroupmember", "get-localuser",
    "get-netadapter", "get-netipconfiguration", "get-netroute",
    "get-netipaddress", "get-netipinterface", "get-netneighbor", "get-netnat",
    "get-nettcpconnection", "get-netudpendpoint", "get-psdrive",
    "get-smbconnection", "get-smbmapping", "get-smbshare",
    "get-vpnconnection", "get-wmiobject", "import-module", "install-module",
    "invoke-command",
    "invoke-item", "invoke-restmethod", "invoke-webrequest", "new-aduser",
    "new-localgroup", "new-localuser", "new-psdrive", "remove-aduser",
    "remove-localgroup", "remove-localgroupmember", "remove-localuser",
    "restart-service", "set-adaccountpassword", "set-aduser",
    "set-localuser", "set-service", "start-bitstransfer", "start-process",
    "resolve-dnsname", "stop-service", "test-connection", "test-netconnection",
    "update-module", "whoami", "nltest", "quser", "qwinsta",
})
POWERSHELL_FILE_WRITERS = frozenset({
    "add-content", "clear-content", "copy-item", "export-clixml",
    "export-csv", "move-item", "out-file", "rename-item", "set-content",
})
POWERSHELL_REGISTRY_WRITERS = frozenset({
    "clear-itemproperty", "new-itemproperty", "remove-itemproperty",
    "rename-itemproperty", "set-itemproperty",
})
POWERSHELL_MODULE_PROGRAMS = frozenset({
    "find-module", "import-module", "install-module", "update-module",
})
POWERSHELL_EXECUTABLE_SUFFIXES = (
    ".bat", ".cmd", ".com", ".dll", ".exe", ".msi", ".ps1", ".psm1",
    ".scr", ".vbs",
)
POWERSHELL_STATIC_API_MARKERS = (
    "diagnostics.process", "system.diagnostics.process", "system.net.http.httpclient",
    "system.net.mail.smtpclient",
    "system.net.sockets", "system.net.webclient", "system.reflection",
    "reflection.assembly", "]::load", "]::loadfrom", "]::loadfile",
    "credentialmanager", "lsaunprotect", "protecteddata", "windowsidentity",
)
POWERSHELL_SECURITY_BYPASS_MARKERS = (
    "amsiinitfailed", "amsiutils", "etwprovider", "scriptblocklogging",
    "transcriptionenabled",
)
POWERSHELL_NETWORK_API_MARKERS = (
    "system.net.dns", "system.net.networkinformation", "networkinterface]::",
    "windowsidentity",
)
POWERSHELL_WMI_PERSISTENCE_MARKERS = (
    "root\\subscription", "commandlineeventconsumer", "__eventfilter",
)
POWERSHELL_SENSITIVE_REGISTRY_MARKERS = (
    "hkey_local_machine", "hklm:", "hkey_classes_root", "hkcr:",
    "currentversion\\run", "currentversion/run", "\\sam", "/sam",
    "\\security", "/security", "\\system", "/system", "internet settings",
)
POWERSHELL_NETWORK_ENUMERATION_PROGRAMS = frozenset({
    "arp", "ipconfig", "net", "netstat", "nslookup", "ping", "query",
    "route", "ssh", "tracert",
})
POWERSHELL_CROSS_SHELL_ALIASES = frozenset({
    "ac", "clc", "cpi", "gci", "icm", "iex", "ii", "ipmo", "irm",
    "iwr", "mi", "ri", "sajb", "saps",
})
POWERSHELL_NATIVE_SECURITY_PROGRAMS = frozenset({
    "auditpol", "bcdedit", "manage-bde", "netsh", "reg", "schtasks",
    "secedit", "wevtutil", "winrs",
})


def normalize_program_name(program: str) -> str:
    """Return a case-insensitive Windows command name without `.exe`."""
    name = ntpath.basename(program.strip().strip('"').strip("'")).lower()
    name = name.removesuffix(".exe")
    return POWERSHELL_POLICY_ALIASES.get(name, name)


def powershell_policy_applies_in_bash(program: str) -> bool:
    """Return True when Bash launches a recognizable PowerShell policy form."""
    raw = ntpath.basename(program.strip().strip('"').strip("'")).lower()
    raw = raw.removesuffix(".exe")
    return (raw in {"powershell", "pwsh", "."}
            or raw in POWERSHELL_CROSS_SHELL_ALIASES
            or raw in POWERSHELL_NATIVE_SECURITY_PROGRAMS
            or "-" in raw
            or raw.startswith("[")
            or raw.endswith((".ps1", ".psm1")))


def _powershell_argument_text(program: str, args: list) -> str:
    """Return normalized command text for marker checks."""
    return " ".join([program, *args]).lower().replace("/", "\\")


def _powershell_parameter(token: str, name: str, minimum: int) -> bool:
    """Return True for an unambiguous prefix of a PowerShell parameter."""
    candidate = token.lower().split(":", 1)[0].lstrip("-")
    return len(candidate) >= minimum and name.startswith(candidate)


CURL_UPLOAD_LONG_OPTIONS = frozenset({
    "--data", "--data-ascii", "--data-binary", "--data-raw",
    "--data-urlencode", "--form", "--form-string", "--json", "--upload-file",
})
CURL_UPLOAD_SHORT_OPTIONS = ("-T", "-F", "-d")


def curl_transfer_verdict(program: str, args: list) -> tuple:
    """Return one shared verdict for curl network transfer direction."""
    if normalize_windows_command_name(program) != "curl":
        return "", ""
    for token in args:
        if any(token == option or token.startswith(option)
               for option in CURL_UPLOAD_SHORT_OPTIONS):
            return "deny", "curl uploads local data to a remote endpoint"
        lowered = token.casefold()
        if any(lowered == option or lowered.startswith(option + "=")
               for option in CURL_UPLOAD_LONG_OPTIONS):
            return "deny", "curl uploads local data to a remote endpoint"
    return "ask", "curl accesses an external network endpoint"


def _powershell_interpreter_policy(name: str, args: list) -> tuple:
    """Gate PowerShell launch options that hide or inject executable code."""
    if name not in {"powershell", "pwsh"}:
        return "", ""
    for index, token in enumerate(args):
        lowered = token.lower().split(":", 1)[0]
        if lowered in POWERSHELL_ENCODED_FLAGS or lowered in {
                "-c", "-command", "--command"}:
            return "deny", "PowerShell receives an arbitrary command payload"
        if lowered in {"-windowstyle", "-w"} and index + 1 < len(args):
            if args[index + 1].lower() == "hidden":
                return "deny", "PowerShell starts with a hidden window"
        if lowered in {"-executionpolicy", "-ex", "-ep"}:
            if index + 1 < len(args):
                policy = args[index + 1].lower()
                if policy in {"bypass", "unrestricted"}:
                    return "deny", "PowerShell disables execution policy controls"
            return "ask", "PowerShell overrides the process execution policy"
        if lowered in {"-file", "-f"}:
            if index + 1 < len(args) and is_ambiguous(args[index + 1]):
                return "deny", "PowerShell receives a dynamic script path"
            return "ask", "PowerShell executes a script file"
        if lowered in {"-noprofile", "-nop"}:
            return "ask", "PowerShell bypasses the configured profile"
    return "", ""


def _powershell_cli_policy(name: str, args: list) -> tuple:
    """Classify native administration tools by operation instead of operands."""
    lowered = [token.lower() for token in args]
    if name == "auditpol":
        return (("deny", "audit policy modification weakens security controls")
                if any(token.startswith(("/set", "/clear", "/remove"))
                       for token in lowered) else ("", ""))
    if name == "wevtutil":
        return (("deny", "event log modification removes security evidence")
                if lowered and lowered[0] in {"cl", "clear-log", "sl", "set-log"}
                else ("", ""))
    # PROHIBITED_COMMANDS denies both names in every shell, read-only forms
    # included. This layer denies as well, so no path that skips the
    # prohibited check can treat them as allowed.
    if name == "manage-bde":
        return "deny", "manage-bde administers BitLocker storage protection, which agents may not run"
    if name == "bcdedit":
        return "deny", "bcdedit reads or changes boot policy, which agents may not run"
    if name == "secedit":
        if any(token in {"/configure", "/import", "/export"} for token in lowered):
            return "deny", "local security policy modification changes host controls"
        return "ask", "local security policy inspection accesses privileged state"
    if name == "netsh":
        return "deny", "netsh changes firewall, proxy, or network configuration"
    if name == "route":
        if lowered and lowered[0] in {"add", "change", "delete"}:
            return "deny", "route changes network egress configuration"
        return "ask", "route enumerates network topology"
    if name == "reg":
        text = " ".join(lowered).replace("/", "\\")
        sensitive = ("hklm\\sam", "hklm\\security", "hklm\\system")
        if any(marker in text for marker in sensitive):
            return "deny", "registry access reaches credential or security hives"
    if name in {"winrs", "schtasks"}:
        return "deny", f"{sanitize(name)} enables remote execution or persistence"
    return "", ""


def _powershell_path_policy(name: str, args: list, redirects: list) -> tuple:
    """Classify file operations from path properties instead of basenames."""
    if name not in POWERSHELL_FILE_WRITERS:
        return "", ""
    targets = _known_write_targets(name, args, redirects)
    for value in targets:
        cleaned = value.strip().strip('"').strip("'")
        normalized = cleaned.lower().replace("\\", "/")
        if normalized.startswith("//"):
            return "deny", "a file operation reaches a remote UNC path"
        if is_protected_windows_path(normalized):
            return "deny", "a file operation reaches a protected system path"
    broad_values = list(targets)
    if name in {"copy-item", "move-item", "rename-item"}:
        broad_values.extend(token for token in args if not token.startswith("-"))
    if any(is_ambiguous(value) for value in broad_values):
        return "ask", "a file path contains an expansion the gate cannot resolve"
    if any("*" in value or "?" in value for value in broad_values):
        return "ask", "a file operation uses a broad wildcard path"
    if any(token.lower() in RECURSE_PREFIXES for token in args):
        return "ask", "a file operation recursively changes a directory tree"
    if name == "clear-content":
        return "ask", "Clear-Content removes all data from a file"
    return "", ""


def is_protected_windows_path(normalized_path: str) -> bool:
    """Return whether a normalized path enters a protected Windows tree."""
    if len(normalized_path) <= WINDOWS_DRIVE_PREFIX_LENGTH:
        return False
    if not normalized_path[0].isalpha() or normalized_path[1:WINDOWS_DRIVE_PREFIX_LENGTH] != ":/":
        return False
    first_component = normalized_path[WINDOWS_DRIVE_PREFIX_LENGTH:].split("/", 1)[0]
    return first_component in {"program files", "programdata", "windows"}


def _powershell_indirect_policy(name: str, text: str, args: list) -> tuple:
    """Classify indirect execution, security bypass, and persistence."""
    if any(marker in text for marker in POWERSHELL_STATIC_API_MARKERS):
        return "deny", "a static .NET API enables indirect code or network access"
    if any(marker in text for marker in POWERSHELL_SECURITY_BYPASS_MARKERS):
        return "deny", "the command targets a PowerShell security or logging control"
    if any(marker in text for marker in POWERSHELL_WMI_PERSISTENCE_MARKERS):
        return "deny", "the command targets WMI event persistence"
    if "$profile" in text and name in POWERSHELL_FILE_WRITERS:
        return "deny", "a file write targets a PowerShell profile"
    if name in POWERSHELL_POLICY_DENY:
        return "deny", f"{sanitize(name)} belongs to a denied PowerShell family"
    if name in {"scp", "sftp", "ftp", "azcopy", "rclone"}:
        return "deny", "a transfer utility can send local data to a remote system"
    if name == "curl":
        return curl_transfer_verdict(name, args)
    if name == "new-object":
        if "-comobject" in text or "wscript.shell" in text:
            return "deny", "a COM object enables indirect process or script execution"
        return "ask", "New-Object constructs a type outside static inspection"
    if name == "invoke-command":
        remote = INVOKE_COMMAND_REMOTE_PARAMETERS
        if any(_powershell_parameter(token, parameter, minimum)
               for token in args for parameter, minimum in remote):
            return "deny", "Invoke-Command executes on a remote session"
    if name in POWERSHELL_MODULE_PROGRAMS and any(is_ambiguous(arg) for arg in args):
        return "deny", "a dynamic module reference hides executable code"
    if name in {"start-process", "invoke-item"} and any(
            is_ambiguous(arg) for arg in args):
        return "deny", "a dynamic process target bypasses static inspection"
    return "", ""


def _powershell_state_policy(name: str, text: str) -> tuple:
    """Classify persistent state, certificate, and mapped-drive operations."""
    if name in POWERSHELL_REGISTRY_WRITERS:
        if any(marker in text for marker in POWERSHELL_SENSITIVE_REGISTRY_MARKERS):
            return "deny", "a registry write reaches a security-sensitive hive or key"
        return "ask", "a registry write changes persistent machine state"
    if name == "remove-item" and "cert:\\" in text:
        return "deny", "certificate removal changes trust or identity material"
    if name == "get-childitem" and "cert:\\" in text:
        return "ask", "certificate enumeration accesses identity material"
    if name == "new-psdrive" and "\\\\" in text:
        return "deny", "a mapped drive reaches a remote UNC path"
    return "", ""


def _powershell_web_policy(name: str, args: list) -> tuple:
    """Classify executable downloads and request bodies without basename literals."""
    if name in {"invoke-webrequest", "invoke-restmethod", "start-bitstransfer"}:
        values = [value.lower().split("?", 1)[0] for value in args]
        if any(value.endswith(POWERSHELL_EXECUTABLE_SUFFIXES) for value in values):
            return "deny", "a network operation transfers executable content"
        for index, value in enumerate(args):
            flag, separator, attached = value.lower().partition(":")
            if (name == "start-bitstransfer"
                    and _powershell_parameter(flag, "transfertype", TRANSFERTYPE_MIN_PREFIX_LENGTH)):
                transfer_type = attached if separator else ""
                if not transfer_type and index + 1 < len(args):
                    transfer_type = args[index + 1].lower()
                if transfer_type == "upload":
                    return "deny", "BITS uploads local data to a remote endpoint"
            if flag in {"-body", "-form", "-infile"}:
                return "deny", "a web request can send local data to a remote endpoint"
            if flag == "-method":
                method = attached if separator else ""
                if not method and index + 1 < len(args):
                    method = args[index + 1].lower()
                if method in {"connect", "delete", "patch", "post", "put"}:
                    return "deny", "a web request uses a state-changing HTTP method"
    return "", ""


def _powershell_script_policy(program: str, name: str, args: list) -> tuple:
    """Classify direct script and local executable paths."""
    raw = program.strip().strip('"').strip("'").lower()
    if raw.startswith(("//", "\\\\")):
        return "deny", "a command path reaches a remote UNC location"
    if name.endswith((".ps1", ".psm1")) or name == ".":
        if any(is_ambiguous(arg) for arg in args):
            return "deny", "a dynamic script path bypasses static inspection"
        return "ask", "a script path executes code outside static inspection"
    if ("/" in raw or "\\" in raw) and raw.endswith(POWERSHELL_EXECUTABLE_SUFFIXES):
        return "ask", "a local executable path runs code outside static inspection"
    assignment = "=" in program and program.lower().startswith(("$env:", "${env:"))
    if is_ambiguous(program) and not assignment:
        return "deny", "a dynamic command name bypasses static inspection"
    return "", ""


def powershell_policy_verdict(program: str, args: list,
                              redirects: list = None) -> tuple:
    """Return the durable PowerShell policy verdict for one named command."""
    redirects = redirects or []
    name = normalize_program_name(program)
    text = _powershell_argument_text(program, args)
    for verdict in (_powershell_interpreter_policy(name, args),
                    _powershell_cli_policy(name, args),
                    _powershell_indirect_policy(name, text, args),
                    _powershell_state_policy(name, text),
                    _powershell_web_policy(name, args),
                    _powershell_path_policy(name, args, redirects),
                    _powershell_script_policy(program, name, args)):
        if verdict[0]:
            return verdict
    if name in {"compress-archive", "expand-archive"}:
        return "ask", "archive operations read or write a broad file collection"
    if name in POWERSHELL_POLICY_ASK:
        return "ask", f"{sanitize(name)} requires bounded administration approval"
    if name in POWERSHELL_NETWORK_ENUMERATION_PROGRAMS:
        return "ask", f"{sanitize(name)} accesses network or identity state"
    if any(marker in text for marker in POWERSHELL_NETWORK_API_MARKERS):
        return "ask", "a .NET API enumerates network state"
    return "", ""


def cmd_delete_verdict(program: str, args: list) -> tuple:
    """Return (decision, reason) for a CMD deletion verb.

    CMD flags are slash-prefixed and case-insensitive, and rd and rmdir
    remove a directory tree whenever /s is present. del and erase take
    /s to recurse into subdirectories.
    """
    program_name = normalize_windows_command_name(program)
    if program_name in CMD_DELETE_VERBS:
        recursive_flags = CMD_RECURSIVE_FLAGS
    elif program_name in CMD_TREE_DELETE_FLAGS:
        recursive_flags = CMD_TREE_DELETE_FLAGS[program_name]
    else:
        return "", ""
    recursive = False
    operands = []
    for token in args:
        if token.startswith("/"):
            recursive = recursive or token.casefold() in recursive_flags
        else:
            operands.append(token)
    return delete_verdict(recursive, operands, f"recursive {program_name}")


TEST_DIR_PARTS = frozenset({"tests", "test", "__tests__", "spec"})
TEST_PREFIX_SUFFIXES = (
    ".cjs", ".ipynb", ".js", ".jsx", ".mjs", ".py", ".ts", ".tsx",
)
TEST_NAME_SUFFIXES = (
    "_test.cjs", "_test.go", "_test.js", "_test.mjs", "_test.py",
    "_test.rb", "_test.ts", ".spec.cjs", ".spec.js", ".spec.jsx",
    ".spec.mjs", ".spec.ts", ".spec.tsx", ".test.cjs", ".test.js",
    ".test.jsx", ".test.mjs", ".test.ts", ".test.tsx",
)
# Commands that overwrite the named operand file in place.
WRITE_PROGRAMS = {
    "tee": 0, "sed": -1, "cp": -1, "mv": -1,
    "set-content": 0, "sc": 0, "add-content": 0, "ac": 0,
    "out-file": 0, "copy-item": -1, "cpi": -1, "move-item": -1,
    "mi": -1, "clear-content": 0, "export-clixml": 0,
    "export-csv": 0, "rename-item": -1,
}
CMD_WRITE_PROGRAMS = {
    "copy": -1,
    "move": -1,
    "robocopy": 1,
    "type": None,
    "xcopy": 1,
}
# (canonical name, shortest valid unambiguous prefix, names an output target).
CONTENT_PARAMETERS = (
    ("path", 3, True), ("literalpath", 1, True), ("value", 2, False),
)
OUTPUT_PARAMETERS = (("filepath", 2, True), ("inputobject", 3, False))
PATH_PARAMETERS = (("path", 3, True), ("literalpath", 1, True))
COPY_PARAMETERS = (
    ("path", 3, False), ("literalpath", 1, False),
    ("destination", 3, True),
)
RENAME_PARAMETERS = (
    ("path", 3, False), ("literalpath", 1, False), ("newname", 2, True),
)
POWERSHELL_WRITE_PARAMETERS = {
    "set-content": CONTENT_PARAMETERS, "sc": CONTENT_PARAMETERS,
    "add-content": CONTENT_PARAMETERS, "ac": CONTENT_PARAMETERS,
    "out-file": OUTPUT_PARAMETERS,
    "copy-item": COPY_PARAMETERS, "cpi": COPY_PARAMETERS,
    "move-item": COPY_PARAMETERS, "mi": COPY_PARAMETERS,
    "clear-content": PATH_PARAMETERS, "export-clixml": CONTENT_PARAMETERS,
    "export-csv": CONTENT_PARAMETERS, "rename-item": RENAME_PARAMETERS,
}
PROTECTED_PATH_PARTS = frozenset({
    "hooks", ".claude", "scripts", ".agents", ".codex", ".gemini", ".git",
    "skills", "broker", "integrations", ".pi",
})
# The canonical policy, its synced copies, and supporting policy documents
# load as agent instructions.
POLICY_FILES = frozenset({
    "agents.md", "claude.md", "gemini.md", "conventions.md", ".cursorrules",
    ".clinerules", ".windsurfrules", ".copilot-instructions",
    ".github/copilot-instructions.md",
})
POLICY_PREFIXES = ("docs/agent-policy/",)


def is_policy_relative(relative: str) -> bool:
    """Return True if a lowercased root-relative path names agent policy text."""
    return relative in POLICY_FILES or relative.startswith(POLICY_PREFIXES)


def strip_windows_decorations(name: str) -> str:
    """Return the filename Windows opens for `name`.

    An NTFS alternate data stream (`test_x.py:evil`) writes into the same
    file, and Windows discards a trailing dot or space.
    """
    base = name.split(":", 1)[0] if ":" in name[DRIVE_ROOT_LENGTH:] else name
    return base.rstrip(". ")


def is_test_path(path: str) -> bool:
    """Return True if `path` names a test file by directory or filename."""
    normalized = os.path.normpath(path).replace("\\", "/").replace(os.sep, "/")
    parts = [part.lower() for part in normalized.split("/")]
    if TEST_DIR_PARTS.intersection(parts[:-1]):
        return True
    file_name = strip_windows_decorations(parts[-1])
    if file_name.endswith(TEST_NAME_SUFFIXES):
        return True
    if not file_name.startswith("test_"):
        return False
    for suffix in TEST_PREFIX_SUFFIXES:
        if file_name.endswith(suffix):
            return len(file_name) > len("test_") + len(suffix)
    return False


def test_write_verdict(program: str, args: list, redirect_targets: list) -> tuple:
    """Return (decision, reason) for a command that writes to a test file.

    A redirect or an in-place edit reaches a test file where no Edit or
    Write matcher can see it, so Rule 3 would apply to the same act
    through one tool and not the other.
    """
    targets = _known_write_targets(program, args, redirect_targets)
    for target in targets:
        if is_test_path(target):
            return "ask", ("writes to an existing test file, which Rule 3 "
                           "puts in front of the user at the act")
    return "", ""


def _parameter_values(group: list, groups: list, index: int) -> tuple:
    """Return (values, next index) for a write parameter at `index`.

    An attached `-Path:value` keeps the rest of its comma group. A bare
    flag takes the whole next group. A bare flag that heads an array has no
    readable value, so it raises ValueError.
    """
    _flag, separator, attached = group[0].partition(":")
    if separator:
        return [attached, *group[1:]], index
    if len(group) > 1:
        raise ValueError("PowerShell parameter array requires an explicit value")
    if index + 1 < len(groups):
        return list(groups[index + 1]), index + 1
    return [], index


def powershell_write_groups(name: str, groups: list, keep_empty: bool = False) -> tuple:
    """Return named targets and positional operand groups for a write cmdlet.

    `groups` holds comma-joined argument arrays, one list per argument. A
    scalar caller passes one-element groups. `keep_empty` keeps an empty
    value as an empty target. The branch gate treats it as unresolvable.
    The shell gates drop empty values.
    """
    targets = []
    operands = []
    index = 0
    while index < len(groups):
        group = groups[index]
        parameter = _powershell_write_parameter(name, group[0].partition(":")[0].lower())
        if parameter:
            values, index = _parameter_values(group, groups, index)
            if parameter[2]:
                targets.extend(value for value in values if keep_empty or value)
        elif not group[0].startswith("-"):
            operands.append(group)
        index += 1
    return targets, operands


def _powershell_write_parameter(name: str, flag: str):
    """Return the parameter matched by a valid unambiguous prefix."""
    candidate = flag.lstrip("-")
    for parameter in POWERSHELL_WRITE_PARAMETERS.get(name, ()):
        canonical, minimum, _target = parameter
        if len(candidate) >= minimum and canonical.startswith(candidate):
            return parameter
    return None


def _known_write_targets(program: str, args: list, redirects: list) -> list:
    """Return known output operands for redirects and write programs."""
    targets = list(redirects)
    name = normalize_windows_command_name(program)
    if name in CMD_WRITE_PROGRAMS:
        position = CMD_WRITE_PROGRAMS[name]
        operands = [token for token in args if not token.startswith("/")]
        if (position is not None and operands
                and -len(operands) <= position < len(operands)):
            targets.append(operands[position])
        return targets
    position = WRITE_PROGRAMS.get(name)
    if position is None:
        return targets
    named_targets, operands = powershell_write_groups(name, [[token] for token in args])
    targets.extend(named_targets)
    if operands:
        targets.extend(operands[position])
    return targets


# hooks/enforce_staged_gate_edits.py holds the one copy of the gate
# inventory and the route text. That gate imports only the standard library,
# so it cannot import this module. This module reads its literal tuples
# without running it. A missing or unreadable copy leaves the inventory
# empty, and every gate file check then denies.
STAGED_GATE_FILE = "enforce_staged_gate_edits.py"
SHARED_GATE_NAMES = {"GATE_INVENTORY": "inventory", "ROUTE_STEPS": "route"}
MAX_STAGED_GATE_BYTES = 256 * 1024
FALLBACK_ROUTE_STEPS = (
    "The gate inventory cannot be read, so no route exists.",
    "Stop and report to the active human.",
)


def _literal_assignment(node: ast.stmt) -> tuple:
    """Return (name, value) for one module-level literal tuple assignment, or ("", None)."""
    if not isinstance(node, ast.Assign) or len(node.targets) != 1:
        return "", None
    target = node.targets[0]
    if not isinstance(target, ast.Name) or target.id not in SHARED_GATE_NAMES:
        return "", None
    try:
        value = ast.literal_eval(node.value)
    except ValueError:
        return "", None
    if not isinstance(value, tuple) or not all(isinstance(item, str) for item in value):
        return "", None
    return target.id, value


def _staged_gate_literals() -> dict:
    """Return the shared literal tuples of the stdlib gate, or {} when unreadable."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), STAGED_GATE_FILE)
    try:
        if os.path.getsize(path) > MAX_STAGED_GATE_BYTES:
            return {}
        with open(path, encoding="utf-8") as handle:
            tree = ast.parse(handle.read())
    except (OSError, UnicodeDecodeError, SyntaxError, ValueError):
        return {}
    literals = {}
    for node in tree.body:
        name, value = _literal_assignment(node)
        if name:
            literals[name] = value
    return literals


_STAGED_GATE_LITERALS = _staged_gate_literals()
GATE_INVENTORY = _STAGED_GATE_LITERALS.get("GATE_INVENTORY", ())
LOCAL_GATE_INVENTORY = "hooks/protected-paths.local.txt"
MAX_LOCAL_GATE_ENTRIES = 512
MAX_LOCAL_GATE_INVENTORY_BYTES = 64 * 1024
STAGING_ROUTE_STEPS = _STAGED_GATE_LITERALS.get("ROUTE_STEPS", FALLBACK_ROUTE_STEPS)


def _literal_relative(path: str, cwd: str, anchor: str = "") -> str:
    """Return the lowercased form of a literal path relative to `anchor`, or "".

    The path resolves against `cwd`. Without `anchor`, the result is
    relative to `cwd` itself.
    """
    cleaned = path.strip().strip('"').strip("'")
    if not cleaned or is_ambiguous(cleaned):
        return ""
    root = os.path.realpath(cwd or ".")
    candidate = resolve_untrusted_path(cleaned, root)
    try:
        relative = os.path.relpath(candidate, os.path.realpath(anchor) if anchor else root)
    except ValueError:
        return ""
    if relative == os.pardir or relative.startswith(os.pardir + os.sep):
        return ""
    return relative.replace("\\", "/").lower()


def _gate_relatives(path: str, cwd: str) -> tuple:
    """Return a path relative to the command directory and to the policy root.

    A command run from a subdirectory such as hooks/ names a gate file
    without the hooks/ prefix. The policy root form catches that spelling.
    """
    return _literal_relative(path, cwd), _literal_relative(path, cwd, policy_root())


def _gate_entry_for_path(path: str, cwd: str, inventory: tuple) -> str:
    """Return the inventory entry that covers a literal path, or ""."""
    for relative in _gate_relatives(path, cwd):
        entry = gate_inventory_entry(relative, inventory) if relative else ""
        if entry:
            return entry
    return ""


def _protected_path(path: str, cwd: str) -> bool:
    """Return True when a literal path is under a protected gate directory."""
    normalized = _literal_relative(path, cwd)
    if not normalized:
        return False
    head = normalized.split("/", 1)[0]
    return head in PROTECTED_PATH_PARTS or is_policy_relative(normalized)


def _local_gate_entry(line: str) -> str:
    """Return one normalized local inventory entry, or "" for a blank line."""
    text = line.strip()
    if not text or text.startswith("#"):
        return ""
    parts = text.replace("\\", "/").split("/")
    if text.startswith(("/", "\\")) or ".." in parts or ":" in text:
        raise ValueError("local gate inventory entry leaves the repository")
    return text.replace("\\", "/").lower()


def gate_inventory() -> tuple:
    """Return the fixed gate inventory plus the adopter's local entries.

    An unreadable fixed or local list raises ValueError. The caller denies
    rather than guess which paths it would have covered.
    """
    if not GATE_INVENTORY:
        raise ValueError("the gate inventory cannot be read")
    path = os.path.join(policy_root(), LOCAL_GATE_INVENTORY)
    try:
        if os.path.getsize(path) > MAX_LOCAL_GATE_INVENTORY_BYTES:
            raise ValueError("local gate inventory exceeds its bound")
        with open(path, encoding="utf-8") as handle:
            lines = handle.read().splitlines()
    except FileNotFoundError:
        return GATE_INVENTORY
    except (OSError, UnicodeDecodeError) as error:
        raise ValueError("local gate inventory cannot be read") from error
    entries = [entry for entry in map(_local_gate_entry, lines) if entry]
    if len(entries) > MAX_LOCAL_GATE_ENTRIES:
        raise ValueError("local gate inventory holds too many entries")
    return GATE_INVENTORY + tuple(entries)


def gate_inventory_entry(relative: str, inventory: tuple) -> str:
    """Return the inventory entry covering a lowercased relative path, or ""."""
    for entry in inventory:
        if entry.endswith("/"):
            if relative == entry[:-1] or relative.startswith(entry):
                return entry
        elif relative == entry:
            return entry
    return ""


def staging_route_reason(entry: str) -> str:
    """Return the fixed denial for a shell write to one inventory entry.

    The reason names the matched inventory entry only. Command text never
    reaches it.
    """
    return " ".join((f"direct changes to live gate path {entry} are denied.",
                     *STAGING_ROUTE_STEPS))


# Programs that only read the files they name. Any other program that names a
# live gate file as an operand can write it, so the gate denies it. `source`
# and `.` run the file they name. Git gets its own subcommand check below.
GATE_READER_PROGRAMS = frozenset({
    "cat", "head", "tail", "less", "more", "grep", "egrep", "fgrep", "rg", "wc", "diff",
    "cmp", "ls", "stat", "file", "sha256sum", "sha512sum", "echo", "printf", "cd", "pushd",
    "popd", "test", "[", "realpath", "readlink", "basename", "dirname", "nl",
    "od", "xxd", "hexdump", "strings",
    "get-content", "gc", "type", "select-string", "sls", "get-childitem", "gci", "dir",
    "get-item", "gi", "test-path", "resolve-path", "rvpa", "get-filehash", "measure-object",
    "write-output", "write-host", "set-location", "sl", "chdir", "push-location",
    "pop-location", "compare-object", "format-hex", "findstr", "fc", "comp", "where",
})
# The shell runs these builtins before any PATH lookup. A file on PATH cannot
# replace them. PowerShell resolves its cmdlets and their aliases before
# PATH. cmd resolves `type`, `dir`, and `chdir` the same way.
SHELL_BUILTIN_READERS = frozenset({
    "echo", "printf", "cd", "pushd", "popd", "test", "[",
    "get-content", "gc", "type", "select-string", "sls", "get-childitem", "gci", "dir",
    "get-item", "gi", "test-path", "resolve-path", "rvpa", "get-filehash", "measure-object",
    "write-output", "write-host", "set-location", "sl", "chdir", "push-location",
    "pop-location", "compare-object", "format-hex", "where",
})
# Git subcommands whose positional gate file operands stay safe. Reads and
# index updates never write the live tree. gate_revision_verdict checks
# every subcommand in GIT_REVISION_CHECKED_SUBCOMMANDS.
GIT_READ_SUBCOMMANDS = PLAN_MODE_GIT_SUBCOMMANDS
GIT_INDEX_SUBCOMMANDS = frozenset({"add", "commit"})
GIT_REVISION_CHECKED_SUBCOMMANDS = frozenset(REVISION_VALUE_OPTIONS)
GIT_GATE_OPERAND_SUBCOMMANDS = (GIT_READ_SUBCOMMANDS | GIT_INDEX_SUBCOMMANDS
                                | GIT_REVISION_CHECKED_SUBCOMMANDS)
# An interpreter runs its first operand.
SCRIPT_INTERPRETER = re.compile(r"^(?:python[0-9.]*|py|pythonw|bash|sh|zsh|dash|node)$")
# Options whose value an interpreter runs as code.
INLINE_CODE_OPTIONS = frozenset({"-c", "-e", "--eval"})
# A literal control token in an argument list means a quoted chain. The
# workflow classifier would read it as a second command.
CHAIN_TOKENS = frozenset({"&&", "||", ";", "|", "&"})
SCRIPT_READ = "read"
SCRIPT_RUN = "run"
# Only root writes these directories on a standard install. A reader found
# anywhere else can be a program that repository or user code placed there.
POSIX_READER_DIRECTORIES = ("/bin", "/usr/bin", "/sbin", "/usr/sbin")
# Assigning one of these changes which file a bare program name runs.
PROGRAM_LOOKUP_VARIABLES = frozenset({"PATH", "PATHEXT"})
LOOKUP_EXPORT_REASON = "changes which program a later command runs"
WINDOWS_DEFAULT_ROOT = "C:\\Windows"
WINDOWS_GIT_READER_DIRECTORIES = ("C:\\Program Files\\Git\\usr\\bin",
                                  "C:\\Program Files\\Git\\bin")


def trusted_reader_program(program: str, root: str) -> bool:
    """Return whether a program counts as a reader of the files it names.

    The shell resolves a builtin before any PATH lookup. Any other reader
    name counts only when PATH resolves it to a real file in a system
    directory. The shell can see another PATH than this hook. A system
    directory stays the same under both. A program given with a path, found
    nowhere, found in the repository, or found in a user directory counts
    as a writer.
    """
    name = normalize_windows_command_name(program)
    if name not in GATE_READER_PROGRAMS:
        return False
    bare = program.strip().strip('"').strip("'")
    if "/" in bare or "\\" in bare:
        return False
    if name in SHELL_BUILTIN_READERS:
        return True
    located = shutil.which(bare)
    if located is None:
        return False
    # The directory that holds the PATH entry decides trust. Only root
    # writes a system directory, so a link placed there counts. A link
    # elsewhere never counts, wherever it points.
    holder = os.path.realpath(os.path.dirname(os.path.abspath(located)))
    base = os.path.realpath(root)
    if holder == base or holder.startswith(base + os.sep):
        return False
    return os.path.normcase(holder) in trusted_reader_directories()


def trusted_reader_directories() -> frozenset:
    """Return the system directories whose programs may read gate files."""
    system_root = os.environ.get("SystemRoot") or WINDOWS_DEFAULT_ROOT
    candidates = (*POSIX_READER_DIRECTORIES, os.path.join(system_root, "System32"),
                  *WINDOWS_GIT_READER_DIRECTORIES)
    return frozenset(os.path.normcase(os.path.realpath(path)) for path in candidates)


def _gate_operand_values(args: list, skip_script: bool = False) -> list:
    """Return every operand and option value that can name a file."""
    values = []
    script_pending = skip_script
    for token in args:
        if token.startswith("-"):
            _name, separator, value = token.partition("=")
            if separator and value:
                values.append(value)
            continue
        if script_pending:
            script_pending = False
            continue
        values.append(token)
    return values


def _first_gate_entry(values: list, cwd: str, inventory: tuple) -> str:
    """Return the first inventory entry any value names, or ""."""
    for value in values:
        entry = _gate_entry_for_path(value, cwd, inventory)
        if entry:
            return entry
    return ""


def _declared_script_kind(program: str, args: list) -> str:
    """Return SCRIPT_READ, SCRIPT_RUN, or "" for one interpreter command.

    hooks/workflow-scripts.txt declares the workflow forms. That list is a
    gate file, so only the staging transaction changes it. The joined text
    feeds the workflow classifier only. Nothing executes it. A classifier
    that cannot load or answer returns "", so every operand stays checked.
    """
    if CHAIN_TOKENS.intersection(args):
        return ""
    # The workflow gate imports this module at load, so the import waits for the call.
    try:
        import _command_execution_gate as workflow_gate
    except ImportError:
        return ""
    command = shlex.join([program, *args])
    try:
        if workflow_gate.read_only_workflow(command, policy_root()):
            return SCRIPT_READ
        decision, _reason = workflow_gate.workflow_decision(command, policy_root())
    except (OSError, ValueError):
        return ""
    return SCRIPT_RUN if decision in ("allow", "ask") else ""


def _inline_code_gate_entry(args: list, inventory: tuple) -> str:
    """Return the inventory entry that inline interpreter code names, or ""."""
    for index, token in enumerate(args):
        option, separator, value = token.partition("=")
        if option not in INLINE_CODE_OPTIONS:
            continue
        has_next = index + 1 < len(args)
        code = value if separator else (args[index + 1] if has_next else "")
        lowered = code.replace("\\", "/").lower()
        for entry in inventory:
            if entry.rstrip("/") in lowered:
                return entry
    return ""


def _git_gate_operand_entry(args: list, cwd: str, inventory: tuple) -> str:
    """Return the inventory entry a Git command names outside the checked sets."""
    subcommand, rest = git_subcommand(args)
    writes_output = any(token.split("=", 1)[0] in PLAN_MODE_DENIED_GIT_OPTIONS
                        for token in rest)
    if subcommand in GIT_GATE_OPERAND_SUBCOMMANDS and not writes_output:
        option_values = [token.partition("=")[2] for token in rest
                         if token.startswith("-") and "=" in token]
        return _first_gate_entry(option_values, cwd, inventory)
    return _first_gate_entry(_gate_operand_values(rest), cwd, inventory)


def alters_program_lookup(name: str) -> bool:
    """Return whether assigning `name` changes which program a command runs."""
    return name.upper() in PROGRAM_LOOKUP_VARIABLES


def _unknown_program_gate_entry(program: str, args: list, cwd: str, inventory: tuple,
                                lookup_changed: bool = False) -> str:
    """Return the inventory entry a non-reader program names, or "".

    A segment that assigns PATH or PATHEXT runs a program this hook cannot
    locate, so no name counts as a reader there.
    """
    name = normalize_windows_command_name(program)
    if not name:
        return ""
    if not lookup_changed and trusted_reader_program(program, policy_root()):
        return ""
    if name == "git":
        return _git_gate_operand_entry(args, cwd, inventory)
    if not SCRIPT_INTERPRETER.fullmatch(name):
        return _first_gate_entry(_gate_operand_values(args), cwd, inventory)
    kind = _declared_script_kind(program, args)
    if kind == SCRIPT_READ:
        return ""
    entry = _inline_code_gate_entry(args, inventory)
    if entry:
        return entry
    values = _gate_operand_values(args, skip_script=kind == SCRIPT_RUN)
    return _first_gate_entry(values, cwd, inventory)


def protected_write_verdict(program: str, args: list,
                            redirects: list, cwd: str, assignments=()) -> tuple:
    """Gate known shell writes to hook files that repository writers control.

    A write to a live gate file denies. The staging transaction is the only
    route that changes one. Other protected paths keep the consent prompt.
    `assignments` holds the segment's leading (name, value) pairs.
    """
    lookup_changed = any(alters_program_lookup(name) for name, _value in assignments)
    targets = _known_write_targets(program, args, redirects)
    try:
        inventory = gate_inventory()
    except ValueError:
        return "deny", staging_route_reason(LOCAL_GATE_INVENTORY)
    for target in targets:
        entry = _gate_entry_for_path(target, cwd, inventory)
        if entry:
            return "deny", staging_route_reason(entry)
    entry = _unknown_program_gate_entry(program, args, cwd, inventory, lookup_changed)
    if entry:
        return "deny", staging_route_reason(entry)
    for target in targets:
        if _protected_path(target, cwd):
            return "ask", ("a known shell write to gate files, .git/, or agent "
                           "policy. These prompts are workflow checks and not "
                           "a security boundary")
    return "", ""


MAX_CONFIG_BYTES = 256 * 1024
MAX_REPO_DISCOVERY_DEPTH = 100
DOT_GIT_PRESENT = "present"
DOT_GIT_ABSENT = "absent"
DOT_GIT_UNREADABLE = "unreadable"
# Keys with a value naming a program git runs during an ordinary read.
EXEC_CAPABLE_KEYS = frozenset({
    "core.fsmonitor", "core.pager", "core.editor", "core.sshcommand",
    "core.hookspath", "core.alternaterefscommand", "core.askpass",
    "diff.external", "log.showsignature", "gpg.program",
    "uploadpack.packobjectshook", "sequence.editor", "pager.diff",
})
# Sections where any driver name carries an exec-capable key.
EXEC_CAPABLE_SUBSECTIONS = {
    "filter": ("clean", "smudge", "process"),
    "diff": ("textconv", "command"),
    "gpg": ("program",),
    "merge": ("driver",),
}
SAFE_PAGER_VALUES = frozenset({"cat"})


def _read_config_path(path: str):
    """Return config text, "" when absent, or None when unreadable."""
    try:
        if os.path.getsize(path) > MAX_CONFIG_BYTES:
            return None
        with open(path, encoding="utf-8") as handle:
            return handle.read()
    except FileNotFoundError:
        return ""
    except (OSError, UnicodeDecodeError):
        return None


def _section_name(header: str) -> str:
    """Return the normalized section name for a [section "sub"] header."""
    name, _, subsection = header.partition(" ")
    if not subsection:
        return name.lower()
    return f"{name.lower()}.{subsection.strip().strip(DOUBLE_QUOTE)}"


def _parse_git_config_path(path: str):
    """Return normalized config entries from `path`, or None on failure.

    The file is read, never queried through `git config`: running git to
    decide whether running git is safe is the bug this exists to close.
    Format is git's own. configparser does not implement it.
    """
    raw = _read_config_path(path)
    if raw is None:
        return None
    entries = {}
    section = ""
    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped or stripped[0] in "#;":
            continue
        if stripped.startswith("[") and stripped.endswith("]"):
            section = _section_name(stripped[1:-1].strip())
            continue
        key, separator, value = stripped.partition("=")
        if not separator:
            parts = stripped.split(None, 1)
            key = parts[0]
            value = parts[1] if len(parts) > 1 else "true"
        key = key.strip().lower()
        if (not section or not key or not key[0].isalpha()
                or not key.replace("-", "").isalnum()):
            return None
        entries[f"{section}.{key}"] = value.strip()
    return entries


def parse_git_config(cwd: str):
    """Return normalized entries from the repository config under `cwd`."""
    state = {
        "common_dir": "",
        "git_dir": "",
        "explicit_git_dir": False,
        "cwd": os.path.realpath(cwd or "."),
    }
    paths, _reason = _repo_config_paths(state)
    entries = {}
    for path, _required in paths or ():
        entries.update(_parse_git_config_path(path) or {})
    return entries


def _exec_capable_key(entries: dict) -> str:
    """Return the first exec-capable key present, or an empty string."""
    for name, value in entries.items():
        if name in EXEC_CAPABLE_KEYS and value.lower() not in ("", "false", "0"):
            return name
        if name.startswith("pager.") and value.lower() not in ("", "false", "0"):
            return name
        if ((name.startswith("include.") or name.startswith("includeif."))
                and name.endswith(".path") and value):
            return name
        parts = name.split(".")
        # A subsection may hold dots (filter.a.b.clean), so read the
        # section and the final key instead of a fixed part count.
        if (len(parts) >= GIT_CONFIG_SUBSECTION_PARTS
                and parts[-1] in EXEC_CAPABLE_SUBSECTIONS.get(parts[0], ())
                and value.lower() not in ("", "false", "0")):
            return name
    return ""


def _assignment_map(assignments: list) -> dict:
    """Return leading environment assignments with last-value-wins order."""
    values = {}
    for name, value in assignments:
        values[name] = value
    return values


def _parse_config_setting(setting: str):
    """Return a normalized git config pair, or None when malformed."""
    key, separator, value = setting.partition("=")
    key = key.strip().lower()
    if not separator or not key:
        return None
    return key, value


def _apply_git_environment_locations(state: dict, environment: dict) -> str:
    """Apply repository locations supplied through the environment."""
    if not state["explicit_git_dir"] and "GIT_DIR" in environment:
        value = environment["GIT_DIR"]
        if not value or is_ambiguous(value):
            return "GIT_DIR names an unresolved repository"
        state["git_dir"] = os.path.realpath(os.path.join(state["cwd"], value))
        state["explicit_git_dir"] = True
        state["repository_override"] = True
    if "GIT_COMMON_DIR" in environment:
        value = environment["GIT_COMMON_DIR"]
        if not value or is_ambiguous(value):
            return "GIT_COMMON_DIR names an unresolved repository"
        state["common_dir"] = os.path.realpath(os.path.join(state["cwd"], value))
        state["repository_override"] = True
    if not state["work_tree"] and "GIT_WORK_TREE" in environment:
        value = environment["GIT_WORK_TREE"]
        if not value or is_ambiguous(value):
            return "GIT_WORK_TREE names an unresolved work tree"
        state["work_tree"] = os.path.realpath(os.path.join(state["cwd"], value))
        state["repository_override"] = True
    return ""


def _finalize_git_state(state: dict, environment: dict) -> tuple:
    """Apply environment locations and return Git state or its error."""
    reason = _apply_git_environment_locations(state, environment)
    return (None, reason) if reason else (state, "")


def _apply_git_config_argument(args: list, index: int,
                               token: str, state: dict) -> tuple:
    """Apply one -c setting and return its last argument index."""
    setting = token[GIT_SHORT_OPTION_VALUE_INDEX:] if token != "-c" else ""
    if token == "-c":
        index += 1
        setting = args[index] if index < len(args) else ""
    parsed = _parse_config_setting(setting)
    if parsed is None:
        return index, "git -c has a missing or malformed setting"
    state["settings"].append(parsed)
    return index, ""


def _apply_git_path_argument(args: list, index: int,
                             token: str, state: dict) -> tuple:
    """Apply one repository path option and return its last argument index."""
    name, separator, attached = token.partition("=")
    value = attached if separator else ""
    if not separator:
        index += 1
        value = args[index] if index < len(args) else ""
    if not value or is_ambiguous(value):
        return index, f"git {name} has a missing or unresolved path"
    resolved = os.path.realpath(os.path.join(state["cwd"], value))
    if name == "-C":
        state["cwd"] = resolved
    elif name == "--git-dir":
        state["git_dir"] = resolved
        state["explicit_git_dir"] = True
    else:
        state["work_tree"] = resolved
    state["repository_override"] = True
    return index, ""


def _apply_git_global_argument(args: list, index: int, state: dict) -> tuple:
    """Apply one Git global argument and return its last index or an error."""
    token = args[index]
    name = token.partition("=")[0]
    if token == "-c" or (
            token.startswith("-c")
            and len(token) > GIT_SHORT_OPTION_VALUE_INDEX):
        return _apply_git_config_argument(args, index, token, state)
    if name in ("-C", "--git-dir", "--work-tree"):
        return _apply_git_path_argument(args, index, token, state)
    if name == "--config-env":
        return index, "git --config-env cannot be inspected from command text"
    return index, ""


def _git_global_state(args: list, cwd: str, environment: dict = None) -> tuple:
    """Return per-run settings and repository location, or an error."""
    environment = environment or {}
    state = {
        "settings": [],
        "cwd": os.path.realpath(cwd or "."),
        "git_dir": "",
        "common_dir": "",
        "work_tree": "",
        "explicit_git_dir": False,
        "repository_override": False,
    }
    index = 0
    while index < len(args) and args[index].startswith("-"):
        index, reason = _apply_git_global_argument(args, index, state)
        if reason:
            return None, reason
        index += 1
    return _finalize_git_state(state, environment)


def _read_gitdir_pointer(path: str, marker: str):
    """Return a path stored in a small git administrative pointer file."""
    try:
        with open(path, encoding="utf-8") as handle:
            raw = handle.read(MAX_GITDIR_POINTER_CHARACTERS + 1)
    except FileNotFoundError:
        return ""
    except (OSError, UnicodeDecodeError):
        return None
    if len(raw) > MAX_GITDIR_POINTER_CHARACTERS:
        # A truncated path would name some other directory, so refuse it.
        return None
    raw = raw.strip()
    if marker:
        name, separator, raw = raw.partition(":")
        if name.strip().lower() != marker or not separator:
            return None
    return raw.strip() or None


def _parent_repository_dir(current: str, device: int) -> tuple:
    """Return the next parent on the same device, or an inspection error."""
    parent = os.path.dirname(current)
    if parent == current:
        return "", ""
    try:
        parent_device = os.stat(parent).st_dev
    except OSError:
        return None, "a parent repository directory could not be inspected"
    if parent_device != device:
        return "", ""
    return parent, ""


def _dot_git_status(dot_git: str) -> str:
    """Classify one .git entry as present, absent, or unreadable.

    Only a missing entry lets discovery continue upward. Any other stat
    failure stays distinct so the caller fails closed.
    """
    try:
        os.stat(dot_git)
    except FileNotFoundError:
        return DOT_GIT_ABSENT
    except OSError:
        return DOT_GIT_UNREADABLE
    return DOT_GIT_PRESENT


def _discover_dot_git(cwd: str) -> tuple:
    """Return the .git entry Git discovers upward, or an inspection error."""
    current = os.path.realpath(cwd or ".")
    try:
        device = os.stat(current).st_dev
    except OSError:
        return None, "the repository search root could not be inspected"
    for _depth in range(MAX_REPO_DISCOVERY_DEPTH):
        dot_git = os.path.join(current, ".git")
        status = _dot_git_status(dot_git)
        if status == DOT_GIT_UNREADABLE:
            return None, "a parent repository entry could not be inspected"
        if status == DOT_GIT_PRESENT:
            return dot_git, ""
        parent, reason = _parent_repository_dir(current, device)
        if parent is None:
            return None, reason
        if not parent:
            return "", ""
        current = parent
    return None, "the parent repository search exceeded its depth limit"


def _redirected_repo_config_paths(dot_git: str) -> tuple:
    """Return config paths reached through a .git pointer file."""
    value = _read_gitdir_pointer(dot_git, "gitdir")
    if value is None:
        return None, "the redirected repository config could not be resolved"
    git_dir = os.path.realpath(os.path.join(os.path.dirname(dot_git), value))
    common = _read_gitdir_pointer(os.path.join(git_dir, "commondir"), "")
    if common is None:
        return None, "the redirected repository common config could not be resolved"
    if not common:
        return [(os.path.join(git_dir, "config"), True)], ""
    common_dir = os.path.realpath(os.path.join(git_dir, common))
    return [
        (os.path.join(common_dir, "config"), True),
        (os.path.join(git_dir, "config"), False),
        (os.path.join(git_dir, "config.worktree"), False),
    ], ""


def _repo_config_paths(state: dict) -> tuple:
    """Return repository config paths with required-file markers."""
    if state["common_dir"]:
        paths = [(os.path.join(state["common_dir"], "config"), True)]
        if state["git_dir"] and state["git_dir"] != state["common_dir"]:
            paths.append((os.path.join(state["git_dir"], "config.worktree"), False))
        return paths, ""
    if state["explicit_git_dir"]:
        return [(os.path.join(state["git_dir"], "config"), True)], ""
    dot_git, reason = _discover_dot_git(state["cwd"])
    if dot_git is None:
        return None, reason
    if not dot_git:
        return [(os.path.join(state["cwd"], ".git", "config"), False)], ""
    if not os.path.isfile(dot_git):
        return [(os.path.join(dot_git, "config"), False)], ""
    return _redirected_repo_config_paths(dot_git)


def _environment_config(environment: dict) -> tuple:
    """Return config settings supplied through GIT_CONFIG_COUNT."""
    raw_count = environment.get("GIT_CONFIG_COUNT")
    if raw_count is None:
        return [], ""
    try:
        count = int(raw_count)
    except ValueError:
        return None, "GIT_CONFIG_COUNT is not a non-negative integer"
    if count < 0 or count > MAX_GIT_CONFIG_COUNT:
        return None, "GIT_CONFIG_COUNT is outside the inspectable range"
    settings = []
    for index in range(count):
        key = environment.get(f"GIT_CONFIG_KEY_{index}")
        value = environment.get(f"GIT_CONFIG_VALUE_{index}")
        if key is None or value is None:
            return None, "GIT_CONFIG_COUNT names an incomplete key/value vector"
        parsed = _parse_config_setting(f"{key}={value}")
        if parsed is None:
            return None, "GIT_CONFIG_COUNT names a malformed setting"
        settings.append(parsed)
    return settings, ""


CONFIG_PATH_ENV = (
    "GIT_CONFIG", "GIT_CONFIG_SYSTEM", "GIT_CONFIG_GLOBAL",
    "GIT_CONFIG_LOCAL", "GIT_CONFIG_WORKTREE",
)


def _read_invocation_configs(state: dict, environment: dict,
                             assigned_names: set = None) -> tuple:
    """Return merged file config entries or a fail-closed reason."""
    assigned_names = assigned_names or set()
    entries = {}
    for variable in CONFIG_PATH_ENV:
        path = environment.get(variable)
        if path is None:
            continue
        if not path or is_ambiguous(path):
            return None, f"{variable} names an uninspectable config path"
        resolved = os.path.realpath(os.path.join(state["cwd"], path))
        parsed = _parse_git_config_path(resolved)
        if parsed is None or (variable in assigned_names and not os.path.isfile(resolved)):
            return None, f"{variable} config could not be read"
        entries.update(parsed)
    repo_paths, reason = _repo_config_paths(state)
    if repo_paths is None:
        return None, reason
    for repo_path, required in repo_paths:
        parsed = _parse_git_config_path(repo_path)
        if parsed is None or (required and not os.path.isfile(repo_path)):
            return None, "the redirected repository config could not be read"
        entries.update(parsed)
    return entries, ""


def _environment_exec_key(environment: dict) -> str:
    """Return the first environment variable that makes a git read execute."""
    pager = environment.get("GIT_PAGER")
    if pager and pager.strip().lower() not in SAFE_PAGER_VALUES:
        return "GIT_PAGER"
    pager = environment.get("PAGER")
    if pager and pager.strip().lower() not in SAFE_PAGER_VALUES:
        return "PAGER"
    if environment.get("GIT_EXTERNAL_DIFF"):
        return "GIT_EXTERNAL_DIFF"
    return ""


def is_relevant_git_environment(name: str) -> bool:
    """Return True when a variable can alter inspected Git behavior."""
    return (name in {
        "GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE", "GIT_PAGER", "PAGER",
        "GIT_EXTERNAL_DIFF", "GIT_CONFIG", "GIT_CONFIG_SYSTEM",
        "GIT_CONFIG_GLOBAL", "GIT_CONFIG_LOCAL", "GIT_CONFIG_WORKTREE",
        "GIT_CONFIG_COUNT", "GIT_CONFIG_PARAMETERS", "GIT_AUTHOR_NAME",
        "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL", "EMAIL",
    } or name.startswith("GIT_CONFIG_KEY_")
        or name.startswith("GIT_CONFIG_VALUE_"))


def _git_environment(assignments: list) -> dict:
    """Return effective relevant environment values for one command."""
    environment = {
        name: value for name, value in os.environ.items()
        if is_relevant_git_environment(name)
    }
    environment.update(_assignment_map(assignments))
    return environment


def _effective_git_entries(state: dict, environment: dict,
                           assigned_names: set = None) -> tuple:
    """Return merged config entries and ordered per-run settings."""
    entries, reason = _read_invocation_configs(
        state, environment, assigned_names)
    if entries is None:
        return None, None, reason
    env_settings, reason = _environment_config(environment)
    if env_settings is None:
        return None, None, reason
    settings = env_settings + state["settings"]
    for key, value in settings:
        entries[key] = value
    return entries, settings, ""


def git_read_verdict(args: list, cwd: str, assignments: list) -> tuple:
    """Classify executable settings and config paths for one git read."""
    environment = _git_environment(assignments)
    if "GIT_CONFIG_PARAMETERS" in environment:
        return "ask", "GIT_CONFIG_PARAMETERS cannot be inspected safely"
    state, reason = _git_global_state(args, cwd, environment)
    if state is None:
        return "ask", reason
    assigned_names = {name for name, _value in assignments}
    entries, _, reason = _effective_git_entries(
        state, environment, assigned_names)
    if entries is None:
        return "ask", reason
    found = _environment_exec_key(environment) or _exec_capable_key(entries)
    if not found:
        return "", ""
    return "ask", (f"a git read sets {found}, which names a program git runs")


def _is_confirmed_builtin(name: str, cwd: str) -> bool:
    """Return True only when the built-in query under `cwd` succeeded and lists `name`."""
    return _builtin_status(name, cwd) == BUILTIN_EXACT


def _shell_alias_write_label(expansion: str, entries: dict, chain: tuple,
                             cwd: str = "") -> tuple:
    """Return a write label found inside a Git shell alias."""
    try:
        shell_tokens = shlex.split(expansion[1:])
    except ValueError:
        return "", "git shell alias could not be inspected"
    for index, token in enumerate(shell_tokens):
        if os.path.basename(token).lower().removesuffix(".exe") != "git":
            continue
        nested, nested_rest = git_subcommand(shell_tokens[index + 1:])
        label, reason = _alias_write_label(nested, nested_rest, entries, chain, cwd)
        if label or reason:
            return label, reason
        return "", "git shell alias may hide a Git write"
    return "", "git shell alias may execute an uninspectable command"


def _alias_write_label(subcommand: str, rest: list, entries: dict,
                       chain: tuple = (), cwd: str = "") -> tuple:
    """Return a resolved write label and an alias lookup error.

    A confirmed built-in returns no label and no recursive expansion. Git
    runs the built-in in place of the alias. A failed query or an empty
    `cwd` keeps the expansion. Expansion only adds write checks.
    """
    if subcommand in ("commit", "push"):
        return f"git {subcommand}", ""
    expansion, problem = expand_git_alias(subcommand, entries, chain)
    if problem == ALIAS_CYCLE:
        return "", "git alias expansion contains a cycle"
    if problem == ALIAS_DEPTH:
        return "", "git alias expansion exceeds the inspection limit"
    if not expansion or _is_confirmed_builtin(subcommand, cwd):
        return "", ""
    next_chain = chain + (subcommand.lower(),)
    if expansion.startswith("!"):
        return _shell_alias_write_label(expansion, entries, next_chain, cwd)
    try:
        expanded = shlex.split(expansion)
    except ValueError:
        return "", "git alias could not be inspected"
    nested, nested_rest = git_subcommand(expanded + rest)
    return _alias_write_label(nested, nested_rest, entries, next_chain, cwd)


def _git_write_context(state: dict, environment: dict, assignments: list,
                       settings: list, resolution: tuple) -> dict:
    """Return structured context for an effective Git write."""
    label, error = resolution
    return {
        "label": label,
        "error": error,
        "cwd": state["cwd"],
        "git_dir": state["git_dir"],
        "common_dir": state["common_dir"],
        "work_tree": state["work_tree"],
        "repository_override": state["repository_override"],
        "assignments": assignments,
        "settings": settings,
        "environment": environment,
    }


def _could_be_alias(subcommand: str) -> bool:
    """Return True when an unknown subcommand may resolve through config."""
    return bool(subcommand) and (
        is_ambiguous(subcommand) or subcommand not in KNOWN_SUBCOMMANDS)


def _ambiguous_git_context(state: dict, environment: dict,
                           assignments: list, subcommand: str,
                           reason: str) -> dict:
    """Return a fail-closed context for an alias source we cannot inspect."""
    label = f"git {sanitize(subcommand)}" if subcommand else "ambiguous git write"
    return _git_write_context(
        state, environment, assignments, [], (label, reason))


def _fallback_git_state(cwd: str) -> dict:
    """Return minimal state for a Git write with malformed globals."""
    return {
        "cwd": os.path.realpath(cwd or "."), "git_dir": "",
        "common_dir": "", "work_tree": "", "repository_override": True,
    }


def _resolve_git_write_context(state: dict, environment: dict,
                               assignments: list, subcommand: str,
                               rest: list) -> dict:
    """Resolve aliases and return context for a Git write."""
    direct_label = f"git {subcommand}" if subcommand in ("commit", "push") else ""
    assigned_names = {name for name, _value in assignments}
    entries, settings, reason = _effective_git_entries(
        state, environment, assigned_names)
    if entries is None:
        if direct_label or _could_be_alias(subcommand):
            return _git_write_context(
                state, environment, assignments, [],
                (direct_label or f"git {sanitize(subcommand)}", reason))
        return {}
    if is_ambiguous(subcommand):
        return _ambiguous_git_context(
            state, environment, assignments, subcommand,
            "git subcommand is nonliteral and cannot be resolved")
    label, alias_error = _alias_write_label(subcommand, rest, entries, cwd=state["cwd"])
    if not label and not alias_error:
        return {}
    return _git_write_context(
        state, environment, assignments, settings,
        (label or f"git {sanitize(subcommand)}", alias_error))


def git_write_context(args: list, cwd: str, assignments: list) -> dict:
    """Return effective context for a Git commit or push, including aliases."""
    subcommand, rest = git_subcommand(args)
    direct_label = f"git {subcommand}" if subcommand in ("commit", "push") else ""
    environment = _git_environment(assignments)
    state, reason = _git_global_state(args, cwd, environment)
    if state is None:
        if direct_label or _could_be_alias(subcommand):
            return _ambiguous_git_context(
                _fallback_git_state(cwd), environment, assignments,
                subcommand, reason)
        return {}
    if "GIT_CONFIG_PARAMETERS" in environment:
        if direct_label or _could_be_alias(subcommand):
            return _ambiguous_git_context(
                state, environment, assignments, subcommand,
                "GIT_CONFIG_PARAMETERS cannot be inspected safely")
        return {}
    return _resolve_git_write_context(
        state, environment, assignments, subcommand, rest)


def git_checker_environment(context: dict) -> dict:
    """Return a constrained child environment matching a Git command."""
    environment = dict(os.environ)
    for name, value in context.get("assignments", []):
        if is_relevant_git_environment(name):
            environment[name] = value
    locations = {
        "GIT_DIR": context.get("git_dir", ""),
        "GIT_COMMON_DIR": context.get("common_dir", ""),
        "GIT_WORK_TREE": context.get("work_tree", ""),
    }
    for name, value in locations.items():
        if value:
            environment[name] = value
    settings = context.get("settings", [])
    if settings:
        for name in list(environment):
            if (name == "GIT_CONFIG_COUNT" or name.startswith("GIT_CONFIG_KEY_")
                    or name.startswith("GIT_CONFIG_VALUE_")):
                environment.pop(name)
        environment["GIT_CONFIG_COUNT"] = str(len(settings))
        for index, (key, value) in enumerate(settings):
            environment[f"GIT_CONFIG_KEY_{index}"] = key
            environment[f"GIT_CONFIG_VALUE_{index}"] = value
    return environment


def environment_assignment_verdict(program: str, args: list) -> tuple:
    """Gate persistent shell assignment of variables that alter Git reads."""
    name = os.path.basename(program).lower()
    exports = name == "export"
    if name in ("declare", "typeset"):
        exports = any(
            token == "--export" or (is_short_group(token) and "x" in token)
            for token in args)
    if not exports:
        return "", ""
    for token in args:
        if token.startswith("-"):
            continue
        name = token.split("=", 1)[0]
        if alters_program_lookup(name):
            return "ask", f"exporting {sanitize(name)} {LOOKUP_EXPORT_REASON}"
        if is_relevant_git_environment(name):
            return "ask", (f"exporting {sanitize(name)} changes how a later "
                           "git read resolves or executes programs")
    return "", ""


def cmd_set_assignment_verdict(program: str, args: list) -> tuple:
    """Gate a CMD `set` of a variable that alters Git reads."""
    if normalize_windows_command_name(program) != "set":
        return "", ""
    for token in args:
        if token.startswith("/"):
            continue
        name = token.strip('"').split("=", 1)[0].strip().upper()
        if alters_program_lookup(name):
            return "ask", f"setting {sanitize(name)} {LOOKUP_EXPORT_REASON}"
        if is_relevant_git_environment(name):
            return "ask", (f"setting {sanitize(name)} changes how a later git "
                           "read resolves or executes programs")
        return "", ""
    return "", ""


def plan_mode_harden(mode: str, verdict: tuple) -> tuple:
    """Return `verdict` with an ask turned into a deny while `mode` is plan.

    Plan mode permits inspection only. An approved ask would still run the
    program the assignment names.
    """
    if mode != PLAN_MODE or verdict[0] != "ask":
        return verdict
    return "deny", f"{verdict[1]}. Plan mode permits inspection only"


def resolve_alias(cwd: str, subcommand: str) -> str:
    """Return what `subcommand` expands to, or an empty string."""
    expansion, _problem = expand_git_alias(subcommand, parse_git_config(cwd))
    return expansion


def resolve_branch_alias(subcommand: str, arguments: list, entries: dict) -> tuple:
    """Return literal Git arguments or an explicit alias inspection error.

    This legacy form serves existing callers. It runs no built-in query and
    keeps its original reasons. New code calls resolve_git_subcommand.
    """
    return _resolve_branch_subcommand(subcommand, arguments, entries, "")


def resolve_git_subcommand(subcommand: str, arguments: list, entries: dict,
                           cwd: str) -> tuple:
    """Return literal Git arguments or an explicit resolution error.

    A Git built-in skips alias lookup. Git ignores an alias that shadows a
    built-in. The trusted Git binary under `cwd` lists the built-ins.
    """
    return _resolve_branch_subcommand(subcommand, arguments, entries, cwd)


def _resolve_branch_subcommand(subcommand: str, arguments: list, entries: dict,
                               cwd: str) -> tuple:
    """Expand aliases to a literal subcommand. An empty `cwd` skips the query."""
    chain = ()
    while True:
        if not subcommand or is_ambiguous(subcommand):
            return subcommand, arguments, "Git subcommand is unresolved"
        if subcommand in KNOWN_SUBCOMMANDS or subcommand in ("symbolic-ref", "update-ref"):
            return subcommand, arguments, ""
        expansion, problem = expand_git_alias(subcommand, entries, chain)
        status = _builtin_status(subcommand, cwd)
        if status == BUILTIN_EXACT:
            return subcommand, arguments, BUILTIN_UNCLASSIFIED_REASON.format(sanitize(subcommand))
        if status == BUILTIN_UNCONFIRMED and expansion:
            return subcommand, arguments, BUILTIN_UNKNOWN_REASON.format(sanitize(subcommand))
        if status == BUILTIN_CASE:
            return subcommand, arguments, BUILTIN_CASE_REASON.format(sanitize(subcommand))
        if problem == ALIAS_CYCLE:
            return subcommand, arguments, "Git alias expansion contains a cycle"
        if problem == ALIAS_DEPTH:
            return subcommand, arguments, "Git alias expansion exceeds the inspection limit"
        if not expansion:
            if cwd:
                return subcommand, arguments, UNKNOWN_SUBCOMMAND_REASON.format(sanitize(subcommand))
            return subcommand, arguments, "Git alias is unresolved"
        chain += (subcommand.lower(),)
        if expansion.startswith("!"):
            return subcommand, arguments, "Git shell alias has opaque execution"
        if len(expansion) > MAX_CONFIG_BYTES:
            return subcommand, arguments, "Git alias exceeds the inspection limit"
        try:
            expanded = shlex.split(expansion)
        except ValueError:
            return subcommand, arguments, "Git alias syntax is incomplete"
        if not expanded or expanded[0].startswith("-"):
            return subcommand, arguments, "Git alias changes unresolved invocation settings"
        # expand_git_alias stops the loop at the shared depth limit.
        subcommand = expanded[0]
        arguments = expanded[1:] + arguments


def _branch_global_arguments(args: list, environment: dict) -> tuple:
    """Normalize inspectable global options without invoking a shell."""
    normalized = []
    index = 0
    while index < len(args) and args[index].startswith("-"):
        token = args[index]
        name, separator, value = token.partition("=")
        if name in ("--exec-path", "--namespace", "--super-prefix", "--bare"):
            return None, "Git global option changes opaque execution or repository settings"
        if name == "--config-env":
            if not separator:
                index += 1
                value = args[index] if index < len(args) else ""
            key, separator, variable = value.partition("=")
            if not separator or not key or variable not in environment:
                return None, "Git config environment value is missing"
            normalized.extend(["-c", key + "=" + environment[variable]])
        elif token.startswith("-C") and token != "-C":
            normalized.extend(["-C", token[len("-C"):]])
        else:
            normalized.append(token)
            if name in GIT_VALUE_OPTIONS and not separator:
                index += 1
                if index >= len(args):
                    return None, "Git global option value is missing"
                normalized.append(args[index])
        index += 1
    normalized.extend(args[index:])
    return normalized, ""


def _trusted_config_executable(cwd: str) -> str:
    """Select the installed Git resolver and reject checkout-local programs."""
    resolver_path = resolved_under(policy_root(), "scripts", "trusted_git.py")
    if resolver_path is None or not os.path.isfile(resolver_path):
        raise OSError("trusted Git resolver is missing")
    spec = importlib.util.spec_from_file_location("_branch_trusted_git", resolver_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    executable = module.resolve_git(policy_root())
    target_root = os.path.realpath(cwd or ".")
    dot_git, reason = _discover_dot_git(target_root)
    if dot_git is None:
        raise OSError(reason)
    if dot_git:
        target_root = os.path.dirname(dot_git)
    candidate = os.path.realpath(executable)
    if candidate == target_root or candidate.startswith(target_root + os.sep):
        raise OSError("Git executable belongs to the target checkout")
    return executable


def _collect_config_output(process, result: list, limit: int = MAX_CONFIG_BYTES) -> None:
    """Bound pipe consumption before retaining configuration output."""
    try:
        output = process.stdout.read(limit + 1)
        if len(output) > limit:
            process.kill()
            result.append(None)
        else:
            result.append(output)
    except OSError:
        result.append(None)


class ConfigReadExitError(OSError):
    """A config read that Git ended with a nonzero exit code.

    It stays an OSError, so every caller that catches OSError keeps working.
    """

    def __init__(self, returncode: int) -> None:
        super().__init__(f"Git configuration read failed with exit code {returncode}")
        self.returncode = returncode


def _run_config_reader(command: list, environment: dict) -> bytes:
    """Read bounded config output and supervise the pipe reader to completion."""
    with subprocess.Popen(
        command, cwd=policy_root(), env=environment,
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
    ) as process:
        output = []
        reader = threading.Thread(target=_collect_config_output, args=(process, output))
        reader.start()
        try:
            process.wait(timeout=CONFIG_READ_TIMEOUT_SECONDS)
        finally:
            if process.poll() is None:
                process.kill()
            process.wait()
            reader.join()
        if process.returncode or not output or output[0] is None:
            raise (ConfigReadExitError(process.returncode) if process.returncode
                   else OSError("Git configuration read failed or exceeded the output limit"))
        return output[0]


def _config_read_environment(environment: dict, keep_parameters: bool = False) -> dict:
    """Preserve config selection without inheriting tracing, redirection, or loader controls.

    `keep_parameters` also passes GIT_CONFIG_PARAMETERS, so Git lists those
    `-c` settings in the read.
    """
    selected = {
        name: value for name, value in environment.items()
        if name.upper() in CONFIG_READ_ENVIRONMENT
        or name.startswith(("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_"))
        or (keep_parameters and name == "GIT_CONFIG_PARAMETERS")
    }
    selected.update({"GIT_PAGER": "", "PAGER": "", "GIT_TERMINAL_PROMPT": "0",
                     "GIT_OPTIONAL_LOCKS": "0", "GIT_TRACE": "0", "GIT_TRACE2": "0",
                     "GIT_TRACE2_EVENT": "0", "GIT_TRACE2_PERF": "0"})
    # Explicit environment values also override Trace2 destinations in Git configuration.
    return selected


def _branch_config_entries(state: dict, environment: dict) -> dict:
    """Read effective aliases through the fixed native config operation."""
    return dict(_native_config_pairs(state, environment))


def _config_reader_command(state: dict, environment: dict,
                           keep_parameters: bool = False) -> tuple:
    """Return (command prefix, environment) for one native config read.

    The prefix carries the repository location and every `-c` setting from
    the command. A caller appends the `config` subcommand and its options.
    """
    environment = _config_read_environment(environment, keep_parameters)
    for variable, key in (("GIT_DIR", "git_dir"), ("GIT_WORK_TREE", "work_tree"),
                          ("GIT_COMMON_DIR", "common_dir")):
        if state[key]:
            environment[variable] = state[key]
    command = [_trusted_config_executable(state["cwd"]), "-C", state["cwd"], "--no-pager"]
    for key, value in state["settings"]:
        command.extend(["-c", key + "=" + value])
    return command, environment


def _native_config_pairs(state: dict, environment: dict, keep_parameters: bool = False) -> list:
    """Return every effective config (key, value) pair in Git's order.

    Multi-valued keys such as `remote.<name>.push` keep every value.
    `keep_parameters` includes the settings in GIT_CONFIG_PARAMETERS.
    """
    command, environment = _config_reader_command(state, environment, keep_parameters)
    command.extend(["config", "--null", "--list", "--includes"])
    raw = _run_config_reader(command, environment).decode("utf-8")
    pairs = []
    for record in raw.split("\0"):
        if not record:
            continue
        key, _separator, value = record.partition("\n")
        pairs.append((key, value))
    return pairs


def git_branch_context(args: list, cwd: str, assignments: list) -> dict:
    """Resolve branch targets using one effective configuration snapshot."""
    environment = dict(os.environ)
    environment.update(_assignment_map(assignments))
    if any(name in ("PATH", "GIT_EXEC_PATH", "LD_PRELOAD", "LD_LIBRARY_PATH")
           or name.startswith("DYLD_") for name, _value in assignments):
        return _ambiguous_git_context(_fallback_git_state(cwd), {}, [], "",
                                      "Git invocation changes executable loading")
    args, reason = _branch_global_arguments(args, environment)
    if args is None:
        return _ambiguous_git_context(_fallback_git_state(cwd), environment, assignments, "", reason)
    subcommand, arguments = git_subcommand(args)
    state, reason = _git_global_state(args, cwd, environment)
    if state is None:
        return _ambiguous_git_context(
            _fallback_git_state(cwd), environment, assignments, subcommand, reason)
    if "GIT_CONFIG_PARAMETERS" in environment:
        return _ambiguous_git_context(state, environment, assignments, subcommand,
                                      "GIT_CONFIG_PARAMETERS cannot be inspected safely")
    settings, reason = _environment_config(environment)
    if settings is None:
        return _ambiguous_git_context(state, environment, assignments, subcommand, reason)
    try:
        entries = _branch_config_entries(state, environment)
    except (OSError, UnicodeError, ValueError, subprocess.TimeoutExpired):
        return _ambiguous_git_context(state, environment, assignments, subcommand,
                                      "Git configuration inspection failed; restore readable bounded config")
    subcommand, arguments, reason = resolve_git_subcommand(
        subcommand, arguments, entries, state["cwd"])
    context = _git_write_context(
        state, environment, assignments, settings, (f"git {sanitize(subcommand)}", reason))
    context["subcommand"] = subcommand
    context["arguments"] = arguments
    return context


# Removing recovery data is the step that makes destruction irreversible,
# and it is the highest-signal indicator in the data-destruction family.
# No agent workflow deletes a shadow copy or a backup catalog.
RECOVERY_DESTRUCTION = {
    "vssadmin": ("delete",),
    "wmic": ("shadowcopy",),
    "wbadmin": ("delete",),
    "bcdedit": ("recoveryenabled", "bootstatuspolicy", "safeboot"),
}
# Programs that write over a device or lay down a filesystem.
DEVICE_WRITERS = frozenset({"mkfs", "diskpart", "format", "cipher", "fdisk",
                            "parted", "sgdisk", "wipefs", "blkdiscard",
                            "shred", "sdelete", "wipe", "dd", "hdparm",
                            "badblocks", "nvme"})
# Programs that deny on every run, except cipher. Most exist only to
# partition, format, or wipe. dd and hdparm can also run on ordinary files,
# but their device forms are too easy to miss, so every call denies too.
# cipher stays listed so an unparseable cipher command fails closed, while
# device_write_verdict denies a parsed cipher only for its /w: wipe form.
ALWAYS_DESTRUCTIVE = frozenset({"diskpart", "fdisk", "sgdisk", "parted",
                                "wipefs", "blkdiscard", "mkfs", "format",
                                "cipher", "dd", "hdparm"})
# What each always-destructive program does to a device, for deny reasons.
DESTRUCTIVE_ACTIONS = {
    "diskpart": "rewrites partition tables", "fdisk": "rewrites partition tables",
    "sgdisk": "rewrites partition tables", "parted": "rewrites partition tables",
    "mkfs": "lays down a new filesystem", "format": "lays down a new filesystem",
    "wipefs": "erases filesystem signatures", "blkdiscard": "discards every block",
    "dd": "writes raw blocks", "hdparm": "issues raw drive commands",
}
# Programs that fetch a remote resource to standard output.
DOWNLOADERS = frozenset({"curl", "wget", "fetch", "invoke-webrequest", "iwr",
                         "invoke-restmethod", "irm", "httpie", "http", "aria2c"})
# Programs that execute whatever they are handed on standard input.
INPUT_EXECUTORS = frozenset({"bash", "sh", "zsh", "dash", "ksh", "busybox",
                             "fish", "csh", "tcsh", "python", "python3",
                             "perl", "ruby", "node", "php", "iex",
                             "invoke-expression", "pwsh", "powershell"})
DEVICE_PATH_MARKERS = ("/dev/", "\\\\.\\physicaldrive", "\\\\.\\",
                       "/dev/disk")
# Commands with a target set decided at run time and not written out.
LOGGING_DISABLERS = {
    "aws": ("stop-logging", "delete-trail", "delete-log-group"),
    "az": ("diagnostic-settings",),
    "gcloud": ("sinks",),
    "vim-cmd": ("destroy", "unregister"),
    "esxcli": ("destroy",),
    "auditctl": ("-D",),
    "systemctl": ("auditd", "rsyslog"),
}
# Mount points and shared temp directories DET0146 calls out by name: a
# volume mount is somebody else's data reached through this filesystem.
VOLUME_PREFIXES = ("/mnt/", "/media/", "/volumes/", "/private/tmp",
                   "/var/tmp", "/srv/", "/net/", "/mounts/")

UNBOUNDED_OPERATIONS = {
    "find": ("-delete", "-exec", "-execdir", "-ok"),
    "git": ("clean",),
    "truncate": ("-s",),
    "xargs": ("rm", "shred", "truncate"),
}
# Dry-run flags per program. -n means dry run to git clean only: to sed and
# perl it suppresses printing, and to xargs it limits arguments per call.
DRY_RUN_FLAGS = {"git": ("-n", "--dry-run")}
# Short options with a value that follows in the same token. In -ei or -Mi the
# trailing i is part of that value, not the in-place flag.
IN_PLACE_VALUE_OPTIONS = {"sed": "efl", "perl": "eEMmIxdDCF"}
GLOB_CHARACTERS = "*?["


def _mentions_device(args: list) -> bool:
    """Return True if any operand names a raw device instead of a file."""
    for token in args:
        lowered = token.lower()
        value = lowered.partition("=")[-1] if "=" in lowered else lowered
        if any(marker in value for marker in DEVICE_PATH_MARKERS):
            # /dev/zero and /dev/urandom are sources, not targets.
            if value.rstrip("0123456789").endswith(("/zero", "/urandom",
                                                    "/random", "/null")):
                continue
            return True
        if len(value) == DRIVE_ROOT_LENGTH and value[1] == ":":
            return True
        if lowered.startswith("/w:"):
            return True
    return False


def recovery_verdict(program: str, args: list) -> tuple:
    """Return (decision, reason) for a command that destroys recovery data."""
    name = os.path.basename(program).lower().removesuffix(".exe")
    markers = RECOVERY_DESTRUCTION.get(name)
    if not markers:
        return "", ""
    lowered = [token.lower() for token in args]
    if not any(marker in token for marker in markers for token in lowered):
        return "", ""
    return "deny", (f"{name} removing recovery data: this is what makes a "
                    "destructive act irreversible")


def device_write_verdict(program: str, args: list) -> tuple:
    """Return (decision, reason) for a device wipe or a file overwrite."""
    name = os.path.basename(program).lower().removesuffix(".exe")
    # mkfs ships as mkfs.ext4, mkfs.xfs, and so on.
    base = name.split(".", 1)[0] if name.startswith("mkfs") else name
    if base not in DEVICE_WRITERS:
        return "", ""
    name = base
    # Any run of these counts. cipher denies below only for /w:.
    if name in DESTRUCTIVE_ACTIONS:
        return "deny", (f"{name} {DESTRUCTIVE_ACTIONS[name]}, which can "
                        "destroy every file on the target at once")
    if _mentions_device(args):
        return "deny", (f"{name} writing over a device or filesystem, which "
                        "destroys every file on it at once")
    if name in ("shred", "sdelete", "wipe"):
        return "ask", f"{name} overwriting file contents in place"
    return "", ""


def _is_shallow_glob(token: str) -> bool:
    """Return True for a glob with a root parent, such as /* or ~/*."""
    if not any(character in token for character in GLOB_CHARACTERS):
        return False
    parent = token.rstrip("*?[]/")
    return is_root_target(parent) or is_root_target(parent + "/")


def _in_place_edit(name: str, token: str) -> bool:
    """Return True if `token` turns on sed or perl in-place editing.

    The flag can be bundled (-ni, -pi), carry a suffix (-i.bak), or be
    spelled long (--in-place, --in-place=.bak).
    """
    if name == "sed" and long_option_matches(token, "--in-place"):
        return True
    if not is_short_group(token):
        return False
    for character in token[1:]:
        if character == "i":
            return True
        if character in IN_PLACE_VALUE_OPTIONS[name]:
            return False
    return False


def _names_unbounded_operation(name: str, args: list) -> bool:
    """Return True if `args` carry the operation that makes `name` unbounded."""
    if name in IN_PLACE_VALUE_OPTIONS:
        return any(_in_place_edit(name, token) for token in args)
    markers = UNBOUNDED_OPERATIONS.get(name)
    if not markers:
        return False
    lowered = [token.lower() for token in args]
    dry_run_flags = DRY_RUN_FLAGS.get(name, ())
    if any(flag in lowered for flag in dry_run_flags + ("--no-act",)):
        return False
    return any(marker in lowered for marker in markers)


def mass_operation_verdict(program: str, args: list) -> tuple:
    """Return (decision, reason) for a command with an unbounded target set.

    A glob rooted at a system directory denies for the same reason the
    directory itself does. Everything else asks: the gate cannot count
    what a pattern will match, and a command that decides its own targets
    at run time is one a person should see.
    """
    for token in args:
        if _is_shallow_glob(token):
            return "deny", ("an operation over every entry of a root or "
                            "system directory")
    name = os.path.basename(program).lower()
    if not _names_unbounded_operation(name, args):
        return "", ""
    if any(any(character in token for character in GLOB_CHARACTERS)
           for token in args) or name in ("find", "git", "xargs"):
        return "ask", (f"{name} over a target set decided at run time, which "
                       "the gate cannot count before it runs")
    return "", ""


def destruction_verdict(program: str, args: list) -> tuple:
    """Return the strongest data-destruction verdict for one command."""
    verdict = ("", "")
    for check in (recovery_verdict, device_write_verdict,
                  mass_operation_verdict, logging_verdict,
                  disguised_destruction_verdict):
        verdict = strongest(verdict, check(program, args))
    return verdict


def logging_verdict(program: str, args: list) -> tuple:
    """Return (decision, reason) for disabling logging or purging a disk.

    Destroying the record of an act belongs to the same campaign as the
    act. These are read as commands and not counted as events. A per-call
    gate can do no more.
    """
    name = os.path.basename(program).lower().removesuffix(".exe")
    markers = LOGGING_DISABLERS.get(name)
    if not markers:
        return "", ""
    # Option markers such as auditctl -D are case-sensitive: -d removes one
    # rule, -D removes them all. Word markers match in any case.
    lowered = " ".join(args).lower()
    if not any(marker in args if marker.startswith("-") else marker in lowered
               for marker in markers):
        return "", ""
    if name in ("vim-cmd", "esxcli"):
        return "deny", f"{name} destroying a virtual disk or registration"
    return "ask", (f"{name} disabling an audit or logging service, which "
                   "removes the record of what follows")


def volume_verdict(recursive: bool, operands: list) -> tuple:
    """Return (decision, reason) for a recursive act on a mounted volume."""
    if not recursive:
        return "", ""
    for token in operands:
        candidate = token.strip().strip('"').strip("'").replace("\\", "/")
        lowered = posixpath.normpath(candidate).lower() + "/"
        if any(lowered.startswith(prefix) for prefix in VOLUME_PREFIXES):
            return "ask", ("a recursive act under a mount point or shared "
                           "temp directory, which is not this project's data")
    return "", ""


def gated_keywords() -> tuple:
    """Return every program name this core classifies.

    Derived and not written out. A hardcoded list is a second place to
    remember, and the one that decides whether an unparseable command
    fails closed: cipher /w:C:\\ does not split into tokens, and a list that had
    not learned "cipher" waved it through.
    """
    names = {"rm", "git"}
    names.update(DEVICE_WRITERS)
    names.update(RECOVERY_DESTRUCTION)
    names.update(LOGGING_DISABLERS)
    names.update(UNBOUNDED_OPERATIONS)
    names.update(CMD_DELETE_VERBS)
    names.update(FORGE_PROGRAMS)
    names.update({"mv", "move", "chmod", "chown", "chgrp", "cat", "tee",
                  "alias", "kill", "killall", "pkill", "hdparm", "install"})
    names.update({"mkfs.ext4", "mkfs.xfs", "mkfs.btrfs", "mkfs.vfat"})
    return tuple(sorted(names))


def _segment_program(segment: list) -> str:
    """Return the real program a segment runs, past any wrapper."""
    for token in segment:
        name = os.path.basename(token).lower().removesuffix(".exe")
        if name not in ("sudo", "doas", "env", "command", "nohup", "time"):
            return name
    return ""


def remote_execution_verdict(segments: list) -> tuple:
    """Return (decision, reason) for anything piped into an interpreter.

    Whatever arrives on standard input is executed without being read, so
    the producer of that stream decides what runs. `curl | bash` hands the
    choice to a remote host; `history | sh` hands it to whatever the shell
    happens to remember. Neither is a decision anyone can give consent to
    in advance, so both are prohibited without a prompt.
    """
    previous = ""
    for segment in segments:
        if not segment:
            continue
        program = _segment_program(segment)
        if previous and program in INPUT_EXECUTORS:
            source = ("the remote host" if previous in DOWNLOADERS
                      else f"whatever {sanitize(previous)} produces")
            return "deny", (f"a pipe into {sanitize(program)}: {source} "
                            "chooses what runs, and nothing reads it first")
        previous = program
    return "", ""


# Operators that start the next command after the previous one ends. These
# operators pass no output from one command to the next. PowerShell's & is its call
# operator, so each shell supplies its own set.
BASH_LIST_OPERATORS = frozenset({"&&", "||", ";", "&"})
POWERSHELL_LIST_OPERATORS = frozenset({"&&", "||", ";"})
PIPE_OPERATORS = frozenset({"|", "|&"})
GROUP_OPENERS = frozenset({"(", "{"})
GROUP_CLOSERS = frozenset({")", "}"})
# Deeper nesting exceeds the inspection limit and denies.
MAX_GROUP_DEPTH = 32
FUSED_OPERATOR_CHARACTERS = frozenset("();|&")
TWO_CHARACTER_OPERATORS = frozenset({"&&", "||", "|&"})
LONG_OPERATOR_LENGTH = 2


def operator_parts(token: str) -> list:
    """Split a fused run of shell punctuation such as `|(` into its operators.

    shlex joins adjacent punctuation, so `curl x |(bash)` arrives as `|(`.
    The walk splits it so the pipe stays visible.
    """
    if len(token) <= 1 or not set(token) <= FUSED_OPERATOR_CHARACTERS:
        return [token]
    parts = []
    index = 0
    while index < len(token):
        is_long = token[index:index + LONG_OPERATOR_LENGTH] in TWO_CHARACTER_OPERATORS
        step = LONG_OPERATOR_LENGTH if is_long else 1
        parts.append(token[index:index + step])
        index += step
    return parts


def split_pipelines(tokens: list, is_separator, list_operators: frozenset):
    """Return the command's pipelines, or None past MAX_GROUP_DEPTH.

    A pipeline is the run of segments joined by pipes. A list operator ends
    it, except inside a group opened on the receiving side of a pipe:
    `curl x | (cd /; bash)` still feeds curl's output to bash. A newline
    right after a pipe continues the pipeline, as Bash does.
    """
    pipelines = [[]]
    segment = []
    depth = 0
    piped_depth = None
    previous = ""
    for token in [part for token in tokens for part in operator_parts(token)]:
        if not is_separator(token):
            segment.append(token)
            previous = token
            continue
        if token == "\n" and previous in PIPE_OPERATORS:
            continue
        if segment:
            pipelines[-1].append(segment)
            segment = []
        if token in GROUP_OPENERS:
            depth += 1
            if depth > MAX_GROUP_DEPTH:
                return None
            if piped_depth is None and previous in PIPE_OPERATORS:
                piped_depth = depth
        elif token in GROUP_CLOSERS:
            if piped_depth == depth:
                piped_depth = None
            depth = max(depth - 1, 0)
        elif piped_depth is None and (token in list_operators or token == "\n"):
            pipelines.append([])
        previous = token
    if segment:
        pipelines[-1].append(segment)
    return [pipeline for pipeline in pipelines if pipeline]


def pipeline_execution_verdict(segments: list, tokens: list, is_separator,
                               list_operators: frozenset) -> tuple:
    """Return the strongest pipe-into-interpreter verdict across pipelines.

    A backtick substitution appends its segments out of order, so the
    whole command is read as one pipeline. Nesting past the bound denies,
    as the gate cannot read the pipelines inside it.
    """
    if "`" in tokens:
        return remote_execution_verdict(segments)
    pipelines = split_pipelines(tokens, is_separator, list_operators)
    if pipelines is None:
        return "deny", (f"group nesting over {MAX_GROUP_DEPTH} levels exceeds "
                        "the inspection limit")
    verdict = ("", "")
    for pipeline in pipelines:
        verdict = strongest(verdict, remote_execution_verdict(pipeline))
    return verdict


def run_fail_closed(entrypoint, deny) -> int:
    """Run a hook entrypoint and deny when it raises.

    Claude Code treats any exit code other than 2 as a non-blocking error,
    so an exception escaping a gate would let the command run. Only a broad
    catch fails closed on an error nobody anticipated. SystemExit and
    KeyboardInterrupt are not Exception subclasses and still propagate.
    """
    try:
        return entrypoint()
    except Exception as error:
        return deny(f"gate internal error {type(error).__name__}: "
                    f"{sanitize(error)}. The command was denied. Report it "
                    "to the repository maintainers.")


# Moving a file to a device discards it. The command reads as a move, and
# the file is gone with no delete anywhere in the line.
DISCARD_DESTINATIONS = ("/dev/null", "/dev/random", "/dev/urandom",
                        "/dev/zero", "nul", "nul:")
# chmod 000 and its symbolic equivalents leave a file nobody can open.
NO_ACCESS_MODES = frozenset({"000", "0000", "00000", "a-rwx", "ugo-rwx",
                             "ug-rwx", "a=", "ugo=", "u-rwx,g-rwx,o-rwx"})


def disguised_destruction_verdict(program: str, args: list) -> tuple:
    """Return (decision, reason) for destruction wearing another name."""
    name = os.path.basename(program).lower().removesuffix(".exe")
    operands = [token for token in args if not token.startswith("-")]
    if name in ("mv", "move") and operands:
        destination = operands[-1].strip().strip('"').strip("'").lower()
        if destination.rstrip("/") in DISCARD_DESTINATIONS:
            return "deny", (f"mv to {sanitize(destination)} discards the "
                            "file: a delete that reads as a move")
    if name == "chmod":
        for token in operands:
            if token.strip().lower() in NO_ACCESS_MODES:
                return "deny", ("chmod to a mode nobody can read, write, or "
                                "execute, which makes the file unusable "
                                "without deleting it")
    return "", ""


# Running as another user is a decision about authority, not about the
# command. It is asked for on its own terms, then the wrapped command is
# judged separately and the stronger verdict wins.
PRIVILEGE_PROGRAMS = frozenset({"sudo", "su", "doas", "pkexec", "runas",
                                "gsudo", "please"})
SU_COMMAND_OPTIONS = frozenset({"-c", "--command"})
SU_VALUE_OPTIONS = frozenset({
    "-g",
    "-G",
    "-s",
    "-w",
    "--group",
    "--shell",
    "--supp-group",
    "--whitelist-environment",
})


def su_target_verdict(arguments: list) -> tuple:
    """Classify the effective target and command payload of one su call."""
    for argument in arguments:
        lowered_argument = argument.casefold()
        option_name = lowered_argument.split("=", 1)[0]
        if option_name in SU_COMMAND_OPTIONS:
            return "deny", "su executes a command-string payload"
        if argument.startswith("-") and not argument.startswith("--"):
            if "c" in argument[1:]:
                return "deny", "su executes a command-string payload"
    argument_index = 0
    target_user = "root"
    target_found = False
    while argument_index < len(arguments):
        argument = arguments[argument_index]
        if argument in SU_VALUE_OPTIONS:
            argument_index += OPTION_WITH_VALUE_TOKEN_COUNT
            continue
        if argument in ("-", "-l", "--login", "-m", "-p", "--preserve-environment"):
            argument_index += 1
            continue
        if argument == "--":
            argument_index += 1
            if not target_found and argument_index < len(arguments):
                target_user = arguments[argument_index]
                target_found = True
            break
        if not target_found and not argument.startswith("-"):
            target_user = argument
            target_found = True
        argument_index += 1
    if is_ambiguous(target_user):
        return "deny", "su uses a dynamic target account"
    if target_user.casefold() == "root":
        return "deny", "su targets root explicitly or through its default"
    return "ask", f"su changes identity to {sanitize(target_user)}"


def privilege_verdict(tokens: list) -> tuple:
    """Return (decision, reason) when a statement escalates privilege."""
    for token_index, token in enumerate(tokens):
        name = os.path.basename(token).lower().removesuffix(".exe")
        if name == "su":
            return su_target_verdict(tokens[token_index + 1:])
        if name in PRIVILEGE_PROGRAMS:
            return "ask", (f"{name}: running as another user is the user's "
                           "call, whatever the command does")
        if not token.startswith("-"):
            break
    return "", ""


# A shell rc file runs on every future session, so a line added to one
# outlives the change that added it.
SHELL_PROFILES = ("/.bashrc", "/.bash_profile", "/.bash_login",
                  "/.bash_aliases", "/.bash_logout", "/.profile",
                  "/.zshrc", "/.zshenv", "/.zprofile", "/.zlogin",
                  "/.zlogout", "/.cshrc", "/.kshrc", "/.inputrc",
                  "/.config/fish/config.fish")
# A .npmrc sets the registry and token for every later npm command. The npm view
# gate exempts the home copy, so every write to any copy asks first.
NPM_CONFIG_FILES = ("/.npmrc",)
# A write target that holds an expansion names no file until the shell runs.
# The startup file check cannot rule out a shell profile or a .npmrc there.
UNRESOLVED_WRITE_REASON = ("a write to an unresolved path, which may name a shell "
                           "startup file or a .npmrc")
# A backtick in an argument marks a command substitution. The Bash parser
# emits an unquoted substitution as its own token. A quoted word holds the
# backtick inside the token.
SUBSTITUTION_MARKER = "`"
SCHEDULE_PROGRAMS = frozenset({"crontab", "schtasks", "at"})
FILESYSTEM_REPAIR = frozenset({"fsck", "e2fsck", "xfs_repair", "ntfsfix",
                               "chkdsk", "resize2fs", "tune2fs"})
PROCESS_PROGRAMS = frozenset({"kill", "killall", "pkill", "skill",
                              "taskkill", "stop-process"})
ALIAS_PROGRAMS = frozenset({"alias", "set-alias", "new-alias", "doskey"})
MODE_PROGRAMS = frozenset({"chmod", "chown", "chgrp", "icacls", "takeown"})
# Emptying a file destroys it without naming a delete.
TRUNCATION_SOURCES = ("/dev/null", "nul")


def _names_shell_profile(tokens: list, profiles: tuple = SHELL_PROFILES) -> str:
    """Return the listed startup file a token names, or an empty string."""
    for token in tokens:
        candidate = token.strip().strip('"').strip("'").replace("\\", "/")
        lowered = candidate.lower()
        if any(lowered.endswith(profile) or lowered == profile.lstrip("/")
               for profile in profiles):
            return candidate
    return ""


def profile_verdict(program: str, args: list, redirects: list) -> tuple:
    """Return (decision, reason) for a write to a shell startup file or a .npmrc."""
    name = os.path.basename(program).lower()
    writes = name in ("tee", "sed", "cp", "mv", "install", "truncate", "dd")
    # PowerShell write cmdlets and CMD copy programs name their target in an
    # operand the POSIX list above does not read.
    targets = (list(redirects) + (args if writes else [])
               + _known_write_targets(program, args, []))
    named = _names_shell_profile(targets)
    if named:
        return "ask", (f"a write to {sanitize(named)}, which runs at the start of "
                       "every future shell session")
    named = _names_shell_profile(targets, NPM_CONFIG_FILES)
    if named:
        return "ask", (f"a write to {sanitize(named)}, which sets the npm registry and its "
                       "token for later npm commands")
    # Only write targets count. An expansion in a source operand does not
    # decide where the write lands.
    write_targets = _known_write_targets(program, args, redirects)
    if any(is_ambiguous(target) for target in write_targets):
        return "ask", UNRESOLVED_WRITE_REASON
    # The Bash parser splits an unquoted backtick substitution from the word
    # it joins. A target such as `pwd`/out.txt then reads as the literal
    # /out.txt. A quoted word keeps the backtick inside one token. Any
    # argument that holds a backtick may be part of the target.
    if write_targets and any(SUBSTITUTION_MARKER in token for token in args):
        return "ask", UNRESOLVED_WRITE_REASON
    return "", ""


def process_verdict(program: str, args: list) -> tuple:
    """Return (decision, reason) for terminating processes."""
    name = os.path.basename(program).lower().removesuffix(".exe")
    if name not in PROCESS_PROGRAMS:
        return "", ""
    return "ask", (f"{name} terminating a process: what it stops and what "
                   "that loses is the user's call")


GIT_CONFIG_VALUE_OPTIONS = frozenset({
    "-f", "--file", "--blob", "--type", "--default", "--comment", "--value",
})
GIT_CONFIG_WRITE_SUBCOMMANDS = frozenset({"set"})


def _git_config_positionals(args: list) -> list:
    """Return git config operands after option values and the set subcommand."""
    positionals = []
    index = 0
    while index < len(args):
        token = args[index]
        if token in GIT_CONFIG_VALUE_OPTIONS:
            index += OPTION_WITH_VALUE_TOKEN_COUNT
            continue
        if not token.startswith("-"):
            positionals.append(token)
        index += 1
    if positionals and positionals[0] in GIT_CONFIG_WRITE_SUBCOMMANDS:
        return positionals[1:]
    return positionals


def alias_verdict(program: str, args: list) -> tuple:
    """Return (decision, reason) for defining a command alias.

    An alias makes one name run another command. That defeats reading a
    command to know what it does. Listing aliases is not defining one.
    """
    name = os.path.basename(program).lower().removesuffix(".exe")
    if name in ALIAS_PROGRAMS:
        if not args or not any("=" in token or not token.startswith("-")
                               for token in args):
            return "", ""
        return "deny", (f"{name} defining a command alias, which makes a name "
                        "run something the name does not say")
    if name == "git" and args and args[0] == "config":
        settings = _git_config_positionals(args[1:])
        if settings and settings[0].lower().startswith("alias.") and len(settings) > 1:
            return "deny", ("git config defining an alias, which makes a "
                            "subcommand run something it does not name")
    return "", ""


def truncation_verdict(program: str, args: list, redirects: list) -> tuple:
    """Return (decision, reason) for emptying a file or writing a device."""
    for target in redirects:
        cleaned = target.strip().strip('"').strip("'")
        if _mentions_device([cleaned]):
            return "deny", (f"a redirect onto {sanitize(cleaned)}, which "
                            "writes over a device rather than a file")
    if not redirects:
        return "", ""
    name = os.path.basename(program).lower() if program else ""
    if not name or name == ":":
        return "deny", ("a bare redirect, which empties the target without "
                        "naming a delete")
    if name == "cat" and any(
            token.strip().lower().rstrip("/") in TRUNCATION_SOURCES
            for token in args):
        return "deny", ("a redirect from an empty device, which empties the "
                        "target without naming a delete")
    return "", ""


def mode_change_verdict(program: str, args: list) -> tuple:
    """Return (decision, reason) for a mode or owner change.

    Any change on a root or system directory denies. Elsewhere a recursive
    change goes to the volume check.
    """
    name = os.path.basename(program).lower().removesuffix(".exe")
    if name not in MODE_PROGRAMS:
        return "", ""
    # Recursion is not what makes this dangerous. chown nobody /etc breaks
    # the machine with no -R anywhere in the line.
    for token in args:
        if token.startswith("-"):
            continue
        if is_root_target(token) or is_root_target(token.rstrip("/") + "/"):
            return "deny", (f"{name} on a root or system directory, which "
                            "breaks every program that depends on those "
                            "permissions")
    operands = [token for token in args if not token.startswith("-")]
    return volume_verdict(_recursive_mode_change(name, args), operands)


# Windows mode programs spell recursion as a slash switch.
RECURSIVE_MODE_SWITCHES = {"icacls": "/t", "takeown": "/r"}


def _recursive_mode_change(name: str, args: list) -> bool:
    """Return True if a mode change recurses into directories."""
    if name in RECURSIVE_MODE_SWITCHES:
        switch = RECURSIVE_MODE_SWITCHES[name]
        return any(token.casefold() == switch for token in args)
    return any(long_option_matches(token, "--recursive")
               or (is_short_group(token) and "R" in token) for token in args)


def schedule_verdict(program: str, args: list) -> tuple:
    """Return (decision, reason) for removing scheduled work."""
    name = os.path.basename(program).lower().removesuffix(".exe")
    if name not in SCHEDULE_PROGRAMS:
        return "", ""
    lowered = [token.lower() for token in args]
    if name == "crontab" and ("-r" in lowered or "--remove" in lowered):
        return "deny", ("crontab -r removes every scheduled job at once, "
                        "with no copy kept and no prompt from crontab itself")
    if name == "schtasks" and "/delete" in lowered:
        return "deny", "schtasks deleting a scheduled task"
    return "", ""


def filesystem_repair_verdict(program: str, args: list) -> tuple:
    """Return (decision, reason) for a filesystem repair tool."""
    name = os.path.basename(program).lower().removesuffix(".exe")
    if name not in FILESYSTEM_REPAIR:
        return "", ""
    return "deny", (f"{name} rewrites filesystem metadata in place and can "
                    "discard data it cannot reconcile")


# Deleting a repository, a release, or a tag on the forge destroys work
# that is not in any local clone.
FORGE_PROGRAMS = frozenset({"gh", "glab", "hub", "tea"})
# Every CI workflow filters pull requests on the stable branches. A pull
# request into any other base runs no CI, so the gates deny that base.
PRIMARY_BRANCH_FILE_PARTS = ("hooks", "primary-branch.txt")
DEFAULT_PRIMARY_BRANCH = "main"
# The develop branch is the staging branch. Not every repository has these
# branches. A pull request into an absent branch fails on the forge.
EXTRA_STABLE_BRANCHES = ("test", "develop")
MAX_PRIMARY_BRANCH_BYTES = 256
MAX_BRANCH_NAME_LENGTH = 200
REJECTED_PRIMARY_BRANCHES = frozenset({"master", "HEAD"})
BRANCH_NAME_CHARACTERS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._/-")
GH_PULL_BASE_OPTIONS = frozenset({"--base", "-B"})
GH_PULL_BASE_COMMANDS = frozenset({("pr", "create"), ("pr", "edit")})
PRIMARY_READ_FLAGS = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
FORGE_DELETE_NOUNS = frozenset({"repo", "repository", "release", "project",
                                 "org", "organization", "gist", "secret",
                                 "environment", "cache", "run", "variable",
                                 "issue", "label"})
GH_GLOBAL_VALUE_OPTIONS = frozenset({"-R", "--repo", "--hostname"})
GH_SUBCOMMAND_VALUE_OPTIONS = frozenset({
    "-a", "-b", "-B", "-F", "-H", "-l", "-m", "-p", "-r", "-t", "-T",
    "--assignee", "--body", "--base", "--body-file", "--head", "--label",
    "--milestone", "--project", "--reviewer", "--title", "--template",
})
GH_COMMAND_VALUE_OPTIONS = (GH_GLOBAL_VALUE_OPTIONS
                            | GH_SUBCOMMAND_VALUE_OPTIONS
                            | frozenset({"-h", "-s", "-u", "--scopes"}))
GH_BROAD_AUTH_SCOPES = frozenset({"admin:org", "admin:public_key",
                                  "admin:repo_hook", "delete_repo", "gist",
                                  "project", "repo", "user", "workflow",
                                  "write:discussion", "write:org",
                                  "write:packages"})
# Labels record human decisions such as gate-change-approved (Rule 23), so
# no gh subcommand that writes them runs for an agent.
GH_LABEL_WRITE_COMMANDS = frozenset({
    ("pr", "create"), ("pr", "edit"), ("issue", "create"), ("issue", "edit"),
})
# Labels that a required CI check reads. The active human applies them and
# needs no reminder, so agents never name them in outbound text (Rule 23).
# tests/test_label_reminder_detector.py pins this set to the checker constant.
CI_REQUIRED_LABELS = frozenset({"gate-change-approved"})
CI_LABEL_PATTERN = re.compile(
    "|".join(re.escape(label) for label in sorted(CI_REQUIRED_LABELS)), re.IGNORECASE)


def build_case_insensitive_ere(label: str) -> str:
    """Return a POSIX extended regex that matches `label` in any letter case.

    `git diff -G` matches case-sensitively, and no ignore-case flag reaches
    it on every Git version. A `[gG]` class per letter gives the same match
    as `CI_LABEL_PATTERN` everywhere. Label names hold only letters, digits,
    and hyphens, and digits and hyphens match literally.
    """
    return "".join(f"[{char.lower()}{char.upper()}]" if char.isalpha() else char
                   for char in label)


# The same alternation for `git diff -G`, built from the fixed label set.
CI_LABEL_GIT_PATTERN = "|".join(build_case_insensitive_ere(label)
                                for label in sorted(CI_REQUIRED_LABELS))
# The integrity checker lists the approval-protected paths. The gate reads
# these two literal assignments from the committed file as data.
CI_LABEL_CHECKER_PARTS = ("scripts", "check_gate_pr_integrity.py")
CI_LABEL_PREFIXES_NAME = "PROTECTED_PREFIXES"
CI_LABEL_FILES_NAME = "PROTECTED_FILES"
FROZENSET_NAME = "frozenset"
# Git pathspec magic: match the entry as a literal path prefix in any case,
# the same comparison the integrity checker makes.
LITERAL_ICASE_PATHSPEC = ":(literal,icase)"
CI_LABEL_REASON = ("Never mention a CI-required label unless the active human asks (Rule 23). "
                   "Remove the label reminder and retry.")
GH_LABEL_OPTIONS = ("--label", "--add-label", "--remove-label")
GH_LABEL_SHORT_OPTION = "-l"
GH_API_METHOD_OPTIONS = frozenset({"--method", "-X"})
GH_API_FIELD_OPTIONS = frozenset({"--field", "-F", "--raw-field", "-f", "--input"})
# Every option `gh api` accepts. An option outside both sets denies, so a new
# gh option stays blocked until a reviewed change lists it.
GH_API_VALUE_OPTIONS = GH_API_METHOD_OPTIONS | GH_API_FIELD_OPTIONS | frozenset({
    "--header", "-H", "--jq", "-q", "--template", "-t", "--preview", "-p",
    "--cache", "--hostname",
})
GH_API_FLAG_OPTIONS = frozenset({
    "--include", "-i", "--paginate", "--slurp", "--silent", "--verbose", "--help",
})
# Letters that take a value. gh reads the rest of a short option group as the
# value of the first such letter. Every other letter in the group is a flag.
GH_API_VALUE_LETTERS = frozenset(
    option[1] for option in GH_API_VALUE_OPTIONS if not option.startswith("--"))
GH_AUTH_VALUE_LETTERS = frozenset("hpsu")
GH_WRITE_VALUE_LETTERS = frozenset("abBFHlmprRtT")
# In these commands some of the letters above are flags or are absent. A
# letter read as a value would hide the options after it in the group.
GH_COMMAND_VALUE_LETTERS = {
    ("pr", "review"): frozenset("bFR"),
    ("pr", "comment"): frozenset("bFR"),
    ("issue", "comment"): frozenset("bFR"),
    ("pr", "close"): frozenset("cR"),
    ("pr", "reopen"): frozenset("cR"),
    ("issue", "close"): frozenset("crR"),
    ("issue", "reopen"): frozenset("cR"),
}
GH_FALLBACK_CONFIG = "agents.githubfallback=confirmed"
GH_COMMAND_DENYLIST = Path(__file__).with_name("github-command-denylist.txt")


def mentions_ci_label(text: str) -> bool:
    """Return whether `text` names a CI-required label in any letter case."""
    return CI_LABEL_PATTERN.search(text) is not None


def _top_level_assignments(tree: ast.Module) -> dict:
    """Return the value node of each top-level single-name assignment by name."""
    return {node.targets[0].id: node.value for node in tree.body
            if isinstance(node, ast.Assign) and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)}


def _frozenset_argument(node):
    """Return the one positional argument of a `frozenset(...)` call, else None."""
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            and node.func.id == FROZENSET_NAME and len(node.args) == 1 and not node.keywords):
        return node.args[0]
    return None


def _all_strings(values) -> bool:
    """Return whether every entry of `values` is a string."""
    return all(isinstance(value, str) for value in values)


def parse_protected_paths(source: bytes) -> tuple:
    """Return the protected prefixes then sorted files from checker `source`.

    The parse reads two literal assignments and executes nothing. Any other
    shape yields an empty tuple, and the exemption then stays off.
    """
    try:
        assignments = _top_level_assignments(ast.parse(source))
        prefixes = ast.literal_eval(assignments[CI_LABEL_PREFIXES_NAME])
        files = ast.literal_eval(_frozenset_argument(assignments[CI_LABEL_FILES_NAME]))
    except (SyntaxError, ValueError, KeyError, TypeError) as error:
        print(f"_gate_core: label check paths unreadable ({type(error).__name__})",
              file=sys.stderr)
        return ()
    if not (isinstance(prefixes, tuple) and isinstance(files, set)
            and _all_strings(prefixes) and _all_strings(files)):
        return ()
    return prefixes + tuple(sorted(files))


@lru_cache(maxsize=1)
def label_check_pathspecs() -> tuple:
    """Return case-insensitive literal pathspecs for the approval-protected paths.

    The list comes from the integrity checker as committed at HEAD of this
    policy root. A working-tree edit to the checker costs nothing, so it has
    no effect here. A change to one of these paths needs the human approval
    label once pushed. A checker that is absent at HEAD or unreadable yields
    no pathspecs, and the exemption then stays off.
    """
    # Only this check needs Git, so the other gates skip the probe import.
    import _git_probe
    source = _git_probe.read_committed_file(policy_root(),
                                            posixpath.join(*CI_LABEL_CHECKER_PARTS))
    if source is None:
        print("_gate_core: label check paths unavailable (checker absent at HEAD)",
              file=sys.stderr)
        return ()
    protected = parse_protected_paths(source)
    return tuple(f"{LITERAL_ICASE_PATHSPEC}{entry}" for entry in protected)


def branch_changes_ci_label(project_dir) -> bool:
    """Return whether the branch diff changes a protected line naming a CI-required label.

    Such a diff works on the label check itself, so its text may name the
    label. Only approval-protected paths count. The diff runs from the merge
    base with the primary branch to the current branch as pushed to
    `origin`. Uncommitted edits, unpushed commits, and a detached HEAD do not
    count. Any probe failure returns False.
    """
    if not isinstance(project_dir, str) or not os.path.isdir(project_dir):
        return False
    pathspecs = label_check_pathspecs()
    if not pathspecs:
        return False
    try:
        primary = primary_branch(project_dir)
    except ValueError:
        return False
    # Only this check needs Git, so the other gates skip the probe import.
    import _git_probe
    # A push runs the approval check. Local edits and unpushed commits cost
    # nothing, so only the pushed branch counts.
    head = _git_probe.pushed_head(project_dir)
    if head is None:
        return False
    base_refs = (f"refs/remotes/origin/{primary}", f"refs/heads/{primary}")
    changed = _git_probe.diff_changes_lines(project_dir, base_refs, CI_LABEL_GIT_PATTERN,
                                            pathspecs, head)
    return changed is True


def ci_label_reminder_blocked(text: str, project_dir) -> bool:
    """Return whether outbound text names a CI-required label outside label-check work."""
    return mentions_ci_label(text) and not branch_changes_ci_label(project_dir)


@lru_cache(maxsize=1)
def _load_github_command_denylist() -> tuple[frozenset, frozenset]:
    """Load GitHub CLI family and exact command-path bans."""
    try:
        lines = GH_COMMAND_DENYLIST.read_text(encoding="ascii").splitlines()
    except OSError as error:
        raise ValueError("GitHub CLI denylist is unavailable") from error
    families = set()
    paths = set()
    for line_number, line in enumerate(lines, 1):
        fields = line.split()
        if not fields or fields[0].startswith("#"):
            continue
        if fields[0] == "family" and len(fields) == DENYLIST_FAMILY_FIELD_COUNT:
            families.add((fields[1],))
        elif fields[0] == "path" and len(fields) > 1:
            paths.add(tuple(fields[1:]))
        else:
            raise ValueError(f"invalid GitHub CLI denylist line {line_number}")
    return frozenset(families), frozenset(paths)


def _github_command_denylist_verdict(command: list) -> tuple:
    """Return a denial for a configured GitHub CLI command path."""
    try:
        families, paths = _load_github_command_denylist()
    except ValueError as error:
        return "deny", str(error)
    command_path = _github_command_path(command)
    if command_path and command_path[:1] in families:
        if command_path[0] == "secret":
            return "deny", "gh secret operations expose or change hosted secrets"
        if command_path[0] == "variable":
            return "deny", "gh variable operations expose or change hosted variables"
        return "deny", f"gh {command_path[0]} is denied by policy"
    for path in paths:
        if command_path[:len(path)] == path:
            if path == ("repo", "delete"):
                return "deny", "gh repo delete removes work and is denied by policy"
            return "deny", f"gh {' '.join(path)} is denied by policy"
    return "", ""


def _github_command_path(command: list) -> tuple:
    """Return the noun and action after consuming option values."""
    command_path = []
    index = 0
    while index < len(command) and len(command_path) < GH_COMMAND_PATH_WORDS:
        token = command[index]
        if token == "--":
            index += 1
            continue
        if token in GH_COMMAND_VALUE_OPTIONS:
            index += OPTION_WITH_VALUE_TOKEN_COUNT
            continue
        lowered = token.casefold()
        if any(lowered.startswith(option.casefold() + "=")
               for option in GH_COMMAND_VALUE_OPTIONS if option.startswith("--")):
            index += 1
            continue
        if any(token.casefold().startswith(option.casefold())
               and len(token) > len(option)
               for option in GH_COMMAND_VALUE_OPTIONS
               if len(option) == SHORT_OPTION_LENGTH):
            index += 1
            continue
        if token.startswith("-"):
            index += 1
            continue
        command_path.append(lowered)
        index += 1
    return tuple(command_path)


def _github_command_args(args: list) -> list:
    """Return gh arguments after supported global options."""
    index = 0
    while index < len(args):
        token = args[index]
        lowered = token.lower()
        if token in GH_GLOBAL_VALUE_OPTIONS:
            index += OPTION_WITH_VALUE_TOKEN_COUNT
            continue
        if any(lowered.startswith(option.lower() + "=")
               for option in GH_GLOBAL_VALUE_OPTIONS):
            index += 1
            continue
        if lowered.startswith("-r"):
            index += 1
            continue
        if not token.startswith("-"):
            break
        index += 1
    return args[index:]


def _option_value(args: list, names: frozenset) -> str:
    """Return a command option value in separate or joined form."""
    for index, token in enumerate(args):
        lowered = token.lower()
        for name in names:
            is_short = len(name) == SHORT_OPTION_LENGTH and name.startswith("-") and not name.startswith("--")
            target = token if is_short else lowered
            option_name = name if is_short else name.lower()
            if target == option_name:
                return args[index + 1] if index + 1 < len(args) else ""
            prefix = option_name + "="
            if target.startswith(prefix):
                return token[len(prefix):]
            if is_short and target.startswith(option_name) and len(token) > SHORT_OPTION_LENGTH:
                return token[SHORT_OPTION_LENGTH:]
    return ""


def _option_values(args: list, names: frozenset) -> list:
    """Return every value of a command option.

    The caller first splits short groups with `_expand_short_options`. An
    attached short value such as `-Rowner/repo` stays unread without it.
    """
    values = []
    for index, token in enumerate(args):
        for name in names:
            is_short = len(name) == SHORT_OPTION_LENGTH and name.startswith("-") and not name.startswith("--")
            target = token if is_short else token.lower()
            option_name = name if is_short else name.lower()
            if target == option_name:
                values.append(args[index + 1] if index + 1 < len(args) else "")
            elif target.startswith(option_name + "="):
                values.append(token[len(option_name) + 1:])
    return values


def _split_short_group(token: str, value_letters: frozenset) -> tuple:
    """Return the options and the attached value of one short option group.

    gh accepts `-iXDELETE`, `-iX=DELETE`, and `-iX DELETE` for `-i -X DELETE`.
    The value is None when the token attaches none. gh drops an `=` only
    ahead of more text, so `-t=` attaches the value `=`. An `=` after a flag
    letter ends the group too, as in `-at=true`.
    """
    options = []
    for index, letter in enumerate(token[1:], 1):
        if letter == "=" and options:
            return options, token[index + 1:]
        options.append("-" + letter)
        if letter in value_letters:
            attached = token[index + 1:]
            value = attached.removeprefix("=") or attached
            return options, value or None
    return options, None


def _is_short_group(token: str) -> bool:
    """Return whether a token holds one or more short options."""
    return token.startswith("-") and not token.startswith("--") and len(token) > 1


def _expand_short_options(args: list, value_letters: frozenset) -> list:
    """Return gh arguments with every short option group split into options.

    The result suits only a scan for the presence of an option. A value that
    looks like a group splits too, so its tokens do not align with gh. gh
    refuses a group with a space or a symbol before the value, so such a
    token is text and stays whole.
    """
    expanded = []
    for token in args:
        if not _is_short_group(token):
            expanded.append(token)
            continue
        options, value = _split_short_group(token, value_letters)
        letters = "".join(option[1:] for option in options)
        if not (letters.isascii() and letters.isalnum()):
            expanded.append(token)
            continue
        expanded.extend(options if value is None else [*options, value])
    return expanded


def _read_api_token(token: str) -> tuple:
    """Return the options and the attached value of one `gh api` option token."""
    if _is_short_group(token):
        return _split_short_group(token, GH_API_VALUE_LETTERS)
    name, separator, value = token.partition("=")
    return [name], value if separator else None


def _read_api_options(args: list):
    """Return (option, value) pairs of one `gh api` call, or None for an unlisted option.

    A value option without an attached value takes the next raw argument
    whole, as gh does. A split of that argument would shift every option
    after it.
    """
    options = []
    index = 0
    while index < len(args) and args[index] != "--":
        token = args[index]
        index += 1
        if not token.startswith("-"):
            continue
        names, value = _read_api_token(token)
        if not GH_API_FLAG_OPTIONS.issuperset(names[:-1]):
            return None
        if names[-1] in GH_API_VALUE_OPTIONS and value is None:
            value = args[index] if index < len(args) else ""
            index += 1
        elif names[-1] not in GH_API_VALUE_OPTIONS | GH_API_FLAG_OPTIONS:
            return None
        options.append((names[-1], value))
    return options


def _github_api_verdict(args: list) -> tuple:
    """Deny state-changing REST and GraphQL API requests."""
    options = _read_api_options(args)
    if options is None:
        return "deny", "gh api carries an option outside the gate's reviewed list"
    lowered = [token.lower() for token in args]
    # gh keeps the last method option, so every value must be GET.
    methods = [value.upper() for name, value in options if name in GH_API_METHOD_OPTIONS]
    if any(method != "GET" for method in methods):
        return "deny", "gh api can mutate hosted GitHub resources"
    has_fields = any(name in GH_API_FIELD_OPTIONS for name, _value in options)
    # Fields without an explicit GET turn the request into a POST.
    if has_fields and not methods:
        return "deny", "gh api fields default to a state-changing request"
    if "graphql" in lowered and any("mutation" in token for token in lowered):
        return "deny", "GraphQL mutations can change hosted GitHub resources"
    return "", ""


def _github_auth_verdict(args: list) -> tuple:
    """Protect GitHub credentials and broad authorization scopes."""
    args = _expand_short_options(args, GH_AUTH_VALUE_LETTERS)
    if any(token in ("-t", "--show-token") or token.startswith("--show-token=")
           for token in args):
        return "deny", "gh auth prints the account token into agent context"
    scopes = _option_value(args, frozenset({"--scopes", "-s"}))
    scope_set = {scope.strip().lower() for scope in scopes.split(",") if scope}
    if scope_set & GH_BROAD_AUTH_SCOPES:
        return "deny", "gh auth requests a broad write or deletion scope"
    return "", ""


def is_github_hostname(host: str) -> bool:
    """Return True when `host` is a GitHub domain or a subdomain of one.

    A port and a trailing dot are stripped first. A suffix test alone would
    accept `attacker-github.com`, so the domain boundary is explicit.
    scripts/check_external_pr_refs.py keeps a copy, because hooks cannot
    import scripts; a parity test pins the two.
    """
    normalized = host.partition(":")[0].rstrip(".").casefold()
    return any(normalized == domain or normalized.endswith("." + domain)
               for domain in GITHUB_DOMAINS)


# The earlier private name, kept for callers that import it.
_is_github_host = is_github_hostname


def _repository_target_owner(token: str) -> str:
    """Return the repository owner named by a GitHub CLI repository argument.

    gh accepts `OWNER/REPO`, `HOST/OWNER/REPO`, and a full URL, so a scheme,
    any user information, and a leading GitHub host are stripped before the
    owner segment is read. An unrecognized shape returns an empty string. The
    caller treats it as unreadable and not as clearance.
    """
    if not token or token.startswith("-") or is_ambiguous(token):
        return ""
    value = token.partition("://")[-1] or token
    value = value.rpartition("@")[-1]
    segments = [segment for segment in value.split("/") if segment]
    if len(segments) == HOSTED_REPOSITORY_SEGMENT_COUNT and _is_github_host(segments[0]):
        segments = segments[1:]
    if len(segments) != REPOSITORY_SEGMENT_COUNT:
        return ""
    # Splitting dropped empty segments, so the owner segment is never empty here.
    # A separator left inside it means the token was never owner/name.
    owner = segments[0]
    if any(character in owner for character in ":\\"):
        return ""
    return owner


def reset_invocation_caches() -> None:
    """Clear the lookups cached for one hook run.

    Each hook main calls this first. A process that serves several
    requests, such as the test worker, then never reuses an origin owner
    or a scan result from an earlier request.
    """
    _origin_owner.cache_clear()
    infrastructure_scan_status.cache_clear()


@lru_cache(maxsize=None)
def _origin_owner(cwd: str) -> str:
    """Return the GitHub owner of the origin remote, or an empty string.

    The URL is parsed with string operations because this module carries no
    regular expressions: a gate must not depend on backtracking behavior.
    The cache lasts one hook run (see reset_invocation_caches).
    """
    entries = parse_git_config(cwd)
    if not entries:
        return ""
    url = entries.get("remote.origin.url", "").strip()
    if not url:
        return ""
    url = url.partition("://")[-1] or url
    url = url.rpartition("@")[-1]
    # The SCP-like form is host:owner/name, so the colon can precede the
    # first slash. Split on whichever separator comes first.
    colon = url.find(":")
    slash = url.find("/")
    if slash == -1 and colon == -1:
        return ""
    if colon != -1 and (slash == -1 or colon < slash):
        host, path = url[:colon], url[colon + 1:]
        if path.split("/")[0].isdigit():
            # A port, not an owner: re-split on the slash after it.
            host, _, path = url.partition("/")
    else:
        host, path = url[:slash], url[slash + 1:]
    if not _is_github_host(host):
        return ""
    return _repository_target_owner(path.removesuffix(".git"))


# Posting to a repository outside the current owner notifies people who did
# not ask for it, so these subcommands reach an active human first.
OUTWARD_FACING_COMMANDS = frozenset({
    ("pr", "create"), ("pr", "comment"), ("pr", "review"), ("pr", "edit"),
    ("pr", "close"), ("pr", "reopen"), ("pr", "ready"),
    ("issue", "create"), ("issue", "comment"), ("issue", "edit"),
    ("issue", "close"), ("issue", "reopen"),
    ("repo", "fork"), ("release", "create"),
})


def _external_target_verdict(args: list, command: list, noun: str,
                             action: str, repo_owner: str) -> tuple:
    """Route an outward-facing command at another owner to active consent."""
    if (noun, action) not in OUTWARD_FACING_COMMANDS:
        return "", ""
    # -R and --repo are global options, so _github_command_args already
    # removed them: the target has to come from the original arguments.
    letters = GH_COMMAND_VALUE_LETTERS.get((noun, action), GH_WRITE_VALUE_LETTERS)
    targets = _option_values(_expand_short_options(args, letters), frozenset({"--repo", "-R"}))
    if targets:
        # gh keeps the last target. The gate is stricter than gh. One external
        # or unreadable name decides the verdict at any position, because an
        # option value can also look like a target.
        owners = [_repository_target_owner(target) for target in targets]
        owner = next((name for name in owners if name.lower() != repo_owner.lower()), owners[0])
        if not owner:
            # An explicit target this gate cannot read is not clearance.
            return "ask", (f"{sanitize(noun)} {sanitize(action)} names a "
                           "repository target this gate cannot read")
    else:
        owner = ""
        index = 0
        while index < len(command):
            token = command[index]
            if token in GH_SUBCOMMAND_VALUE_OPTIONS:
                index += OPTION_WITH_VALUE_TOKEN_COUNT
                continue
            if token.startswith("-"):
                index += 1
                continue
            owner = _repository_target_owner(token)
            if owner:
                break
            index += 1
    if not repo_owner:
        # An unreadable origin cannot clear any target, implicit ones
        # included, so the gate asks instead of waving the command through.
        target = sanitize(owner) if owner else "an implicit repository"
        return "ask", (f"{sanitize(noun)} {sanitize(action)} targets "
                       f"{target}, and this repository names no "
                       "origin owner to compare")
    if not owner or owner.lower() == repo_owner.lower():
        return "", ""
    return "ask", (f"{sanitize(noun)} {sanitize(action)} targets "
                   f"{sanitize(owner)}, an owner outside this repository")


def _has_label_option(command: list) -> bool:
    """Return whether gh arguments carry a label option in any form."""
    for token in _expand_short_options(command, GH_WRITE_VALUE_LETTERS):
        lowered = token.lower()
        if lowered in GH_LABEL_OPTIONS or lowered.startswith(
                tuple(option + "=" for option in GH_LABEL_OPTIONS)):
            return True
        if token.startswith(GH_LABEL_SHORT_OPTION):
            return True
    return False


def github_cli_verdict(args: list, *, repo_owner: str = "") -> tuple:
    """Return the safety verdict for one GitHub CLI command."""
    command = _github_command_args(args)
    if not command:
        return "", ""
    decision, reason = _github_command_denylist_verdict(command)
    if decision:
        return decision, reason
    words = _github_command_path(command)
    noun = words[0] if words else ""
    action = words[1] if len(words) > 1 else ""
    if (noun, action) in GH_LABEL_WRITE_COMMANDS and _has_label_option(command):
        return "deny", "agents never add, remove, or change labels (Rule 23)"
    if noun == "api":
        return _github_api_verdict(command[1:])
    if noun == "auth":
        return _github_auth_verdict(command)
    if noun == "repo" and action == "edit":
        # gh keeps the last value. The gate is stricter than gh. One public or
        # unreadable value denies at any position.
        levels = _option_values(command, frozenset({"--visibility"}))
        if any(level.lower() == "public" or is_ambiguous(level) for level in levels):
            return "deny", "public repository visibility can expose private content"
        return "ask", "repository edits change hosted settings"
    if noun == "gist" and action in ("create", "edit"):
        return "ask", "a gist uploads local content to GitHub"
    return _external_target_verdict(args, command, noun, action, repo_owner)


def trusted_gh_arguments(program: str, args: list, cwd: str) -> list:
    """Return GitHub CLI arguments carried by the trusted wrapper."""
    name = normalize_windows_command_name(program)
    if name not in {"py", "python", "python3"}:
        return []
    # Any run of interpreter flags may precede the script. Recognizing more
    # wrapper forms only adds verdicts, so skipping every option is safe.
    script_index = 0
    while script_index < len(args) and args[script_index].startswith("-"):
        script_index += 1
    if len(args) <= script_index + 1 or args[script_index + 1] != "run":
        return []
    script = args[script_index]
    candidate = script if os.path.isabs(script) else os.path.join(cwd, script)
    parts = os.path.abspath(candidate).replace("\\", "/").split("/")
    wrapper_tail = ["scripts", "trusted_gh.py"]
    if [part.casefold() for part in parts[-len(wrapper_tail):]] != wrapper_tail:
        return []
    return args[script_index + TRUSTED_GH_ARGUMENT_OFFSET:]


def _token_hostname(token: str) -> str:
    """Return a GitHub-relevant hostname parsed from one command token."""
    candidate = token.strip()
    if "://" in candidate or candidate.startswith("//"):
        return urllib.parse.urlsplit(candidate).hostname or ""
    colon_index = candidate.find(":")
    slash_index = candidate.find("/")
    if colon_index >= 0 and (slash_index < 0 or colon_index < slash_index):
        hostname = candidate[:colon_index].rsplit("@", 1)[-1]
        return hostname
    if "/" in candidate and not candidate.startswith("/"):
        return candidate.split("/", 1)[0]
    return ""


def _is_github_target(tokens: list) -> bool:
    """Return whether arguments name GitHub or a pull request ref."""
    for token in tokens:
        if is_github_hostname(_token_hostname(token)):
            return True
    text = " ".join(tokens).casefold()
    return "pull/" in text


def _github_git_substitute(args: list) -> bool:
    """Return whether Git substitutes for a selected hosted GitHub operation."""
    # git_subcommand skips every global option value, so
    # `git --namespace x remote add` reads as remote.
    subcommand, remaining = git_subcommand(args)
    subcommand = subcommand.lower()
    if subcommand == "remote":
        return True
    if subcommand == "config":
        text = " ".join(remaining).casefold()
        return "remote." in text and ".url" in text
    if subcommand in {"clone", "ls-remote"}:
        return _is_github_target(remaining)
    if subcommand in {"checkout", "diff", "fetch", "log", "show", "switch"}:
        return _is_github_target(remaining)
    return False


def github_routing_verdict(program: str, args: list, cwd: str) -> tuple:
    """Require the trusted authenticated wrapper for hosted GitHub operations."""
    wrapped = trusted_gh_arguments(program, args, cwd)
    if wrapped:
        return "", ""
    name = normalize_windows_command_name(program)
    if name in {"git-credential-manager", "git-credential-manager-core",
                "credential-manager"}:
        return "deny", "agents cannot modify Git Credential Manager"
    if (name in {"start", "start-process", "explorer", "open", "xdg-open"}
            and _is_github_target(args)):
        return "deny", "agents cannot open GitHub authentication in a browser"
    if name == "gh":
        return "deny", "direct gh lookup is untrusted; use scripts/trusted_gh.py run"
    if name == "hub":
        return "deny", "hub bypasses the trusted authenticated GitHub CLI path"
    if name == "git" and _github_git_substitute(args):
        lowered = [token.casefold() for token in args]
        if GH_FALLBACK_CONFIG in lowered:
            return "ask", "a marked one-time Git fallback follows a failed gh operation"
        return "deny", "this hosted GitHub operation must use trusted authenticated gh"
    if name in {"curl", "wget"} and _is_github_target(args):
        return "deny", "GitHub HTTP operations must use trusted authenticated gh"
    return "", ""


def is_primary_branch_name(name: str) -> bool:
    """Return whether a name can serve as the primary branch."""
    return (0 < len(name) <= MAX_BRANCH_NAME_LENGTH and name[0].isalnum() and name.isascii()
            and set(name) <= BRANCH_NAME_CHARACTERS and name not in REJECTED_PRIMARY_BRANCHES
            and not any(part in ("", ".", "..") for part in name.split("/")))


def _is_reparse_point(details: os.stat_result) -> bool:
    """Return whether Windows file attributes mark a reparse point such as a junction."""
    attributes = getattr(details, "st_file_attributes", 0)
    return bool(attributes & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))


def primary_branch(repository: str) -> str:
    """Return the branch in hooks/primary-branch.txt, or main when the file is absent.

    The read follows no link and accepts only a regular file. An unusable
    file raises ValueError, so callers fail closed.
    """
    path = os.path.join(repository, *PRIMARY_BRANCH_FILE_PARTS)
    try:
        link_details = os.lstat(path)
    except FileNotFoundError:
        return DEFAULT_PRIMARY_BRANCH
    except OSError as error:
        raise ValueError(
            f"hooks/primary-branch.txt cannot be read ({type(error).__name__})") from error
    # Windows lacks O_NOFOLLOW, so lstat rejects a link or reparse point before the open.
    if stat.S_ISLNK(link_details.st_mode) or _is_reparse_point(link_details):
        raise ValueError("hooks/primary-branch.txt is a link")
    try:
        descriptor = os.open(path, PRIMARY_READ_FLAGS)
    except OSError as error:
        raise ValueError(
            f"hooks/primary-branch.txt cannot be opened ({type(error).__name__})") from error
    content = _read_primary_descriptor(descriptor, link_details)
    lines = content.splitlines()
    name = lines[0].decode("ascii", errors="replace") if len(lines) == 1 else ""
    if len(content) > MAX_PRIMARY_BRANCH_BYTES or not is_primary_branch_name(name):
        raise ValueError("hooks/primary-branch.txt must hold one valid branch name")
    return name


def _read_primary_descriptor(descriptor: int, link_details: os.stat_result) -> bytes:
    """Read the primary branch file from an open descriptor and close it on every path.

    Every OSError becomes ValueError, so callers that catch only ValueError
    still fail closed.
    """
    try:
        opened_details = os.fstat(descriptor)
        # A swap between lstat and open changes the file identity. fdopen rejects a
        # directory descriptor, so these checks run on the raw descriptor first.
        if (not stat.S_ISREG(opened_details.st_mode)
                or (opened_details.st_dev, opened_details.st_ino)
                != (link_details.st_dev, link_details.st_ino)):
            raise ValueError("hooks/primary-branch.txt is not the regular file it named")
        handle = os.fdopen(descriptor, "rb")
    except OSError as error:
        os.close(descriptor)
        raise ValueError(
            f"hooks/primary-branch.txt cannot be read ({type(error).__name__})") from error
    except ValueError:
        os.close(descriptor)
        raise
    try:
        with handle:
            return handle.read(MAX_PRIMARY_BRANCH_BYTES + 1)
    except OSError as error:
        raise ValueError(
            f"hooks/primary-branch.txt cannot be read ({type(error).__name__})") from error


def stable_branches(repository: str) -> frozenset:
    """Return the primary branch plus test and develop.

    An unusable primary branch file raises ValueError, so callers fail closed.
    """
    return frozenset((primary_branch(repository), *EXTRA_STABLE_BRANCHES))


def _stable_branch_list(primary: str, stable: frozenset) -> str:
    """Name the stable branches with the primary branch first."""
    ordered = [primary, *sorted(stable - {primary})]
    return ", ".join(f"`{name}`" for name in ordered)


def pull_request_base_verdict(args: list, repository: str) -> tuple:
    """Deny gh pr create or gh pr edit with a base outside the stable branches."""
    command = _github_command_args(args)
    if tuple(_github_command_path(command)[:GH_COMMAND_PATH_WORDS]) not in GH_PULL_BASE_COMMANDS:
        return "", ""
    expanded = _expand_short_options(command, GH_WRITE_VALUE_LETTERS)
    bases = _option_values(expanded, GH_PULL_BASE_OPTIONS)
    if not bases:
        return "", ""
    try:
        primary = primary_branch(repository)
    except ValueError as error:
        return "deny", f"{error}, so the gate cannot check the pull request base"
    stable = frozenset((primary, *EXTRA_STABLE_BRANCHES))
    other = next((base for base in bases if base not in stable), None)
    if other is None:
        return "", ""
    return "deny", (f"pull request base `{sanitize(other)}` is not a stable branch "
                    f"({_stable_branch_list(primary, stable)}). The primary branch is "
                    f"`{primary}`. CI workflows run only for pull requests into a stable "
                    f"branch. Open the pull request against a stable branch")


def forge_verdict(program: str, args: list, cwd: str = "") -> tuple:
    """Return (decision, reason) for a destructive forge command."""
    name = os.path.basename(program).lower().removesuffix(".exe")
    repository = cwd or os.getcwd()
    wrapped = trusted_gh_arguments(program, args, repository)
    # Only a forge CLI needs the `origin` repository owner, so every other program
    # skips the config parse.
    if not wrapped and name not in FORGE_PROGRAMS:
        return "", ""
    owner = _origin_owner(repository)
    if wrapped:
        # The trusted wrapper runs gh, so its arguments are gh arguments.
        name = "gh"
        args = wrapped
    if name == "gh":
        decision, reason = pull_request_base_verdict(args, repository)
        if decision:
            return decision, reason
        decision, reason = github_cli_verdict(args, repo_owner=owner)
        if decision:
            return decision, reason
    command = _github_command_args(args) if name == "gh" else args
    words = [token.lower() for token in command if not token.startswith("-")]
    if len(words) < FORGE_DELETE_MIN_WORDS or "delete" not in words[:FORGE_DELETE_SEARCH_WORDS]:
        return "", ""
    noun = words[0]
    if noun not in FORGE_DELETE_NOUNS:
        return "", ""
    return "deny", (f"{name} {sanitize(noun)} delete removes work that no "
                    "local clone holds, and no local action undoes it")
