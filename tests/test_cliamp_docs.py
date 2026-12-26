#!/usr/bin/env python3
"""Contract checks for the cliamp provider pages and the indexes that point at them.

Protects: a missing index link, an em dash in the new pages, and a contract
that drops the reviewed cliamp version, the exit codes, or the LibriVox counts.

Run from the repo root:

    python3 -I -m unittest discover -s tests -p 'test_cliamp*.py' -v
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

NEW_PAGES = (
    ROOT / "cliamp" / "README.md",
    ROOT / "cliamp" / "apply-defaults.sh",
    ROOT / "cliamp" / "defaults.toml",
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
    def test_new_pages_have_no_dash_separators(self):
        for path in NEW_PAGES:
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("\u2014", text, path.name)
            self.assertNotIn("\u2013", text, path.name)
        # `rm --` in the helper is the end-of-options marker, not prose.
        for path in NEW_PAGES:
            if path.suffix == ".sh":
                continue
            self.assertNotIn(" -- ", path.read_text(encoding="utf-8"), path.name)

    def test_indexes_point_at_the_contract(self):
        agents = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("`cliamp/`", agents)
        self.assertIn("`docs/cliamp.md`", agents)
        self.assertIn("`docs/decisions/cliamp-provider-defaults.md`", agents)
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("cliamp/README.md", readme)
        self.assertIn("docs/cliamp.md", readme)
        self.assertIn("docs/decisions/cliamp-provider-defaults.md", readme)
        docs_index = (ROOT / "docs" / "README.md").read_text(encoding="utf-8")
        self.assertIn("(cliamp.md)", docs_index)
        self.assertIn("(decisions/cliamp-provider-defaults.md)", docs_index)
        for path in INDEXES:
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("\u2014", text, path.name)
            self.assertNotIn("\u2013", text, path.name)

    def test_contract_records_the_review_and_the_helper(self):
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
            self.assertIn("0600", text)
            self.assertIn("0700", text)
            self.assertIn("78", text)
        for text in (contract, decision):
            self.assertIn("a8386f83cf0d3a0c71cda7b3cf1288eea1e3aaef", text)
            self.assertIn("a10f10f5f08225dd9b38bc88b64eb6b4b26215da", text)
            self.assertIn("radios.toml", text)
            self.assertIn("librivox.org/rss/47", text)
            self.assertIn("128", text)
            self.assertIn("latest_releases", text)
            self.assertIn("yt-dlp", text)
            self.assertIn("ffmpeg", text)
            self.assertIn("CLIAMP_CONFIG_DIR", text)
            self.assertIn("%APPDATA%", text)
            self.assertIn("music.163.com", text)
            self.assertIn("Sign in to confirm you're not a bot", text)
            self.assertIn("[[station]]", text)
            self.assertIn("feed = true", text)
        self.assertIn("Status: accepted", decision)
        self.assertIn("bash 3.2", decision)
        for path in (
            ROOT / "docs" / "cliamp.md",
            ROOT / "docs" / "decisions" / "cliamp-provider-defaults.md",
            ROOT / "cliamp" / "README.md",
        ):
            for target in _links(path.read_text(encoding="utf-8"), path):
                self.assertTrue(target.is_file(), f"{path.name} -> {target}")
