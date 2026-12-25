#!/usr/bin/env python3
"""Contract checks for the shared Rex terminal multiplexer guidance."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAGE = ROOT / "docs" / "rex.md"
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
TAILSCALE_IP = re.compile(r"\b100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}\b")

REQUIRED = (
    "https://www.superlogical.com/rex",
    "libghostty",
    "$XDG_CONFIG_HOME/rex/init.lua",
    "~/.config/rex/init.lua",
    r"%AppData%\rex\init.lua",
    "rex config reload",
    "rex server install",
    "rex server start",
    "groundwork-mac",
    "rex-app",
    "Rex.app",
    "brew install --cask rex-app",
    "shell completions",
    "groundwork-omarchy-mac-arm64",
    "https://pkgs.superlogical.com/rex/install.sh",
    "omarchy update",
    "omarchy/little-arms",
    "pacman -S --needed little-arms",
    "groundwork-linux",
    "--user",
    "~/.local/bin",
    "groundwork-windows",
    "WSL2",
    "Superlogical.RexServer",
    "https://pkgs.superlogical.com/rex/winget",
    "tailscale.md",
    "rex version",
    "pacman -Q little-arms",
    "0.0.0.0",
)


class RexDocsTest(unittest.TestCase):
    def test_page_states_contract_and_os_conventions(self) -> None:
        self.assertTrue(PAGE.is_file())
        text = PAGE.read_text()
        for phrase in REQUIRED:
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, text)
        self.assertNotIn("rex --version", text)

    def test_indexes_and_agents_point_to_one_source(self) -> None:
        readme = (ROOT / "README.md").read_text()
        docs_index = (ROOT / "docs" / "README.md").read_text()
        agents = (ROOT / "AGENTS.md").read_text()
        dev_setup = (ROOT / "docs" / "developer-setup.md").read_text()
        self.assertIn("docs/rex.md", readme)
        self.assertIn("rex.md", docs_index)
        self.assertIn("docs/rex.md", agents)
        self.assertIn("rex.md", dev_setup)

    def test_relative_links_resolve(self) -> None:
        sources = (
            PAGE,
            ROOT / "README.md",
            ROOT / "docs" / "README.md",
            ROOT / "docs" / "developer-setup.md",
            ROOT / "AGENTS.md",
        )
        for source in sources:
            for link in re.findall(r"\[[^\]]+\]\(([^)]+)\)", source.read_text()):
                target = link.split("#", 1)[0].strip()
                if not target or "://" in target or target.startswith("mailto:"):
                    continue
                with self.subTest(source=source.name, target=target):
                    self.assertTrue((source.parent / target).resolve().exists(), target)

    def test_no_dashes_secrets_or_attribution(self) -> None:
        text = PAGE.read_text()
        self.assertNotIn("\u2014", text)
        self.assertNotIn("\u2013", text)
        self.assertNotIn("Co-authored-by:", text)
        self.assertIsNone(EMAIL.search(text))
        self.assertIsNone(TAILSCALE_IP.search(text))


if __name__ == "__main__":
    unittest.main()
