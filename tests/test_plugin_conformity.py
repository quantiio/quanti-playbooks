"""The Claude plugin directory checks that block a submission, run on every plugin.

Source: claude.com/docs/plugins/pre-submission-checklist. A plugin that fails here would be
refused or held by the directory: fix the plugin, not the test.
"""

import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PLUGINS = sorted(p for p in (ROOT / "plugins").iterdir() if p.is_dir())
NAME = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$")
MAX_TEXT_BYTES = 256 * 1024
MEDIA = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".woff", ".woff2", ".ttf", ".otf"}
FORBIDDEN_FILES = {".DS_Store", "Thumbs.db"}


def files_of(plugin):
    return [f for f in plugin.rglob("*") if "__pycache__" not in f.parts]


def readme_words(text):
    return len(re.sub(r"```.*?```", "", text, flags=re.S).split())


class PluginConformity(unittest.TestCase):
    def test_manifest(self):
        for plugin in PLUGINS:
            with self.subTest(plugin=plugin.name):
                manifest = json.loads((plugin / ".claude-plugin" / "plugin.json").read_text())
                self.assertEqual(manifest.get("name"), plugin.name, "name = folder name")
                self.assertRegex(manifest["name"], NAME)
                for key in ("version", "description", "author", "license"):
                    self.assertTrue(manifest.get(key), f"plugin.json has no {key}")

    def test_readme(self):
        for plugin in PLUGINS:
            with self.subTest(plugin=plugin.name):
                readme = plugin / "README.md"
                self.assertTrue(readme.exists(), "README.md is required")
                self.assertGreaterEqual(readme_words(readme.read_text()), 40)

    def test_mcp_servers_are_remote_https(self):
        for plugin in PLUGINS:
            with self.subTest(plugin=plugin.name):
                servers = json.loads((plugin / ".mcp.json").read_text())["mcpServers"]
                for name, server in servers.items():
                    self.assertIn(server.get("type"), {"http", "sse", "ws"}, name)
                    self.assertRegex(server.get("url", ""), r"^(https|wss)://", name)
                    self.assertNotIn("headers", server, f"{name}: no secret in .mcp.json")

    def test_files(self):
        for plugin in PLUGINS:
            for f in files_of(plugin):
                with self.subTest(file=str(f.relative_to(ROOT))):
                    self.assertFalse(f.is_symlink(), "no symbolic link")
                    self.assertNotIn(f.name, FORBIDDEN_FILES)
                    if f.is_file() and f.suffix.lower() not in MEDIA:
                        self.assertLessEqual(f.stat().st_size, MAX_TEXT_BYTES, "256 KiB at most")

    def test_guide_version_follows_the_plugin(self):
        # get_guide_progress compares the guide_version recorded by a conversation with the
        # plugin's latest version: a guide_version left behind announces a false update.
        for plugin in PLUGINS:
            version = json.loads((plugin / ".claude-plugin" / "plugin.json").read_text())["version"]
            for skill in plugin.glob("skills/*/SKILL.md"):
                found = re.findall(r"`guide_version` = `([^`]+)`", skill.read_text())
                with self.subTest(skill=str(skill.relative_to(ROOT))):
                    for v in found:
                        self.assertEqual(v, version, "raise guide_version with plugin.json version")

    def test_listed_in_the_marketplace(self):
        listed = {p["name"] for p in json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text())["plugins"]}
        self.assertEqual(listed, {p.name for p in PLUGINS})


if __name__ == "__main__":
    unittest.main()
