#!/usr/bin/env python3
"""Parse Bash command boundaries and executable prefixes for hook classifiers."""
import collections
import os
import shlex

from _gate_core import MAX_COMMAND_CHARACTERS

# Bash reads a quoted or escaped angle bracket as a literal character. The
# tokens lose their quotes, so each such character turns into a private-use
# stand-in. No redirection check reads a stand-in as an operator.
QUOTED_ANGLE_STANDINS = {"<": "", ">": ""}
# Bash ends a command line only at a newline. A carriage return and the
# other characters str.splitlines breaks at stay inside a Bash word.
NEWLINE = "\n"
QUOTE_CHARACTERS = frozenset("'\"")
ANSI_QUOTE_OPENER = "$'"
ESCAPE_CHARACTER = "\\"
HEREDOC_OPERATOR = "<<"
HERE_STRING_OPERATOR = "<<<"
TAB_STRIP_MARKER = "-"
# Bash ends a heredoc delimiter word at a metacharacter or a newline.
DELIMITER_END_CHARACTERS = frozenset(" \t\n;&|()<>")
BLANK_CHARACTERS = frozenset(" \t")
# An unquoted delimiter lets Bash expand these characters in the body.
HEREDOC_EXPANSION_CHARACTERS = frozenset("$`\\")
COMMENT_CHARACTER = "#"
# A `#` starts a Bash comment only at the start of a word.
WORD_BREAK_CHARACTERS = frozenset(" \t\n;&|()<>")
# Inside arithmetic, a test, or a parameter expansion `<<` is no heredoc.
# A line holding one of these markers and `<<` cannot be read safely.
NON_HEREDOC_CONTEXTS = ("((", "$[", "[[", "${")
# These programs read a heredoc body as data. Any other receiver keeps the body as commands.
HEREDOC_DATA_READERS = frozenset({
    "git", "cat", "tee", "head", "tail", "wc", "grep", "egrep", "fgrep", "sort", "uniq",
})
# xargs turns its input into the arguments of another program.
STDIN_ARGUMENT_RUNNER = "xargs"
Heredoc = collections.namedtuple("Heredoc", ("delimiter", "strip_tabs", "quoted"))

OPERATOR_CHARS = frozenset("&|;")
# A brace group and a backtick substitution both put a command where a
# program name goes. Reading "{" or a backtick as the program name sees
# no delete at all, so each ends a segment the way a parenthesis does.
GROUPING = frozenset({"(", ")", "{", "}", "`", "\n"})
# shlex's default punctuation set plus the backtick, so `cmd` splits
# into its own tokens instead of arriving glued to the words beside it.
PUNCTUATION_CHARS = "();<>|&`"
# A redirection operator and its target occupy two tokens.
REDIRECTION_WITH_TARGET_TOKEN_COUNT = 2
# An option and its separate value occupy two tokens.
OPTION_WITH_VALUE_TOKEN_COUNT = 2
REDIRECTION_CHARS = frozenset("<>&0123456789")
PROCESS_SUBSTITUTION_CHARS = frozenset("<>")
WRAPPERS = frozenset({
    "sudo", "doas", "env", "time", "nohup", "nice", "command", "xargs",
    "timeout", "exec", "builtin",
})
WRAPPER_VALUE_OPTIONS = {
    "sudo": frozenset({
        "-u", "-g", "-p", "-C", "-h", "-U", "-r", "-t", "--user",
        "--group", "--prompt", "--close-from", "--host", "--role", "--type",
    }),
    "doas": frozenset({"-u", "-C"}),
    "env": frozenset({"-u", "--unset", "-C", "--chdir", "-S", "--split-string"}),
    "xargs": frozenset({
        "-n", "-I", "-L", "-P", "-s", "-d", "-E", "-a", "--max-args",
        "--replace", "--max-procs", "--delimiter", "--arg-file",
    }),
    "nice": frozenset({"-n", "--adjustment"}),
    "timeout": frozenset({"-k", "-s", "--kill-after", "--signal"}),
    "exec": frozenset({"-a"}),
}


def is_env_assignment(token: str) -> bool:
    """Return True if `token` is a leading shell environment assignment."""
    if token.startswith("-") or "=" not in token:
        return False
    return token.split("=", 1)[0].isidentifier()


def is_redirection(token: str) -> bool:
    """Return True if `token` is a redirection operator."""
    return bool(token) and ("<" in token or ">" in token) and set(token) <= REDIRECTION_CHARS


def redirect_targets(tokens: list) -> list:
    """Return the files a segment redirects into."""
    targets = []
    for index, token in enumerate(tokens):
        if is_redirection(token) and index + 1 < len(tokens):
            targets.append(tokens[index + 1])
        elif ">" in token and not is_redirection(token):
            tail = token.partition(">")[-1]
            if tail:
                targets.append(tail)
    return targets


def _env_split_value(token: str) -> tuple:
    """Return an env -S value and whether `token` carries one."""
    if token in ("-S", "--split-string"):
        return "", True
    for prefix in ("-S", "--split-string="):
        if token.startswith(prefix) and len(token) > len(prefix):
            return token[len(prefix):], True
    return "", False


def _expand_env_split(tokens: list, index: int):
    """Return tokens expanded through env -S, or None when not applicable."""
    value, applies = _env_split_value(tokens[index])
    if not applies:
        return None, True
    next_index = index + 1
    if not value:
        if next_index >= len(tokens):
            return [], False
        value = tokens[next_index]
        next_index += 1
    expanded, complete = _tokenize_line(value)
    if not complete or not expanded:
        return [], False
    return expanded + tokens[next_index:], True


def strip_prefixes(tokens: list) -> tuple:
    """Return executable tokens, assignments, and complete prefix parsing."""
    index = 0
    wrapper = ""
    wrapper_index = -1
    assignments = []
    while index < len(tokens):
        token = tokens[index]
        if is_redirection(token):
            index += REDIRECTION_WITH_TARGET_TOKEN_COUNT
            continue
        if is_env_assignment(token):
            assignments.append(token.split("=", 1))
            index += 1
            continue
        name = os.path.basename(token).lower()
        if name in WRAPPERS:
            wrapper = name
            wrapper_index = index
            index += 1
            continue
        expanded, complete = _expand_env_split(tokens, index) if wrapper == "env" else (None, True)
        if expanded is not None:
            if not complete:
                return [], assignments, False
            tokens = expanded
            index = 0
            wrapper = ""
            wrapper_index = -1
            continue
        if wrapper and token.startswith("-"):
            takes_value = ("=" not in token
                           and token in WRAPPER_VALUE_OPTIONS.get(wrapper, frozenset()))
            index += OPTION_WITH_VALUE_TOKEN_COUNT if takes_value else 1
            continue
        break
    if index >= len(tokens) and wrapper_index >= 0:
        # A wrapper with no program runs itself: a bare `env` prints the
        # whole environment.
        return [tokens[wrapper_index]], assignments, True
    return tokens[index:], assignments, True


def is_process_substitution(token: str) -> bool:
    """Return True for a fused `<(` or `>(` token that opens a command.

    shlex fuses the redirection character with the parenthesis. Read as a
    word, the token hides the substituted command inside its neighbor's
    arguments.
    """
    head = token[:-1]
    return token.endswith("(") and bool(head) and set(head) <= PROCESS_SUBSTITUTION_CHARS


def _is_separator(token: str) -> bool:
    """Return True if `token` separates commands."""
    return (token in GROUPING
            or (bool(token) and set(token) <= OPERATOR_CHARS)
            or is_process_substitution(token))


def _split_plain_segments(tokens: list) -> list:
    """Split a token stream at command separators."""
    segments = [[]]
    for token in tokens:
        if _is_separator(token):
            segments.append([])
        else:
            segments[-1].append(token)
    return [segment for segment in segments if segment]


def _collapse_backticks(tokens: list) -> list:
    """Return the enclosing command with substitutions kept as markers."""
    outer = []
    nested = []
    inside = False
    for token in tokens:
        if token != "`":
            (nested if inside else outer).append(token)
            continue
        if inside:
            outer.append("`" + " ".join(nested) + "`")
            nested = []
        inside = not inside
    if inside:
        outer.append("`" + " ".join(nested))
    return outer


def _split_segments(tokens: list) -> list:
    """Split commands while preserving the context around backticks."""
    segments = _split_plain_segments(tokens)
    if "`" not in tokens:
        return segments
    seen = {tuple(segment) for segment in segments}
    for segment in _split_plain_segments(_collapse_backticks(tokens)):
        key = tuple(segment)
        if key not in seen:
            segments.append(segment)
            seen.add(key)
    return segments


class _CommandScanner:
    """Split Bash text into logical lines and set heredoc bodies aside.

    A newline inside quotes stays inside its word. A heredoc body is data
    for the command that reads it, unless that command runs its input as
    code. With `data_angles`, a quoted or escaped angle bracket becomes its
    stand-in.
    """

    def __init__(self, command: str, data_angles: bool) -> None:
        self.text = command
        self.data_angles = data_angles
        self.index = 0
        self.current = []
        self.lines = []
        self.pending = []
        self.complete = True
        self.unquoted_comment = False

    def scan(self) -> tuple:
        """Return the logical lines and whether every heredoc body is plain data."""
        while self.index < len(self.text):
            self._step()
        if self.current:
            self._end_line()
        return self.lines, self.complete

    def _step(self) -> None:
        character = self.text[self.index]
        if character == NEWLINE:
            self.index += 1
            self._end_line()
        elif character == ESCAPE_CHARACTER:
            self._escape()
        elif character in QUOTE_CHARACTERS:
            self._quoted(character, character == '"')
        elif self.text.startswith(ANSI_QUOTE_OPENER, self.index):
            # Inside $'...' a backslash escapes the next character, a quote included.
            self.current.append(ANSI_QUOTE_OPENER[0])
            self.index += 1
            self._quoted("'", True)
        elif character == COMMENT_CHARACTER:
            self._comment()
        elif self.text.startswith(HEREDOC_OPERATOR, self.index):
            self._heredoc_operator()
        else:
            self.current.append(character)
            self.index += 1

    def _literal(self, character: str) -> str:
        """Return the stand-in for a literal angle bracket, or the character."""
        return QUOTED_ANGLE_STANDINS.get(character, character) if self.data_angles else character

    def _escape(self) -> None:
        following = self.text[self.index + 1:self.index + 2]
        self.index += 2
        if following == NEWLINE:
            # A backslash before a newline continues the line, as Bash does.
            return
        if following in QUOTED_ANGLE_STANDINS and self.data_angles:
            self.current.append(self._literal(following))
            return
        self.current.append(ESCAPE_CHARACTER + following)

    def _quoted(self, quote: str, escapes: bool) -> None:
        self.current.append(quote)
        self.index += 1
        while self.index < len(self.text):
            character = self.text[self.index]
            self.index += 1
            if character == quote:
                self.current.append(quote)
                return
            if escapes and character == ESCAPE_CHARACTER and self.index < len(self.text):
                self.current.append(character)
                character = self.text[self.index]
                self.index += 1
            self.current.append(self._literal(character))
        # The lexer reports the unterminated quote.

    def _comment(self) -> None:
        previous = self.text[self.index - 1] if self.index else " "
        if previous not in WORD_BREAK_CHARACTERS:
            # The lexer ends a word at `#` and Bash does not.
            self.unquoted_comment = True
            self.current.append(COMMENT_CHARACTER)
            self.index += 1
            return
        self.unquoted_comment = True
        while self.index < len(self.text) and self.text[self.index] != NEWLINE:
            self.current.append(self.text[self.index])
            self.index += 1

    def _heredoc_operator(self) -> None:
        if self.text.startswith(HERE_STRING_OPERATOR, self.index):
            self.current.append(HERE_STRING_OPERATOR)
            self.index += len(HERE_STRING_OPERATOR)
            return
        self.current.append(HEREDOC_OPERATOR)
        self.index += len(HEREDOC_OPERATOR)
        strip_tabs = self.text.startswith(TAB_STRIP_MARKER, self.index)
        if strip_tabs:
            self.current.append(TAB_STRIP_MARKER)
            self.index += 1
        while self.index < len(self.text) and self.text[self.index] in BLANK_CHARACTERS:
            self.current.append(self.text[self.index])
            self.index += 1
        delimiter, quoted = self._delimiter_word()
        if not delimiter:
            self.complete = False
            return
        self.pending.append(Heredoc(delimiter, strip_tabs, quoted))

    def _delimiter_word(self) -> tuple:
        """Read one delimiter word and return (delimiter, quoted)."""
        delimiter = []
        quoted = False
        while self.index < len(self.text) and self.text[self.index] not in DELIMITER_END_CHARACTERS:
            character = self.text[self.index]
            self.current.append(character)
            self.index += 1
            if character in QUOTE_CHARACTERS:
                quoted = True
                end = self.text.find(character, self.index)
                end = len(self.text) if end == -1 else end
                delimiter.append(self.text[self.index:end])
                self.current.append(self.text[self.index:end + 1])
                self.index = end + 1
            elif character == ESCAPE_CHARACTER:
                quoted = True
            else:
                delimiter.append(character)
        return "".join(delimiter), quoted

    def _end_line(self) -> None:
        line = "".join(self.current)
        self.lines.append(line)
        self.current = []
        pending, self.pending = self.pending, []
        if not pending:
            return
        if any(marker in line for marker in NON_HEREDOC_CONTEXTS):
            # The lines after it then parse as commands, and the line itself fails.
            self.complete = False
            return
        if _only_data_readers(line):
            for heredoc in pending:
                self._skip_body(heredoc)

    def _skip_body(self, heredoc: Heredoc) -> None:
        """Consume one heredoc body through its delimiter line or the end of input."""
        while self.index < len(self.text):
            end = self.text.find(NEWLINE, self.index)
            end = len(self.text) if end == -1 else end
            body_line = self.text[self.index:end]
            self.index = end + 1
            candidate = body_line.lstrip("\t") if heredoc.strip_tabs else body_line
            if candidate == heredoc.delimiter:
                return
            if not heredoc.quoted and HEREDOC_EXPANSION_CHARACTERS.intersection(body_line):
                self.complete = False


def _only_data_readers(line: str) -> bool:
    """Return whether every command on a line reads its input only as data.

    Each segment must run a listed data reader with no `xargs` around it.
    `source /dev/stdin` and `awk -f -` run their input, and an unlisted
    program might, so their heredoc body stays a command.
    """
    tokens, parsed = _tokenize_line(line)
    if not parsed:
        return False
    for segment in _split_segments(tokens):
        if any(os.path.basename(token).lower() == STDIN_ARGUMENT_RUNNER for token in segment):
            return False
        executable, _assignments, complete = strip_prefixes(segment)
        if not complete or not executable:
            return False
        if os.path.basename(executable[0]).lower() not in HEREDOC_DATA_READERS:
            return False
    return True


def _restored_token(token: str) -> str:
    """Return one token with its literal angle brackets back in place.

    A token made only of redirection characters keeps its stand-ins. Read
    as text, such a token would pass for a redirection operator.
    """
    restored = token
    for character, standin in QUOTED_ANGLE_STANDINS.items():
        restored = restored.replace(standin, character)
    return token if is_redirection(restored) else restored


def _tokenize_line(line: str, data_angles: bool = False) -> tuple:
    """Return tokens and whether the whole line parsed.

    With `data_angles`, a quoted or escaped angle bracket stays data. Only
    a token that would read as a redirection keeps the stand-in.
    """
    if data_angles:
        lines, _complete = _CommandScanner(line, True).scan()
        line = lines[0] if len(lines) == 1 else line
    tokens, complete = _lexed_tokens(line)
    return ([_restored_token(token) for token in tokens] if data_angles else tokens), complete


def _lexed_tokens(line: str) -> tuple:
    """Return the shlex tokens of one line and whether the whole line parsed."""
    lexer = shlex.shlex(line, posix=True,
                        punctuation_chars=PUNCTUATION_CHARS)
    lexer.whitespace_split = True
    tokens = []
    try:
        for token in lexer:
            tokens.append(token)
    except ValueError:
        return tokens, False
    return tokens, True


def command_segments_and_tokens(command: str, posix: bool = False) -> tuple:
    """Return segments, the token stream, and whether every line parsed.

    The stream joins lines with a newline token, so a caller can walk the
    whole command without tokenizing it a second time. With `posix`, the
    text follows Bash rules: a newline inside quotes stays in its word, a
    quoted angle bracket stays data, and heredoc bodies stay out of both
    lists unless the receiving command runs its input as code. Without it
    every physical line parses alone.
    """
    if not isinstance(command, str) or len(command) > MAX_COMMAND_CHARACTERS:
        return [], [], False
    if posix:
        lines, complete = _CommandScanner(command, True).scan()
    else:
        lines, complete = command.splitlines(), True
    segments = []
    stream = []
    for line in lines:
        tokens, parsed = _lexed_tokens(line)
        if posix:
            tokens = [_restored_token(token) for token in tokens]
        segments.extend(_split_segments(tokens))
        stream.extend(tokens)
        stream.append("\n")
        complete = complete and parsed
    return segments, stream, complete


def command_segments(command: str, posix: bool = False) -> tuple:
    """Return parsed segments and whether every line parsed completely."""
    segments, _stream, complete = command_segments_and_tokens(command, posix)
    return segments, complete


def has_unquoted_comment(command: str) -> bool:
    """Return whether a `#` outside quotes can end a word for the lexer."""
    scanner = _CommandScanner(command, False)
    scanner.scan()
    return scanner.unquoted_comment


def has_quoted_redirects(command: str) -> bool:
    """Detect operator data that tokenization cannot distinguish from redirects."""
    quote = ""
    escaped = False
    for character in command:
        if escaped:
            if character in "<>":
                return True
            escaped = False
        elif character == "\\" and quote != "'":
            escaped = True
        elif quote:
            if character == quote:
                quote = ""
            elif character in "<>":
                return True
        elif character in "\"'":
            quote = character
    return False


def _ambiguous_context(label: str, error: str, cwd: str) -> dict:
    """Return the context a caller blocks on when a command cannot be read."""
    return {
        "label": label,
        "error": error,
        "cwd": os.path.realpath(cwd or "."),
        "settings": [],
    }


def git_write_operation(command: str, resolve_git, cwd: str = "") -> list:
    """Return every effective or ambiguous Git write in `command`."""
    if not isinstance(command, str):
        return []
    contexts = []
    recovered_git = False
    segments, parsed = command_segments(command)
    for segment in segments:
        executable, assignments, complete = strip_prefixes(segment)
        if not complete:
            contexts.append(_ambiguous_context(
                "unresolved env -S command",
                "env -S command text could not be inspected", cwd))
            continue
        if not executable:
            continue
        program = os.path.basename(executable[0]).lower().removesuffix(".exe")
        if program != "git":
            continue
        recovered_git = True
        context = resolve_git(executable[1:], cwd, assignments)
        if context:
            contexts.append(context)
    if not parsed and recovered_git:
        # Only recovered Git syntax supplies evidence of an ambiguous Git write.
        contexts.append(_ambiguous_context(
            "unparseable command",
            "the command could not be parsed, so a git write it names "
            "could not be read", cwd))
    return contexts
