#!/usr/bin/env python3
"""A pi mcp proxy call whose names hold the MCP separator denies."""
import unittest

try:
    from tests.test_pi_command_ask_reason import load_adapter
except ImportError:
    from test_pi_command_ask_reason import load_adapter


class ProxySeparatorTest(unittest.TestCase):
    """A `__` inside a server or tool name would split differently in the gate."""

    @classmethod
    def setUpClass(cls):
        cls.adapter = load_adapter()

    def test_separator_names_rejected(self):
        for server, action in (("git__hub", "get_me"), ("github", "get__me")):
            with self.subTest(server=server, action=action):
                arguments = {"server": server, "tool": action, "args": {}}
                self.assertIsNone(self.adapter.proxy_target(arguments))
                self.assertIsNone(self.adapter.gate_plan(self.adapter.MCP_PROXY_TOOL,
                                                         arguments))

    def test_missing_args_empty_input(self):
        target = self.adapter.proxy_target({"server": "github", "tool": "get_me"})
        self.assertEqual(target, ("mcp__github__get_me", {}))


if __name__ == "__main__":
    unittest.main()
