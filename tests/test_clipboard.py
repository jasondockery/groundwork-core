#!/usr/bin/env python3
"""Contract and behavior tests for docs/clipboard.md and clipboard/gw-clip.sh."""

from __future__ import annotations

import json
import os
import re
import socket
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "clipboard" / "gw-clip.sh"
CLIP_README = ROOT / "clipboard" / "README.md"
DOC = ROOT / "docs" / "clipboard.md"

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
TAILSCALE_IP_RE = re.compile(r"\b100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}\b")

REQUIRED_DOC_PHRASES = (
    "gw-clip push <host>",
    "gw-clip pull <host>",
    "UTF-8",
    "GW_CLIP_MAX_BYTES",
    "1048576",
    "tailscale status --json",
    "pbcopy",
    "pbpaste",
    "wl-copy",
    "wl-paste",
    "WAYLAND_DISPLAY",
    "XDG_RUNTIME_DIR",
    "Never log clipboard contents",
    "Never write clipboard contents to disk",
    "Automatic background clipboard sync is out of scope",
    "tailscale.md",
)


def write_exec(path: Path, content: str) -> Path:
    path.write_text(content)
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def make_unix_socket(path: Path) -> socket.socket:
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.bind(str(path))
    sock.listen(1)
    return sock


class ClipboardDocsTest(unittest.TestCase):
    def test_doc_states_contract_and_no_forbidden_markers(self) -> None:
        self.assertTrue(DOC.is_file())
        self.assertTrue(CLIP_README.is_file())
        self.assertTrue(HELPER.is_file())
        text = DOC.read_text()
        for phrase in REQUIRED_DOC_PHRASES:
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, text)
        self.assertNotIn("\u2014", text)
        self.assertNotIn("\u2013", text)
        self.assertNotIn("Co-authored-by:", text)
        self.assertIsNone(EMAIL_RE.search(text))
        self.assertIsNone(TAILSCALE_IP_RE.search(text))

    def test_indexes_and_links_resolve(self) -> None:
        readme = (ROOT / "README.md").read_text()
        docs_index = (ROOT / "docs" / "README.md").read_text()
        agents = (ROOT / "AGENTS.md").read_text()
        self.assertIn("docs/clipboard.md", readme)
        self.assertIn("clipboard/README.md", readme)
        self.assertIn("clipboard.md", docs_index)
        self.assertIn("docs/clipboard.md", agents)
        self.assertIn("`clipboard/`", agents)

        for source in (DOC, CLIP_README, ROOT / "README.md", ROOT / "docs" / "README.md"):
            for link in re.findall(r"\[[^\]]+\]\(([^)]+)\)", source.read_text()):
                target = link.split("#", 1)[0].strip()
                if not target or "://" in target or target.startswith("mailto:"):
                    continue
                with self.subTest(source=source.name, target=target):
                    self.assertTrue((source.parent / target).resolve().exists(), target)


class GwClipTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.local_bin = self.root / "local-bin"
        self.remote_bin = self.root / "remote-bin"
        self.local_bin.mkdir()
        self.remote_bin.mkdir()
        self.state = self.root / "state"
        self.state.mkdir()

        self.local_clip = self.state / "local.clip"
        self.remote_clip = self.state / "remote.clip"
        self.ssh_log = self.state / "ssh.log"
        self.remote_env_log = self.state / "remote-env.log"
        self.tailscale_json = self.state / "tailscale.json"

        self.set_tailscale_status({
            "BackendState": "Running",
            "Self": {
                "HostName": "macbook",
                "DNSName": "macbook.tailnet.ts.net.",
            },
            "Peer": {
                "nodekey:1": {
                    "HostName": "omarchy",
                    "DNSName": "omarchy.tailnet.ts.net.",
                    "Online": True,
                },
                "nodekey:2": {
                    "HostName": "studio",
                    "DNSName": "studio.tailnet.ts.net.",
                    "Online": True,
                },
            },
        })

        self._sockets: list[socket.socket] = []
        self.addCleanup(self._close_sockets)

        self._install_fake_tailscale()
        self._install_fake_ssh()
        self.configure_local_os("Darwin")
        self.configure_remote_os("Linux")

    def _close_sockets(self) -> None:
        for sock in self._sockets:
            try:
                sock.close()
            except OSError:
                pass

    def set_tailscale_status(self, payload: dict) -> None:
        self.tailscale_json.write_text(json.dumps(payload))

    def _install_fake_tailscale(self) -> None:
        write_exec(
            self.local_bin / "tailscale",
            f"""#!/usr/bin/env bash
if [ "${{FAKE_TAILSCALE_FAIL:-0}}" = "1" ]; then
  echo "tailscaled not running" >&2
  exit 1
fi
if [ "${{1:-}}" = "status" ] && [ "${{2:-}}" = "--json" ]; then
  cat "{self.tailscale_json}"
  exit 0
fi
exit 2
""",
        )

    def _install_fake_ssh(self) -> None:
        # Fake ssh records invocation args and executes the remote command in
        # an isolated environment using remote_bin so both sides are exercised
        # end-to-end without any network or real clipboard access.
        write_exec(
            self.local_bin / "ssh",
            f"""#!/usr/bin/env bash
printf '%s\\n' "$@" > "{self.ssh_log}"
if [ -n "${{FAKE_SSH_STDERR_MSG:-}}" ]; then
  printf '%s\\n' "${{FAKE_SSH_STDERR_MSG}}" >&2
fi
if [ -n "${{FAKE_SSH_WAIT_FILE:-}}" ]; then
  while [ ! -f "${{FAKE_SSH_WAIT_FILE}}" ]; do
    sleep 0.05
  done
fi
while [ $# -gt 0 ]; do
  case "$1" in
    -T|-n) shift ;;
    --) shift; break ;;
    *) break ;;
  esac
done
target="${{1:-}}"
shift || true
remote_cmd="$*"
env_args=(
  "PATH={self.remote_bin}:/usr/bin:/bin"
  "HOME={self.home}"
)
if [ -n "${{FAKE_REMOTE_XDG_RUNTIME_DIR:-}}" ]; then
  env_args+=("XDG_RUNTIME_DIR=${{FAKE_REMOTE_XDG_RUNTIME_DIR}}")
fi
if [ -n "${{FAKE_REMOTE_WAYLAND_DISPLAY:-}}" ]; then
  env_args+=("WAYLAND_DISPLAY=${{FAKE_REMOTE_WAYLAND_DISPLAY}}")
fi
exec env -i "${{env_args[@]}}" /bin/sh -c "$remote_cmd"
""",
        )

    def _install_clipboard_fakes(self, bin_dir: Path, clip_file: Path, env_log: Path | None = None) -> None:
        log_line = ""
        if env_log is not None:
            log_line = (
                f'printf "LC_CTYPE=%s WAYLAND_DISPLAY=%s XDG_RUNTIME_DIR=%s ARGS=%s\\n" '
                f'"${{LC_CTYPE:-}}" "${{WAYLAND_DISPLAY:-}}" "${{XDG_RUNTIME_DIR:-}}" "$*" >> "{env_log}"\n'
            )
        write_exec(
            bin_dir / "pbcopy",
            f"#!/usr/bin/env bash\n{log_line}cat > \"{clip_file}\"\n",
        )
        write_exec(
            bin_dir / "pbpaste",
            f"#!/usr/bin/env bash\n{log_line}[ -f \"{clip_file}\" ] && cat \"{clip_file}\"\n",
        )
        write_exec(
            bin_dir / "wl-copy",
            f"#!/usr/bin/env bash\n{log_line}cat > \"{clip_file}\"\n",
        )
        write_exec(
            bin_dir / "wl-paste",
            f"#!/usr/bin/env bash\n{log_line}[ -f \"{clip_file}\" ] && cat \"{clip_file}\"\n",
        )

    def configure_local_os(self, os_name: str) -> None:
        write_exec(
            self.local_bin / "uname",
            f"#!/usr/bin/env bash\necho '{os_name}'\n",
        )
        self._install_clipboard_fakes(self.local_bin, self.local_clip)

    def configure_remote_os(self, os_name: str) -> None:
        write_exec(
            self.remote_bin / "uname",
            f"#!/usr/bin/env bash\necho '{os_name}'\n",
        )
        self._install_clipboard_fakes(self.remote_bin, self.remote_clip, self.remote_env_log)

    def make_wayland_dir(self, name: str, displays: tuple[str, ...] = ("wayland-1",)) -> Path:
        d = self.root / name
        d.mkdir(exist_ok=True)
        for disp in displays:
            self._sockets.append(make_unix_socket(d / disp))
            (d / f"{disp}.lock").write_text("lock")
        return d

    def run_clip(
        self,
        *args: str,
        extra_env: dict[str, str] | None = None,
        shell: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        env = {
            "PATH": f"{self.local_bin}:{os.environ['PATH']}",
            "HOME": str(self.home),
            "TMPDIR": str(self.root / "tmp"),
        }
        (self.root / "tmp").mkdir(exist_ok=True)
        if extra_env:
            env.update(extra_env)
        cmd = [shell, str(HELPER), *args] if shell else [str(HELPER), *args]
        return subprocess.run(cmd, env=env, capture_output=True, text=True)

    def test_push_macos_to_omarchy_discovers_wayland_and_preserves_utf8(self) -> None:
        remote_xdg = self.make_wayland_dir("remote-xdg", ("wayland-1",))
        payload = "héllo 🌍\nline two\n"
        self.local_clip.write_bytes(payload.encode("utf-8"))

        r = self.run_clip(
            "push",
            "omarchy",
            extra_env={"FAKE_REMOTE_XDG_RUNTIME_DIR": str(remote_xdg)},
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, "")
        self.assertEqual(r.stderr, "")
        self.assertEqual(self.remote_clip.read_bytes(), payload.encode("utf-8"))
        self.assertIn("omarchy.tailnet.ts.net", self.ssh_log.read_text())
        env_log = self.remote_env_log.read_text()
        self.assertIn("WAYLAND_DISPLAY=wayland-1", env_log)
        self.assertIn("text/plain;charset=utf-8", env_log)
        # Never writes clipboard files to HOME or TMPDIR.
        self.assertEqual(list(self.home.iterdir()), [])
        self.assertEqual(list((self.root / "tmp").iterdir()), [])

    def test_pull_from_omarchy_to_macos_preserves_exact_bytes(self) -> None:
        remote_xdg = self.make_wayland_dir("remote-xdg-pull", ("wayland-1",))
        payload = "no-trailing-newline — café"
        self.remote_clip.write_bytes(payload.encode("utf-8"))

        r = self.run_clip(
            "pull",
            "alice@omarchy.tailnet.ts.net",
            extra_env={"FAKE_REMOTE_XDG_RUNTIME_DIR": str(remote_xdg)},
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, "")
        self.assertEqual(self.local_clip.read_bytes(), payload.encode("utf-8"))
        self.assertIn("alice@omarchy.tailnet.ts.net", self.ssh_log.read_text())
        self.assertIn("--no-newline", self.remote_env_log.read_text())

    def test_pull_from_macos_to_omarchy_local_wayland_discovery(self) -> None:
        self.configure_local_os("Linux")
        self.configure_remote_os("Darwin")
        local_xdg = self.make_wayland_dir("local-xdg", ("wayland-1",))
        payload = "from macOS to Omarchy\n"
        self.remote_clip.write_bytes(payload.encode("utf-8"))

        r = self.run_clip(
            "pull",
            "studio",
            extra_env={"XDG_RUNTIME_DIR": str(local_xdg)},
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.local_clip.read_bytes(), payload.encode("utf-8"))
        self.assertIn("LC_CTYPE=UTF-8", self.remote_env_log.read_text())

    def test_refuses_non_tailnet_host_self_and_stopped_tailscale(self) -> None:
        self.local_clip.write_text("hello")
        for bad_host in ("example.com", "192.168.1.50", "macbook", "macbook.tailnet.ts.net"):
            with self.subTest(host=bad_host):
                if self.ssh_log.exists():
                    self.ssh_log.unlink()
                r = self.run_clip("push", bad_host)
                self.assertEqual(r.returncode, 1)
                self.assertFalse(self.ssh_log.exists(), "ssh must not be called")

        self.set_tailscale_status({"BackendState": "Stopped", "Peer": {}})
        r = self.run_clip("push", "omarchy")
        self.assertEqual(r.returncode, 1)
        self.assertIn("not running", r.stderr)
        self.assertFalse(self.ssh_log.exists())

        r = self.run_clip("push", "omarchy", extra_env={"FAKE_TAILSCALE_FAIL": "1"})
        self.assertEqual(r.returncode, 1)
        self.assertIn("tailscale status failed", r.stderr)

    def test_usage_and_injection_guards(self) -> None:
        for bad_args in (
            (),
            ("push",),
            ("push", "omarchy", "extra"),
            ("sync", "omarchy"),
            ("push", "-oProxyCommand=id"),
            ("push", "-bad@omarchy"),
            ("push", "a@b@omarchy"),
            ("push", "omarchy/evil"),
        ):
            with self.subTest(args=bad_args):
                r = self.run_clip(*bad_args)
                self.assertEqual(r.returncode, 2)
                self.assertFalse(self.ssh_log.exists())

        for bad_max in ("0", "00", "000", "016", "-5", "abc"):
            with self.subTest(bad_max=bad_max):
                r = self.run_clip("push", "omarchy", extra_env={"GW_CLIP_MAX_BYTES": bad_max})
                self.assertEqual(r.returncode, 2)

    def test_size_cap_enforced_without_logging_or_clobbering(self) -> None:
        remote_xdg = self.make_wayland_dir("remote-xdg-cap", ("wayland-1",))
        self.remote_clip.write_text("existing-remote")
        secret = "TOP_SECRET_PAYLOAD_1234567890"
        self.local_clip.write_text(secret)

        r = self.run_clip(
            "push",
            "omarchy",
            extra_env={
                "GW_CLIP_MAX_BYTES": "16",
                "FAKE_REMOTE_XDG_RUNTIME_DIR": str(remote_xdg),
            },
        )
        self.assertEqual(r.returncode, 1)
        self.assertIn("exceeds size limit (16 bytes)", r.stderr)
        self.assertNotIn("TOP_SECRET", r.stdout + r.stderr)
        self.assertFalse(self.ssh_log.exists(), "push must fail before opening ssh")
        self.assertEqual(self.remote_clip.read_text(), "existing-remote")

        # Pull size cap leaves local clipboard intact and never logs payload.
        self.local_clip.write_text("existing-local")
        self.remote_clip.write_text(secret)
        r = self.run_clip(
            "pull",
            "omarchy",
            extra_env={
                "GW_CLIP_MAX_BYTES": "16",
                "FAKE_REMOTE_XDG_RUNTIME_DIR": str(remote_xdg),
            },
        )
        self.assertEqual(r.returncode, 1)
        self.assertIn("exceeds size limit (16 bytes)", r.stderr)
        self.assertNotIn("TOP_SECRET", r.stdout + r.stderr)
        self.assertEqual(self.local_clip.read_text(), "existing-local")

        # Exact limit succeeds.
        exact = "0123456789abcdef"
        self.local_clip.write_text(exact)
        r = self.run_clip(
            "push",
            "omarchy",
            extra_env={
                "GW_CLIP_MAX_BYTES": "16",
                "FAKE_REMOTE_XDG_RUNTIME_DIR": str(remote_xdg),
            },
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.remote_clip.read_text(), exact)

    def test_invalid_utf8_and_nul_rejected_without_clobbering(self) -> None:
        remote_xdg = self.make_wayland_dir("remote-xdg-utf8", ("wayland-1",))
        self.remote_clip.write_text("keep-remote")

        for bad_bytes in (b"\xff\xfe\xfd", b"secret\x00binary"):
            with self.subTest(bad_bytes=bad_bytes):
                if self.ssh_log.exists():
                    self.ssh_log.unlink()
                self.local_clip.write_bytes(bad_bytes)
                r = self.run_clip(
                    "push",
                    "omarchy",
                    extra_env={"FAKE_REMOTE_XDG_RUNTIME_DIR": str(remote_xdg)},
                )
                self.assertEqual(r.returncode, 1)
                self.assertIn("not valid UTF-8 text", r.stderr)
                self.assertNotIn("secret", r.stdout + r.stderr)
                self.assertFalse(self.ssh_log.exists())
                self.assertEqual(self.remote_clip.read_text(), "keep-remote")

        self.local_clip.write_text("keep-local")
        self.remote_clip.write_bytes(b"\x80\x81\x82")
        r = self.run_clip(
            "pull",
            "omarchy",
            extra_env={"FAKE_REMOTE_XDG_RUNTIME_DIR": str(remote_xdg)},
        )
        self.assertEqual(r.returncode, 1)
        self.assertIn("not valid UTF-8 text", r.stderr)
        self.assertEqual(self.local_clip.read_text(), "keep-local")

    def test_remote_wayland_session_errors_and_explicit_display(self) -> None:
        empty_xdg = self.root / "empty-xdg"
        empty_xdg.mkdir()
        self.local_clip.write_text("hello")

        r = self.run_clip(
            "push",
            "omarchy",
            extra_env={"FAKE_REMOTE_XDG_RUNTIME_DIR": str(empty_xdg)},
        )
        self.assertEqual(r.returncode, 1)
        self.assertIn("no active remote Wayland session", r.stderr)

        multi_xdg = self.make_wayland_dir("multi-xdg", ("wayland-1", "wayland-2"))
        r = self.run_clip(
            "push",
            "omarchy",
            extra_env={"FAKE_REMOTE_XDG_RUNTIME_DIR": str(multi_xdg)},
        )
        self.assertEqual(r.returncode, 1)
        self.assertIn("multiple remote Wayland displays", r.stderr)
        self.assertIn("on the remote side or remove stale sockets", r.stderr)

        r = self.run_clip(
            "push",
            "omarchy",
            extra_env={
                "FAKE_REMOTE_XDG_RUNTIME_DIR": str(multi_xdg),
                "FAKE_REMOTE_WAYLAND_DISPLAY": "wayland-2",
            },
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("WAYLAND_DISPLAY=wayland-2", self.remote_env_log.read_text())

        r = self.run_clip(
            "push",
            "omarchy",
            extra_env={
                "FAKE_REMOTE_XDG_RUNTIME_DIR": str(multi_xdg),
                "FAKE_REMOTE_WAYLAND_DISPLAY": "wayland-missing",
            },
        )
        self.assertEqual(r.returncode, 1)
        self.assertIn("remote Wayland socket not found", r.stderr)

    def test_empty_clipboard_refused_without_clobbering(self) -> None:
        remote_xdg = self.make_wayland_dir("remote-xdg-empty", ("wayland-1",))
        self.local_clip.write_bytes(b"")
        self.remote_clip.write_text("keep-remote")

        r = self.run_clip(
            "push",
            "omarchy",
            extra_env={"FAKE_REMOTE_XDG_RUNTIME_DIR": str(remote_xdg)},
        )
        self.assertEqual(r.returncode, 1)
        self.assertIn("local clipboard is empty", r.stderr)
        self.assertFalse(self.ssh_log.exists(), "push must refuse empty clipboard before ssh")
        self.assertEqual(self.remote_clip.read_text(), "keep-remote")

        # Pull with empty remote clipboard leaves local clipboard untouched.
        self.local_clip.write_text("keep-local")
        self.remote_clip.write_bytes(b"")
        r = self.run_clip(
            "pull",
            "omarchy",
            extra_env={"FAKE_REMOTE_XDG_RUNTIME_DIR": str(remote_xdg)},
        )
        self.assertEqual(r.returncode, 1)
        self.assertIn("remote clipboard is empty", r.stderr)
        self.assertEqual(self.local_clip.read_text(), "keep-local")

    def test_ssh_stderr_streams_live_and_pull_detaches_stdin(self) -> None:
        remote_xdg = self.make_wayland_dir("remote-xdg-stream", ("wayland-1",))
        self.local_clip.write_text("push-stream-ok")
        self.remote_clip.write_text("pull-stream-ok")

        for mode in ("push", "pull"):
            with self.subTest(mode=mode):
                gate = self.state / f"gate-{mode}"
                if gate.exists():
                    gate.unlink()
                env = {
                    "PATH": f"{self.local_bin}:{os.environ['PATH']}",
                    "HOME": str(self.home),
                    "TMPDIR": str(self.root / "tmp"),
                    "FAKE_REMOTE_XDG_RUNTIME_DIR": str(remote_xdg),
                    "FAKE_SSH_STDERR_MSG": "To authenticate, visit: https://login.tailscale.example/a/123",
                    "FAKE_SSH_WAIT_FILE": str(gate),
                }
                (self.root / "tmp").mkdir(exist_ok=True)
                proc = subprocess.Popen(
                    [str(HELPER), mode, "omarchy"],
                    env=env,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                try:
                    # Must receive the reauth prompt BEFORE releasing the gate.
                    line = proc.stderr.readline()
                    self.assertIn("https://login.tailscale.example/a/123", line)
                    gate.write_text("go")
                    out, rest_err = proc.communicate(timeout=5)
                    self.assertEqual(proc.returncode, 0, rest_err)
                    self.assertEqual(out, "")
                finally:
                    if proc.poll() is None:
                        proc.kill()
                        proc.wait()

        ssh_args = self.ssh_log.read_text().splitlines()
        self.assertIn("-n", ssh_args, "pull must pass -n to ssh")

    def test_bash_32_compatible_invocation(self) -> None:
        if not Path("/bin/bash").is_file():
            self.skipTest("/bin/bash not present")
        remote_xdg = self.make_wayland_dir("remote-xdg-b32", ("wayland-1",))
        self.local_clip.write_text("bash-3.2-ok")
        r = self.run_clip(
            "push",
            "omarchy",
            extra_env={"FAKE_REMOTE_XDG_RUNTIME_DIR": str(remote_xdg)},
            shell="/bin/bash",
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.remote_clip.read_text(), "bash-3.2-ok")


if __name__ == "__main__":
    unittest.main()
