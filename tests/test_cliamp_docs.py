#!/usr/bin/env python3
"""Contract checks for the cliamp v3 pages and the indexes that point at them.

Protects: a missing index link, an em dash in the cliamp pages, accidental
re-introduction of dead v2 defaults or YouTube sign-in config, and a contract
that drops the reviewed cliamp versions, login-free yt-dlp guidance, or
LibriVox counts.

Run from the repo root:

    python3 -I -m unittest discover -s tests -p 'test_cliamp*.py' -v
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

CLIAMP_PAGES = (
    ROOT / "cliamp" / "README.md",
    ROOT / "docs" / "cliamp.md",
    ROOT / "docs" / "decisions" / "cliamp-provider-defaults.md",
)

INDEXES = (
    ROOT / "AGENTS.md",
    ROOT / "README.md",
    ROOT / "docs" / "README.md",
)


def _links(text: str, source: Path) -> list[Path]:
    found = []
    for match in re.finditer(r"\[[^\]]+\]\(([^)]+)\)", text):
        link = match.group(1).split("#", 1)[0].strip()
        if not link or "://" in link or link.startswith("mailto:"):
            continue
        found.append((source.parent / link).resolve())
    return found


class CliampDocsTests(unittest.TestCase):
    def test_cliamp_pages_have_no_dash_separators(self):
        for path in CLIAMP_PAGES:
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("\u2014", text, path.name)
            self.assertNotIn("\u2013", text, path.name)
            self.assertNotIn(" -- ", text, path.name)

    def test_dead_v2_defaults_and_helper_are_removed(self):
        self.assertFalse((ROOT / "cliamp" / "defaults.toml").exists())
        self.assertFalse((ROOT / "cliamp" / "apply-defaults.sh").exists())
        cliamp_files = sorted(
            p.name for p in (ROOT / "cliamp").iterdir() if not p.name.startswith(".")
        )
        self.assertEqual(cliamp_files, ["README.md"])

    def test_indexes_point_at_the_contract(self):
        agents = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("`cliamp/`", agents)
        self.assertIn("`docs/cliamp.md`", agents)
        self.assertIn("`docs/decisions/cliamp-provider-defaults.md`", agents)
        self.assertIn("sets no cliamp provider config", agents)
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("cliamp/README.md", readme)
        self.assertIn("docs/cliamp.md", readme)
        self.assertIn("docs/decisions/cliamp-provider-defaults.md", readme)
        self.assertIn("sets no cliamp provider config", readme)
        docs_index = (ROOT / "docs" / "README.md").read_text(encoding="utf-8")
        self.assertIn("(cliamp.md)", docs_index)
        self.assertIn("(decisions/cliamp-provider-defaults.md)", docs_index)
        for path in INDEXES:
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("\u2014", text, path.name)
            self.assertNotIn("\u2013", text, path.name)

    def test_contract_records_v3_policy_and_login_free_youtube_rule(self):
        contract = (ROOT / "docs" / "cliamp.md").read_text(encoding="utf-8")
        decision = (ROOT / "docs" / "decisions" / "cliamp-provider-defaults.md").read_text(
            encoding="utf-8"
        )
        readme = (ROOT / "cliamp" / "README.md").read_text(encoding="utf-8")
        for text in (contract, decision, readme):
            self.assertIn("v2.4.0", text)
            self.assertIn("2026-11-09", text)
            self.assertIn("v3.1.0", text)
            self.assertIn("2026-12-25", text)
            self.assertIn("2026-12-26", text)
            self.assertIn("yt-dlp", text)
            self.assertIn("ffmpeg", text)
            self.assertIn("cliamp search", text)
            self.assertIn("cliamp search-sc", text)
            self.assertIn("cliamp plugins install", text)
            self.assertIn("cookies_from", text)
            self.assertIn("cookies_file", text)
            self.assertIn("OAuth", text)
        for text in (contract, decision):
            self.assertIn("a8386f83cf0d3a0c71cda7b3cf1288eea1e3aaef", text)
            self.assertIn("a10f10f5f08225dd9b38bc88b64eb6b4b26215da", text)
            self.assertIn("radios.toml", text)
            self.assertIn("librivox.org/rss/47", text)
            self.assertIn("128", text)
            self.assertIn("latest_releases", text)
            self.assertIn("cliamp/provider-ytmusic", text)
            self.assertIn("cliamp/provider-netease", text)
            self.assertIn("cliamp/provider-yandex", text)
            self.assertIn("cliamp/provider-audiobookshelf", text)
            self.assertIn("client_id", text)
            self.assertIn("client_secret", text)
            self.assertIn("Sign in to confirm you're not a bot", text)
            self.assertIn("[[station]]", text)
            self.assertIn("feed = true", text)
        self.assertIn("CLIAMP_CONFIG_DIR", contract)
        self.assertIn("%APPDATA%", contract)
        self.assertIn("Status: accepted", decision)
        for path in CLIAMP_PAGES:
            for target in _links(path.read_text(encoding="utf-8"), path):
                self.assertTrue(target.is_file(), f"{path.name} -> {target}")

    def test_no_toml_config_or_youtube_auth_settings_shipped(self):
        for path in (ROOT / "cliamp").rglob("*.toml"):
            self.fail(f"unexpected config file under cliamp/: {path.name}")
        for path in CLIAMP_PAGES:
            text = path.read_text(encoding="utf-8")
            self.assertNotRegex(
                text,
                r"(?m)^\s*(cookies_from|cookies_file|oauth_client|client_secret)\s*=",
                path.name,
            )


if __name__ == "__main__":
    unittest.main()
