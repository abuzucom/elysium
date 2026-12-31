#!/usr/bin/env python3
"""Verify that both platforms open join links and may reach the venue."""
import plistlib
import unittest
import xml.etree.ElementTree as ElementTree
from pathlib import Path

APP = Path(__file__).resolve().parent.parent / "app"
INFO_PLIST = APP / "ios/Runner/Info.plist"
MANIFEST = APP / "android/app/src/main/AndroidManifest.xml"
ANDROID = "{http://schemas.android.com/apk/res/android}"


def names(parent: ElementTree.Element, tag: str) -> set[str]:
    """Return the android:name values of all direct children with the tag."""
    return {child.get(f"{ANDROID}name") for child in parent.findall(tag)}


class AppLinkRegistrationTest(unittest.TestCase):
    """The join link contract names the scheme elysium and the action join."""

    def test_ios_opens_join_links(self):
        info = plistlib.loads(INFO_PLIST.read_bytes())
        schemes = [scheme for entry in info["CFBundleURLTypes"] for scheme in entry["CFBundleURLSchemes"]]
        self.assertEqual(schemes, ["elysium"])

    def test_ios_explains_local_network(self):
        info = plistlib.loads(INFO_PLIST.read_bytes())
        self.assertIn("audio system of the venue", info["NSLocalNetworkUsageDescription"])

    def test_android_opens_join_links(self):
        root = ElementTree.parse(MANIFEST).getroot()
        filters = [entry for entry in root.iter("intent-filter") if entry.find("data") is not None]
        self.assertEqual(len(filters), 1)
        data = filters[0].findall("data")
        self.assertEqual([entry.attrib for entry in data], [{f"{ANDROID}scheme": "elysium", f"{ANDROID}host": "join"}])
        self.assertEqual(names(filters[0], "action"), {"android.intent.action.VIEW"})
        self.assertEqual(
            names(filters[0], "category"),
            {"android.intent.category.DEFAULT", "android.intent.category.BROWSABLE"},
        )

    def test_android_release_uses_network(self):
        root = ElementTree.parse(MANIFEST).getroot()
        self.assertIn("android.permission.INTERNET", names(root, "uses-permission"))


if __name__ == "__main__":
    unittest.main()
