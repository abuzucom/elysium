"""One link resolution decides each rg path operand.

Two lookups of the same name can disagree when a link changes between them.
The search verdict passes a missing-path verdict into the shared resolver.
The checksum reads keep the resolver default, where a missing name is allowed.
"""
import unittest

from tests.test_gate_hardening import CAN_SYMLINK
from tests.test_search_operand_links import GateTestBase


class SharedResolverTest(GateTestBase):
    """The resolver takes the verdict for a missing name."""

    def test_missing_verdict_keyword_asks(self) -> None:
        verdict = self.gate._resolved_path_verdict(str(self.root), "missing.txt",
                                                   missing=self.gate.ASK)
        self.assertEqual(verdict, (self.gate.ASK, None))

    def test_default_missing_verdict_allows(self) -> None:
        verdict = self.gate._resolved_path_verdict(str(self.root), "missing.txt")
        self.assertEqual(verdict, (self.gate.ALLOW, None))

    def test_checksum_missing_name_allowed(self) -> None:
        verdict = self.gate._checksum_path_verdict(str(self.root), "missing.txt")
        self.assertEqual(verdict, self.gate.ALLOW)

    def test_search_missing_path_asks(self) -> None:
        self.assertEqual(self.decide("rg -n x missing.txt")[0], "ask")


@unittest.skipUnless(CAN_SYMLINK, "symlinks need privileges on this platform")
class DanglingLinkResolverTest(GateTestBase):
    """A dangling link resolves to a missing target."""

    def test_dangling_link_missing_verdict(self) -> None:
        (self.root / "dangling").symlink_to(self.root / "absent.txt")
        verdict = self.gate._resolved_path_verdict(str(self.root), "dangling",
                                                   missing=self.gate.ASK)
        self.assertEqual(verdict, (self.gate.ASK, None))
        self.assertEqual(self.decide("rg -n x dangling")[0], "ask")


if __name__ == "__main__":
    unittest.main()
