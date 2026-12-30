#!/usr/bin/env python3
"""The command gate allows strict read-only program forms in a POSIX shell."""
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.test_command_execution_gate import _load_gate_module
from tests.test_enforce_branch_name import REPO_ROOT
from tests.test_gate_hardening import _can_symlink, _write_programs

PROJECT_DIR = str(REPO_ROOT)
POSIX_TOOL = "Bash"
NON_POSIX_TOOLS = ("CMD", "PowerShell", "")

ALLOWED_COMMANDS = (
    "date",
    "date -u",
    "date --utc",
    "date -u +%F",
    "date +%Y-%m-%d",
    "stat README.md",
    "stat -L README.md",
    "stat -c %n README.md",
    "stat --format %s README.md hooks",
    "grep -n stat README.md",
    "grep -e stat -i README.md CHANGELOG.md",
    "grep --regexp stat --line-number README.md",
    "egrep -l stat README.md",
    "fgrep -F stat README.md",
    "grep -- -n README.md",
    "file README.md",
    "nl README.md",
    "od README.md",
    "hexdump README.md",
    "strings README.md",
    "readlink README.md",
    "realpath README.md hooks",
    "basename hooks/_gate_core.py",
    "basename hooks/_gate_core.py .py",
    "dirname /etc/hosts",
    "diff -rq hooks scripts",
    "diff -N README.md CHANGELOG.md",
    "diff -uN README.md CHANGELOG.md",
    "diff --new-file -u README.md CHANGELOG.md",
    "diff -rq --exclude=__pycache__ hooks scripts",
    "diff -r -x __pycache__ hooks scripts",
    "diff -u README.md CHANGELOG.md; sha256sum README.md",
    "date -u; stat README.md",
    "date -u && stat README.md",
)
CONSENT_COMMANDS = (
    "stat /etc/hosts",
    "grep -n root /etc/hosts",
    "file ../outside",
    "nl ~/notes.txt",
    "realpath /etc/hosts",
    "grep -e todo hooks/*.py",
    "grep -e todo* README.md",
    "file hooks/*.py",
    "basename hooks/*.py",
    "od hooks/[a-z]*.py",
)
UNMATCHED_COMMANDS = (
    "date -s 2020-01-01",
    "date --set=2020-01-01",
    "date --set 2020-01-01",
    "date --se=2020-01-01",
    "date -us",
    "date -f README.md",
    "date --file=README.md",
    "date 0101000020",
    "date -u +%F +%Y",
    "date -d tomorrow",
    "stat --printf=%n README.md",
    "stat -c",
    "stat -c %n",
    "stat -Lc %n README.md",
    "grep -r todo .",
    "grep -R todo .",
    "grep -nr todo README.md",
    "grep -f README.md CHANGELOG.md",
    "grep --include=x todo README.md",
    "grep todo",
    "grep -e todo",
    "grep -n README.md -e",
    "grep -n todo hooks",
    "rgrep todo .",
    "file -C -m magic",
    "file -m README.md CHANGELOG.md",
    "file -z README.md",
    "file -f README.md",
    "file -",
    "hexdump -f README.md CHANGELOG.md",
    "strings -T x README.md",
    "readlink -f README.md",
    "nl",
    "basename",
    "basename -a hooks scripts",
    "diff -rql hooks scripts",
    "diff -l README.md CHANGELOG.md",
    "diff --paginate README.md CHANGELOG.md",
    "diff --out README.md CHANGELOG.md",
    "diff --from-file=README.md CHANGELOG.md hooks",
    "diff -X README.md hooks scripts",
    "diff --exclude-from=README.md hooks scripts",
    "diff --exclude=*.pyc hooks scripts",
    "diff -x hooks scripts",
    "diff -u README.md CHANGELOG.md;",
    "sha256sum README.md; rm -rf build",
    "date;; date",
)
SHELL_SPECIFIC_COMMANDS = (
    "date -u",
    "stat README.md",
    "grep -n stat README.md",
    "diff -rq hooks scripts",
    "sha256sum README.md; md5sum README.md",
)
# Windows resolves the planted launcher through PATHEXT, so the launcher name varies.
PLANTED_DATE_NOTE = ("PATH resolves date to `{launcher}` inside the repository "
                     "(untrusted repository code).")


class ReadProgramModuleTest(unittest.TestCase):
    """Classify read-only program forms through the gate module."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.gate = _load_gate_module()

    def decide(self, command: str, project_dir: str = PROJECT_DIR,
               tool_name: str = POSIX_TOOL) -> tuple:
        """Return the untrusted gate decision for one command."""
        with patch.object(self.gate, "_trusted_project", return_value=False):
            return self.gate.workflow_decision(command, project_dir, tool_name=tool_name)

    def test_read_forms_allowed(self) -> None:
        for command in ALLOWED_COMMANDS:
            with self.subTest(command=command):
                self.assertEqual(self.decide(command), ("allow", ""))

    def test_read_forms_read_only(self) -> None:
        for command in ALLOWED_COMMANDS:
            with self.subTest(command=command):
                self.assertIs(self.gate.read_only_workflow(
                    command, PROJECT_DIR, tool_name=POSIX_TOOL), True)

    def test_outside_or_glob_operands_ask(self) -> None:
        for command in CONSENT_COMMANDS:
            with self.subTest(command=command):
                self.assertEqual(self.decide(command), ("ask", self.gate.WORKFLOW_CONSENT))

    def test_write_and_exec_forms_unmatched(self) -> None:
        for command in UNMATCHED_COMMANDS:
            with self.subTest(command=command):
                self.assertEqual(self.decide(command), ("", ""))

    def test_non_posix_shells_unmatched(self) -> None:
        for tool_name in ("CMD", ""):
            for command in SHELL_SPECIFIC_COMMANDS:
                with self.subTest(tool_name=tool_name, command=command):
                    self.assertEqual(self.decide(command, tool_name=tool_name), ("", ""))

    def test_powershell_gets_semicolon_lists(self) -> None:
        for command in SHELL_SPECIFIC_COMMANDS[:-1]:
            with self.subTest(command=command):
                self.assertEqual(self.decide(command, tool_name="PowerShell"), ("", ""))
        listed = self.decide(SHELL_SPECIFIC_COMMANDS[-1], tool_name="PowerShell")
        self.assertEqual(listed, ("allow", ""))

    def test_bash_semicolon_list_allowed(self) -> None:
        self.assertEqual(self.decide(SHELL_SPECIFIC_COMMANDS[-1]), ("allow", ""))

    def test_legacy_diff_forms_unchanged(self) -> None:
        for tool_name in NON_POSIX_TOOLS:
            with self.subTest(tool_name=tool_name):
                decision = self.decide("diff -u README.md CHANGELOG.md", tool_name=tool_name)
                self.assertEqual(decision, ("allow", ""))

    def test_repository_date_needs_consent(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            planted = root / "bin"
            _write_programs(planted, ("date",))
            path_value = os.pathsep.join((str(planted), os.environ.get("PATH", "")))
            with patch.dict(os.environ, {"PATH": path_value}):
                launcher = os.path.relpath(shutil.which("date"), root)
                decision = self.decide("date -u", str(root))
        self.assertEqual(Path(launcher).parent, Path("bin"))
        note = PLANTED_DATE_NOTE.format(launcher=launcher)
        self.assertEqual(decision, ("ask", f"{self.gate.WORKFLOW_CONSENT}. {note}"))

    @unittest.skipUnless(_can_symlink(), "symlinks unavailable")
    def test_outside_symlink_operand_asks(self) -> None:
        with tempfile.TemporaryDirectory() as outside, tempfile.TemporaryDirectory() as project:
            target = Path(outside) / "secret.txt"
            target.write_text("x", encoding="utf-8")
            (Path(project) / "link").symlink_to(target)
            for command in ("stat link", "grep -e x link", "nl link"):
                with self.subTest(command=command):
                    decision = self.decide(command, str(Path(project).resolve()))
                    self.assertEqual(decision, ("ask", self.gate.WORKFLOW_CONSENT))


if __name__ == "__main__":
    unittest.main()
