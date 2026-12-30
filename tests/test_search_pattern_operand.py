"""The rg pattern operand gets no path resolution, and path operands must exist.

A pattern names no file, so resolving it as a path judges the wrong thing. On
Windows a regex escape such as `\\bword` resolves to the drive root. Path
operands resolve through links, and a name that matches no file asks: a link
created after the check could otherwise point outside the repository. Glob
characters ask in every token because the parsed tokens carry no quotes.
"""
import unittest

from tests.test_gate_hardening import CAN_SYMLINK
from tests.test_search_operand_links import GateTestBase


@unittest.skipUnless(CAN_SYMLINK, "symlinks need privileges on this platform")
class PatternOperandLinkTest(GateTestBase):
    """A pattern that names an outside link stays a pattern."""

    def setUp(self) -> None:
        super().setUp()
        (self.root / "outlink").symlink_to(self.outside / "secret.txt")

    def test_pattern_naming_link_allowed(self) -> None:
        self.assertEqual(self.decide("rg -n outlink inside.txt"), ("allow", ""))

    def test_regexp_value_is_pattern(self) -> None:
        self.assertEqual(self.decide("rg -e outlink inside.txt"), ("allow", ""))

    def test_path_after_regexp_resolved(self) -> None:
        self.assertEqual(self.decide("rg -e x outlink")[0], "ask")

    def test_dangling_path_link_asks(self) -> None:
        (self.root / "dangling").symlink_to(self.root / "absent.txt")
        self.assertEqual(self.decide("rg -n x dangling")[0], "ask")


class PathOperandExistenceTest(GateTestBase):
    """A path operand that names no file asks."""

    def test_missing_path_operand_asks(self) -> None:
        self.assertEqual(self.decide("rg -n x missing.txt")[0], "ask")

    def test_missing_path_after_regexp_asks(self) -> None:
        self.assertEqual(self.decide("rg -e x missing.txt")[0], "ask")

    def test_missing_path_after_separator_asks(self) -> None:
        self.assertEqual(self.decide("rg -- x missing.txt")[0], "ask")

    def test_files_listing_missing_path_asks(self) -> None:
        self.assertEqual(self.decide("rg --files missing.txt")[0], "ask")

    def test_files_listing_existing_path_allowed(self) -> None:
        self.assertEqual(self.decide("rg --files inside.txt"), ("allow", ""))

    def test_glob_value_not_path(self) -> None:
        self.assertEqual(self.decide("rg -g missing.md x inside.txt"), ("allow", ""))

    def test_pattern_only_search_allowed(self) -> None:
        self.assertEqual(self.decide("rg -n missing-name-pattern"), ("allow", ""))

    def test_pattern_glob_still_asks(self) -> None:
        self.assertEqual(self.decide("rg 'foo.*bar' inside.txt")[0], "ask")


if __name__ == "__main__":
    unittest.main()
