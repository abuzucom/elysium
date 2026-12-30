#!/usr/bin/env python3
"""Trusted workflows match a pinned blob and keep their job names reserved."""
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import check_compliance_tree

GATE_PATH = ".github/workflows/gate-integrity.yml"
OTHER_PATH = ".github/workflows/other.yml"
JOB = "protected-gate-changes"
GATE = f"""\
name: Gate Integrity
"on":
  pull_request_target:
    types: [opened, synchronize]
permissions:
  contents: read
jobs:
  {JOB}:
    runs-on: ubuntu-latest
    steps:
      - run: echo base
"""
SINGLE_CHANGES = (
    ("contents: read", "contents: write"),
    ("pull_request_target:", "pull_request:"),
    ("echo base", "true"),
    (JOB + ":", "renamed-job:"),
    ("ubuntu-latest", "self-hosted"),
)
MISSING_JOB = f"{GATE_PATH}: trusted workflow publishes no job named {JOB}"
SECOND_JOB = "immutable-compliance"
GIT_IDENTITY = ("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid")


def digest_text(text: str) -> str:
    """Return the SHA-256 hex digest of UTF-8 text."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def load_manifest(section: object) -> object:
    """Parse a manifest that holds one trusted_workflows value."""
    document = {"version": 1, "trusted_workflows": section}
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        (root / check_compliance_tree.EXEMPTIONS_FILE).write_text(
            json.dumps(document), encoding="ascii")
        return check_compliance_tree.load_exemptions(root)


def trust_gate(*contents: str) -> object:
    """Return exemptions that pin the gate workflow to the given contents."""
    pins = [digest_text(text) for text in contents]
    return load_manifest({GATE_PATH: {"sha256": pins, "jobs": [JOB]}})


def job_workflow(job_id: str, name: str | None = None) -> str:
    """Return a workflow with one job and an optional display name."""
    label = f"    name: {json.dumps(name)}\n" if name is not None else ""
    return ('name: other\n"on":\n  pull_request:\njobs:\n'
            f"  {job_id}:\n{label}    runs-on: ubuntu-latest\n    steps:\n      - run: echo x\n")


class TrustedTreeTest(unittest.TestCase):
    """The tree scan compares each trusted workflow with its pins."""

    checkers = check_compliance_tree._load_checkers()

    def scan(self, files: dict, exemptions: object, link: str = "") -> list[str]:
        """Commit files and return the violations of the real tree scan."""
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory) / "repo"
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            for relative, text in files.items():
                path = repo / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(text.encode("utf-8"))
            if link:
                (repo / link).parent.mkdir(parents=True, exist_ok=True)
                (repo / link).symlink_to("other.yml")
            subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
            subprocess.run(["git", "-C", str(repo), *GIT_IDENTITY, "commit", "-q", "-m", "x"],
                           check=True)
            head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                                  check=True, capture_output=True, text=True).stdout.strip()
            return check_compliance_tree._scan_tree(repo, head, self.checkers, None, exemptions)

    def test_pinned_workflow_passes(self) -> None:
        self.assertEqual(self.scan({GATE_PATH: GATE}, trust_gate(GATE)), [])

    def test_second_pin_passes(self) -> None:
        self.assertEqual(self.scan({GATE_PATH: GATE}, trust_gate("previous\n", GATE)), [])

    def test_each_change_fails(self) -> None:
        for old, new in SINGLE_CHANGES:
            with self.subTest(change=new):
                self.assertEqual(GATE.count(old), 1)
                expected = [f"{GATE_PATH}: trusted workflow does not match a manifest sha256"]
                if new == "renamed-job:":
                    expected.append(MISSING_JOB)
                self.assertCountEqual(
                    self.scan({GATE_PATH: GATE.replace(old, new)}, trust_gate(GATE)), expected)

    def test_absent_workflow_fails(self) -> None:
        self.assertEqual(self.scan({OTHER_PATH: job_workflow("build")}, trust_gate(GATE)),
                         [f"{GATE_PATH}: trusted workflow is absent from the tree"])

    @unittest.skipIf(sys.platform == "win32", "symlink creation needs a Windows privilege")
    def test_symlink_counts_as_absent(self) -> None:
        self.assertIn(f"{GATE_PATH}: trusted workflow is absent from the tree",
                      self.scan({OTHER_PATH: job_workflow("build")}, trust_gate(GATE), GATE_PATH))

    def test_unlisted_target_trigger_fails(self) -> None:
        violations = self.scan({GATE_PATH: GATE}, load_manifest({}))
        self.assertTrue(violations)
        for violation in violations:
            self.assertIn(f"{GATE_PATH}: pull_request_target ", violation)


class ReservedJobNameTest(unittest.TestCase):
    """No other workflow can publish a check under a trusted job name."""

    checkers = check_compliance_tree._load_checkers()
    message = f"{OTHER_PATH}: job uses the reserved trusted job name {JOB}"
    expression_message = (
        f"{OTHER_PATH}: a job name expression can render as the reserved trusted job name "
        f"{JOB}. Fix: use a literal job name")

    def check(self, text: str, path: str = OTHER_PATH, exemptions: object = None) -> list[str]:
        """Return workflow violations, by default under a manifest that trusts the gate."""
        return check_compliance_tree._workflow_violations(
            text, path, self.checkers["check_persist_credentials"],
            exemptions or trust_gate(GATE))

    def test_reserved_names_fail(self) -> None:
        for text in (job_workflow(JOB), job_workflow(JOB.upper()), job_workflow("x", JOB),
                     job_workflow("x", f" {JOB} "), job_workflow(JOB, "harmless")):
            with self.subTest(text=text):
                self.assertEqual(self.check(text), [self.message])

    def test_expression_names_fail(self) -> None:
        for name in ("${{ matrix.name }}", "protected-${{ matrix.name }}",
                     "${{ matrix.a }}-gate-${{ matrix.b }}", "protected${{ '-' }}gate-changes",
                     "${{ '' }} protected-gate-changes", "protected-gate-changes${{ matrix.a }}"):
            with self.subTest(name=name):
                self.assertEqual(self.check(job_workflow("x", name)), [self.expression_message])

    def test_quoted_close_fails(self) -> None:
        # A `}}` inside a quoted string does not end the expression.
        for name in ("${{ 'x}}y' && 'protected-gate-changes' }}",
                     "protected-${{ 'it''s }}' && 'gate' }}-changes",
                     "${{ 'a}}b' && 'protected' }}-gate-${{ 'c}}d' && 'changes' }}",
                     "protected-${{ 'never closed }}"):
            with self.subTest(name=name):
                self.assertEqual(self.check(job_workflow("x", name)), [self.expression_message])

    def test_quoted_text_outside_passes(self) -> None:
        for name in ("tests ${{ matrix.os == 'a}}b' }} on 'main'", "it's ${{ matrix.os }} here"):
            with self.subTest(name=name):
                self.assertEqual(self.check(job_workflow("x", name)), [])

    def test_other_names_pass(self) -> None:
        for text in (job_workflow("build"), job_workflow("x", "tests ${{ matrix.os }}"),
                     job_workflow("x", "protected-gate-changes-${{ matrix.os }}")):
            with self.subTest(text=text):
                self.assertEqual(self.check(text), [])

    def test_near_names_pass(self) -> None:
        for name in ("protected-gate", "gate-changes", f"my-{JOB}-job", "",
                     # The literals sit out of order, overlap, or exceed the name.
                     "changes-${{ matrix.x }}-protected",
                     "protected-gate-${{ matrix.x }}gate-changes",
                     "${{ matrix.a }}changes${{ matrix.b }}gate${{ matrix.c }}",
                     f"{JOB}-extra-${{{{ matrix.x }}}}"):
            with self.subTest(name=name):
                self.assertEqual(self.check(job_workflow("x", name)), [])

    def test_malformed_jobs_are_ignored(self) -> None:
        for text in ('name: x\n"on": push\n', 'name: x\n"on": push\njobs: [a]\n',
                     'name: x\n"on": push\njobs:\n  build: text\n'):
            with self.subTest(text=text):
                self.assertEqual(self.check(text), [])

    def test_trusted_path_keeps_name(self) -> None:
        self.assertEqual(self.check(GATE, GATE_PATH), [])

    def test_trusted_workflows_stay_separate(self) -> None:
        # One trusted workflow cannot publish under the name of another.
        second = job_workflow(SECOND_JOB)
        exemptions = load_manifest({
            GATE_PATH: {"sha256": [digest_text(GATE)], "jobs": [JOB]},
            OTHER_PATH: {"sha256": [digest_text(second)], "jobs": [SECOND_JOB]}})
        self.assertEqual(self.check(second, OTHER_PATH, exemptions), [])
        self.assertEqual(self.check(GATE, GATE_PATH, exemptions), [])
        self.assertCountEqual(
            self.check(job_workflow(JOB), OTHER_PATH, exemptions),
            [self.message, f"{OTHER_PATH}: trusted workflow publishes no job named {SECOND_JOB}"])

    def test_trusted_job_must_exist(self) -> None:
        # GitHub names the check after the display name when a job has one.
        for text in (GATE.replace(JOB, "renamed-job"), 'name: x\n"on": push\n',
                     job_workflow(JOB, "display")):
            with self.subTest(text=text):
                self.assertEqual(self.check(text, GATE_PATH), [MISSING_JOB])


class TrustedManifestTest(unittest.TestCase):
    """A malformed trusted entry fails the load."""

    def test_malformed_entries_rejected(self) -> None:
        pin = "0" * 64
        entries = (
            [], {OTHER_PATH: None}, {OTHER_PATH: {"sha256": [pin]}},
            {OTHER_PATH: {"sha256": [], "jobs": [JOB]}},
            {OTHER_PATH: {"sha256": [pin] * 3, "jobs": [JOB]}},
            {OTHER_PATH: {"sha256": pin, "jobs": [JOB]}},
            {OTHER_PATH: {"sha256": ["abc"], "jobs": [JOB]}},
            {OTHER_PATH: {"sha256": [pin], "jobs": []}},
            {OTHER_PATH: {"sha256": [pin], "jobs": ["${{ x }}"]}},
            {"scripts/x.yml": {"sha256": [pin], "jobs": [JOB]}},
            {OTHER_PATH: {"sha256": [1], "jobs": [JOB]}},
            {OTHER_PATH: {"sha256": [pin], "jobs": [1]}},
        )
        for section in entries:
            with self.subTest(section=section), self.assertRaises(RuntimeError):
                load_manifest(section)

    def test_repeated_values_rejected(self) -> None:
        pin = "0" * 64
        for entry, reason in (({"sha256": [pin, pin], "jobs": [JOB]}, "repeats a sha256 pin"),
                              ({"sha256": [pin], "jobs": [JOB, JOB.upper()]},
                               "repeats a job name")):
            with self.subTest(reason=reason), self.assertRaisesRegex(RuntimeError, reason):
                load_manifest({OTHER_PATH: entry})

    def test_path_in_both_sections_rejected(self) -> None:
        pin = "0" * 64
        reviewed = {GATE_PATH: check_compliance_tree.ReviewedWorkflow(frozenset(), frozenset())}
        with self.assertRaisesRegex(RuntimeError, "two manifest sections"):
            check_compliance_tree._parse_trusted_workflows(
                {GATE_PATH: {"sha256": [pin], "jobs": [JOB]}}, reviewed)


class RepositoryManifestTest(unittest.TestCase):
    """The repository manifest covers both workflows that judge a pull request."""

    root = Path(__file__).resolve().parent.parent
    checkers = check_compliance_tree._load_checkers()

    def test_template_accepts_compliance_workflow(self) -> None:
        # Without a pin, the structural template still judges the real file.
        text = (self.root / ".github/workflows/immutable-conflict-check.yml").read_text(
            encoding="utf-8")
        self.assertEqual(check_compliance_tree._workflow_violations(
            text, OTHER_PATH, self.checkers["check_persist_credentials"], load_manifest({})), [])

    def test_trusted_workflows_match_pins(self) -> None:
        exemptions = check_compliance_tree.load_exemptions(self.root)
        trusted = exemptions.trusted_workflows
        jobs = {name for entry in trusted.values() for name in entry.jobs}
        self.assertEqual(jobs, {JOB, SECOND_JOB})
        for path, entry in trusted.items():
            with self.subTest(path=path):
                # The pins cover the LF blob. A Windows checkout can hold CRLF.
                content = (self.root / path).read_bytes().replace(b"\r\n", b"\n")
                self.assertIn(hashlib.sha256(content).hexdigest(), entry.digests)
                self.assertEqual(check_compliance_tree._workflow_violations(
                    content.decode("utf-8"), path,
                    self.checkers["check_persist_credentials"], exemptions), [])


if __name__ == "__main__":
    unittest.main()
