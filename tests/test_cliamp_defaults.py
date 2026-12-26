#!/usr/bin/env python3
"""Behavior checks for the cliamp defaults helper.

Protects: a fresh config, an existing file whose keys and comments stay
byte for byte, a second run that does not rewrite, a missing cliamp binary,
fail-closed shapes, bad arguments, and a defaults file that is only the two
opt-in keys.

Run from the repo root:

    python3 -I -m unittest discover -s tests -p 'test_cliamp*.py' -v

Configs live under mkdtemp. These tests do not set HOME or XDG_CONFIG_HOME.
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "cliamp" / "apply-defaults.sh"
DEFAULTS = ROOT / "cliamp" / "defaults.toml"

SOUNDCLOUD = (
    b"# Opt-in upstream; search and browse need no account.\n"
    b"[soundcloud]\n"
    b"enabled = true\n"
)
MIXCLOUD = (
    b"# Opt-in upstream; public catalog browsing needs no account.\n"
    b"[mixcloud]\n"
    b"enabled = true\n"
)
SHIPPED = SOUNDCLOUD + b"\n" + MIXCLOUD

FORBIDDEN = (
    "ytmusic",
    "cookies_from",
    "cookies_file",
    "oauth",
    "netease",
    "yandex",
    "audiobookshelf",
    "podcast",
    "sample_rate",
    "buffer_ms",
    "resample_quality",
    "bit_depth",
)


def _toml(data: bytes):
    try:
        import tomllib
    except ModuleNotFoundError as exc:
        raise AssertionError(
            "python3 -I is missing tomllib; refusing to skip the TOML parse"
        ) from exc
    return tomllib.loads(data.decode())


class CliampDefaultsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        env = {"PATH": "/usr/bin:/bin", "LC_ALL": "C"}
        version = subprocess.check_output(
            ["/usr/bin/env", "bash", "-c", 'printf %s "$BASH_VERSION"'],
            env=env,
        )
        if not version:
            raise AssertionError("stock PATH bash reported an empty BASH_VERSION")
        if os.path.exists("/bin/bash"):
            bin_bash_version = subprocess.check_output(
                ["/bin/bash", "-c", 'printf %s "$BASH_VERSION"'],
                env=env,
            )
            if bin_bash_version.startswith(b"3.2") and not version.startswith(b"3.2"):
                raise AssertionError(
                    f"stock PATH bash is {version!r}, want 3.2 to match /bin/bash"
                )

    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="cliamp-apply-")
        self.addCleanup(self._remove_work)
        self.shim = os.path.join(self.work, "shim")
        os.mkdir(self.shim)
        self.stamp = os.path.join(self.work, "cliamp-executed")
        self._install_cliamp()

    def _remove_work(self):
        root = os.path.realpath(self.work)
        temp_root = os.path.realpath(tempfile.gettempdir())
        if root != temp_root and not root.startswith(temp_root + os.sep):
            raise RuntimeError(f"refusing to remove {root}")
        shutil.rmtree(root)

    def _install_cliamp(self):
        path = os.path.join(self.shim, "cliamp")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\nprintf ran >> '%s'\nexit 99\n" % self.stamp)
        os.chmod(path, 0o755)

    def _remove_cliamp(self):
        os.remove(os.path.join(self.shim, "cliamp"))

    def _env(self):
        return {"PATH": self.shim + ":/usr/bin:/bin", "LC_ALL": "C"}

    def run_helper(self, *args, defaults=None):
        if defaults is None:
            defaults = str(DEFAULTS)
        proc = subprocess.run(
            [str(SCRIPT), *args],
            cwd=self.work,
            env=self._env(),
            capture_output=True,
        )
        self.assertFalse(
            os.path.exists(self.stamp),
            "helper executed cliamp: %r" % (proc.stderr,),
        )
        return proc

    def write(self, name, data, mode=None):
        path = os.path.join(self.work, name)
        parent = os.path.dirname(path)
        if parent != self.work:
            os.makedirs(parent, exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(data)
        if mode is not None:
            os.chmod(path, mode)
        return path

    def freeze(self, path):
        stamp = 1_700_000_000_000_000_000
        os.utime(path, ns=(stamp, stamp))
        return os.stat(path).st_mtime_ns

    def assert_no_temps(self):
        found = []
        for dirpath, _dirnames, filenames in os.walk(self.work):
            for name in filenames:
                if name.startswith(".cliamp-apply-defaults."):
                    found.append(os.path.join(dirpath, name))
        self.assertEqual(found, [])

    def assert_same(self, path, data, mtime):
        with open(path, "rb") as fh:
            self.assertEqual(fh.read(), data)
        self.assertEqual(os.stat(path).st_mtime_ns, mtime)

    def assert_closed(self, name, data):
        path = self.write(name, data, 0o640)
        mtime = self.freeze(path)
        proc = self.run_helper("--config", path, "--defaults", str(DEFAULTS))
        self.assertEqual(proc.returncode, 78, proc.stderr.decode())
        self.assertEqual(proc.stdout, b"")
        text = proc.stderr.decode()
        self.assertIn(path, text)
        self.assertIn("unchanged", text)
        self.assertIn("Run again after you fix that", text)
        self.assertNotIn("CANARY", text)
        self.assert_same(path, data, mtime)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o640)
        self.assert_no_temps()
        return text

    def test_stock_files(self):
        self.assertTrue(os.access(SCRIPT, os.X_OK))
        self.assertEqual(SCRIPT.read_bytes().splitlines()[0], b"#!/usr/bin/env bash")
        body = DEFAULTS.read_bytes()
        self.assertEqual(body, SHIPPED)
        lowered = body.decode().lower()
        for word in FORBIDDEN:
            self.assertNotIn(word, lowered)
        doc = _toml(body)
        self.assertEqual(set(doc), {"soundcloud", "mixcloud"})
        self.assertEqual(doc["soundcloud"], {"enabled": True})
        self.assertEqual(doc["mixcloud"], {"enabled": True})

    def test_fresh_config_and_rerun(self):
        path = os.path.join(self.work, "fresh", "config.toml")
        proc = self.run_helper("--config", path, "--defaults", str(DEFAULTS))
        self.assertEqual(proc.returncode, 0, proc.stderr.decode())
        self.assertEqual(proc.stdout, b"")
        self.assertEqual(proc.stderr, f"apply-defaults.sh: created {path}\n".encode())
        self.assertEqual(Path(path).read_bytes(), SHIPPED)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.dirname(path)).st_mode), 0o700)
        parsed = _toml(SHIPPED)
        self.assertTrue(parsed["soundcloud"]["enabled"])
        mtime = self.freeze(path)
        again = self.run_helper("--config", path, "--defaults", str(DEFAULTS))
        self.assertEqual(again.returncode, 0, again.stderr.decode())
        self.assertEqual(again.stdout, b"")
        self.assertEqual(
            again.stderr, f"apply-defaults.sh: nothing changed in {path}\n".encode()
        )
        self.assert_same(path, SHIPPED, mtime)
        self.assert_no_temps()

    def test_existing_parent_keeps_its_mode(self):
        parent = os.path.join(self.work, "keep-mode")
        os.mkdir(parent, 0o755)
        path = os.path.join(parent, "config.toml")
        proc = self.run_helper("--config", path, "--defaults", str(DEFAULTS))
        self.assertEqual(proc.returncode, 0, proc.stderr.decode())
        self.assertEqual(stat.S_IMODE(os.stat(parent).st_mode), 0o755)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)

    def test_nested_parents_are_private(self):
        path = os.path.join(self.work, "a", "b", "config.toml")
        proc = self.run_helper("--config", path, "--defaults", str(DEFAULTS))
        self.assertEqual(proc.returncode, 0, proc.stderr.decode())
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.work, "a")).st_mode), 0o700)
        self.assertEqual(
            stat.S_IMODE(os.stat(os.path.join(self.work, "a", "b")).st_mode), 0o700
        )
        self.assertEqual(Path(path).read_bytes(), SHIPPED)

    def test_empty_file_keeps_mode_and_matches_defaults(self):
        path = self.write("empty.toml", b"", 0o640)
        proc = self.run_helper("--config", path, "--defaults", str(DEFAULTS))
        self.assertEqual(proc.returncode, 0, proc.stderr.decode())
        self.assertEqual(proc.stdout, b"")
        self.assertEqual(proc.stderr, f"apply-defaults.sh: updated {path}\n".encode())
        self.assertEqual(Path(path).read_bytes(), SHIPPED)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o640)
        _toml(Path(path).read_bytes())

    def test_enabled_false_and_comments_stay_a_prefix(self):
        original = (
            b"# keep this comment\n"
            b"[soundcloud]\n"
            b"enabled = false\n"
            b'user = "ada" # end comment\n'
        )
        path = self.write("user.toml", original, 0o640)
        proc = self.run_helper("--config", path, "--defaults", str(DEFAULTS))
        self.assertEqual(proc.returncode, 0, proc.stderr.decode())
        self.assertEqual(proc.stderr, f"apply-defaults.sh: updated {path}\n".encode())
        result = Path(path).read_bytes()
        self.assertEqual(result, original + b"\n" + MIXCLOUD)
        self.assertTrue(result.startswith(original))
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o640)
        doc = _toml(result)
        self.assertFalse(doc["soundcloud"]["enabled"])
        self.assertEqual(doc["soundcloud"]["user"], "ada")
        self.assertTrue(doc["mixcloud"]["enabled"])
        mtime = self.freeze(path)
        again = self.run_helper("--config", path, "--defaults", str(DEFAULTS))
        self.assertEqual(again.returncode, 0, again.stderr.decode())
        self.assertEqual(
            again.stderr, f"apply-defaults.sh: nothing changed in {path}\n".encode()
        )
        self.assert_same(path, result, mtime)
        self.assert_no_temps()

    def test_section_with_other_keys_inserts_inside_it(self):
        original = (
            b"# note\n"
            b"[soundcloud]\n"
            b'user = "ada"\n'
            b"\n"
            b"[playback]\n"
            b"# do not touch\n"
            b"volume = 1\n"
        )
        expected = (
            b"# note\n"
            b"[soundcloud]\n"
            b'user = "ada"\n'
            b"enabled = true\n"
            b"\n"
            b"[playback]\n"
            b"# do not touch\n"
            b"volume = 1\n"
            b"\n" + MIXCLOUD
        )
        path = self.write("section.toml", original)
        proc = self.run_helper("--config", path, "--defaults", str(DEFAULTS))
        self.assertEqual(proc.returncode, 0, proc.stderr.decode())
        result = Path(path).read_bytes()
        self.assertEqual(result, expected)
        self.assertEqual(result.count(b"[soundcloud]"), 1)
        self.assertIn(b"# note\n", result)
        self.assertIn(b"# do not touch\n", result)
        doc = _toml(result)
        self.assertEqual(doc["soundcloud"]["user"], "ada")
        self.assertTrue(doc["soundcloud"]["enabled"])
        self.assertEqual(doc["playback"]["volume"], 1)
        self.assertTrue(doc["mixcloud"]["enabled"])

    def test_blank_lines_inside_a_section_stay(self):
        original = b"[soundcloud]\n\nuser = \"ada\"\n\n[next]\na = 1\n"
        expected = (
            b"[soundcloud]\n\n"
            b'user = "ada"\n'
            b"enabled = true\n"
            b"\n"
            b"[next]\n"
            b"a = 1\n"
            b"\n" + MIXCLOUD
        )
        path = self.write("blanks.toml", original)
        self.run_helper("--config", path, "--defaults", str(DEFAULTS))
        self.assertEqual(Path(path).read_bytes(), expected)

    def test_dotted_false_stays_false(self):
        original = b"soundcloud.enabled = false\n"
        path = self.write("dotted.toml", original)
        proc = self.run_helper("--config", path, "--defaults", str(DEFAULTS))
        self.assertEqual(proc.returncode, 0, proc.stderr.decode())
        result = Path(path).read_bytes()
        self.assertEqual(result, original + b"\n" + MIXCLOUD)
        self.assertNotIn(b"[soundcloud]", result)
        doc = _toml(result)
        self.assertFalse(doc["soundcloud"]["enabled"])
        self.assertTrue(doc["mixcloud"]["enabled"])

    def test_both_dotted_false_is_a_noop(self):
        original = b"soundcloud.enabled = false\nmixcloud.enabled = false\n"
        path = self.write("both.toml", original)
        mtime = self.freeze(path)
        proc = self.run_helper("--config", path, "--defaults", str(DEFAULTS))
        self.assertEqual(proc.returncode, 0, proc.stderr.decode())
        self.assertEqual(
            proc.stderr, f"apply-defaults.sh: nothing changed in {path}\n".encode()
        )
        self.assert_same(path, original, mtime)
        self.assert_no_temps()

    def test_dotted_user_inserts_preamble_key(self):
        original = b'soundcloud.user = "me"\n'
        expected = b'soundcloud.user = "me"\nsoundcloud.enabled = true\n\n' + MIXCLOUD
        path = self.write("dotted-user.toml", original)
        proc = self.run_helper("--config", path, "--defaults", str(DEFAULTS))
        self.assertEqual(proc.returncode, 0, proc.stderr.decode())
        result = Path(path).read_bytes()
        self.assertEqual(result, expected)
        self.assertNotIn(b"[soundcloud]", result)
        doc = _toml(result)
        self.assertEqual(doc["soundcloud"]["user"], "me")
        self.assertTrue(doc["soundcloud"]["enabled"])

    def test_subtable_with_parent_inserts_before_the_subtable(self):
        original = b'[soundcloud]\nuser = "me"\n\n[soundcloud.likes]\nlimit = 1\n'
        expected = (
            b"[soundcloud]\n"
            b'user = "me"\n'
            b"enabled = true\n"
            b"\n"
            b"[soundcloud.likes]\n"
            b"limit = 1\n"
            b"\n" + MIXCLOUD
        )
        path = self.write("sub-parent.toml", original)
        self.run_helper("--config", path, "--defaults", str(DEFAULTS))
        result = Path(path).read_bytes()
        self.assertEqual(result, expected)
        doc = _toml(result)
        self.assertEqual(doc["soundcloud"]["user"], "me")
        self.assertTrue(doc["soundcloud"]["enabled"])
        self.assertEqual(doc["soundcloud"]["likes"]["limit"], 1)

    def test_subtable_without_parent_uses_a_dotted_key(self):
        original = b"[soundcloud.likes]\nlimit = 1\n"
        expected = b"soundcloud.enabled = true\n" + original + b"\n" + MIXCLOUD
        path = self.write("sub.toml", original)
        self.run_helper("--config", path, "--defaults", str(DEFAULTS))
        result = Path(path).read_bytes()
        self.assertEqual(result, expected)
        self.assertFalse(result.startswith(b"[soundcloud]\n"))
        self.assertNotIn(b"\n[soundcloud]\n", result)
        doc = _toml(result)
        self.assertTrue(doc["soundcloud"]["enabled"])
        self.assertEqual(doc["soundcloud"]["likes"]["limit"], 1)

    def test_spaced_header_gets_the_key_inside_the_section(self):
        original = b'[ soundcloud ]\nuser = "ada"\n'
        expected = b'[ soundcloud ]\nuser = "ada"\nenabled = true\n\n' + MIXCLOUD
        path = self.write("spaced.toml", original)
        self.run_helper("--config", path, "--defaults", str(DEFAULTS))
        result = Path(path).read_bytes()
        self.assertEqual(result, expected)
        doc = _toml(result)
        self.assertEqual(doc["soundcloud"]["user"], "ada")
        self.assertTrue(doc["soundcloud"]["enabled"])

    def test_comments_and_strings_do_not_count_as_keys(self):
        comment = b"# enabled = false in [soundcloud]\n# [mixcloud] enabled = true\n"
        path = self.write("comments.toml", comment)
        self.run_helper("--config", path, "--defaults", str(DEFAULTS))
        self.assertEqual(Path(path).read_bytes(), comment + b"\n" + SHIPPED)

        quoted = b'note = "[soundcloud] enabled = false"\ntitle = \'[mixcloud]\'\n'
        path = self.write("strings.toml", quoted)
        self.run_helper("--config", path, "--defaults", str(DEFAULTS))
        result = Path(path).read_bytes()
        self.assertEqual(result, quoted + b"\n" + SHIPPED)
        doc = _toml(result)
        self.assertEqual(doc["note"], "[soundcloud] enabled = false")
        self.assertEqual(doc["title"], "[mixcloud]")
        self.assertTrue(doc["soundcloud"]["enabled"])
        self.assertTrue(doc["mixcloud"]["enabled"])

        hash_inside = b'note = "# [soundcloud] enabled = false"\n'
        path = self.write("hash.toml", hash_inside)
        self.run_helper("--config", path, "--defaults", str(DEFAULTS))
        self.assertEqual(Path(path).read_bytes(), hash_inside + b"\n" + SHIPPED)

        fake_multi = b'# """ is only a comment\nvolume = 1\n'
        path = self.write("fake-multi.toml", fake_multi)
        self.run_helper("--config", path, "--defaults", str(DEFAULTS))
        self.assertEqual(Path(path).read_bytes(), fake_multi + b"\n" + SHIPPED)

    def test_unicode_comment_is_preserved(self):
        original = "# café stays\n".encode() + b"[soundcloud]\nenabled = false\n"
        path = self.write("unicode.toml", original)
        self.run_helper("--config", path, "--defaults", str(DEFAULTS))
        result = Path(path).read_bytes()
        self.assertEqual(result, original + b"\n" + MIXCLOUD)
        self.assertTrue(result.startswith(original))

    def test_missing_trailing_newline_noop_and_add(self):
        original = b"[soundcloud]\nenabled = true\n\n[mixcloud]\nenabled = true"
        path = self.write("no-nl-noop.toml", original)
        mtime = self.freeze(path)
        proc = self.run_helper("--config", path, "--defaults", str(DEFAULTS))
        self.assertEqual(proc.returncode, 0, proc.stderr.decode())
        self.assertEqual(
            proc.stderr, f"apply-defaults.sh: nothing changed in {path}\n".encode()
        )
        self.assert_same(path, original, mtime)

        added = b'[soundcloud]\nuser = "ada"'
        path = self.write("no-nl-add.toml", added)
        self.run_helper("--config", path, "--defaults", str(DEFAULTS))
        self.assertEqual(
            Path(path).read_bytes(),
            b'[soundcloud]\nuser = "ada"\nenabled = true\n\n' + MIXCLOUD,
        )

    def test_only_a_newline_is_already_a_blank_line(self):
        path = self.write("just-nl.toml", b"\n")
        self.run_helper("--config", path, "--defaults", str(DEFAULTS))
        self.assertEqual(Path(path).read_bytes(), b"\n" + SHIPPED)

    def test_custom_defaults_drive_the_merge(self):
        custom = self.write("only-mix.toml", MIXCLOUD)
        path = self.write("volume.toml", b"volume = 1\n")
        self.run_helper("--config", path, "--defaults", custom)
        result = Path(path).read_bytes()
        self.assertEqual(result, b"volume = 1\n\n" + MIXCLOUD)
        self.assertNotIn(b"soundcloud", result)

        richer = self.write(
            "two-keys.toml",
            b'[soundcloud]\nenabled = true\nuser = "from-defaults"\n',
        )
        path = self.write("has-user.toml", b'[soundcloud]\nuser = "ada"\n')
        self.run_helper("--config", path, "--defaults", richer)
        result = Path(path).read_bytes()
        self.assertEqual(result, b'[soundcloud]\nuser = "ada"\nenabled = true\n')
        self.assertNotIn(b"from-defaults", result)

        path = self.write("header-only.toml", b"[soundcloud]\n")
        self.run_helper("--config", path, "--defaults", richer)
        self.assertEqual(
            Path(path).read_bytes(),
            b'[soundcloud]\nenabled = true\nuser = "from-defaults"\n',
        )

    def test_relative_path_and_spaces(self):
        proc = self.run_helper("--config", "rel.toml", "--defaults", str(DEFAULTS))
        self.assertEqual(proc.returncode, 0, proc.stderr.decode())
        self.assertEqual(proc.stderr, b"apply-defaults.sh: created rel.toml\n")
        rel = os.path.join(self.work, "rel.toml")
        self.assertEqual(Path(rel).read_bytes(), SHIPPED)
        self.assertEqual(stat.S_IMODE(os.stat(rel).st_mode), 0o600)

        spaced = os.path.join(self.work, "my config.toml")
        proc = self.run_helper("--config", spaced, "--defaults", str(DEFAULTS))
        self.assertEqual(proc.returncode, 0, proc.stderr.decode())
        self.assertEqual(Path(spaced).read_bytes(), SHIPPED)

    def test_cliamp_absent_changes_nothing(self):
        self._remove_cliamp()
        missing = os.path.join(self.work, "missing", "config.toml")
        proc = self.run_helper("--config", missing, "--defaults", str(DEFAULTS))
        self.assertEqual(proc.returncode, 0, proc.stderr.decode())
        self.assertEqual(proc.stdout, b"")
        self.assertEqual(
            proc.stderr,
            b"apply-defaults.sh: cliamp is not on PATH. Left the config unchanged.\n",
        )
        self.assertFalse(os.path.exists(missing))
        self.assertFalse(os.path.isdir(os.path.dirname(missing)))

        path = self.write("kept.toml", b"volume = 1\n")
        mtime = self.freeze(path)
        proc = self.run_helper("--config", path, "--defaults", str(DEFAULTS))
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(
            proc.stderr,
            b"apply-defaults.sh: cliamp is not on PATH. Left the config unchanged.\n",
        )
        self.assert_same(path, b"volume = 1\n", mtime)

    def test_bad_defaults_fail_even_when_cliamp_is_absent(self):
        self._remove_cliamp()
        bad = self.write("bad.toml", b"not toml SUPERSECRET\n")
        missing = os.path.join(self.work, "nope.toml")
        proc = self.run_helper("--config", missing, "--defaults", bad)
        self.assertEqual(proc.returncode, 1, proc.stderr.decode())
        self.assertEqual(proc.stdout, b"")
        self.assertNotIn(b"SUPERSECRET", proc.stderr)
        self.assertFalse(os.path.exists(missing))

        path = self.write("kept.toml", b"volume = 1\n")
        mtime = self.freeze(path)
        proc = self.run_helper("--config", path, "--defaults", bad)
        self.assertEqual(proc.returncode, 1, proc.stderr.decode())
        self.assert_same(path, b"volume = 1\n", mtime)
        self.assert_no_temps()

    def test_help_and_bad_arguments_mutate_nothing(self):
        path = self.write("kept.toml", b"volume = 1\n")
        mtime = self.freeze(path)
        nowhere = os.path.join(self.work, "not-created.toml")

        help_proc = self.run_helper("--bogus", "--help", "--config", nowhere)
        self.assertEqual(help_proc.returncode, 0, help_proc.stderr.decode())
        self.assertEqual(help_proc.stderr, b"")
        self.assertIn(b"Usage:", help_proc.stdout)
        self.assertIn(b"--config", help_proc.stdout)
        self.assertFalse(os.path.exists(nowhere))
        self.assert_same(path, b"volume = 1\n", mtime)

        cases = [
            [],
            ["--config", path],
            ["--defaults", str(DEFAULTS)],
            ["--config", path, "--defaults", str(DEFAULTS), "extra"],
            ["--config", path, "--defaults", str(DEFAULTS), "--"],
            ["--config", path, "--config", path, "--defaults", str(DEFAULTS)],
            ["--config", "-secret", "--defaults", str(DEFAULTS)],
            ["--config", "--defaults", str(DEFAULTS)],
        ]
        for args in cases:
            proc = self.run_helper(*args)
            self.assertEqual(proc.returncode, 64, (args, proc.stderr))
            self.assertEqual(proc.stdout, b"", args)
            self.assertEqual(
                proc.stderr,
                b"apply-defaults.sh: usage: apply-defaults.sh --config <path> --defaults <path>\n",
            )
            self.assert_same(path, b"volume = 1\n", mtime)
            self.assertFalse(os.path.exists(nowhere))

        same = self.run_helper("--config", path, "--defaults", path)
        self.assertEqual(same.returncode, 1, same.stderr.decode())
        self.assertEqual(same.stdout, b"")
        self.assertIn(b"same path", same.stderr)
        self.assert_same(path, b"volume = 1\n", mtime)
        self.assert_no_temps()

    def test_config_directory_and_parent_file(self):
        directory = os.path.join(self.work, "dir-config")
        os.mkdir(directory)
        proc = self.run_helper("--config", directory, "--defaults", str(DEFAULTS))
        self.assertEqual(proc.returncode, 1, proc.stderr.decode())
        self.assertTrue(os.path.isdir(directory))

        parent = self.write("not-a-dir", b"x")
        nested = os.path.join(parent, "config.toml")
        proc = self.run_helper("--config", nested, "--defaults", str(DEFAULTS))
        self.assertEqual(proc.returncode, 1, proc.stderr.decode())
        self.assertEqual(Path(parent).read_bytes(), b"x")
        self.assertFalse(os.path.exists(nested))

    def test_fail_closed_shapes_leave_bytes_unchanged(self):
        samples = {
            "crlf.toml": b'token = "CANARY"\r\n[soundcloud]\r\n',
            "bom.toml": b'\xef\xbb\xbftoken = "CANARY"\n',
            "nul.toml": b'token = "CANARY"\n\x00',
            "multi.toml": b'note = """CANARY\n[soundcloud]\n"""\n',
            "multi-sq.toml": b"note = '''CANARY\n'''\n",
            "unclosed.toml": b'note = "CANARY\n',
            "unclosed-sq.toml": b"note = 'CANARY\n",
            "unclosed-brace.toml": b"soundcloud = { CANARY\n",
            "unclosed-bracket.toml": b'items = [ "CANARY"\n',
            "quoted-header.toml": b'["soundcloud"]\ntoken = "CANARY"\n',
            "quoted-header-sub.toml": b'["soundcloud".likes]\ntoken = "CANARY"\n',
            "quoted-array.toml": b'[["soundcloud"]]\ntoken = "CANARY"\n',
            "quoted-array-sub.toml": b'[["soundcloud".likes]]\ntoken = "CANARY"\n',
            "empty-array.toml": b'[[]]\ntoken = "CANARY"\n',
            "bad-array-dots.toml": b'[[soundcloud..likes]]\ntoken = "CANARY"\n',
            "bad-header-dots.toml": b'[.soundcloud]\ntoken = "CANARY"\n',
            "quoted-key.toml": b'"enabled" = false\ntoken = "CANARY"\n',
            "inline.toml": b'soundcloud = { enabled = false, token = "CANARY" }\n',
            "direct.toml": b'soundcloud = "CANARY"\n',
            "dotted-and-header.toml": b'soundcloud.enabled = false\n[soundcloud]\ntoken = "CANARY"\n',
            "array.toml": b'[[soundcloud]]\ntoken = "CANARY"\n',
            "array-sub.toml": b'[[soundcloud.likes]]\ntoken = "CANARY"\n',
            "duplicate.toml": b'[soundcloud]\ntoken = "CANARY"\n\n[soundcloud]\nenabled = false\n',
            "bad-header.toml": b'[sound cloud]\ntoken = "CANARY"\n',
            "dotted-inside.toml": b'[soundcloud]\nsoundcloud.enabled = "CANARY"\n',
        }
        for name, data in samples.items():
            with self.subTest(name=name):
                self.assert_closed(name, data)

    def test_symlink_is_left_alone(self):
        target = self.write("real.toml", b"volume = 1\n")
        link = os.path.join(self.work, "link.toml")
        os.symlink(target, link)
        link_mtime = self.freeze(link)
        target_mtime = self.freeze(target)
        proc = self.run_helper("--config", link, "--defaults", str(DEFAULTS))
        self.assertEqual(proc.returncode, 78, proc.stderr.decode())
        self.assertEqual(proc.stdout, b"")
        self.assertIn(link, proc.stderr.decode())
        self.assertIn("symbolic link", proc.stderr.decode())
        self.assertTrue(os.path.islink(link))
        self.assertEqual(os.stat(link).st_mtime_ns, link_mtime)
        self.assertEqual(Path(target).read_bytes(), b"volume = 1\n")
        self.assertEqual(os.stat(target).st_mtime_ns, target_mtime)
        self.assert_no_temps()

    def test_readonly_parent_allows_noop_and_fail_closed(self):
        ro_dir = os.path.join(self.work, "readonly")
        os.mkdir(ro_dir, 0o755)
        self.addCleanup(os.chmod, ro_dir, 0o755)
        complete = self.write("readonly/complete.toml", SHIPPED, 0o644)
        nul_file = self.write("readonly/nul.toml", b'token = "CANARY"\n\x00', 0o644)
        os.chmod(ro_dir, 0o555)

        noop = self.run_helper("--config", complete, "--defaults", str(DEFAULTS))
        self.assertEqual(noop.returncode, 0, noop.stderr.decode())
        self.assertEqual(
            noop.stderr,
            f"apply-defaults.sh: nothing changed in {complete}\n".encode(),
        )

        closed = self.run_helper("--config", nul_file, "--defaults", str(DEFAULTS))
        self.assertEqual(closed.returncode, 78, closed.stderr.decode())
        self.assertIn("NUL", closed.stderr.decode())
        self.assertNotIn("CANARY", closed.stderr.decode())
