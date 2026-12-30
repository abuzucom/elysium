"""Exercise the checked merge resolution guards against a real repository."""

import importlib
from unittest import TestCase, mock

import test_merge_checked as base


class MergeResolutionGuardTest(TestCase):
    """Reject ambiguous conflicts and resolution files outside the session scratch directory."""

    @classmethod
    def setUpClass(cls) -> None:
        base.MergeCheckedTest.setUpClass()
        cls.addClassCleanup(base.MergeCheckedTest.tearDownClass)

    def setUp(self) -> None:
        self.fixture = base.MergeCheckedTest()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()

    def test_manifest_entry_conflict_refuses_merge(self) -> None:
        fixture = self.fixture
        path = "new-gate.txt"
        base.commit_file(fixture.root, path, "base\n")
        base.commit_file(fixture.root, "shared-files.json", '{"shared":{"new-gate.txt":"digest"}}\n')
        target = base.branch_with(fixture.root, "feat/manifest-entry", path, "target\n")
        head = base.commit_file(fixture.root, path, "head\n")
        code, message = fixture.merge(target)
        self.assertEqual(code, base.FAILURE_EXIT_CODE)
        self.assertIn("critical gate files", message)
        self.assertIn(path, message)
        self.assertEqual(fixture.branch_tip(), head)

    def test_conflict_path_disagreement_refuses_merge(self) -> None:
        fixture = self.fixture
        core = fixture.script._load_gate_core()
        target = fixture.ids["notes"]
        with mock.patch.object(core, "preview_merge_conflicts", return_value=(["other.txt"], "")):
            code, message = fixture.merge(target)
        self.assertEqual(code, base.FAILURE_EXIT_CODE)
        self.assertIn("conflicting paths differ", message)
        fixture.assert_untouched()

    def test_resolution_outside_scratch_refuses_merge(self) -> None:
        fixture = self.fixture
        resolution = fixture.root / "resolution.patch"
        resolution.write_bytes(b"patch")
        code, message = fixture.merge(fixture.ids["notes"], resolution_file=resolution)
        self.assertEqual(code, base.FAILURE_EXIT_CODE)
        self.assertIn("resolution file must be a regular file below .scratch/", message)
        fixture.assert_untouched()

    def test_wrong_resolution_tree_refuses_merge(self) -> None:
        fixture = self.fixture
        target = fixture.ids["notes"]
        patch = fixture.write_resolution(target, "notes.txt", "resolved\n")
        _header, _separator, body = patch.read_bytes().partition(b"\n")
        patch.write_bytes(f"Resolution-Tree: {target}\n".encode("ascii") + body)
        code, message = fixture.merge(target, resolution_file=patch)
        self.assertEqual(code, base.FAILURE_EXIT_CODE)
        self.assertIn("Resolution-Tree", message)
        fixture.assert_untouched()

    def test_quoted_conflict_path_matches_candidate(self) -> None:
        fixture = self.fixture
        path = "caf\N{LATIN SMALL LETTER E WITH ACUTE} notes.txt"
        base.commit_file(fixture.root, path, "base\n")
        target = base.branch_with(fixture.root, "feat/quoted-conflict", path, "target\n")
        head = base.commit_file(fixture.root, path, "head\n")
        code, message = fixture.merge(target)
        self.assertEqual(code, base.FAILURE_EXIT_CODE)
        self.assertIn("--resolution-file", message)
        self.assertEqual(fixture.branch_tip(), head)

    def test_resolution_consent_requires_exact_form(self) -> None:
        self.fixture.script._load_gate_core()
        gate = importlib.import_module("_command_execution_gate")
        target = self.fixture.ids["notes"]
        message = ("--message-file", ".scratch/message.txt")
        resolution = ("--resolution-file", ".scratch/resolution.patch")
        check = gate._script_verdict
        script = "scripts/merge_checked.py"
        self.assertEqual(check(script, (target, *message, *resolution)), ("consent-write", ""))
        self.assertEqual(check(script, (target, *resolution, *message)), ("", ""))
        self.assertEqual(check(script, (target, *message, *resolution, *resolution)), ("", ""))
        self.assertEqual(check(script, (target, *message, *resolution, "--extra")), ("", ""))

    def test_literal_tilde_path_stays_ordinary(self) -> None:
        fixture = self.fixture
        path = f"shared-files.json~{fixture.ids['base']}"
        base.commit_file(fixture.root, path, "base\n")
        target = base.branch_with(fixture.root, "feat/literal-tilde", path, "target\n")
        head = base.commit_file(fixture.root, path, "head\n")
        code, message = fixture.merge(target)
        self.assertEqual(code, base.FAILURE_EXIT_CODE)
        self.assertIn("--resolution-file", message)
        self.assertEqual(fixture.branch_tip(), head)

    def test_mixed_case_gate_conflict_refuses(self) -> None:
        fixture = self.fixture
        path = "Policy-Digests.json"
        base.commit_file(fixture.root, path, "{}\n")
        target = base.branch_with(fixture.root, "feat/case-variant", path, '{"side": 1}\n')
        head = base.commit_file(fixture.root, path, '{"side": 2}\n')
        code, message = fixture.merge(target)
        self.assertEqual(code, base.FAILURE_EXIT_CODE)
        self.assertIn("critical gate files", message)
        self.assertIn(path, message)
        self.assertEqual(fixture.branch_tip(), head)

    def test_partial_resolution_names_missing_paths(self) -> None:
        fixture = self.fixture
        root = fixture.root
        base.commit_file(root, "extra.txt", "base\n")
        base.run_git(root, "switch", "-c", "feat/two-conflicts")
        base.commit_file(root, "notes.txt", "target\n")
        target = base.commit_file(root, "extra.txt", "target\n")
        base.run_git(root, "switch", base.BASE_BRANCH)
        base.commit_file(root, "notes.txt", "head\n")
        head = base.commit_file(root, "extra.txt", "head\n")
        patch = fixture.write_resolution(target, "notes.txt", "resolved\n")
        code, message = fixture.merge(target, resolution_file=patch)
        self.assertEqual(code, base.FAILURE_EXIT_CODE)
        self.assertIn("Missing paths: 'extra.txt'", message)
        self.assertEqual(fixture.branch_tip(), head)

    def test_relocated_gate_file_refuses_merge(self) -> None:
        fixture = self.fixture
        path = "new-gate.txt"
        base.commit_file(fixture.root, path, "base\n")
        base.commit_file(fixture.root, "shared-files.json", '{"shared":{"new-gate.txt":"digest"}}\n')
        target = base.branch_with(fixture.root, "feat/relocated-gate", path, "target\n")
        base.run_git(fixture.root, "rm", "--", path)
        (fixture.root / path).mkdir()
        head = base.commit_file(fixture.root, f"{path}/child.txt", "head\n")
        code, message = fixture.merge(target)
        self.assertEqual(code, base.FAILURE_EXIT_CODE)
        self.assertIn("critical gate files", message)
        self.assertIn(f"{path}~", message)
        self.assertEqual(fixture.branch_tip(), head)
