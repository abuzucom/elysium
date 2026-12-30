"""Classify shell programs and repository workflows for the branch hook.

The branch hook imports this module for every shell command it inspects.
Denials and consent prompts from this module name this file, so a blocked
program points at the command allowlist and not at branch naming.
"""
import collections
import functools
import json
import os
import re
import shlex
import shutil
import stat

# The importing hook puts hooks/ on sys.path and fails closed when these are absent.
import _gate_core as core
import _bash_parser as bash_parser
import _test_runners
import _trust
import _zones

GATE = "_command_execution_gate.py"
INSPECTABLE_PROGRAMS = frozenset({
    "echo", "printf", "pwd", "cat", "head", "tail", "wc", "ls", "dir",
    "get-content", "get-childitem", "get-location", "write-output",
    "touch", "tee", "cp", "mv", "set-content", "add-content", "out-file",
    "copy-item", "move-item", "copy", "move", "type", "true", "false",
})
# The script list sits beside this module, so every adopted copy carries it.
WORKFLOW_SCRIPT_LIST = "workflow-scripts.txt"
WORKFLOW_SCRIPT_LIST_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), WORKFLOW_SCRIPT_LIST)
# Each adopter may list its own scripts beside the shared list. The file stays out of the
# shared set, and an entry may not repeat a shared entry.
LOCAL_WORKFLOW_SCRIPT_LIST = "workflow-scripts.local.txt"
LOCAL_WORKFLOW_SCRIPT_LIST_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                               LOCAL_WORKFLOW_SCRIPT_LIST)
# The shipped list holds under 3 KiB. The cap bounds the read of a repository-controlled file
# and leaves room for adopter entries.
MAX_WORKFLOW_SCRIPT_LIST_BYTES = 64 * 1024
ALLOW = "allow"
ASK = "ask"
DENY = "deny"
ALLOW_VERDICT = "allow"
CONSENT_READ_VERDICT = "consent-read"
CONSENT_WRITE_VERDICT = "consent-write"
# A trusted-read script allows for a trusted origin owner and asks elsewhere.
TRUSTED_READ_VERDICT = "trusted-read"
SCRIPT_VERDICTS = frozenset({ALLOW_VERDICT, CONSENT_READ_VERDICT, CONSENT_WRITE_VERDICT,
                             TRUSTED_READ_VERDICT})
INSPECTING_SCRIPT_VERDICTS = frozenset({ALLOW_VERDICT, CONSENT_READ_VERDICT, TRUSTED_READ_VERDICT})
REVISION_PLACEHOLDER = "<revision>"
PATH_PLACEHOLDER = "<path>"
PATHS_PLACEHOLDER = "<paths>"
SCRIPT_PLACEHOLDERS = frozenset({REVISION_PLACEHOLDER, PATH_PLACEHOLDER, PATHS_PLACEHOLDER})
LISTED_SCRIPT_PATTERN = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._/-]{0,199}\.py")
# A leading letter or digit keeps a revision from reading as an option.
REVISION_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/~-]{0,199}")
# `*` lets the shell expand a glob. Expansion of a relative pattern stays below the working directory.
WORKFLOW_PATH_PATTERN = re.compile(r"[A-Za-z0-9._@+/*-]{1,512}")
PARENT_DIRECTORY = ".."
BRACE_OPEN = "{"
BRACE_CLOSE = "}"
# Bash expands a brace body that holds a comma list or a sequence range.
BRACE_EXPANSION_MARKERS = (",", "..")
# Bash expands an unquoted token that holds one of these characters into matching names.
SEARCH_GLOB_CHARACTERS = frozenset("*?[")
SEARCH_FLAGS = frozenset({
    "-n", "--line-number", "-l", "--files-with-matches", "-i", "--ignore-case",
    "-F", "--fixed-strings", "--files", "--hidden", "-g", "--glob", "-e", "--regexp", "--",
})
# These rg flags consume the next token as their value.
SEARCH_VALUE_FLAGS = frozenset({"-g", "--glob", "-e", "--regexp"})
# A pattern flag value replaces the first positional pattern, so every positional names a path.
SEARCH_PATTERN_FLAGS = frozenset({"-e", "--regexp"})
# --files lists file names and takes no pattern, so every positional names a path.
SEARCH_PATTERNLESS_FLAGS = frozenset({"--files"})
# The cap bounds token matching for one command part. Listed script shapes hold at most six
# tokens. The room above that serves path lists.
MAX_WORKFLOW_ARGUMENTS = 64
MAKE_TARGETS = ("lint", "test", "check", "sync", "identity")
MAKE_TEST_TARGET = "test"
# pytest reads extra arguments from a file named after a leading @.
ARGUMENT_FILE_PREFIX = "@"
MAKE_ARGUMENTS = ([], ["PYTHON=python"], ["PYTHON=python3"])
PYTHON_PROGRAMS = ("python", "python3", "python.exe", "python3.exe", "py", "py.exe")
VERSIONED_PYTHON_PATTERN = re.compile(r"python3\.[0-9]{1,2}(?:\.exe)?")
# Interpreter options that take no value. A value-taking option such as -c,
# -m, -W, or -X changes which token names the script, so none of those pass.
VALUELESS_INTERPRETER_OPTIONS = frozenset({"-B", "-E", "-I", "-P", "-s", "-S", "-u"})
TRUSTED_GH_SCRIPT = "scripts/trusted_gh.py"
TRUSTED_GIT_SCRIPT = "scripts/trusted_git.py"
# trusted_git.py validates the full argument shape itself and exits 2 otherwise.
TRUSTED_GIT_MINIMUM_ARGUMENTS = {"clone": 3, "fetch": 2}
# trusted_gh.py comment operations. The wrapper validates the target and body
# again before it calls GitHub CLI.
COMMENT_KINDS = frozenset({"issue", "pr"})
THREAD_NUMBER = re.compile(r"[1-9][0-9]{0,9}")
COMMENT_DRAFT_PREFIX = ".comment-drafts/"
COMMENT_BODY_OPTION = "--body-file"
COMMENTS_ARGUMENT_COUNT = 3
COMMENT_ARGUMENT_COUNT = 5
# A comment read fetches one bounded page, so a long thread cannot exhaust memory.
COMMENT_PAGE_OPTION = "--page"
COMMENT_PAGE_NUMBER = re.compile(r"[1-9][0-9]{0,3}")
MAX_COMMENT_PAGE = 1000
COMMENT_PAGE_ARGUMENT_COUNT = 2
# Read-only wrapper `run api` requests. gh api sends GET unless a method,
# field, or input option changes it. A read therefore accepts only GET
# method values, output flags, and exactly one REST path. A jq filter
# (`--jq` or `-q`) keeps the earlier prompt: gh loads the process
# environment into the gojq `$ENV` and `env` builtins, so a filter such
# as `env.GH_TOKEN` prints any token held in an environment variable.
API_READ_METHOD = "GET"
API_METHOD_OPTIONS = frozenset(("-X", "--method"))
API_READ_FLAGS = frozenset(("--paginate", "--slurp", "-i", "--include", "--silent"))
API_GRAPHQL_PATH = "graphql"
# A read names plain REST path segments and an optional plain query. A
# segment cannot be empty, "." or "..", and no character can percent-encode,
# so no spelling of the path can reach the GraphQL endpoint.
API_PATH_SEGMENT = re.compile(r"\A[A-Za-z0-9_-][A-Za-z0-9._-]*\Z")
API_QUERY = re.compile(r"\A[A-Za-z0-9._~=&,+-]*\Z")
# A split URL query shows as a URL token, a lone & token, and a name=value token. The route
# class holds host, port, and path characters. The input error requires at least one slash.
URL_ROUTE = re.compile(r"\A[A-Za-z0-9._~:/-]+\Z")
URL_PATH_SEPARATOR = "/"
QUERY_PARAMETER = re.compile(r"\A[A-Za-z_][A-Za-z0-9_]*=[A-Za-z0-9._~,+-]*\Z")
BACKGROUND_OPERATOR = "&"
SHELL_OPERATORS = (";", "&", "&&", "|", "||", "(", ")")
OPERATOR_CHARACTERS = frozenset(bash_parser.PUNCTUATION_CHARS)
CHAIN_OPERATOR = "&&"
# Eight parts cover a lint, format, and test chain with room to spare. The cap bounds the
# verdict work for one command.
MAX_CHAIN_PARTS = 8
# shlex ends a word at `#` and Bash does not. A command holding `#` could run text the tokens omit.
COMMENT_CHARACTER = "#"
WORKFLOW_FORBIDDEN_CHARACTERS = "<>%!^\0"
RUFF_PROGRAM = "ruff"
RUFF_MODULE_LAUNCHER = "python -m ruff"
RUFF_FLAGS = {
    "check": frozenset({"--fix", "--no-fix", "--diff", "--statistics", "--show-fixes", "--no-cache",
                        "--quiet", "-q"}),
    "format": frozenset({"--check", "--diff", "--no-cache", "--quiet", "-q"}),
}
# `python -m` imports from the working directory first, so either name replaces Ruff.
RUFF_SHADOW_NAMES = ("ruff.py", "ruff")
PYTEST_PROGRAM = "pytest"
PYTEST_MODULE_LAUNCHER = "python -m pytest"
# Output and stop flags only. Options that load plugins, change the root,
# read another config, or start a debugger stay outside the accepted form.
PYTEST_FLAGS = frozenset({"-q", "-x", "-v", "--tb=short"})
PYTEST_KEYWORD_OPTION = "-k"
PYTEST_KEYWORD_OPERATORS = frozenset({"and", "or", "not"})
PYTEST_KEYWORD_NAME = re.compile(r"[A-Za-z0-9_]{1,128}")
# `python -m` imports from the working directory first, so either name replaces pytest.
PYTEST_SHADOW_NAMES = ("pytest.py", "pytest")
PYTEST_CONSENT = (
    "Repository workflow requires execution consent. "
    "pytest imports repository code, including conftest.py."
)
UNITTEST_VERBOSITY_OPTIONS = ("-v", "-q")
UNITTEST_DIRECTORY_OPTIONS = frozenset({"-s", "--start-directory", "-t", "--top-level-directory"})
UNITTEST_PATTERN_OPTIONS = frozenset({"-p", "--pattern"})
UNITTEST_PATTERN = re.compile(r"[A-Za-z0-9._*][A-Za-z0-9._*-]{0,127}")
# Discovery from the project root or this directory loads every test module unless the pattern
# narrows it. The gate compares file identity. Case variants and links to the same directory count.
TEST_DIRECTORY_NAME = "tests"
# A list of broad globs always misses one, so only a literal after this prefix counts as narrowing.
NARROWING_PATTERN_PREFIX = "test_"
GLOB_WILDCARD = "*"
# unittest's argparse gives each long and short spelling one destination and keeps the last value.
DISCOVERY_OPTION_ALIASES = {"--start-directory": "-s", "--pattern": "-p", "--top-level-directory": "-t"}
# The parallel runner shards the same discovery. Its presence marks a serial run as redundant.
PARALLEL_RUNNER_SCRIPT = os.path.join("scripts", "run_tests.py")
SERIAL_SUITE_REASON = ("Serial full-suite run. Run python scripts/run_tests.py once before the push, "
                       "or python -m unittest tests.<module> for focused runs. Narrow discovery "
                       "with -p test_<name>*.py.")
OPAQUE_REASON = "Opaque command execution requires an inspectable operation"
CHAIN_HINT = "Run one accepted form per command, or join accepted forms with &&."
RUFF_HINT = ("Accepted Ruff forms: ruff check [--fix|--no-fix|--diff|--statistics|--show-fixes|--no-cache|-q] "
             "[paths], ruff format [--check|--diff|--no-cache|-q] [paths], and the same after python -m ruff. "
             "Paths stay repository-relative. " + CHAIN_HINT)
UNITTEST_HINT = ("Accepted unittest forms: python -m unittest [-v|-q] tests.<module>, and "
                 "python -m unittest discover [-v|-q] [-s <directory>] [-t <directory>] [-p <pattern>]. "
                 + CHAIN_HINT)
PYTEST_HINT = ("Accepted pytest forms: pytest [-q|-x|-v|--tb=short] [-k <expression>] <paths>, "
               "and the same after python -m pytest. A -k expression holds names joined by and, or, "
               "and not. Paths stay repository-relative. " + CHAIN_HINT)
SCRIPT_HINT = (f"hooks/{WORKFLOW_SCRIPT_LIST} lists the accepted repository script forms. "
               "Run each repository script as its own command.")
# Prefix wrappers that only adjust the environment or skip shell lookup.
TRANSPARENT_WRAPPERS = ("env", "command", "exec")
# The gate judges the program name only. A lookup assignment picks which file runs under that
# name. A dynamic loader assignment runs a chosen shared object inside the named program. The glibc
# loader reads every listed name with the LD_ prefix, and some, such as LD_DEBUG_OUTPUT, write files.
LOADER_VARIABLES = frozenset({"PATH", "GIT_EXEC_PATH"})
LOADER_VARIABLE_PREFIXES = ("LD_", "DYLD_")
LOADER_ASSIGNMENT_REASON = "Command assignment changes program loading or lookup"
# CMD `type` and the PowerShell `type` alias read a file. The POSIX `type` builtin reports PATH
# lookups and prints function bodies, so every other tool name keeps the opaque denial.
TYPE_PROGRAM = "type"
TYPE_READER_TOOLS = frozenset({"CMD", "Cmd", "CommandPrompt", "PowerShell"})
WORKFLOW_CONSENT = "Repository workflow requires execution consent"
NPM_MANIFEST = "package.json"
NPM_CONFIG = ".npmrc"
# `npm view` and its aliases read registry metadata. They run no package script.
NPM_VIEW_VERBS = frozenset({"view", "info", "show"})
NPM_JSON_FLAG = "--json"
NPM_NAME_MAX_LENGTH = 214
# cmd.exe runs these names from the shell working directory before PATH.
NPM_PROGRAM_FILES = ("npm", "npm.cmd", "npm.bat", "npm.exe", "npm.ps1")
# Structured fields only. Free text such as `readme` would reach the agent without a prompt.
NPM_VIEW_FIELDS = frozenset({
    "name", "version", "versions", "dist-tags", "repository", "repository.url", "license",
    "dependencies", "peerDependencies", "engines", "bin", "main", "exports", "type",
    "dist.tarball", "dist.integrity",
})
# A registry name with an optional exact version or tag. The classes exclude path, URL, git,
# file, and alias specs, and every character cmd.exe reparses inside an argument. npm reads a
# version that starts with `.` as a file spec, so the version starts with a letter or digit.
NPM_PACKAGE_SPEC_PATTERN = re.compile(
    r"(?:@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]*(?:@[A-Za-z0-9][A-Za-z0-9._+-]*)?")
NPM_VIEW_SHAPE = ("npm view <package>[@<version>] <field>... [--json] accepts these fields: "
                  + ", ".join(sorted(NPM_VIEW_FIELDS)))
NPM_RUN_SCRIPTS = frozenset({"lint", "typecheck", "build"})
NPM_LOCKFILES = ("package-lock.json", "npm-shrinkwrap.json")
# Root package scripts that npm ci runs around the dependency install.
NPM_CI_LIFECYCLE = ("preinstall", "install", "postinstall", "prepublish",
                    "preprepare", "prepare", "postprepare")
MAX_PACKAGE_MANIFEST_BYTES = 1024 * 1024
# Real manifests nest under 10 levels. The bound keeps json.loads recursion shallow.
MAX_PACKAGE_MANIFEST_DEPTH = 32
MAX_TEST_PATH_COMPONENTS = 32
# `-m <module>` takes two arguments after the interpreter token.
MODULE_LAUNCH_ARGUMENTS = 2
MODULE_LAUNCH_END = 1 + MODULE_LAUNCH_ARGUMENTS
# Only these launches earn a bare-command correction inside a pipe or chain.
TEST_OR_LINT_MODULE_LAUNCHES = (["-m", "pytest"], ["-m", "ruff"], ["-m", "unittest"])
# A script list line holds a verdict and a script before its argument pattern.
SCRIPT_LINE_REQUIRED_FIELDS = 2
# Arguments start after the program token and its subcommand or target.
SUBCOMMAND_ARGUMENTS_INDEX = 2
NPM_TEST_TOKEN_COUNT = 2
NPM_TEST_FILES_INDEX = 3
NPM_RUN_TOKEN_COUNT = 3
# npm joins test arguments into a shell string, so only inert characters pass.
TEST_PATH_PATTERN = re.compile(r"[A-Za-z0-9._@+/-]+")
# One alternation per match keeps the scan linear. A lone quote marks an
# unterminated string. That match stops the scan before any retry at later quotes.
JSON_TOKEN_PATTERN = re.compile(r'"(?:[^"\\]|\\.)*"|[\[\]{}]|"')
NPM_READ_FLAGS = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
UNTRUSTED_SCRIPTS_LABEL = "npm runs these package.json scripts (untrusted repository data)"
UNSHOWN_CODE_NOTE = "Dependency lifecycle scripts and node_modules binaries also run and are not shown."
# pnpm reads .npmrc. A yarn rc file can set yarnPath, which runs a repository file as yarn.
JS_RUNNER_LOCKFILES = {"pnpm": "pnpm-lock.yaml", "yarn": "yarn.lock"}
JS_RUNNER_CONFIGS = {"pnpm": (".npmrc",), "yarn": (".yarnrc", ".yarnrc.yml")}
JS_TEST_SCRIPT = "test"
JS_TEST_LIFECYCLE = ("pretest", "test", "posttest")
DELETE_ZONE_SCRIPT = "scripts/delete_zone_path.py"
ZONE_SESSION_OPTION = "--session"
# The session option, its value, and at least one operand.
ZONE_HELPER_MINIMUM_ARGUMENTS = 3
ZONE_DELETE_REASON = ("Repository workflow requires execution consent. The zone delete helper "
                      "deletes inside this session's own zone folder.")
# Checksum and comparison programs only read their operands. Flags that write a file, sign,
# or fetch stay unlisted, so the opaque denial applies to them.
SUM_FAMILY_FLAGS = frozenset({
    "-c", "--check", "-b", "--binary", "-t", "--text", "--tag", "-z", "--zero",
    "--ignore-missing", "--quiet", "--status", "--strict", "-w", "--warn",
})
CHECKSUM_PROGRAM_FLAGS = {
    "md5sum": SUM_FAMILY_FLAGS, "sha1sum": SUM_FAMILY_FLAGS, "sha224sum": SUM_FAMILY_FLAGS,
    "sha256sum": SUM_FAMILY_FLAGS, "sha384sum": SUM_FAMILY_FLAGS, "sha512sum": SUM_FAMILY_FLAGS,
    "b2sum": SUM_FAMILY_FLAGS,
    "shasum": frozenset({"-c", "--check", "-b", "-t"}),
    "md5": frozenset({"-q", "-r"}),
    "cksum": frozenset(),
    "sum": frozenset(),
    "cmp": frozenset({"-s", "-l", "-b"}),
    "diff": frozenset({"-u", "-q", "-r", "--brief", "--unified"}),
}
# Each option consumes the next token, which must come from the listed values.
CHECKSUM_VALUE_OPTIONS = {"shasum": {"-a": frozenset({"1", "224", "256", "384", "512"})}}
OPTION_WITH_VALUE_WIDTH = 2
STDIN_OPERAND = "-"
DRIVE_SEPARATOR = ":"
OPENSSL_PROGRAM = "openssl"
OPENSSL_DIGEST_SUBCOMMAND = "dgst"
OPENSSL_DIGEST_FLAGS = frozenset({
    "-md5", "-sha1", "-sha256", "-sha384", "-sha512", "-sha3-256", "-sha3-512",
})
OPENSSL_FORMAT_FLAGS = frozenset({"-r"})
FILE_HASH_CMDLET = "get-filehash"
FILE_HASH_PATH_OPTIONS = frozenset({"-path", "-literalpath"})
FILE_HASH_ALGORITHM_OPTION = "-algorithm"
FILE_HASH_ALGORITHMS = frozenset({"sha1", "sha256", "sha384", "sha512", "md5"})
CERTUTIL_PROGRAM = "certutil"
CERTUTIL_HASH_VERB = "-hashfile"
# The file operand and one optional algorithm name.
CERTUTIL_MAX_HASH_VALUES = 2
CERTUTIL_ALGORITHMS = frozenset({"md2", "md4", "md5", "sha1", "sha256", "sha384", "sha512"})
# Check mode reads every file a manifest lists, so each listed name passes the same path check.
CHECK_MODE_FLAGS = frozenset({"-c", "--check"})
# A zero-terminated manifest splits names on NUL, which the line parser does not model.
ZERO_TERMINATED_FLAGS = frozenset({"-z", "--zero"})
MAX_CHECKSUM_MANIFEST_BYTES = 256 * 1024
# The shell and PowerShell expand globs and braces after the gate judges the literal operand.
CHECKSUM_EXPANSION_CHARACTERS = frozenset("*?[{}")
# cmp reads standard input for an omitted second file, so both programs need two files.
COMPARISON_PROGRAMS = frozenset({"cmp", "diff"})
COMPARISON_OPERAND_COUNT = 2
# diff reads every entry below a folder operand, so the gate walks that tree first.
# The cap bounds the walk across every folder of one command. More entries keep the opaque denial.
MAX_COMPARED_TREE_ENTRIES = 10000
MANIFEST_FORBIDDEN_CHARACTERS = ("\r", "\x00")
HEX_DIGITS = frozenset("0123456789abcdefABCDEF")
# GNU lines read `<digest> <mode><name>`, where the mode is a space for text or `*` for binary.
GNU_MODE_MARKERS = frozenset({" ", "*"})
# BSD tag lines read `<ALGORITHM> (<name>) = <digest>`.
TAG_NAME_OPENER = " ("
TAG_DIGEST_SEPARATOR = ") = "
ESCAPED_NAME_PREFIX = "\\"
# The read program forms below assume POSIX programs and a POSIX shell. CMD and PowerShell bind
# names such as `date` to other commands. CMD `date <value>` sets the system clock.
POSIX_SHELL_TOOLS = frozenset({"Bash"})
# A generic shell tool starts a POSIX shell everywhere except Windows.
GENERIC_SHELL_TOOLS = frozenset({"run_command", "run_shell_command"})
WINDOWS_OS_NAME = "nt"
# PowerShell ends a statement at `;` like a POSIX shell. CMD reads `;` as an argument delimiter.
SEMICOLON_LIST_TOOLS = frozenset({"PowerShell"})
LIST_OPERATOR = ";"
UNMATCHED = ("", "", False)
OPERANDS_NONE = "none"
OPERANDS_FILES = "files"
# Name operands are strings the program transforms without opening them.
OPERANDS_NAMES = "names"
ReadProgramForm = collections.namedtuple("ReadProgramForm", ("flags", "value_options", "operands"))
# A format holds conversion specifiers and plain separators only. Backslash escapes stay out.
FORMAT_VALUE_PATTERN = re.compile(r"[A-Za-z0-9%:._/ -]{1,64}")
FORMAT_OPTIONS = frozenset({"-c", "--format"})
DATE_PROGRAM = "date"
STAT_PROGRAM = "stat"
DATE_FORMAT_PREFIX = "+"
# Each listed token must match exactly. GNU getopt accepts unique abbreviations such as
# `--se` for `--set`, so a token outside these sets leaves the form unmatched. Every
# operand-free `date` call only prints. Any `date` operand except one `+FORMAT` sets the clock.
READ_PROGRAM_FORMS = {
    DATE_PROGRAM: ReadProgramForm(frozenset({"-u", "--utc"}), {}, OPERANDS_NONE),
    STAT_PROGRAM: ReadProgramForm(
        frozenset({"-L"}), {option: FORMAT_VALUE_PATTERN for option in FORMAT_OPTIONS}, OPERANDS_FILES),
    "file": ReadProgramForm(frozenset(), {}, OPERANDS_FILES),
    "nl": ReadProgramForm(frozenset(), {}, OPERANDS_FILES),
    "od": ReadProgramForm(frozenset(), {}, OPERANDS_FILES),
    "hexdump": ReadProgramForm(frozenset(), {}, OPERANDS_FILES),
    "strings": ReadProgramForm(frozenset(), {}, OPERANDS_FILES),
    "readlink": ReadProgramForm(frozenset(), {}, OPERANDS_FILES),
    "realpath": ReadProgramForm(frozenset(), {}, OPERANDS_FILES),
    "basename": ReadProgramForm(frozenset(), {}, OPERANDS_NAMES),
    "dirname": ReadProgramForm(frozenset(), {}, OPERANDS_NAMES),
}
# Bare `date` prints the time. No other single-token part names a listed read.
BARE_READ_PROGRAMS = frozenset({DATE_PROGRAM})
# `%` stays forbidden elsewhere because CMD expands `%NAME%`. A POSIX shell leaves it literal.
FORMAT_FORBIDDEN_CHARACTERS = WORKFLOW_FORBIDDEN_CHARACTERS.replace("%", "")
# rgrep and `-r` stay out. A recursive grep ignores .gitignore and reads secrets that rg skips.
SEARCH_PROGRAMS = frozenset({"grep", "egrep", "fgrep"})
GREP_FLAGS = frozenset({
    "-n", "--line-number", "-l", "--files-with-matches", "-i", "--ignore-case",
    "-F", "--fixed-strings", "-E", "--extended-regexp",
})
GREP_PATTERN_OPTIONS = frozenset({"-e", "--regexp"})
END_OF_OPTIONS = "--"
DIFF_PROGRAM = "diff"
# `-N` reads absent files as empty. It opens nothing beyond the judged operands.
DIFF_EXTRA_FLAGS = frozenset({"-N", "--new-file"})
# A grouped short flag expands only to these letters. `-l` starts the pr program.
DIFF_GROUP_LETTERS = frozenset("uqrN")
DIFF_EXCLUDE_OPTION = "-x"
DIFF_EXCLUDE_PREFIX = "--exclude="
# Shell glob characters stay out. The tokens have lost their quotes, so Bash could expand them.
DIFF_EXCLUDE_PATTERN = re.compile(r"[A-Za-z0-9._-]{1,128}")
SHORT_GROUP_PATTERN = re.compile(r"-[A-Za-z]{2,}")
# A POSIX shell leaves `%` and `^` literal. A search pattern often holds them. An angle bracket
# in a search token came from quotes. An unquoted one lexes as its own operator token.
SEARCH_PATTERN_FORBIDDEN_CHARACTERS = "!\0"
PIPE_OPERATOR = "|"
# Each later pipeline stage reads only the output before it. These filters open no file.
LINE_FILTER_PROGRAMS = frozenset({"head", "tail"})
LINE_FILTER_VALUE_OPTIONS = frozenset({"-n", "-c"})
LINE_COUNT_PATTERN = re.compile(r"[0-9]{1,9}")
SHORT_LINE_COUNT_PATTERN = re.compile(r"-[0-9]{1,9}")
COUNT_PROGRAM = "wc"
COUNT_FLAGS = frozenset({"-l", "-w", "-c", "-m"})
# A test runner or linter also counts as read-only, but it runs repository code. Only programs
# that open the judged files and run nothing start a read pipeline.
PIPELINE_SOURCE_PROGRAMS = (frozenset(READ_PROGRAM_FORMS) | SEARCH_PROGRAMS
                            | frozenset(CHECKSUM_PROGRAM_FLAGS) | frozenset({"rg"}))
OUTSIDE_CWD_REASON = ("The shell working directory sits outside the repository. The gate "
                      "cannot judge relative operands there. Run the command from the repository.")
NESTED_CWD_REASON = ("The shell working directory differs from the repository root. "
                     "Run the command from the repository root.")


def _loader_assignment(assignments: list) -> bool:
    """Return whether any prefix assignment changes program loading or lookup."""
    return any(name in LOADER_VARIABLES or name.startswith(LOADER_VARIABLE_PREFIXES)
               for name, _value in assignments)


def _program_inspectable(program: str, tool_name: str) -> bool:
    """Return whether the gate accepts one program name for one shell tool."""
    if program == TYPE_PROGRAM:
        return tool_name in TYPE_READER_TOOLS
    return program == "git" or program in INSPECTABLE_PROGRAMS


def _stdin_search(executable: list, tool_name: str) -> bool:
    """Return whether one POSIX grep call reads only its standard input."""
    if not _posix_shell(tool_name) or executable[0] not in SEARCH_PROGRAMS:
        return False
    parsed = _grep_arguments(executable[1:])
    return parsed is not None and bool(parsed[0]) and not parsed[1]


def segment_program_reason(segment: list, tool_name: str = "") -> str:
    """Return why one command segment runs an uninspectable program, or "".

    `tool_name` names the shell tool. Only a CMD or PowerShell tool accepts
    `type`. An empty name denies it.
    """
    executable, assignments, complete = bash_parser.strip_prefixes(segment)
    if not complete:
        return "Command wrapper could not be inspected"
    if _loader_assignment(assignments):
        return LOADER_ASSIGNMENT_REASON
    if not executable:
        return ""
    program = core.normalize_windows_command_name(executable[0])
    if executable[0].casefold() not in (program, program + ".exe"):
        return "A script or executable path cannot claim an inspectable program name"
    # Prefix options can change cwd or remove inherited configuration.
    prefix_count = len(segment) - len(executable)
    if any(token in bash_parser.WRAPPERS and token not in TRANSPARENT_WRAPPERS
           for token in segment[:prefix_count]):
        return "Command wrapper has opaque input or execution context"
    if any(token.startswith("-") for token in segment[:prefix_count]):
        return "Command wrapper changes unresolved execution settings"
    if not _program_inspectable(program, tool_name) and not _stdin_search(executable, tool_name):
        correction = _standalone_script_correction(program, executable)
        if correction:
            return correction
        reason = f"{OPAQUE_REASON} (rejected: {core.sanitize(program)})"
        hint = _accepted_forms_hint(program, executable[1:])
        return f"{reason}. {hint}" if hint else reason
    return ""


def _standalone_script_correction(program: str, executable: list) -> str:
    """Return a correction reason when one segment alone is a listed script form, or ""."""
    # A listed form reaches this check only when other shell syntax surrounds it.
    if not _python_program(program):
        return ""
    index = 1
    while index < len(executable) and executable[index] in VALUELESS_INTERPRETER_OPTIONS:
        index += 1
    if index >= len(executable):
        return ""
    script = os.path.normpath(executable[index]).replace(os.sep, "/")
    if os.path.isabs(script) or PARENT_DIRECTORY in script.split("/"):
        return ""
    verdict, error = _script_verdict(script, tuple(executable[index + 1:]))
    if error or not verdict:
        return ""
    standalone = core.sanitize(" ".join(executable))
    return (f"{core.CORRECTION_PREFIX} Repository scripts run alone. Run exactly '{standalone}' "
            "as its own command. That run is the required correction and not a variant")


def standalone_form_correction(segment: list, project_dir: str) -> str:
    """Return a correction reason when one bare segment is an accepted test or lint form, or ""."""
    # Only an ALLOW form earns the correction. An ASK form keeps the stop response, so the
    # active human still decides before any run. The caller offers it only when every other
    # segment of the command passes.
    executable, assignments, complete = bash_parser.strip_prefixes(segment)
    # A stripped wrapper such as env changes how the form runs. The correction names only
    # the exact segment, so any stripped prefix withholds it.
    if not complete or assignments or not executable or len(executable) != len(segment):
        return ""
    if bash_parser.redirect_targets(segment) or not _test_or_lint_form(executable):
        return ""
    # A token that needs shell quoting, such as a -k expression or a glob, would not survive a
    # space join. Every remaining token holds only shell-safe characters, so the joined text
    # parses back to the same tokens and is the exact text the agent runs.
    if any(shlex.quote(token) != token for token in executable):
        return ""
    standalone = " ".join(executable)
    # The hook allows a standalone command through workflow_decision. Judging the named text
    # with that same call keeps the correction and the later bare run on one verdict.
    decision, _reason = workflow_decision(standalone, project_dir)
    if decision != ALLOW:
        return ""
    standalone = core.sanitize(standalone)
    # The shared core maps only CORRECTION_PREFIX to the run-once response. That module is
    # mirrored into other repositories, so this form reuses the existing prefix.
    return (f"{core.CORRECTION_PREFIX} Run exactly '{standalone}' as its own command. "
            "That run is the required correction and not a variant")


def _url_query_argument(token: str) -> bool:
    """Return whether a token is a URL or REST path that carries a query with a value."""
    route, separator, query = token.partition("?")
    if not separator or "=" not in query or not API_QUERY.fullmatch(query):
        return False
    path = route.removeprefix("https://").removeprefix("http://")
    return URL_PATH_SEPARATOR in path and bool(URL_ROUTE.fullmatch(path))


def _split_query_end(tokens: list, start: int) -> int:
    """Return the index after the last `& name=value` pair that continues a split query."""
    end = start
    while (end + 1 < len(tokens) and tokens[end] == BACKGROUND_OPERATOR
           and QUERY_PARAMETER.fullmatch(tokens[end + 1])):
        end += 2
    return end


def unquoted_ampersand_reason(command: str, project_dir: str) -> str:
    """Return the input error for a URL query split at an unquoted &, or "".

    Only a URL or REST path argument with a query qualifies. Every other &
    keeps the standard denial. The named correction is judged again when
    the agent submits it, so naming it grants nothing.
    """
    tokens, complete = bash_parser._tokenize_line(command)
    if not complete:
        return ""
    for index, token in enumerate(tokens[1:], 1):
        if _url_query_argument(token) and _split_query_end(tokens, index + 1) > index + 1:
            return _input_error_text(tokens, index, project_dir)
    return ""


def _input_error_text(tokens: list, index: int, project_dir: str) -> str:
    """Describe the split URL query at `index` when the quoted command is allowed, or "".

    The input error tells the agent that no policy rejected the operation. That holds only
    when the gate allows the quoted command, so every other split keeps the original denial.
    """
    end = _split_query_end(tokens, index + 1)
    prefix = tokens[:index]
    if end != len(tokens) or any(shlex.quote(token) != token for token in prefix):
        return ""
    pieces = [tokens[index]] + tokens[index + 2:end:2]
    corrected = " ".join(prefix + [shlex.quote(BACKGROUND_OPERATOR.join(pieces))])
    decision, _reason = workflow_decision(corrected, project_dir)
    if decision != ALLOW:
        return ""
    detached = core.sanitize(" & ".join(pieces[1:]))
    return (f"{core.INPUT_ERROR_PREFIX} An unquoted & split the URL argument "
            f"'{core.sanitize(tokens[index])}'. Bash runs the first part in the background and "
            f"'{detached}' as a separate command. Quote the whole URL. "
            f"Run exactly `{core.sanitize(corrected)}` as its own command")


def _test_or_lint_form(executable: list) -> bool:
    """Return whether a command launches pytest, Ruff, or unittest."""
    program = executable[0]
    if program in (PYTEST_PROGRAM, RUFF_PROGRAM):
        return True
    module = executable[1:MODULE_LAUNCH_END]
    return _python_program(program) and module in TEST_OR_LINT_MODULE_LAUNCHES


def _accepted_forms_hint(program: str, arguments: list) -> str:
    """Return the accepted forms for a known tool, or "" for another program."""
    if program == RUFF_PROGRAM:
        return RUFF_HINT
    if program == PYTEST_PROGRAM:
        return PYTEST_HINT
    if not _python_program(program):
        return ""
    if arguments[:MODULE_LAUNCH_ARGUMENTS] == ["-m", RUFF_PROGRAM]:
        return RUFF_HINT
    if arguments[:MODULE_LAUNCH_ARGUMENTS] == ["-m", PYTEST_PROGRAM]:
        return PYTEST_HINT
    if arguments[:MODULE_LAUNCH_ARGUMENTS] == ["-m", "unittest"]:
        return UNITTEST_HINT
    if any(argument.endswith(".py") for argument in arguments):
        return SCRIPT_HINT
    return ""


def arguments_reason(executable: list) -> str:
    """Return why non-Git arguments depend on shell expansion, or ""."""
    if any(core.is_ambiguous(token) for token in executable):
        return "Command arguments contain unresolved expansion"
    return ""


def _python_program(name: str) -> bool:
    """Return whether a program name selects a Python interpreter."""
    return name in PYTHON_PROGRAMS or bool(VERSIONED_PYTHON_PATTERN.fullmatch(name))


def _python_script_call(tokens: list, project_dir: str) -> tuple:
    """Return (repository-relative script, arguments), or ("", ()) for no script."""
    index = 1
    while index < len(tokens) and tokens[index] in VALUELESS_INTERPRETER_OPTIONS:
        index += 1
    if index >= len(tokens):
        return "", ()
    path = core.resolved_under(project_dir, tokens[index])
    if path is None or not os.path.isfile(path):
        return "", ()
    relative = os.path.relpath(path, os.path.realpath(project_dir)).replace(os.sep, "/")
    return relative, tuple(tokens[index + 1:])


def _trusted_git_workflow(arguments: tuple) -> bool:
    """Recognize the fixed trusted Git clone and fetch operations."""
    minimum = TRUSTED_GIT_MINIMUM_ARGUMENTS.get(arguments[0] if arguments else "")
    return minimum is not None and len(arguments) >= minimum


def _parse_script_line(fields: list, line_number: int) -> tuple:
    """Return (script, argument pattern, verdict) for one list line, or raise ValueError."""
    if len(fields) < SCRIPT_LINE_REQUIRED_FIELDS or fields[0] not in SCRIPT_VERDICTS:
        raise ValueError(f"line {line_number} needs a verdict and a script")
    script = fields[1]
    pattern = tuple(fields[SCRIPT_LINE_REQUIRED_FIELDS:])
    if not LISTED_SCRIPT_PATTERN.fullmatch(script) or PARENT_DIRECTORY in script.split("/"):
        raise ValueError(f"line {line_number} names no repository-relative Python script")
    for position, field in enumerate(pattern, 1):
        if field.startswith("<") and field not in SCRIPT_PLACEHOLDERS:
            raise ValueError(f"line {line_number} uses an unknown placeholder")
        if field == PATHS_PLACEHOLDER and position != len(pattern):
            raise ValueError(f"line {line_number} puts {PATHS_PLACEHOLDER} before the last position")
    return script, pattern, fields[0]


def _parse_workflow_scripts(text: str) -> tuple:
    """Return every (script, argument pattern, verdict) entry, or raise ValueError."""
    entries = []
    for line_number, line in enumerate(text.splitlines(), 1):
        fields = line.split()
        if fields and not fields[0].startswith("#"):
            entries.append(_parse_script_line(fields, line_number))
    return tuple(entries)


def _read_script_list(path: str) -> tuple:
    """Return the parsed entries of one script list file, or raise ValueError or OSError."""
    with open(path, "rb") as handle:
        content = handle.read(MAX_WORKFLOW_SCRIPT_LIST_BYTES + 1)
    if len(content) > MAX_WORKFLOW_SCRIPT_LIST_BYTES:
        raise ValueError("the file exceeds 64 KiB")
    try:
        return _parse_workflow_scripts(content.decode("ascii"))
    except UnicodeDecodeError as error:
        raise ValueError("the file holds non-ASCII bytes") from error


def _load_shared_scripts() -> tuple:
    """Return the shared list entries, or raise ValueError naming the repair."""
    try:
        return _read_script_list(WORKFLOW_SCRIPT_LIST_PATH)
    except OSError as error:
        detail = _os_error_text(error)
    except ValueError as error:
        detail = str(error)
    raise ValueError(f"hooks/{WORKFLOW_SCRIPT_LIST} cannot be used ({detail}). "
                     "Restore the file from the policy source.")


def _load_local_scripts(shared: tuple) -> tuple:
    """Return adopter entries from the local list, or () when the file is absent."""
    try:
        entries = _read_script_list(LOCAL_WORKFLOW_SCRIPT_LIST_PATH)
    except FileNotFoundError:
        return ()
    except OSError as error:
        detail = _os_error_text(error)
    except ValueError as error:
        detail = str(error)
    else:
        shared_shapes = {(script, pattern) for script, pattern, _verdict in shared}
        duplicate = next((script for script, pattern, _verdict in entries
                          if (script, pattern) in shared_shapes), "")
        if not duplicate:
            return entries
        detail = f"it repeats the shared entry for {duplicate}"
    raise ValueError(f"hooks/{LOCAL_WORKFLOW_SCRIPT_LIST} cannot be used ({detail}). "
                     "Fix or remove the adopter entries.")


@functools.lru_cache(maxsize=1)
def _load_workflow_scripts() -> tuple:
    """Return the shared and adopter script entries, or raise ValueError naming the repair."""
    shared = _load_shared_scripts()
    return shared + _load_local_scripts(shared)


def _literal_script_arguments(verdicts: frozenset) -> dict:
    """Return {script: argument tuples} for listed shapes without placeholders."""
    try:
        entries = _load_workflow_scripts()
    except ValueError:
        # An unusable list leaves the tables empty. Every script call then denies with the cause.
        return {}
    table = {}
    for script, pattern, verdict in entries:
        if verdict in verdicts and not SCRIPT_PLACEHOLDERS.intersection(pattern):
            table.setdefault(script, []).append(pattern)
    return {script: tuple(shapes) for script, shapes in table.items()}


def _is_workflow_path(argument: str) -> bool:
    """Return whether an argument is an inert repository-relative path."""
    return (bool(WORKFLOW_PATH_PATTERN.fullmatch(argument))
            and not argument.startswith(("-", "/"))
            and PARENT_DIRECTORY not in argument.split("/"))


def _is_revision(argument: str) -> bool:
    """Return whether an argument names one Git revision and no range."""
    return bool(REVISION_PATTERN.fullmatch(argument)) and PARENT_DIRECTORY not in argument


def _argument_matches(field: str, argument: str) -> bool:
    """Match one argument against a literal or a single-value placeholder."""
    if field == REVISION_PLACEHOLDER:
        return _is_revision(argument)
    if field == PATH_PLACEHOLDER:
        return _is_workflow_path(argument)
    return field == argument


def _pattern_matches(pattern: tuple, arguments: tuple) -> bool:
    """Match script arguments against one listed shape."""
    open_ended = pattern[-1:] == (PATHS_PLACEHOLDER,)
    fixed = pattern[:-1] if open_ended else pattern
    if len(arguments) < len(fixed) or (not open_ended and len(arguments) != len(fixed)):
        return False
    return (all(_argument_matches(field, argument) for field, argument in zip(fixed, arguments))
            and all(_is_workflow_path(argument) for argument in arguments[len(fixed):]))


def _script_verdict(script: str, arguments: tuple) -> tuple:
    """Return (list verdict, "") for a listed shape, ("", "") otherwise, or ("", load error)."""
    try:
        entries = _load_workflow_scripts()
    except ValueError as error:
        return "", str(error)
    for listed, pattern, verdict in entries:
        if listed == script and _pattern_matches(pattern, arguments):
            return verdict, ""
    return "", ""


def _unittest_modules_accepted(arguments: list) -> bool:
    """Accept dotted module names below the tests package."""
    modules = [token for token in arguments if token not in UNITTEST_VERBOSITY_OPTIONS]
    return bool(modules) and all(
        token.startswith("tests.") and all(part.isidentifier() for part in token.split("."))
        for token in modules)


def _unittest_discover_accepted(arguments: list, project_dir: str) -> bool:
    """Accept discovery options that name directories inside the repository."""
    index = 0
    while index < len(arguments):
        option = arguments[index]
        index += 1
        if option in UNITTEST_VERBOSITY_OPTIONS:
            continue
        if index >= len(arguments):
            return False
        value = arguments[index]
        index += 1
        if option in UNITTEST_DIRECTORY_OPTIONS:
            accepted = (_is_workflow_path(value) and "*" not in value
                        and core.resolved_under(project_dir, value) is not None)
        else:
            accepted = option in UNITTEST_PATTERN_OPTIONS and bool(UNITTEST_PATTERN.fullmatch(value))
        if not accepted:
            return False
    return True


def _unittest_accepted(arguments: list, project_dir: str) -> bool:
    """Recognize unittest module runs and bounded discovery."""
    if arguments[:1] == ["discover"]:
        return _unittest_discover_accepted(arguments[1:], project_dir)
    return _unittest_modules_accepted(arguments)


def _parallel_runner_present(project_dir: str) -> bool:
    """Return whether the parallel runner is a regular file or a link to one in the project."""
    # Presence only tightens the gate. Following a link cannot loosen any verdict.
    try:
        details = os.stat(os.path.join(project_dir, PARALLEL_RUNNER_SCRIPT))
    except OSError:
        # A missing runner or a dangling link leaves the earlier verdict in place.
        return False
    return stat.S_ISREG(details.st_mode)


def _discovery_options(arguments: list) -> dict:
    """Return the effective value of each accepted discovery option under its short spelling."""
    options = {}
    index = 0
    while index < len(arguments):
        option = arguments[index]
        index += 1
        if option in UNITTEST_VERBOSITY_OPTIONS or index >= len(arguments):
            continue
        options[DISCOVERY_OPTION_ALIASES.get(option, option)] = arguments[index]
        index += 1
    return options


def _pattern_narrows(pattern: str) -> bool:
    """Return whether a discovery pattern holds a literal after the test_ prefix."""
    remainder = pattern.removeprefix(NARROWING_PATTERN_PREFIX)
    if remainder == pattern or not remainder:
        return False
    return not remainder.startswith(GLOB_WILDCARD)


def _same_directory(candidate: str, reference: str) -> bool:
    """Return whether two paths name one existing directory entry."""
    try:
        return os.path.samefile(candidate, reference)
    except OSError:
        # A missing path matches nothing. unittest fails on a missing start directory.
        return False


def _full_suite_directory(start: str, project_dir: str) -> bool:
    """Return whether a start directory is the project root or its tests directory."""
    resolved = core.resolved_under(project_dir, start)
    if resolved is None:
        return False
    roots = (project_dir, os.path.join(project_dir, TEST_DIRECTORY_NAME))
    return any(_same_directory(resolved, root) for root in roots)


def _serial_full_suite(arguments: list, project_dir: str) -> bool:
    """Return whether accepted unittest arguments discover the whole suite serially."""
    if arguments[:1] != ["discover"] or not _parallel_runner_present(project_dir):
        return False
    options = _discovery_options(arguments[1:])
    start = options.get("-s", ".")
    pattern = options.get("-p", "test*.py")
    return _full_suite_directory(start, project_dir) and not _pattern_narrows(pattern)


def _program_lookup_error(program: str, shadow_names: tuple, launcher: str,
                          project_dir: str) -> str:
    """Deny a tool launch that repository content can replace."""
    if launcher == program:
        relative = _repository_program_path(program, project_dir)
        if not relative:
            return ""
        return (f"PATH resolves {program} to `{relative}` inside the repository. "
                "Remove that directory from PATH.")
    shadow = next((name for name in shadow_names
                   if os.path.lexists(os.path.join(project_dir, name))), "")
    if not shadow:
        return ""
    return (f"`{shadow}` at the repository root shadows the {program} module under python -m. "
            f"Run the {program} executable instead.")


def _pytest_keyword_accepted(expression: str) -> bool:
    """Return whether a -k expression holds only names joined by and, or, and not."""
    words = expression.split()
    if not words or all(word in PYTEST_KEYWORD_OPERATORS for word in words):
        return False
    return all(word in PYTEST_KEYWORD_OPERATORS or PYTEST_KEYWORD_NAME.fullmatch(word)
               for word in words)


def _trusted_project(project_dir: str) -> bool:
    """Return whether hooks/trusted-owners.txt names the origin owner of the project."""
    return _trust.owner_trusted(core._origin_owner(project_dir))


def _pytest_arguments_accepted(arguments: list) -> bool:
    """Return whether pytest arguments use only fixed flags, -k, and inert paths."""
    # An argument file could carry any option past the flag list.
    if any(argument.startswith(ARGUMENT_FILE_PREFIX) for argument in arguments):
        return False
    index = 0
    while index < len(arguments):
        argument = arguments[index]
        if argument == PYTEST_KEYWORD_OPTION:
            index += 1
            if index >= len(arguments) or not _pytest_keyword_accepted(arguments[index]):
                return False
        elif argument not in PYTEST_FLAGS and not _is_workflow_path(argument):
            return False
        index += 1
    return True


def _pytest_verdict(arguments: list, project_dir: str, launcher: str) -> tuple:
    """Return (decision, reason, read-only) for one accepted pytest command."""
    if not _pytest_arguments_accepted(arguments):
        return "", "", False
    error = _program_lookup_error(PYTEST_PROGRAM, PYTEST_SHADOW_NAMES, launcher, project_dir)
    if error:
        return DENY, error, False
    if _trusted_project(project_dir):
        return ALLOW, "", True
    return ASK, PYTEST_CONSENT, True


def _ruff_writes(subcommand: str, flags: list) -> bool:
    """Return whether one accepted Ruff command rewrites files."""
    if "--diff" in flags:
        return False
    if subcommand == "check":
        return "--fix" in flags
    return "--check" not in flags


def _ruff_verdict(arguments: list, project_dir: str, launcher: str) -> tuple:
    """Return (decision, reason, read-only) for ruff check and ruff format."""
    if not arguments or arguments[0] not in RUFF_FLAGS:
        return "", "", False
    subcommand = arguments[0]
    flags = [argument for argument in arguments[1:] if argument.startswith("-")]
    paths = [argument for argument in arguments[1:] if not argument.startswith("-")]
    if (any(flag not in RUFF_FLAGS[subcommand] for flag in flags)
            or not all(_is_workflow_path(path) for path in paths)):
        return "", "", False
    error = _program_lookup_error(RUFF_PROGRAM, RUFF_SHADOW_NAMES, launcher, project_dir)
    if error:
        return DENY, error, False
    if _ruff_writes(subcommand, flags):
        return ASK, f"{WORKFLOW_CONSENT}. ruff {subcommand} rewrites files in the working tree.", False
    return ALLOW, "", True


def _trusted_wrapper_accepted(script: str, arguments: tuple, project_dir: str) -> bool:
    """Recognize the trusted GitHub and Git wrapper operations."""
    if script == TRUSTED_GIT_SCRIPT:
        return _trusted_git_workflow(arguments)
    if arguments[:1] != ("run",) or len(arguments) <= 1:
        return False
    decision, _reason = core.forge_verdict("gh", list(arguments[1:]), project_dir)
    return decision != DENY


def _comment_page_accepted(extra: tuple) -> bool:
    """Return whether comment read arguments hold no page or one bounded page."""
    if not extra:
        return True
    return (len(extra) == COMMENT_PAGE_ARGUMENT_COUNT and extra[0] == COMMENT_PAGE_OPTION
            and bool(COMMENT_PAGE_NUMBER.fullmatch(extra[1]))
            and int(extra[1]) <= MAX_COMMENT_PAGE)


def _trusted_comment_verdict(arguments: tuple) -> tuple:
    """Return (decision, reason, read-only) for trusted_gh.py comment operations.

    A comment read is a GET on this repository, so it passes on every branch
    state. A comment post changes hosted state, so it asks.
    """
    operation = arguments[0]
    if (len(arguments) < COMMENTS_ARGUMENT_COUNT or arguments[1] not in COMMENT_KINDS
            or not THREAD_NUMBER.fullmatch(arguments[2])):
        return "", "", False
    if operation == "comments":
        return (ALLOW, "", True) if _comment_page_accepted(
            arguments[COMMENTS_ARGUMENT_COUNT:]) else ("", "", False)
    body = arguments[COMMENTS_ARGUMENT_COUNT + 1] if len(arguments) == COMMENT_ARGUMENT_COUNT else ""
    if (arguments[COMMENTS_ARGUMENT_COUNT:COMMENTS_ARGUMENT_COUNT + 1] != (COMMENT_BODY_OPTION,)
            or not body.startswith(COMMENT_DRAFT_PREFIX) or not _is_workflow_path(body)):
        return "", "", False
    return ASK, "Posting a GitHub comment requires active-human consent.", False


def _api_read_path(arguments: tuple) -> str:
    """Return the single REST path of a read-only `api` request, or ""."""
    paths = []
    index = 0
    while index < len(arguments):
        token = arguments[index]
        if token in API_METHOD_OPTIONS:
            if index + 1 >= len(arguments) or arguments[index + 1] != API_READ_METHOD:
                return ""
            index += 2
            continue
        if token.startswith("-") and token not in API_READ_FLAGS:
            return ""
        if token not in API_READ_FLAGS:
            paths.append(token)
        index += 1
    return paths[0] if len(paths) == 1 else ""


def _api_read_path_safe(path: str) -> bool:
    """Return whether a REST path holds plain segments, a plain query, and no GraphQL target."""
    route, _separator, query = path.partition("?")
    segments = route.removeprefix("/").split("/")
    if not all(API_PATH_SEGMENT.fullmatch(segment) for segment in segments):
        return False
    if segments[0].casefold() == API_GRAPHQL_PATH:
        return False
    return bool(API_QUERY.fullmatch(query))


def _trusted_api_read_accepted(arguments: tuple, project_dir: str) -> bool:
    """Return whether a wrapper call is one read-only `run api` GET request.

    Body, header, and hostname options fall outside the read allowlist, so
    any such option leaves the call at its existing verdict.
    """
    if arguments[:2] != ("run", "api"):
        return False
    decision, _reason = core.forge_verdict("gh", list(arguments[1:]), project_dir)
    if decision == DENY:
        return False
    path = _api_read_path(arguments[2:])
    return bool(path) and _api_read_path_safe(path)


def _python_verdict(tokens: list, project_dir: str, session_id: str = "") -> tuple:
    """Return (decision, reason, read-only) for one Python interpreter command."""
    if tokens[1:MODULE_LAUNCH_END] == ["-m", "unittest"]:
        arguments = tokens[MODULE_LAUNCH_END:]
        accepted = _unittest_accepted(arguments, project_dir)
        if accepted and _serial_full_suite(arguments, project_dir):
            return DENY, SERIAL_SUITE_REASON, False
        return (ALLOW if accepted else ""), "", accepted
    if tokens[1:MODULE_LAUNCH_END] == ["-m", RUFF_PROGRAM]:
        return _ruff_verdict(tokens[MODULE_LAUNCH_END:], project_dir, RUFF_MODULE_LAUNCHER)
    if tokens[1:MODULE_LAUNCH_END] == ["-m", PYTEST_PROGRAM]:
        return _pytest_verdict(tokens[MODULE_LAUNCH_END:], project_dir, PYTEST_MODULE_LAUNCHER)
    script, arguments = _python_script_call(tokens, project_dir)
    if not script:
        return "", "", False
    if script == DELETE_ZONE_SCRIPT:
        return _zone_helper_verdict(arguments, project_dir, session_id)
    if script == TRUSTED_GH_SCRIPT and arguments[:1] in (("comments",), ("comment",)):
        return _trusted_comment_verdict(arguments)
    if script == TRUSTED_GH_SCRIPT and _trusted_api_read_accepted(arguments, project_dir):
        return ALLOW, "", True
    if script in (TRUSTED_GH_SCRIPT, TRUSTED_GIT_SCRIPT):
        accepted = _trusted_wrapper_accepted(script, arguments, project_dir)
        return (ASK if accepted else ""), "", False
    verdict, error = _script_verdict(script, arguments)
    if error:
        return DENY, error, False
    if verdict == ALLOW_VERDICT or (verdict == TRUSTED_READ_VERDICT and _trusted_project(project_dir)):
        return ALLOW, "", True
    return (ASK if verdict else ""), "", verdict in INSPECTING_SCRIPT_VERDICTS


def _python_workflow(tokens: list, project_dir: str) -> bool:
    """Recognize bounded repository scripts, unittest, and Ruff module commands."""
    return _python_verdict(tokens, project_dir)[0] in (ALLOW, ASK)


def _posix_shell(tool_name: str) -> bool:
    """Return whether a shell tool runs a POSIX shell."""
    return tool_name in POSIX_SHELL_TOOLS or (
        tool_name in GENERIC_SHELL_TOOLS and os.name != WINDOWS_OS_NAME)


def posix_shell(tool_name: str) -> bool:
    """Return whether a shell tool runs a POSIX shell, for the importing hooks."""
    return _posix_shell(tool_name)


def _list_operators(tool_name: str) -> frozenset:
    """Return the tokens that separate command parts for one shell tool."""
    if _posix_shell(tool_name) or tool_name in SEMICOLON_LIST_TOOLS:
        return frozenset({CHAIN_OPERATOR, LIST_OPERATOR})
    return frozenset({CHAIN_OPERATOR})


def _format_value_token(tokens: list, index: int) -> bool:
    """Return whether one token is a `date +FORMAT` or `stat -c FORMAT` value."""
    if tokens[0] == DATE_PROGRAM:
        return index > 0 and tokens[index].startswith(DATE_FORMAT_PREFIX)
    return tokens[0] == STAT_PROGRAM and index > 1 and tokens[index - 1] in FORMAT_OPTIONS


def _token_forbidden(tokens: list, index: int, posix: bool) -> bool:
    """Return whether one token holds an operator, an expansion, or a forbidden character."""
    token = tokens[index]
    forbidden = WORKFLOW_FORBIDDEN_CHARACTERS
    if posix and _format_value_token(tokens, index):
        forbidden = FORMAT_FORBIDDEN_CHARACTERS
    elif posix and tokens[0] in SEARCH_PROGRAMS:
        forbidden = SEARCH_PATTERN_FORBIDDEN_CHARACTERS
    return (core.is_ambiguous(token) or bool(token and OPERATOR_CHARACTERS.issuperset(token))
            or any(character in token for character in forbidden))


def _literal_part(tokens: list, posix: bool = False) -> bool:
    """Return whether tokens form one command without operators or expansion."""
    bare_read = posix and bool(tokens) and tokens[0] in BARE_READ_PROGRAMS
    minimum = 1 if bare_read else 2
    if not minimum <= len(tokens) <= MAX_WORKFLOW_ARGUMENTS:
        return False
    return not any(_token_forbidden(tokens, index, posix) for index in range(len(tokens)))


def _comment_hazard(command: str, posix: bool) -> bool:
    """Return whether a `#` could hide text from the lexer."""
    # Bash keeps a quoted `#` literal, and the lexer does too.
    if posix:
        return bash_parser.has_unquoted_comment(command)
    return COMMENT_CHARACTER in command


def _pipeline_stages(part: list, posix: bool) -> list:
    """Split one chain part into pipeline stages. Only a POSIX shell splits."""
    if not posix:
        return [part]
    stages = [[]]
    for token in part:
        if token == PIPE_OPERATOR:
            stages.append([])
        else:
            stages[-1].append(token)
    return stages


def _command_pipelines(command: str, tool_name: str = "") -> list:
    """Return each && chain part as its pipeline stages, or [] for any other syntax.

    A POSIX shell or PowerShell tool also splits parts at `;`. A POSIX shell
    reads quoted angle brackets and a quoted `#` as data.
    """
    posix = _posix_shell(tool_name)
    if ("\n" in command or "\r" in command or _comment_hazard(command, posix)
            or len(command) > bash_parser.MAX_COMMAND_CHARACTERS):
        return []
    tokens, complete = bash_parser._tokenize_line(command, data_angles=posix)
    if not complete:
        return []
    separators = _list_operators(tool_name)
    parts = [[]]
    for token in tokens:
        if token in separators:
            parts.append([])
        else:
            parts[-1].append(token)
    if len(parts) > MAX_CHAIN_PARTS:
        return []
    pipelines = [_pipeline_stages(part, posix) for part in parts]
    if not all(_literal_part(stage, posix) for stages in pipelines for stage in stages):
        return []
    return pipelines


def _command_parts(command: str, tool_name: str = "") -> list:
    """Return the token list of each && chain part, or [] for any other syntax.

    A POSIX shell or PowerShell tool also splits parts at `;`. A pipeline
    returns [].
    """
    pipelines = _command_pipelines(command, tool_name)
    if any(len(stages) != 1 for stages in pipelines):
        return []
    return [stages[0] for stages in pipelines]


def _literal_tokens(command: str) -> list:
    """Return the tokens of one literal command without wrappers or redirection."""
    parts = _command_parts(command)
    return parts[0] if len(parts) == 1 else []


def _os_error_text(error: OSError) -> str:
    """Name an OS failure without echoing the absolute path it carries."""
    return f"{type(error).__name__}: {core.sanitize(error.strerror or 'no detail')}"


def _regular_file_details(project_dir: str, name: str) -> tuple:
    """Return (lstat result, "") for one regular root file, or (None, reason)."""
    try:
        details = os.lstat(os.path.join(project_dir, name))
    except OSError as error:
        return None, (f"{name} cannot be read ({_os_error_text(error)}). "
                      f"Add a regular {name} at the repository root.")
    if not stat.S_ISREG(details.st_mode):
        return None, (f"{name} is not a regular file. Replace the symlink or special file "
                      "with a regular file.")
    return details, ""


def _read_package_manifest(project_dir: str) -> tuple:
    """Return (bytes, "") for a bounded regular package.json, or (None, reason)."""
    details, error = _regular_file_details(project_dir, NPM_MANIFEST)
    if error:
        return None, error
    try:
        descriptor = os.open(os.path.join(project_dir, NPM_MANIFEST), NPM_READ_FLAGS)
        with os.fdopen(descriptor, "rb") as handle:
            opened = os.fstat(handle.fileno())
            # A swap between lstat and open could substitute a symlink target or a FIFO.
            if (opened.st_dev, opened.st_ino) != (details.st_dev, details.st_ino):
                return None, (f"{NPM_MANIFEST} changed while the gate read it. "
                              "Keep the file unchanged while the gate reads it.")
            content = handle.read(MAX_PACKAGE_MANIFEST_BYTES + 1)
    except OSError as error:
        return None, (f"{NPM_MANIFEST} cannot be read ({_os_error_text(error)}). "
                      f"Add a regular {NPM_MANIFEST} at the repository root.")
    if len(content) > MAX_PACKAGE_MANIFEST_BYTES:
        return None, f"{NPM_MANIFEST} exceeds 1 MiB. Reduce the manifest size."
    return content, ""


def _manifest_depth_error(text: str) -> str:
    """Bound JSON nesting iteratively so json.loads never recurses past the limit."""
    depth = 0
    for match in JSON_TOKEN_PATTERN.finditer(text):
        token = match.group()
        if token == '"':
            return (f"{NPM_MANIFEST} is not valid JSON (unterminated string). "
                    "Fix the JSON syntax.")
        if token[0] == '"':
            continue
        depth = max(0, depth + (1 if token in "[{" else -1))
        if depth > MAX_PACKAGE_MANIFEST_DEPTH:
            return (f"{NPM_MANIFEST} nests deeper than {MAX_PACKAGE_MANIFEST_DEPTH} levels. "
                    "Flatten the manifest.")
    return ""


def _parse_package_manifest(content: bytes) -> tuple:
    """Return (manifest, "") for UTF-8 JSON within the depth limit, or (None, reason)."""
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError as error:
        return None, (f"{NPM_MANIFEST} is not valid UTF-8 (byte offset {error.start}). "
                      "Re-save it as UTF-8.")
    error_text = _manifest_depth_error(text)
    if error_text:
        return None, error_text
    try:
        return json.loads(text), ""
    except json.JSONDecodeError as error:
        return None, (f"{NPM_MANIFEST} is not valid JSON (lineno {error.lineno}, colno {error.colno}). "
                      "Fix the JSON syntax.")
    except ValueError as error:
        # Integers past the interpreter's digit limit raise plain ValueError.
        return None, (f"{NPM_MANIFEST} holds a value the gate cannot parse ({type(error).__name__}). "
                      "Shorten the value.")


def _package_scripts(project_dir: str) -> tuple:
    """Return (scripts, "") from package.json, or (None, reason)."""
    content, error = _read_package_manifest(project_dir)
    if error:
        return None, error
    manifest, error = _parse_package_manifest(content)
    if error:
        return None, error
    if not isinstance(manifest, dict):
        return None, f"{NPM_MANIFEST} root is not a JSON object. Make the root an object."
    scripts = manifest.get("scripts", {})
    if not isinstance(scripts, dict):
        return None, (f"{NPM_MANIFEST} `scripts` is not a JSON object. "
                      "Make `scripts` an object.")
    invalid = next((name for name, body in scripts.items() if not isinstance(body, str)), None)
    if invalid is not None:
        return None, (f"Script `{core.sanitize(invalid)}` in {NPM_MANIFEST} is not a string. "
                      "Make every script a string.")
    return scripts, ""


def _script_display_error(name: str, body: str) -> str:
    """Deny a script the consent prompt cannot show in full and in plain text."""
    if len(body) > core.MAX_REASON_VALUE:
        return (f"Script `{name}` exceeds {core.MAX_REASON_VALUE} characters, so the consent prompt "
                "cannot show it in full. Move the logic into a file the script calls.")
    if not all(" " <= character <= "~" for character in body):
        return (f"Script `{name}` contains characters outside printable ASCII. "
                "Remove them.")
    return ""


def _repository_program_path(program: str, project_dir: str) -> str:
    """Return the repository-relative path PATH resolves a program to, or ""."""
    found = shutil.which(program)
    if found is None:
        return ""
    location = os.path.abspath(found)
    norm_location = os.path.normcase(location)
    for base in {os.path.abspath(project_dir), os.path.realpath(project_dir)}:
        norm_base = os.path.normcase(base)
        # commonpath raises ValueError across Windows drives; a drive mismatch is never containment.
        if (os.path.splitdrive(norm_location)[0] == os.path.splitdrive(norm_base)[0]
                and os.path.commonpath([norm_location, norm_base]) == norm_base):
            return core.sanitize(os.path.relpath(location, base))
    return ""


def _npm_lookup_error(project_dir: str) -> str:
    """Deny an npm executable that PATH resolves to inside the repository."""
    if shutil.which("npm") is None:
        return "npm is not on PATH. Install Node.js and npm."
    relative = _repository_program_path("npm", project_dir)
    if relative:
        return (f"PATH resolves npm to `{relative}` inside the repository. "
                "Remove that directory from PATH.")
    return ""


def _workflow_consent_text(program: str, project_dir: str) -> str:
    """Name a program resolved from the repository. Repository writers control it."""
    relative = _repository_program_path(program, project_dir)
    if not relative:
        return WORKFLOW_CONSENT
    return (f"{WORKFLOW_CONSENT}. PATH resolves {core.sanitize(program)} to `{relative}` inside "
            "the repository (untrusted repository code).")


def _test_path_components(argument: str) -> tuple:
    """Return (components, "") for one inert relative path, or ((), reason)."""
    label = core.sanitize(argument)
    if argument.startswith("-"):
        return (), f"`{label}`: npm options stay denied. Remove the option."
    if not TEST_PATH_PATTERN.fullmatch(argument):
        return (), (f"`{label}` uses characters outside A-Z a-z 0-9 . _ @ + / -. "
                    "Rename the file or pass another path.")
    parts = tuple(part for part in argument.split("/") if part not in ("", "."))
    if argument.startswith("/") or ".." in parts:
        return (), (f"`{label}` must be a repository-relative path without `..`. "
                    "Pass a path below the repository root.")
    if not parts:
        return (), f"`{label}` does not name a test file. Pass a repository-relative file path."
    if len(parts) > MAX_TEST_PATH_COMPONENTS:
        return (), (f"`{label}` has more than {MAX_TEST_PATH_COMPONENTS} path components. "
                    "Pass a shorter path.")
    return parts, ""


def _test_file_error(base: str, parts: tuple, verified_directories: set) -> str:
    """Walk one path with lstat so no component can be a symlink or leave base."""
    label = core.sanitize("/".join(parts))
    for index in range(1, len(parts) + 1):
        prefix = parts[:index]
        leaf = index == len(parts)
        if not leaf and prefix in verified_directories:
            continue
        try:
            details = os.lstat(os.path.join(base, *prefix))
        except OSError as error:
            return f"`{label}` cannot be read ({_os_error_text(error)}). Check the path."
        expected_type = stat.S_ISREG if leaf else stat.S_ISDIR
        if not expected_type(details.st_mode):
            return (f"`{label}` passes through a symlink or is not a regular file. "
                    "Pass the real file path.")
        verified_directories.add(prefix)
    return ""


def _npm_test_files_error(arguments: list, project_dir: str) -> str:
    """Check every test file argument with string rules first, then the filesystem."""
    if not arguments:
        return "npm test -- needs at least one test file. Name a test file after --."
    checked_paths = []
    for argument in dict.fromkeys(arguments):
        parts, error = _test_path_components(argument)
        if error:
            return error
        checked_paths.append(parts)
    base = os.path.realpath(project_dir)
    verified_directories = set()
    for parts in checked_paths:
        error = _test_file_error(base, parts, verified_directories)
        if error:
            return error
    return ""


def _npm_shape(tokens: list):
    """Return (main script, executed script names, test files) for an accepted form, else None."""
    if tokens == ["npm", "ci"]:
        return "", NPM_CI_LIFECYCLE, None
    bare_test = len(tokens) == NPM_TEST_TOKEN_COUNT
    if tokens[1] == "test" and (bare_test or tokens[SUBCOMMAND_ARGUMENTS_INDEX] == "--"):
        return "test", ("pretest", "test", "posttest"), None if bare_test else tokens[NPM_TEST_FILES_INDEX:]
    if len(tokens) == NPM_RUN_TOKEN_COUNT and tokens[1] == "run" and tokens[-1] in NPM_RUN_SCRIPTS:
        name = tokens[-1]
        return name, (f"pre{name}", name, f"post{name}"), None
    return None


def _npm_requirement_error(main: str, scripts: dict, test_files, project_dir: str) -> str:
    """Require the lockfile or script the repository defines, plus valid test files."""
    if not main:
        if any(_regular_file_details(project_dir, name)[0] is not None for name in NPM_LOCKFILES):
            return ""
        return ("npm ci requires package-lock.json or npm-shrinkwrap.json as a regular file. "
                "Commit a lockfile.")
    if main not in scripts:
        return (f"{NPM_MANIFEST} defines no `{main}` script, so the repository does not require "
                "this workflow. Add the script or skip the command.")
    if test_files is None:
        return ""
    return _npm_test_files_error(test_files, project_dir)


def _npm_decision(tokens: list, project_dir: str) -> tuple:
    """Route an accepted npm form to consent with every script it runs, or deny with a cause."""
    shape = _npm_shape(tokens)
    if shape is None:
        return "", ""
    main, lifecycle, test_files = shape
    if os.path.lexists(os.path.join(project_dir, NPM_CONFIG)):
        return "deny", (f"Project {NPM_CONFIG} can change the shell, node options, and registry "
                        f"npm uses. Remove {NPM_CONFIG}.")
    error = _npm_lookup_error(project_dir)
    if error:
        return "deny", error
    scripts, error = _package_scripts(project_dir)
    if error:
        return "deny", error
    error = _npm_requirement_error(main, scripts, test_files, project_dir)
    if error:
        return "deny", error
    executed = [name for name in lifecycle if name in scripts]
    for name in executed:
        error = _script_display_error(name, scripts[name])
        if error:
            return "deny", error
    if main == MAKE_TEST_TARGET and _trusted_project(project_dir):
        return "allow", ""
    listed = "; ".join(f'{name}="{core.sanitize(scripts[name])}"' for name in executed) or "none"
    return "ask", f"{WORKFLOW_CONSENT}. {UNTRUSTED_SCRIPTS_LABEL}: {listed}. {UNSHOWN_CODE_NOTE}"


def _npm_view_form(tokens: list) -> bool:
    """Return whether tokens name the npm registry metadata query."""
    return tokens[0] == "npm" and tokens[1] in NPM_VIEW_VERBS


def _quoted_operand(operand: str) -> str:
    """Return a sanitized operand in backticks, or a generic name for an overlong one.

    The bound keeps a pasted blob out of the deny message.
    """
    if len(operand) > NPM_NAME_MAX_LENGTH:
        return f"An operand longer than {NPM_NAME_MAX_LENGTH} characters"
    return f"`{core.sanitize(operand)}`"


def _npm_view_operand_problem(arguments: list) -> str:
    """Return a sentence naming the first rejected operand, or "" when every operand passes.

    The spec pattern and the field list already reject every dash token. The
    option check names it first and leaves the deny set unchanged.
    """
    operands = [argument for argument in arguments if argument != NPM_JSON_FLAG]
    for operand in operands:
        if operand.startswith("-"):
            return f"{_quoted_operand(operand)} is not an allowed option. Only {NPM_JSON_FLAG} passes."
    if not operands:
        return "The command names no package."
    spec, *fields = operands
    if len(spec) > NPM_NAME_MAX_LENGTH:
        return f"The package name is longer than {NPM_NAME_MAX_LENGTH} characters."
    if not NPM_PACKAGE_SPEC_PATTERN.fullmatch(spec):
        return f"{_quoted_operand(spec)} is not a registry package name with an optional version or tag."
    if not fields:
        return "The command names no field."
    for field in fields:
        if field not in NPM_VIEW_FIELDS:
            return f"{_quoted_operand(field)} is not an allowed field."
    return ""


def _npm_config_path(read_base: str) -> str:
    """Return the first .npmrc in the shell directory or any ancestor, or "".

    npm reads a project .npmrc from an ancestor that can sit above the
    repository root. Only the home .npmrc passes. The user configures it and
    npm reads it on every run.
    """
    home = os.path.realpath(os.path.expanduser("~"))
    directory, parent = read_base, ""
    # dirname returns its own input at the file system root. The walk ends there.
    while directory != parent:
        candidate = os.path.join(directory, NPM_CONFIG)
        if directory != home and os.path.lexists(candidate):
            return candidate
        directory, parent = os.path.dirname(directory), directory
    return ""


def _npm_view_verdict(tokens: list, read_base: str, project_dir: str) -> tuple:
    """Return (decision, reason, read-only) for one standalone npm view command."""
    problem = _npm_view_operand_problem(tokens[SUBCOMMAND_ARGUMENTS_INDEX:])
    if problem:
        return "deny", f"{problem} {NPM_VIEW_SHAPE}. Pass one registry package name and listed fields.", False
    # Without a shell cwd read_base is the unresolved root. Both sides need one spelling for the walk.
    root, read_base = os.path.realpath(project_dir), os.path.realpath(read_base)
    npm_config = _npm_config_path(read_base)
    if npm_config:
        return "deny", (f"`{core.sanitize(npm_config)}` can redirect the registry and its token. "
                        f"Remove {NPM_CONFIG}."), False
    planted = [name for name in NPM_PROGRAM_FILES if os.path.lexists(os.path.join(read_base, name))]
    if planted:
        return "deny", (f"`{core.sanitize(planted[0])}` in the shell directory can replace npm. "
                        "Run the command from a directory without it."), False
    error = _npm_lookup_error(root)
    if error:
        return "deny", error, False
    if read_base != root:
        return ASK, NESTED_CWD_REASON, False
    return ALLOW, "", False


def _search_stays_in_repository(arguments: list) -> bool:
    """Return whether no search operand can name a path outside the repository."""
    return not any(argument.startswith(("/", "~")) or PARENT_DIRECTORY in argument.split("/")
                   for argument in arguments)


def _has_brace_expansion(token: str) -> bool:
    """Return whether Bash can expand one token into several words."""
    start = token.find(BRACE_OPEN)
    end = token.rfind(BRACE_CLOSE)
    if start == -1 or end < start:
        return False
    # The outermost span covers nested braces, so `{a{2},b}` still counts.
    body = token[start + 1:end]
    return any(marker in body for marker in BRACE_EXPANSION_MARKERS)


def _search_verdict(tokens: list, project_dir: str) -> tuple:
    """Return (decision, reason, read-only) for one rg search."""
    arguments = tokens[1:]
    if not all(not token.startswith("-") or token in SEARCH_FLAGS for token in arguments):
        return "", "", False
    # A pattern and a path look alike, so any operand that can leave the repository asks.
    # The parsed token has lost its quotes, so a quoted regex such as `a{1,2}` or `a*` also asks.
    if (not _search_stays_in_repository(arguments) or any(map(_has_brace_expansion, arguments))
            or _search_glob_in(arguments)):
        return ASK, "", True
    # The pattern names no file, so only path operands resolve. On Windows a regex escape such
    # as `\bword` would otherwise resolve to the drive root. rg skips links below a folder
    # operand unless -L is given, and -L is not a listed flag.
    operands = _search_path_operands(arguments)
    contained = all(_search_path_verdict(project_dir, token) == ALLOW for token in operands)
    return (ALLOW if contained else ASK), "", True


def _search_path_operands(arguments: list) -> list:
    """Return the rg operands that name paths, without the pattern and flag values."""
    positionals = []
    pattern_supplied = False
    options_ended = False
    index = 0
    while index < len(arguments):
        token = arguments[index]
        index += 1
        if options_ended or not token.startswith("-"):
            positionals.append(token)
        elif token == END_OF_OPTIONS:
            options_ended = True
        elif token in SEARCH_VALUE_FLAGS:
            pattern_supplied = pattern_supplied or token in SEARCH_PATTERN_FLAGS
            index += 1
        elif token in SEARCH_PATTERNLESS_FLAGS:
            pattern_supplied = True
    return positionals if pattern_supplied else positionals[1:]


def _search_path_verdict(project_dir: str, name: str) -> str:
    """Return ALLOW for an rg path operand that exists inside the repository, else ASK."""
    # One resolution decides. A missing name asks, and a dangling link resolves to a missing
    # target. The raw token resolves without backslash normalization.
    return _resolved_path_verdict(project_dir, name, missing=ASK)[0]


def _search_glob_in(arguments: list) -> bool:
    """Return whether any rg token holds a character Bash can expand as a glob."""
    return any(SEARCH_GLOB_CHARACTERS.intersection(token) for token in arguments)


def _checksum_operands_inside(operands: list) -> bool:
    """Return whether no checksum operand can name a path outside the repository.

    PowerShell and CMD accept backslash separators and drive letters, so both
    count as a way out of the repository.
    """
    normalized = [operand.replace("\\", "/") for operand in operands]
    return (_search_stays_in_repository(normalized)
            and not any(DRIVE_SEPARATOR in operand for operand in normalized))


def _listed_flag_operands(program: str, arguments: list):
    """Return the operands of a call that uses only listed flags, or None."""
    flags = CHECKSUM_PROGRAM_FLAGS[program]
    value_options = CHECKSUM_VALUE_OPTIONS.get(program, {})
    operands = []
    index = 0
    while index < len(arguments):
        token = arguments[index]
        if token in value_options:
            value = arguments[index + 1] if index + 1 < len(arguments) else ""
            if value not in value_options[token]:
                return None
            index += OPTION_WITH_VALUE_WIDTH
            continue
        if token.startswith("-") and token != STDIN_OPERAND and token not in flags:
            return None
        if not token.startswith("-") or token == STDIN_OPERAND:
            operands.append(token)
        index += 1
    return operands


def _openssl_digest_operands(arguments: list):
    """Return the operands of `openssl dgst` with exactly one listed digest, or None."""
    if not arguments or arguments[0] != OPENSSL_DIGEST_SUBCOMMAND:
        return None
    options = [token for token in arguments[1:] if token.startswith("-")]
    if any(option not in OPENSSL_DIGEST_FLAGS | OPENSSL_FORMAT_FLAGS for option in options):
        return None
    if len([option for option in options if option in OPENSSL_DIGEST_FLAGS]) != 1:
        return None
    return [token for token in arguments[1:] if not token.startswith("-")]


def _file_hash_operands(arguments: list):
    """Return the path values of a `Get-FileHash` call with named options only, or None."""
    operands = []
    for index in range(0, len(arguments), OPTION_WITH_VALUE_WIDTH):
        option = arguments[index].casefold()
        if index + 1 >= len(arguments):
            return None
        value = arguments[index + 1]
        if option == FILE_HASH_ALGORITHM_OPTION and value.casefold() in FILE_HASH_ALGORITHMS:
            continue
        if option not in FILE_HASH_PATH_OPTIONS:
            return None
        operands.append(value)
    return operands or None


def _certutil_operands(arguments: list):
    """Return the file of `certutil -hashfile <path> [algorithm]`, or None."""
    if not arguments or arguments[0].casefold() != CERTUTIL_HASH_VERB:
        return None
    values = arguments[1:]
    if not values or len(values) > CERTUTIL_MAX_HASH_VALUES:
        return None
    if len(values) == CERTUTIL_MAX_HASH_VALUES and values[1].casefold() not in CERTUTIL_ALGORITHMS:
        return None
    return values[:1]


def _checksum_call_operands(program: str, arguments: list):
    """Return the operands of one recognized checksum call, or None."""
    if program in CHECKSUM_PROGRAM_FLAGS:
        return _listed_flag_operands(program, arguments)
    if program == OPENSSL_PROGRAM:
        return _openssl_digest_operands(arguments)
    if program == FILE_HASH_CMDLET:
        return _file_hash_operands(arguments)
    if program == CERTUTIL_PROGRAM:
        return _certutil_operands(arguments)
    return None


def _resolved_operand(project_dir: str, name: str) -> tuple:
    """Return (verdict, folder) for one operand, with the resolved folder for a folder operand."""
    if not _checksum_operands_inside([name]):
        return ASK, None
    return _resolved_path_verdict(project_dir, name.replace("\\", "/"))


def _resolved_path_verdict(project_dir: str, relative: str, missing: str = ALLOW) -> tuple:
    """Return (verdict, folder) for one repository-relative name after link resolution.

    `missing` is the verdict for a name that resolves to no file.
    """
    # Canonical resolution follows symlinks, so a repository link to an outside file asks.
    path = core.resolved_under(project_dir, relative)
    if path is None:
        return ASK, None
    try:
        mode = os.stat(path).st_mode
    except FileNotFoundError:
        # A checksum program reports a missing name and reads nothing.
        return missing, None
    except OSError:
        return ASK, None
    if stat.S_ISREG(mode):
        return ALLOW, None
    # A FIFO, device, or socket can block or stream without end.
    if not stat.S_ISDIR(mode):
        return ASK, None
    # The walk asks for a linked folder below an operand, so a linked folder operand asks too.
    if os.path.islink(os.path.join(project_dir, relative.rstrip("/"))):
        return ASK, None
    return ALLOW, path


def _checksum_path_verdict(project_dir: str, name: str) -> str:
    """Return ALLOW for a name that resolves inside the repository to a file or folder, else ASK."""
    return _resolved_operand(project_dir, name)[0]


def _read_checksum_manifest(project_dir: str, name: str):
    """Return the bytes of one bounded regular manifest inside the repository, or None."""
    path = core.resolved_under(project_dir, name.replace("\\", "/"))
    if path is None:
        return None
    try:
        details = os.lstat(path)
        if not stat.S_ISREG(details.st_mode):
            return None
        descriptor = os.open(path, NPM_READ_FLAGS)
        with os.fdopen(descriptor, "rb") as handle:
            opened = os.fstat(handle.fileno())
            # A swap between lstat and open could substitute a symlink target or a FIFO.
            if (opened.st_dev, opened.st_ino) != (details.st_dev, details.st_ino):
                return None
            return handle.read(MAX_CHECKSUM_MANIFEST_BYTES + 1)
    except OSError:
        # An unreadable manifest cannot be inspected, so the opaque denial applies.
        return None


def _is_hex_digest(text: str) -> bool:
    """Return whether text is a non-empty run of hexadecimal digits."""
    return bool(text) and all(character in HEX_DIGITS for character in text)


def _tag_line_name(line: str):
    """Return the name in a BSD tag line `<ALGORITHM> (<name>) = <digest>`, or None."""
    head, separator, digest = line.rpartition(TAG_DIGEST_SEPARATOR)
    if not separator or not _is_hex_digest(digest):
        return None
    algorithm, opener, name = head.partition(TAG_NAME_OPENER)
    if not opener or not algorithm:
        return None
    if not all(character.isalnum() or character == "-" for character in algorithm):
        return None
    return name


def _manifest_line_name(line: str):
    """Return the file name one manifest line lists, or None for a line the gate cannot read."""
    if not line or any(character in line for character in MANIFEST_FORBIDDEN_CHARACTERS):
        return None
    digest, separator, rest = line.partition(" ")
    if separator and _is_hex_digest(digest) and rest[:1] in GNU_MODE_MARKERS:
        name = rest[1:]
    else:
        name = _tag_line_name(line)
    # An escaped name holds backslash sequences the parser does not decode.
    if not name or name == STDIN_OPERAND or name.startswith(ESCAPED_NAME_PREFIX):
        return None
    return name


def _manifest_entry_names(content):
    """Return every name a manifest lists, or None when any line is unreadable."""
    if content is None or len(content) > MAX_CHECKSUM_MANIFEST_BYTES:
        return None
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError:
        return None
    lines = text.split("\n")
    if lines[-1] == "":
        lines.pop()
    names = [_manifest_line_name(line) for line in lines]
    return names if names and None not in names else None


def _judged_operands_verdict(project_dir: str, names, folders: dict) -> str:
    """Return ASK for the first name that asks, else ALLOW, and record each resolved folder once."""
    for name in names:
        verdict, folder = _resolved_operand(project_dir, name)
        if verdict == ASK:
            return ASK
        if folder is not None:
            folders[folder] = None
    return ALLOW


def _manifest_names_verdict(project_dir: str, manifests: list, folders: dict):
    """Return the verdict for every name the judged manifests list, or None for an unreadable manifest.

    The gate judges each manifest before the command runs. An edit to a
    manifest after that judgment is a race, as with the merge preview.
    """
    listed = {}
    judged = set(manifests)
    for manifest in manifests:
        entries = _manifest_entry_names(_read_checksum_manifest(project_dir, manifest))
        if entries is None:
            return None
        listed.update(dict.fromkeys(entries))
    # A manifest can list one name many times, and the manifests were judged already.
    fresh = (name for name in listed if name not in judged)
    return _judged_operands_verdict(project_dir, fresh, folders)


def _tree_entry_verdict(base: str, entry) -> str:
    """Return ALLOW for a walked entry that stays a repository file or folder, else ASK."""
    try:
        if not entry.is_symlink():
            # A plain entry name holds no separator, so it stays inside its contained parent folder.
            plain = entry.is_file(follow_symlinks=False) or entry.is_dir(follow_symlinks=False)
            return ALLOW if plain else ASK
        path = core.resolved_under(base, entry.path)
        # The walk does not enter a linked folder, so a link to a folder asks with a link outside.
        return ALLOW if path is not None and stat.S_ISREG(os.stat(path).st_mode) else ASK
    except OSError:
        return ASK


def _folder_listing(folder: str, failures: list):
    """Yield the entries of one folder one at a time and record a read failure."""
    try:
        with os.scandir(folder) as listing:
            yield from listing
    except OSError as error:
        failures.append(error)


def _tree_entries(folders: list, failures: list):
    """Yield every entry below the folders one at a time without following links."""
    pending = list(folders)
    while pending:
        for entry in _folder_listing(pending.pop(), failures):
            yield entry
            # The consumer stops on an asking entry, so a resumed walk follows only an allowed entry.
            if entry.is_dir(follow_symlinks=False):
                pending.append(entry.path)


def _operand_tree_verdict(project_dir: str, folders: list):
    """Return the verdict for every entry below the folder operands, or None for an unchecked tree."""
    if not folders:
        return ALLOW
    failures = []
    base = os.path.realpath(project_dir)
    # One budget covers every folder of the command.
    for count, entry in enumerate(_tree_entries(folders, failures), start=1):
        if count > MAX_COMPARED_TREE_ENTRIES:
            return None
        if _tree_entry_verdict(base, entry) == ASK:
            return ASK
    # An unreadable folder hides entries the walk cannot check.
    return None if failures else ALLOW


def _checksum_operands_inspectable(program: str, operands) -> bool:
    """Return whether the operands name only literal files the gate can judge."""
    # With no file operand, or with `-`, the program reads standard input the gate cannot inspect.
    if not operands or STDIN_OPERAND in operands:
        return False
    if any(CHECKSUM_EXPANSION_CHARACTERS.intersection(name) for name in operands):
        return False
    return program not in COMPARISON_PROGRAMS or len(operands) == COMPARISON_OPERAND_COUNT


def _checksum_verdict(tokens: list, project_dir: str) -> tuple:
    """Return (decision, reason, read-only) for one checksum or file comparison command."""
    program = core.normalize_windows_command_name(tokens[0])
    # A path such as ./sha256sum names a repository file, not the listed program.
    if tokens[0].casefold() not in (program, program + ".exe"):
        return "", "", False
    arguments = tokens[1:]
    operands = _checksum_call_operands(program, arguments)
    if not _checksum_operands_inspectable(program, operands):
        return "", "", False
    checks_manifests = program in CHECKSUM_PROGRAM_FLAGS and CHECK_MODE_FLAGS.intersection(arguments)
    if checks_manifests and ZERO_TERMINATED_FLAGS.intersection(arguments):
        return "", "", False
    operands = list(dict.fromkeys(operands))
    folders = {}
    # The operands are judged before any manifest read, so an asking manifest is never read.
    decision = _judged_operands_verdict(project_dir, operands, folders)
    if decision == ALLOW and checks_manifests:
        decision = _manifest_names_verdict(project_dir, operands, folders)
    if decision == ALLOW:
        decision = _operand_tree_verdict(project_dir, list(folders))
    if decision is None:
        return "", "", False
    return decision, "", True


def _js_runner_error(program: str, project_dir: str) -> str:
    """Return the first deny reason for `pnpm test` or `yarn test`, or ""."""
    config = next((name for name in JS_RUNNER_CONFIGS[program]
                   if os.path.lexists(os.path.join(project_dir, name))), "")
    if config:
        return (f"Project {config} can change how {program} runs. Remove {config}.")
    if shutil.which(program) is None:
        return f"{program} is not on PATH. Install {program}."
    relative = _repository_program_path(program, project_dir)
    if relative:
        return (f"PATH resolves {program} to `{relative}` inside the repository. "
                "Remove that directory from PATH.")
    lockfile = JS_RUNNER_LOCKFILES[program]
    if _regular_file_details(project_dir, lockfile)[0] is None:
        return f"{program} test requires {lockfile} as a regular file. Commit a lockfile."
    return ""


def _js_test_decision(program: str, project_dir: str) -> tuple:
    """Allow `pnpm test` or `yarn test` for a trusted owner, else ask with every script it runs."""
    error = _js_runner_error(program, project_dir)
    if error:
        return DENY, error
    scripts, error = _package_scripts(project_dir)
    if error:
        return DENY, error
    if JS_TEST_SCRIPT not in scripts:
        return DENY, (f"{NPM_MANIFEST} defines no `test` script, so the repository does not "
                      "require this workflow. Add the script or skip the command.")
    executed = [name for name in JS_TEST_LIFECYCLE if name in scripts]
    for name in executed:
        error = _script_display_error(name, scripts[name])
        if error:
            return DENY, error
    if _trusted_project(project_dir):
        return ALLOW, ""
    listed = "; ".join(f'{name}="{core.sanitize(scripts[name])}"' for name in executed)
    return ASK, (f"{WORKFLOW_CONSENT}. {program} runs these {NPM_MANIFEST} scripts (untrusted "
                 f"repository data): {listed}. {UNSHOWN_CODE_NOTE}")


def _compiled_test_verdict(tokens: list, project_dir: str) -> tuple:
    """Return (decision, reason, read-only) for an accepted go or cargo test run."""
    program = tokens[0]
    if not _test_runners.compiled_test_shape(program, tokens[1:], project_dir, _is_workflow_path):
        return "", "", False
    error = _program_lookup_error(program, (), program, project_dir)
    if error:
        return DENY, error, False
    # Both runners write build caches, so neither counts as read-only.
    return (ALLOW if _trusted_project(project_dir) else ASK), "", False


def _zone_helper_verdict(arguments: tuple, project_dir: str, session_id: str) -> tuple:
    """Return (decision, reason, read-only) for the zone delete helper.

    The helper asks only for this session's own id and operands that pass
    the zone check. Any other call stays unrecognized. The opaque denial
    then applies.
    """
    if len(arguments) < ZONE_HELPER_MINIMUM_ARGUMENTS or arguments[0] != ZONE_SESSION_OPTION:
        return "", "", False
    if arguments[1] != session_id or not _zones.valid_session_id(session_id):
        return "", "", False
    if not _zones.zone_delete_allowed(list(arguments[2:]), project_dir, session_id):
        return "", "", False
    return ASK, ZONE_DELETE_REASON, False


def _option_value(arguments: list, index: int) -> str:
    """Return the token after an option, or "" when the option ends the arguments."""
    return arguments[index + 1] if index + 1 < len(arguments) else ""


def _date_format_accepted(token: str, formats_seen: int) -> bool:
    """Return whether one `+FORMAT` token is the first and holds a plain format."""
    return formats_seen == 0 and bool(FORMAT_VALUE_PATTERN.fullmatch(token[len(DATE_FORMAT_PREFIX):]))


def _form_operands(program: str, form: ReadProgramForm, arguments: list):
    """Return the operands of a call that uses only listed flags and values, or None."""
    operands = []
    formats_seen = 0
    index = 0
    while index < len(arguments):
        token = arguments[index]
        if token in form.value_options:
            if not form.value_options[token].fullmatch(_option_value(arguments, index)):
                return None
            index += OPTION_WITH_VALUE_WIDTH
            continue
        if token.startswith("-"):
            # A lone `-` reads standard input, which the gate cannot inspect.
            if token not in form.flags:
                return None
        elif program == DATE_PROGRAM and token.startswith(DATE_FORMAT_PREFIX):
            if not _date_format_accepted(token, formats_seen):
                return None
            formats_seen += 1
        else:
            operands.append(token)
        index += 1
    if form.operands == OPERANDS_NONE:
        return None if operands else operands
    # Without an operand the program reads standard input.
    return operands or None


def _expansion_in(arguments: list) -> bool:
    """Return whether any token holds a glob or brace character the shell can expand."""
    return any(CHECKSUM_EXPANSION_CHARACTERS.intersection(token) for token in arguments)


def _read_form_verdict(program: str, arguments: list, project_dir: str) -> tuple:
    """Return (decision, reason, read-only) for one listed read program."""
    form = READ_PROGRAM_FORMS[program]
    operands = _form_operands(program, form, arguments)
    if operands is None:
        return UNMATCHED
    # The parsed tokens have lost their quotes, so an expansion could name unseen paths.
    if _expansion_in(arguments):
        return ASK, "", True
    if form.operands != OPERANDS_FILES:
        return ALLOW, "", True
    # These programs open only the named path. A folder operand reads no tree.
    return _judged_operands_verdict(project_dir, operands, {}), "", True


def _grep_arguments(arguments: list):
    """Return (patterns, operands) for a grep call with listed flags only, or None."""
    patterns = []
    operands = []
    options_done = False
    index = 0
    while index < len(arguments):
        token = arguments[index]
        # GNU grep reads an option after an operand too, so every position is checked.
        if options_done or not token.startswith("-"):
            operands.append(token)
        elif token == END_OF_OPTIONS:
            options_done = True
        elif token in GREP_PATTERN_OPTIONS:
            if index + 1 >= len(arguments):
                return None
            patterns.append(arguments[index + 1])
            index += OPTION_WITH_VALUE_WIDTH
            continue
        elif token not in GREP_FLAGS:
            return None
        index += 1
    if not patterns and operands:
        patterns.append(operands.pop(0))
    return patterns, operands


def _grep_verdict(arguments: list, project_dir: str) -> tuple:
    """Return (decision, reason, read-only) for one grep search of named files."""
    parsed = _grep_arguments(arguments)
    if parsed is None or not parsed[0] or not parsed[1]:
        return UNMATCHED
    _patterns, files = parsed
    if _expansion_in(arguments):
        return ASK, "", True
    folders = {}
    decision = _judged_operands_verdict(project_dir, files, folders)
    # A folder operand needs -r to read anything. Recursion stays outside the accepted form.
    if decision == ALLOW and folders:
        return UNMATCHED
    return decision, "", True


def _diff_exclusion_width(arguments: list, index: int):
    """Return how many tokens one valid exclusion spans, 0 for no exclusion, or None."""
    token = arguments[index]
    if token == DIFF_EXCLUDE_OPTION:
        valid = DIFF_EXCLUDE_PATTERN.fullmatch(_option_value(arguments, index))
        return OPTION_WITH_VALUE_WIDTH if valid else None
    if token.startswith(DIFF_EXCLUDE_PREFIX):
        return 1 if DIFF_EXCLUDE_PATTERN.fullmatch(token[len(DIFF_EXCLUDE_PREFIX):]) else None
    return 0


def _expanded_diff_arguments(arguments: list):
    """Return diff arguments with groups split and read-neutral options removed, or None."""
    expanded = []
    index = 0
    while index < len(arguments):
        width = _diff_exclusion_width(arguments, index)
        if width is None:
            return None
        if width:
            index += width
            continue
        token = arguments[index]
        if SHORT_GROUP_PATTERN.fullmatch(token):
            if not DIFF_GROUP_LETTERS.issuperset(token[1:]):
                return None
            expanded.extend("-" + letter for letter in token[1:] if "-" + letter not in DIFF_EXTRA_FLAGS)
        elif token not in DIFF_EXTRA_FLAGS:
            expanded.append(token)
        index += 1
    return expanded


def _posix_read_verdict(tokens: list, project_dir: str):
    """Return (decision, reason, read-only) for a POSIX read program, or None for another program."""
    program = tokens[0]
    if program in READ_PROGRAM_FORMS:
        return _read_form_verdict(program, tokens[1:], project_dir)
    if program in SEARCH_PROGRAMS:
        return _grep_verdict(tokens[1:], project_dir)
    if program == DIFF_PROGRAM:
        arguments = _expanded_diff_arguments(tokens[1:])
        if arguments is None:
            return UNMATCHED
        # The reduced call keeps the listed flag, operand count, and tree walk checks.
        return _checksum_verdict([program] + arguments, project_dir)
    return None


def _program_verdict(tokens: list, project_dir: str, session_id: str = "",
                     posix: bool = False) -> tuple:
    """Return (decision, reason, read-only) for one literal command by program."""
    program = tokens[0]
    if posix:
        verdict = _posix_read_verdict(tokens, project_dir)
        if verdict is not None:
            return verdict
    if program == "npm":
        decision, reason = _npm_decision(tokens, project_dir)
        return decision, reason, False
    if program in JS_RUNNER_LOCKFILES:
        if tokens[1:] != [JS_TEST_SCRIPT]:
            return "", "", False
        decision, reason = _js_test_decision(program, project_dir)
        return decision, reason, False
    if program in _test_runners.COMPILED_RUNNERS:
        return _compiled_test_verdict(tokens, project_dir)
    if program == RUFF_PROGRAM:
        return _ruff_verdict(tokens[1:], project_dir, RUFF_PROGRAM)
    if program == PYTEST_PROGRAM:
        return _pytest_verdict(tokens[1:], project_dir, PYTEST_PROGRAM)
    if _python_program(program):
        return _python_verdict(tokens, project_dir, session_id)
    if program == "make":
        matched = tokens[1] in MAKE_TARGETS and tokens[SUBCOMMAND_ARGUMENTS_INDEX:] in MAKE_ARGUMENTS
        if matched and tokens[1] == MAKE_TEST_TARGET and _trusted_project(project_dir):
            return ALLOW, "", False
        return (ASK if matched else ""), "", False
    if program == "rg":
        return _search_verdict(tokens, project_dir)
    return _checksum_verdict(tokens, project_dir)


def _part_verdict(tokens: list, project_dir: str, session_id: str = "",
                  posix: bool = False, read_base: str = "") -> tuple:
    """Return (decision, reason, read-only) with consent text and PATH disclosure applied.

    `read_base` names the directory the shell runs in. Without it the
    repository root serves.
    """
    base = read_base or project_dir
    decision, reason, read_only = _program_verdict(tokens, base, session_id, posix)
    # Repository writers control a program that PATH resolves inside the repository.
    if decision == ALLOW and _repository_program_path(tokens[0], project_dir):
        decision = ASK
    # Only a read resolves its operands from the working directory. Other forms assume the root.
    if decision == ALLOW and not read_only and not _same_directory(base, project_dir):
        decision, reason = ASK, NESTED_CWD_REASON
    if decision == ASK and not reason:
        reason = _workflow_consent_text(tokens[0], project_dir)
    return decision, reason, read_only


def _stdin_filter(stage: list) -> bool:
    """Return whether one later pipeline stage only filters the output before it."""
    program, arguments = stage[0], stage[1:]
    if program in LINE_FILTER_PROGRAMS:
        if len(arguments) == 1:
            return bool(SHORT_LINE_COUNT_PATTERN.fullmatch(arguments[0]))
        return (len(arguments) == OPTION_WITH_VALUE_WIDTH and arguments[0] in LINE_FILTER_VALUE_OPTIONS
                and bool(LINE_COUNT_PATTERN.fullmatch(arguments[1])))
    if program == COUNT_PROGRAM:
        return bool(arguments) and COUNT_FLAGS.issuperset(arguments)
    if program in SEARCH_PROGRAMS:
        parsed = _grep_arguments(arguments)
        return parsed is not None and bool(parsed[0]) and not parsed[1]
    return False


def _pipeline_verdict(stages: list, project_dir: str, session_id: str, posix: bool,
                      read_base: str) -> tuple:
    """Return (decision, reason, read-only) for one pipeline of read stages."""
    if len(stages) > 1 and stages[0][0] not in PIPELINE_SOURCE_PROGRAMS:
        return "", "", False
    verdict = _part_verdict(stages[0], project_dir, session_id, posix, read_base)
    if len(stages) == 1:
        return verdict
    # Only a file read feeds a pipeline, and every later stage only filters its output.
    if not verdict[2] or not all(_stdin_filter(stage) for stage in stages[1:]):
        return "", "", False
    return verdict


def _read_base(project_dir: str, cwd: str):
    """Return the directory reads resolve from, or None for one outside the repository."""
    if not cwd:
        return project_dir
    # A relative working directory names no fixed place. It counts as outside.
    if not os.path.isabs(cwd):
        return None
    return core.resolved_under(project_dir, cwd)


def _workflow_verdict(command: str, project_dir: str, session_id: str = "",
                      tool_name: str = "", cwd: str = "") -> tuple:
    """Return (decision, reason, read-only) for one command or a list of commands."""
    pipelines = _command_pipelines(command, tool_name)
    posix = _posix_shell(tool_name)
    read_base = _read_base(project_dir, cwd)
    if read_base is None:
        return _outside_cwd_verdict(pipelines, project_dir, session_id, posix)
    # Only a standalone query qualifies. An earlier chain part could write .npmrc after this check.
    if len(pipelines) == 1 and len(pipelines[0]) == 1 and _npm_view_form(pipelines[0][0]):
        return _npm_view_verdict(pipelines[0][0], read_base, project_dir)
    verdicts = [_pipeline_verdict(stages, project_dir, session_id, posix, read_base)
                for stages in pipelines]
    return _combined_verdict(verdicts)


def _outside_cwd_verdict(pipelines: list, project_dir: str, session_id: str, posix: bool) -> tuple:
    """Return the verdict for a working directory outside the repository.

    Relative operands there name files the gate never judged. A deny still
    denies. Every other recognized form asks.
    """
    verdicts = [_pipeline_verdict(stages, project_dir, session_id, posix, "") for stages in pipelines]
    decision, reason, read_only = _combined_verdict(verdicts)
    if decision in (ALLOW, ASK):
        return ASK, OUTSIDE_CWD_REASON, read_only
    return decision, reason, read_only


def _combined_verdict(verdicts: list) -> tuple:
    """Return the strictest (decision, reason, read-only) across chain parts."""
    decisions = [verdict[0] for verdict in verdicts]
    if not verdicts:
        return "", "", False
    if DENY in decisions:
        return verdicts[decisions.index(DENY)]
    if "" in decisions:
        return "", "", False
    read_only = all(part_read_only for _decision, _reason, part_read_only in verdicts)
    if ASK in decisions:
        reasons = dict.fromkeys(verdict[1] for verdict in verdicts if verdict[0] == ASK)
        return ASK, " ".join(reasons), read_only
    return ALLOW, "", read_only


def workflow_decision(command: str, project_dir: str, session_id: str = "",
                      tool_name: str = "", cwd: str = "") -> tuple:
    """Return ("allow", ""), ("ask", prompt), ("deny", reason), or ("", "").

    The command holds one literal workflow or an && chain of them. A chain
    takes the strictest decision of its parts. `session_id` names the
    caller's zone folders. Without it no delete is recognized. `tool_name`
    names the shell tool. A POSIX shell tool adds the read program forms,
    read pipelines, and `;` lists. PowerShell adds `;` lists. An empty name
    keeps the shell-independent forms only. `cwd` names the shell working
    directory. Relative read operands resolve from it. An empty `cwd` uses
    the repository root.
    """
    decision, reason, _read_only = _workflow_verdict(command, project_dir, session_id, tool_name, cwd)
    return decision, reason


def workflow_needs_consent(command: str, project_dir: str, tool_name: str = "") -> bool:
    """Return whether a recognized workflow routes to consent."""
    return workflow_decision(command, project_dir, tool_name=tool_name)[0] == ASK


def read_only_workflow(command: str, project_dir: str, tool_name: str = "", cwd: str = "") -> bool:
    """Return whether a recognized workflow only inspects the repository."""
    # npm always executes repository code, so skip the manifest read entirely.
    if any(part[0] == "npm" for part in _command_parts(command, tool_name)):
        return False
    decision, _reason, read_only = _workflow_verdict(command, project_dir, tool_name=tool_name, cwd=cwd)
    return decision in (ALLOW, ASK) and read_only


# Literal shapes stay importable under these names for existing callers.
WORKFLOW_SCRIPT_ARGUMENTS = _literal_script_arguments(SCRIPT_VERDICTS)
READ_ONLY_WORKFLOW_ARGUMENTS = _literal_script_arguments(INSPECTING_SCRIPT_VERDICTS)
