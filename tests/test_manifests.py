"""Tests for the Gemini CLI and Antigravity manifests: they start the same server, carry the plugin's version, and
plugin_check flags one that drifts. Run: `python -m unittest tests/test_manifests.py`."""
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from proofmark_mcp import tools as t  # noqa: E402


def load(rel: str) -> dict:
    return json.loads((ROOT / rel).read_text(encoding="utf-8"))


class ManifestTests(unittest.TestCase):
    def test_gemini_extension_starts_the_server(self):
        g = load("gemini-extension.json")
        self.assertEqual(g["name"], "proofmark")
        server = g["mcpServers"]["proofmark"]
        self.assertEqual(server["command"], "uv")
        self.assertEqual(server["args"], ["run", "--project", "${extensionPath}", "proofmark-mcp", "--stdio", "main"])
        self.assertEqual(g["contextFileName"], "gemini/proofmark.md")
        ctx = (ROOT / g["contextFileName"]).read_text(encoding="utf-8")
        self.assertIn("`gates` skill", ctx)
        self.assertNotIn("proofmark:gates", ctx)

    def test_antigravity_plugin_manifest(self):
        m = load(".antigravity-plugin/plugin.json")
        self.assertEqual(m["name"], "proofmark")
        self.assertEqual(m["displayName"], "proofmark")

    def test_antigravity_mcp_config_starts_the_server(self):
        server = load("mcp_config.json")["mcpServers"]["proofmark"]
        self.assertEqual(server["command"], "uv")
        self.assertEqual(server["args"], ["run", "--project", "${PLUGIN_ROOT}", "proofmark-mcp", "--stdio", "main"])

    def test_plugin_check_flags_a_malformed_mcp_config(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            for rel in (".claude-plugin", ".antigravity-plugin"):
                shutil.copytree(ROOT / rel, root / rel)
            shutil.copy(ROOT / "gemini-extension.json", root)
            (root / "mcp_config.json").write_text("{not json", encoding="utf-8")
            with mock.patch.object(t, "PLUGIN_ROOT", root):
                r = t.plugin_check(validate=False)
        self.assertFalse(r["ok"])
        self.assertTrue(any(p.startswith("manifest unreadable") for p in r["problems"]), r["problems"])

    def test_every_manifest_has_the_plugin_version(self):
        version = load(".claude-plugin/plugin.json")["version"]
        self.assertEqual(load("gemini-extension.json")["version"], version)
        self.assertEqual(load(".antigravity-plugin/plugin.json")["version"], version)

    def test_plugin_check_flags_a_manifest_version_mismatch(self):
        m = t.manifests()
        m["gemini"] = dict(m["gemini"], version="0.0.1")
        with mock.patch.object(t, "manifests", return_value=m):
            problems = t.plugin_check(validate=False)["problems"]
        self.assertTrue(any("gemini-extension.json" in p for p in problems), problems)


if __name__ == "__main__":
    unittest.main()
