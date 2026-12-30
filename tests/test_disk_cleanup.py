#!/usr/bin/env python3
"""Hostile fixtures for disk-cleanup/disk-cleanup.sh.

Every tool that could change anything (docker, npm, and the rest) is a logging
fake on a closed PATH, in a synthetic HOME. "Nothing changed" is proved by the
command log and the surviving files. Prompts run on a real pseudo-terminal.
"""

import errno
import os
import pty
import select
import shutil
import signal
import stat
import subprocess
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
with tempfile.TemporaryDirectory() as _probe:
    (Path(_probe) / "Case").touch()
    CASE_INSENSITIVE = (Path(_probe) / "case").exists()
DIR = ROOT / "disk-cleanup"
SCRIPT = DIR / "disk-cleanup.sh"
VECTORS = DIR / "test-lane-vectors.tsv"
DOC = ROOT / "docs" / "disk-cleanup.md"

SYSTEM_TOOLS = (
    "awk bash cat cksum cut date df du find grep head mkdir mktemp nice ps "
    "readlink rm sed sleep sort tail touch tr wc xargs"
).split()

FAKE_DOCKER = r"""#!/bin/bash
printf 'docker %s\n' "$*" >>"$FAKE_LOG"
state="$FAKE_STATE/docker"
case "$1 ${2:-}" in
  "context inspect") cat "$state/host" ;;
  "info --format") [[ ! -f "$state/down" ]] || exit 1; echo 29.0.0 ;;
  "buildx version") [[ ! -f "$state/no-buildx" ]] || exit 1; echo github.com/docker/buildx v0.38 ;;
  "buildx inspect") printf 'Name:          default\nDriver:        %s\n' "$(cat "$state/driver")" ;;
  "system df") cat "$state/df" ;;
  "image ls") cat "$state/images" ;;
  "ps --all")
    cat "$state/containers"
    # Something starts between the question and the answer.
    [[ ! -f "$state/change-after-first-list" ]] || echo "new-container" >>"$state/containers"
    ;;
  "builder prune") printf 'ID\tRECLAIMABLE\tSIZE\nabc\ttrue\t1GB\nTotal:\t1.2GB\n' ;;
  "image prune") printf 'Deleted Images:\nTotal reclaimed space: 5GB\n' ;;
  *) echo "fake docker: unexpected: $*" >&2; exit 99 ;;
esac
"""

FAKE_NPM = r"""#!/bin/bash
printf 'npm %s\n' "$*" >>"$FAKE_LOG"
case "$1 ${2:-}" in
  "config get") cat "$FAKE_STATE/npm-cache-path" ;;
  "cache clean") rm -rf "$HOME/.npm/_cacache" ;;
  *) echo "fake npm: unexpected: $*" >&2; exit 99 ;;
esac
"""

STEPS = """\
dc_adapter_steps() {
  dc_step auto tool npm-cache "npm cache"
  dc_step auto tool docker-build-cache "Docker build cache"
  dc_step ask tool docker-images "Unused Docker images"
  dc_step ask any trash "Trash"
}
DC_TRASH_DIR="$HOME/.Trash"
DC_LOW_SPACE_HINT="Try the hint."
"""

MUTATING = ("prune", "cache clean", "rm -rf", "volume")


class Fixture(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.tmp = self.root / "tmp"
        self.tmp.mkdir()
        self.state = self.root / "state"
        (self.state / "docker").mkdir(parents=True)
        self.log = self.root / "log"
        self.log.touch()
        for tool in SYSTEM_TOOLS:
            found = shutil.which(tool, path="/bin:/usr/bin:/usr/sbin:/sbin")
            self.assertIsNotNone(found, tool)
            (self.bin / tool).symlink_to(found)
        self.env = {
            "HOME": str(self.home),
            "PATH": str(self.bin),
            "TMPDIR": str(self.tmp),
            "FAKE_LOG": str(self.log),
            "FAKE_STATE": str(self.state),
            "GROUNDWORK_DISK_NPM_CLEAN_MIB": "1",
        }
        self.write_tool("docker", FAKE_DOCKER)
        self.write_tool("npm", FAKE_NPM)
        self.docker_state(
            host="unix:///run/docker.sock\n",
            driver="docker\n",
            df=(
                "Images|12|2|9GB|5GB (55%)\n"
                "Containers|2|2|1MB|0B (0%)\n"
                "Local Volumes|3|1|40GB|30GB (75%)\n"
                "Build Cache|40|0|7GB|7GB\n"
            ),
            images="sha256:aaa\nsha256:bbb\n",
            containers="c1\n",
        )
        (self.state / "npm-cache-path").write_text(f"{self.home}/.npm\n")
        self.fill(self.home / ".npm/_cacache/blob", 2048)
        self.fill(self.home / ".Trash/old-report.pdf", 16)
        self.steps = self.root / "steps.sh"
        self.steps.write_text(STEPS)
        # The lane scan must see this fixture, never the host's real test runs.
        self.fake_ps("  1 /sbin/init\n")

    def fake_ps(self, listing, fail=False):
        real = shutil.which("ps", path="/bin:/usr/bin")
        (self.state / "ps-listing").write_text(listing)
        body = '#!/bin/bash\n'
        # Only the lane scan uses command=; the bounded runner keeps the real ps.
        body += 'for arg in "$@"; do\n  if [[ "$arg" == *command=* ]]; then\n'
        body += '    exit 1\n' if fail else '    cat "$FAKE_STATE/ps-listing"; exit 0\n'
        body += '  fi\ndone\n'
        body += f'exec {real} "$@"\n'
        self.write_tool("ps", body)

    def write_tool(self, name, body):
        path = self.bin / name
        if path.exists() or path.is_symlink():
            path.unlink()
        path.write_text(body)
        path.chmod(path.stat().st_mode | stat.S_IEXEC)

    def docker_state(self, **files):
        for name, text in files.items():
            (self.state / "docker" / name).write_text(text)

    def fill(self, path, kib):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * (kib * 1024))

    def commands(self):
        return self.log.read_text().splitlines()

    def npm_clean(self):
        return f"npm cache clean --force --cache {self.home}/.npm"

    def assert_no_mutation(self):
        for line in self.commands():
            for word in MUTATING:
                self.assertNotIn(word, line)
        self.assertTrue((self.home / ".npm/_cacache/blob").exists())
        self.assertTrue((self.home / ".Trash/old-report.pdf").exists())

    @staticmethod
    def _kill_process_group(pid):
        try:
            os.killpg(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    def run_script(self, *args, env=None, stdin=subprocess.DEVNULL, timeout=60):
        merged = dict(self.env, **(env or {}))
        process = subprocess.Popen(
            [str(SCRIPT), *args],
            env=merged,
            stdin=stdin,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except BaseException:
            self._kill_process_group(process.pid)
            process.kill()
            process.communicate()
            raise
        finally:
            self._kill_process_group(process.pid)
        return subprocess.CompletedProcess(process.args, process.returncode, stdout, stderr)

    def run_steps(self, *args, env=None, timeout=60):
        return self.run_script("run", "--steps", str(self.steps), *args, env=env, timeout=timeout)

    def run_pty(self, *args, answers=(), env=None, timeout=60, interrupt_on=None, interrupt_when=None, before_answer=None):
        """Drive the prompts on a real terminal. Returns (exit status, output)."""
        merged = dict(self.env, **(env or {}))
        pid, master = pty.fork()
        if pid == 0:
            os.execve(str(SCRIPT), [str(SCRIPT), "run", "--steps", str(self.steps), *args], merged)
        output = b""
        pending = list(answers)
        answered = 0
        interrupted = False
        deadline = time.monotonic() + timeout
        status = None
        master_closed = False
        try:
            while time.monotonic() < deadline:
                ready, _, _ = select.select([master], [], [], 0.2)
                if ready:
                    try:
                        chunk = os.read(master, 65536)
                    except OSError as error:
                        if error.errno == errno.EIO:
                            break
                        raise
                    if not chunk:
                        break
                    output += chunk
                if pending and output.count(b"[y/N] ") + output.count(b"Please answer") > answered:
                    if before_answer and answered in before_answer:
                        before_answer[answered]()
                    answered += 1
                    os.write(master, pending.pop(0))
                due = interrupt_on and interrupt_on.encode() in output
                if not due and interrupt_when is not None:
                    due = interrupt_when()
                if due and not interrupted:
                    interrupted = True
                    os.write(master, b"\x03")
            else:
                self._kill_process_group(pid)
                self.fail(f"timed out; output so far: {output!r}")
            os.close(master)
            master_closed = True
            _, status = os.waitpid(pid, 0)
        finally:
            if not master_closed:
                os.close(master)
            self._kill_process_group(pid)
            if status is None:
                try:
                    os.waitpid(pid, 0)
                except ChildProcessError:
                    pass
        code = os.WEXITSTATUS(status) if os.WIFEXITED(status) else 128 + os.WTERMSIG(status)
        return code, output.decode(errors="replace").replace("\r\n", "\n")


class UsageTest(Fixture):
    def test_help_runs_no_tool_and_exits_zero(self):
        for args in (("--help",), ("-h",), ("run", "--help")):
            result = self.run_script(*args)
            self.assertEqual(result.returncode, 0, args)
            self.assertIn("--dry-run", result.stdout)
        self.assertEqual(self.commands(), [])

    def test_bad_usage_exits_64_and_changes_nothing(self):
        for args in (
            (),
            ("frobnicate",),
            ("run",),
            ("run", "--steps"),
            ("run", "--steps", str(self.steps), "--yes"),
            ("run", "--steps", str(self.steps), "extra"),
            ("run", "--steps", str(self.steps), "--dry-run", "--report-only"),
            ("never-touch", "extra"),
            ("check-path",),
            ("check-command", "docker"),
            ("check-command", "--"),
            ("test-lanes", "extra"),
        ):
            result = self.run_script(*args)
            self.assertEqual(result.returncode, 64, args)
        self.assertEqual(self.commands(), [])
        self.assert_no_mutation()

    def test_bad_threshold_override_exits_64(self):
        for value in ("0", "abc", "-1", "9999999999"):
            result = self.run_steps(env={"GROUNDWORK_DISK_NPM_CLEAN_MIB": value})
            self.assertEqual(result.returncode, 64, value)
        self.assertEqual(self.commands(), [])

    def test_invalid_steps_file_changes_nothing(self):
        cases = {
            "missing adapter function": "true\n",
            "syntax error": "dc_adapter_steps() {\n",
            "bad level": 'dc_adapter_steps() { dc_step always tool npm-cache "x"; }\n',
            "bad lane": 'dc_adapter_steps() { dc_step auto sometimes npm-cache "x"; }\n',
            "bad id": 'dc_adapter_steps() { dc_step auto tool "npm cache" "x"; }\n',
            "no functions": 'dc_adapter_steps() { dc_step auto tool nothing-here "x"; }\n',
        }
        for name, body in cases.items():
            self.steps.write_text(body)
            result = self.run_steps()
            self.assertEqual(result.returncode, 1, name)
            self.assertIn("Nothing was changed", result.stderr, name)
        self.steps.unlink()
        self.assertEqual(self.run_steps().returncode, 1)
        self.assertEqual(self.commands(), [])
        self.assert_no_mutation()


class NeverTouchTest(Fixture):
    def setUp(self):
        super().setUp()
        (self.home / ".ssh").mkdir()
        (self.home / "project/.git").mkdir(parents=True)
        (self.home / "project/src").mkdir()
        (self.home / "safe").mkdir()
        (self.home / "link-to-ssh").symlink_to(self.home / ".ssh")

    def protected(self, path):
        return self.run_script("check-path", str(path)).returncode == 1

    def test_named_paths_their_contents_and_their_parents(self):
        for path in (
            "~/.t3", "~/.t3/state/db", "~/.aws", "~/.aws/credentials", "~/.ssh", "~/.ssh/id_ed25519",
            "~/.config/gh", "~/.config/gh/hosts.yml", "~/.config", "~/code", "~/code/app",
            "~/.colima", "~/.lima/default/diffdisk", "/var/lib/docker/volumes/db/_data",
            "~", "/",
        ):
            self.assertTrue(self.protected(path), path)

    def test_git_pnpm_docker_and_checkouts_anywhere(self):
        for path in (
            self.home / "project", self.home / "project/src", self.home / "project/src/new-file",
            self.home / "project/.git/config", self.home / "elsewhere/.git/objects",
            self.home / "Library/pnpm/store/v11", self.home / ".local/share/pnpm/store",
            self.home / "work/.pnpm-store/v3", self.home / "x/docker/volumes/db",
        ):
            self.assertTrue(self.protected(path), path)

    def test_a_symlink_cannot_hide_a_protected_path(self):
        self.assertTrue(self.protected(self.home / "link-to-ssh"))
        self.assertTrue(self.protected(self.home / "link-to-ssh/id"))
        self.assertTrue(self.protected(self.home / "safe/../.ssh"))
        self.assertTrue(self.protected(self.home / "nothing-here/../.ssh"))
        (self.home / "dangling-to-aws").symlink_to(self.home / ".aws")
        (self.home / "safe/rel-to-aws").symlink_to("../.aws")
        (self.home / "loop").symlink_to(self.home / "loop")
        self.assertTrue(self.protected(self.home / "dangling-to-aws/credentials"))
        self.assertTrue(self.protected(self.home / "safe/rel-to-aws/credentials"))
        self.assertTrue(self.protected(self.home / "loop/child"))

    def test_a_path_ending_in_a_dot_means_the_folder_it_names(self):
        for path in (".", "..", "~/.", "~/..", "/.", "/..", "~/safe/..", "~/safe/../.", f"{self.home}/safe/..",
                     "~/.ssh/.", "~/.ssh/.."):
            self.assertTrue(self.protected(path), path)
        for path in ("~/safe/.", "~/safe/x/..", f"{self.home}/safe/."):
            (self.home / "safe/x").mkdir(exist_ok=True)
            self.assertFalse(self.protected(path), path)
        for operand in (["--cache", "."], ["--cache", ".."], ["--cache=."], ["--cache=.."], ["--cache", "~/safe/.."]):
            result = self.run_script("check-command", "--", "npm", "cache", "clean", "--force", *operand)
            self.assertEqual(result.returncode, 1, operand)

    def test_repeated_slashes_and_trailing_slash_home_cannot_bypass_checks(self):
        (self.home / "link-double-slash").symlink_to(f"{self.home}//.aws")
        for path in (
            f"{self.home}//.aws",
            f"{self.home}///code///app",
            "~/.config//gh",
            f"{self.home}/x/docker//volumes/db",
            f"{self.home}/x/pnpm//store/v10",
            "~/safe///../.ssh",
            f"{self.home}/link-double-slash/credentials",
        ):
            self.assertTrue(self.protected(path), path)
        for trailing_home in (f"{self.home}/", f"{self.home}///"):
            env = {"HOME": trailing_home}
            for path in ("~/.aws", f"{self.home}/.aws", "~/.ssh/id", "~", trailing_home):
                result = self.run_script("check-path", path, env=env)
                self.assertEqual(result.returncode, 1, (trailing_home, path))
            result = self.run_script("check-path", f"{self.home}/safe", env=env)
            self.assertEqual(result.returncode, 0, (trailing_home, "safe"))

    def test_ordinary_paths_pass(self):
        for path in (self.home / "safe", self.home / "safe/x", self.home / ".npm", self.home / ".Trash/x", self.tmp):
            self.assertFalse(self.protected(path), path)

    def test_a_missing_or_empty_list_stops_everything(self):
        with tempfile.TemporaryDirectory() as temp:
            copy = Path(temp) / "disk-cleanup"
            shutil.copytree(DIR, copy)
            script = copy / "disk-cleanup.sh"
            listing = copy / "never-touch.tsv"
            for broken in ("missing", "empty", "only comments"):
                if listing.exists():
                    listing.unlink()
                if broken == "empty":
                    listing.write_text("")
                if broken == "only comments":
                    listing.write_text("# nothing\n")
                for args in (["check-path", str(self.home / ".ssh/id")], ["never-touch"],
                             ["check-command", "--", "npm", "cache", "clean", "--force"],
                             ["run", "--steps", str(self.steps)]):
                    result = subprocess.run([str(script), *args], env=self.env, stdin=subprocess.DEVNULL,
                                            capture_output=True, text=True)
                    self.assertEqual(result.returncode, 1, (broken, args))
                    self.assertIn("never-touch list is missing or empty", result.stderr, (broken, args))
        self.assertEqual(self.commands(), [])
        self.assert_no_mutation()

    def test_an_entry_that_cannot_be_resolved_protects_rather_than_passes(self):
        (self.home / ".aws").symlink_to(self.home / ".aws")
        self.assertTrue(self.protected(self.home / "safe"))

    @unittest.skipUnless(CASE_INSENSITIVE, "this volume is case-sensitive")
    def test_a_case_variant_of_a_listed_path_is_the_same_path(self):
        (self.home / ".config/gh").mkdir(parents=True)
        (self.home / "code").mkdir()
        (self.home / "code/app").mkdir()
        home_upper = str(self.home.parent / self.home.name.upper())
        parent_upper = str(self.root.parent / self.root.name.upper())
        for path in ("~/.SSH", "~/.SSH/id", "~/.Ssh/new", "~/CODE", "~/Code/app", "~/Code/new-file",
                     "~/.CONFIG/GH", "~/.Config", "~/.CONFIG/GH/hosts.yml",
                     home_upper, parent_upper):
            self.assertTrue(self.protected(path), path)
        self.assertFalse(self.protected("~/.CONFIG/other"))
        # Differently-cased home and parent are still protected even when no listed entry exists yet.
        empty_root = self.root / "emptycase"
        empty_home = empty_root / "home"
        empty_home.mkdir(parents=True)
        for path in (str(empty_root / "HOME"), str(self.root / "EMPTYCASE")):
            result = self.run_script("check-path", path, env={"HOME": str(empty_home)})
            self.assertEqual(result.returncode, 1, path)
        for operand in ("~/.SSH", home_upper, parent_upper):
            result = self.run_script("check-command", "--", "npm", "cache", "clean", "--force", "--cache", operand)
            self.assertEqual(result.returncode, 1, operand)

    def test_a_folder_holding_home_is_protected(self):
        self.assertTrue(self.protected(self.root))

    def test_a_dotfiles_repo_at_home_does_not_protect_everything(self):
        (self.home / ".git").mkdir()
        self.assertFalse(self.protected(self.home / "safe/x"))
        self.assertTrue(self.protected(self.home / ".git/config"))

    def test_commands(self):
        refused = (
            ["docker", "volume", "prune"],
            ["docker", "volume", "rm", "db"],
            ["docker", "system", "prune", "--volumes"],
            ["docker", "system", "prune", "-a"],
            ["docker", "image", "prune", "--volumes"],
            ["docker", "builder", "prune", "--volumes=true"],
            ["docker", "builder", "prune"],
            ["docker", "image", "prune", "--all", "--force", "--filter", "label=x"],
            ["docker", "rmi", "x"],
            ["/usr/bin/docker", "builder", "prune", "--all", "--force", "--filter", "until=168h"],
            ["pnpm", "store", "path"],
            ["pnpm", "store", "prune", "--force"],
            ["pnpm", "install"],
            ["sudo", "-n", "pnpm", "store", "prune"],
            ["mise", "exec", "--", "bash"],
            ["mise", "prune"],
            ["mise", "install"],
            ["mise", "cache", "clear", "--extra"],
            ["sudo", "-n", "mise", "cache", "clear"],
            ["rm", "-rf", "~/.ssh"],
            ["rm", "-rf", ".ssh"],
            ["rm", "-rf", f"{self.home}/.aws"],
            ["rm", "-rf", f"{self.home}/project/src"],
            ["find", f"{self.home}/code", "-delete"],
            ["unknown-tool", "x"],
            ["brew", f"--path={self.home}/.ssh"],
            ["brew", "ruby", "-e", "FileUtils.rm_rf(File.expand_path('~/.ssh'))"],
            ["npm", "exec", "--", "bash", "-c", "rm -rf ~/.ssh"],
            ["npm", "run", "anything"],
            ["npm", "cache", "clean"],
            ["npm", "cache", "clean", "--force", "--cache=.ssh"],
            ["npm", "cache", "clean", "--force", "--cache=code"],
            ["npm", "cache", "clean", "--force", "--cache", ".aws"],
            ["xcrun", "python3", "-c", "print(1)"],
            ["xcrun", "simctl", "spawn", "booted", "rm"],
            ["paccache", "-r", "-c", ".ssh"],
            ["paccache", f"-c{self.home}/.ssh"],
            ["paccache", "-c.ssh"],
            ["paccache", "-ccode"],
            ["bash", "-c", "rm -rf ~/.ssh"],
            ["env", "rm", "-rf", "x"],
            ["nice", "rm", "-rf", ".ssh"],
            ["nice", "-n", "10", "rm", "-rf", ".ssh"],
            ["timeout", "60", "docker", "volume", "prune", "--force"],
            ["command", "rm", "-rf", ".ssh"],
            ["busybox", "rm", "-rf", ".ssh"],
            ["python3", "-c", "x"],
            ["python3.12", "-c", "x"],
            ["sudo", "paccache", "-r"],
            ["sudo", "-n", "rm", "-rf", "/"],
            ["sudo", "-n", "docker", "volume", "prune"],
            ["sudo", "-n", "-E", "docker", "volume", "prune"],
            ["sudo", "-n", "--", "docker", "volume", "prune"],
            ["sudo", "-n", "-u", "root", "rm", "-rf", ".ssh"],
            ["sudo", "-n", "env", "rm", "-rf", "x"],
            ["/usr/bin/sudo", "-n", "paccache", "-ruk1"],
            ["sudo"],
            ["sudo", "-n"],
        )
        for argv in refused:
            result = self.run_script("check-command", "--", *argv)
            self.assertEqual(result.returncode, 1, argv)
            self.assertIn("refused", result.stdout, argv)
        allowed = (
            ["docker", "builder", "prune", "--all", "--force", "--filter", "until=168h"],
            ["docker", "image", "prune", "--all", "--force"],
            ["mise", "cache", "clear"],
            ["pnpm", "store", "prune"],
            ["npm", "cache", "clean", "--force"],
            ["npm", "cache", "clean", "--force", "--cache", f"{self.home}/.npm"],
        )
        for argv in allowed:
            self.assertEqual(self.run_script("check-command", "--", *argv).returncode, 0, argv)

    def test_a_steps_file_names_exact_commands(self):
        self.steps.write_text(textwrap.dedent("""\
            dc_adapter_steps() {
              dc_allow_command sudo -n apt-get clean
              dc_allow_command yay -Sc --aur --noconfirm
              dc_allow_command xcrun simctl delete unavailable
              dc_allow_command_prefix xcrun simctl runtime delete
              dc_allow_command_prefix paccache -r
            }
            """))
        def check(*argv):
            return self.run_script("check-command", "--steps", str(self.steps), "--", *argv).returncode
        for argv in (
            ["sudo", "-n", "apt-get", "clean"],
            ["yay", "-Sc", "--aur", "--noconfirm"],
            ["xcrun", "simctl", "delete", "unavailable"],
            ["xcrun", "simctl", "runtime", "delete", "ABC-123"],
            ["paccache", "-r", "-k1"],
        ):
            self.assertEqual(check(*argv), 0, argv)
        for argv in (
            ["apt-get", "clean"],
            ["sudo", "-n", "apt-get", "autoremove"],
            ["yay", "-Sc"],
            ["yay", "-Sc", "--aur", "--noconfirm", "--extra"],
            ["xcrun", "simctl", "delete", "all"],
            ["xcrun", "simctl", "runtime", "delete", ".ssh"],
            ["paccache", "-r", "-c.ssh"],
            ["paccache", "-r", "-ccode"],
            ["paccache", "-r", "-c", "code"],
            ["paccache", "-rk1"],
        ):
            self.assertEqual(check(*argv), 1, argv)

    def test_a_steps_file_cannot_name_a_wrapper_or_a_protected_path(self):
        for declaration in (
            "dc_allow_command env rm -rf x",
            "dc_allow_command_prefix nice",
            "dc_allow_command python3.12 -c x",
            "dc_allow_command_prefix bash",
            "dc_allow_command rm -rf .ssh",
            'dc_allow_command rm -rf "$HOME/code"',
            "dc_allow_command logged .",
            "dc_allow_command logged ..",
            "dc_allow_command logged .ssh",
            'dc_allow_command logged "$HOME/.ssh/id"',
            'dc_allow_command logged --path="$HOME/.aws"',
            "dc_allow_command logged -c.ssh",
            'dc_allow_command_prefix logged "$HOME/code/app"',
            "dc_allow_command docker volume prune",
            "dc_allow_command docker system prune",
            "dc_allow_command pnpm store path",
            "dc_allow_command sudo apt-get clean",
            "dc_allow_command",
        ):
            self.steps.write_text(f"dc_adapter_steps() {{ {declaration}; }}\n")
            result = self.run_steps()
            self.assertEqual(result.returncode, 1, declaration)
            self.assertIn("Nothing was changed", result.stderr, declaration)
        self.assertEqual(self.commands(), [])

    def test_a_steps_file_cannot_weaken_a_shared_step(self):
        for declaration, reason in (
            ('dc_step auto any trash "Trash"', "must ask first"),
            ('dc_step auto tool trash "Trash"', "must ask first"),
            ('dc_step auto tool docker-images "Images"', "must ask first"),
            ('dc_step auto any docker-build-cache "Cache"', "must stand down"),
            ('dc_step ask any docker-images "Images"', "must stand down"),
            ('dc_step auto any npm-cache "npm"', "must stand down"),
            ('dc_step auto any mise-cache "mise"', "must stand down"),
            ('dc_step auto any pnpm-store "pnpm"', "must stand down"),
        ):
            self.steps.write_text(f"dc_adapter_steps() {{ {declaration}; }}\nDC_TRASH_DIR=\"$HOME/.Trash\"\n")
            result = self.run_steps()
            self.assertEqual(result.returncode, 1, declaration)
            self.assertIn(reason, result.stderr, declaration)
        self.assert_no_mutation()

    def test_no_tool_that_can_delete_volumes_can_be_named(self):
        for argv in (
            ["docker-compose", "down", "-v"], ["docker-compose", "down", "--volumes"],
            ["podman", "volume", "prune", "--force"], ["podman", "system", "prune", "--volumes"],
            ["podman", "image", "prune"], ["nerdctl", "volume", "prune"], ["colima", "delete", "--force"],
            ["limactl", "delete", "default"], ["anything", "--volumes"], ["anything", "volume-prune"],
        ):
            self.assertEqual(self.run_script("check-command", "--", *argv).returncode, 1, argv)
            words = " ".join(argv)
            self.steps.write_text(f"dc_adapter_steps() {{ dc_allow_command {words}; }}\n")
            result = self.run_steps()
            self.assertEqual(result.returncode, 1, argv)
            self.assertIn("Nothing was changed", result.stderr, argv)

    def test_a_refusal_says_why(self):
        for argv, reason in (
            (["nice", "rm", "-rf", ".ssh"], "could run anything"),
            (["env", "rm", "-rf", "x"], "could run anything"),
            (["sudo", "-n", "env", "rm"], "could run anything"),
            (["sudo", "paccache", "-r"], "sudo -n COMMAND"),
            (["sudo", "-n", "-E", "paccache", "-r"], "sudo -n COMMAND"),
            (["sudo", "-n", "--", "paccache", "-r"], "sudo -n COMMAND"),
            (["unknown-tool"], "do not name this exact command"),
            (["npm", "exec", "--", "ls"], "do not name this exact command"),
            (["/usr/bin/docker", "image", "prune"], "without a path"),
        ):
            self.assertIn(reason, self.run_script("check-command", "--", *argv).stdout, argv)

    def test_a_folder_named_like_a_subcommand_does_not_stop_a_named_command(self):
        (self.home / "builder/.git").mkdir(parents=True)
        (self.home / "cache/.git").mkdir(parents=True)
        (self.home / "c/.git").mkdir(parents=True)
        (self.home / "uk1/.git").mkdir(parents=True)
        self.assertEqual(self.run_script("check-command", "--", "docker", "builder", "prune", "--all", "--force",
                                         "--filter", "until=168h").returncode, 0)
        self.assertEqual(self.run_script("check-command", "--", "npm", "cache", "clean", "--force").returncode, 0)
        self.steps.write_text(textwrap.dedent("""\
            dc_adapter_steps() {
              dc_allow_command yay -Sc --aur --noconfirm
              dc_allow_command sudo -n paccache -ruk1 --nocolor
            }
            """))
        for argv in (["yay", "-Sc", "--aur", "--noconfirm"], ["sudo", "-n", "paccache", "-ruk1", "--nocolor"]):
            result = self.run_script("check-command", "--steps", str(self.steps), "--", *argv)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_a_later_argument_is_always_checked_whatever_its_spelling(self):
        (self.home / "cache/.git").mkdir(parents=True)
        (self.home / ".ssh").mkdir(exist_ok=True)
        (self.home / "store").symlink_to(self.home / ".ssh")
        for operand in (["--cache", "cache"], ["--cache=cache"], ["--cache", "store"], ["--cache", f"{self.home}/cache"],
                        ["-ccache"], ["cache"]):
            result = self.run_script("check-command", "--", "npm", "cache", "clean", "--force", *operand)
            self.assertEqual(result.returncode, 1, operand)

    def test_a_file_remover_can_never_be_named(self):
        for tool in ("rm", "rmdir", "mv", "unlink", "shred", "truncate", "dd", "tee", "rsync", "tar"):
            self.assertEqual(self.run_script("check-command", "--", tool, "x").returncode, 1, tool)
            self.steps.write_text(f'dc_adapter_steps() {{ dc_allow_command {tool} x; }}\n')
            result = self.run_steps()
            self.assertEqual(result.returncode, 1, tool)
            self.assertIn("Nothing was changed", result.stderr, tool)

    def test_a_separator_or_newline_cannot_add_a_named_command(self):
        (self.home / "cache/.git").mkdir(parents=True)
        for declaration in (
            r"""dc_allow_command logged --$'\n'"npm"$'\037'"exec"$'\037'"x" """,
            r"""dc_allow_command logged "ok"$'\037'"--delete" """,
            r"""dc_allow_command_prefix logged $'\n'"npm" """,
        ):
            self.steps.write_text(f"dc_adapter_steps() {{ {declaration}; }}\n")
            result = self.run_script("check-command", "--steps", str(self.steps), "--", "npm", "exec", "x")
            self.assertEqual(result.returncode, 1, declaration)
            self.assertIn("newline or a unit separator", result.stderr, declaration)
        result = self.run_script("check-command", "--", "docker\037image\037prune\037--all\037--force")
        self.assertEqual(result.returncode, 1)
        self.assertIn("newline or a unit separator", result.stdout)

    def test_a_home_folder_named_like_a_duration_breaks_nothing(self):
        (self.home / ".ssh").mkdir(exist_ok=True)
        (self.home / "168h").symlink_to(self.home / ".ssh")
        self.assertEqual(self.run_script("never-touch").returncode, 0)
        self.assertEqual(self.run_script("check-path", str(self.home / "safe")).returncode, 0)
        self.assertEqual(self.run_script("test-lanes").returncode, 10)
        self.assertEqual(self.run_script("check-command", "--", "docker", "builder", "prune", "--all", "--force",
                                         "--filter", "until=168h").returncode, 0)

    def test_a_pnpm_store_anywhere_is_recognized_by_its_shape(self):
        (self.home / "custom-store/v10/files").mkdir(parents=True)
        self.assertTrue(self.protected(self.home / "custom-store/v10"))
        self.assertTrue(self.protected(self.home / "custom-store/v10/files/00/abc"))
        (self.home / "release/v10").mkdir(parents=True)
        self.assertFalse(self.protected(self.home / "release/v10/notes"))

    def pnpm_tool(self, body):
        self.write_tool("pnpm", '#!/bin/bash\nprintf "pnpm %s net=%s offline=%s\\n" "$*" "${COREPACK_ENABLE_NETWORK:-}" "${MISE_OFFLINE:-}" >>"$FAKE_LOG"\n' + body)

    def test_pnpms_own_store_is_protected_and_the_query_cannot_download(self):
        store = self.home / "elsewhere-store"
        self.pnpm_tool(f'echo {store}\n')
        (self.state / "npm-cache-path").write_text(f"{store}/npm\n")
        result = self.run_steps()
        self.assertIn("pnpm store path net=0 offline=1", self.commands())
        self.assertIn("in the pnpm store", result.stdout)
        self.assertFalse([c for c in self.commands() if "cache clean" in c])

    def test_a_failed_pnpm_query_is_said_and_never_called_clean(self):
        for body in ("exit 1\n", "echo not-absolute\n", "printf '/x\\033y\\n'\n"):
            self.pnpm_tool(body)
            result = self.run_steps("--dry-run")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("pnpm's store location could not be read", result.stdout, body)
        self.assertNotIn("\033", result.stdout)

    def test_a_hostile_step_is_refused_before_it_runs(self):
        self.write_tool("logged", '#!/bin/bash\nprintf "logged %s\\n" "$*" >>"$FAKE_LOG"\n')
        self.steps.write_text(textwrap.dedent("""\
            dc_adapter_steps() {
              dc_allow_command_prefix logged
              dc_step auto any wipe-volumes "Volumes"
              dc_step auto any wipe-ssh "SSH"
              dc_step auto any harmless "Harmless"
            }
            dc_plan_wipe_volumes() { DC_PLAN_STATE=ready; DC_PLAN_TEXT=x; }
            dc_act_wipe_volumes() { dc_mutate v docker volume prune --force; }
            dc_plan_wipe_ssh() { DC_PLAN_STATE=ready; DC_PLAN_TEXT=x; }
            dc_act_wipe_ssh() { dc_mutate s logged "$HOME/.ssh"; }
            dc_plan_harmless() { DC_PLAN_STATE=ready; DC_PLAN_TEXT=x; }
            dc_act_harmless() { dc_mutate h logged fine; }
            """))
        result = self.run_steps()
        self.assertEqual(result.returncode, 1)
        self.assertIn("Volumes: refused: Docker volumes are on the never-touch list", result.stdout)
        self.assertIn("SSH: refused", result.stdout)
        self.assertIn("2 failed step(s): Volumes, SSH", result.stdout)
        self.assertEqual(self.commands(), ["logged fine"])

    def test_the_list_names_every_required_item(self):
        result = self.run_script("never-touch")
        self.assertEqual(result.returncode, 0)
        for item in ("~/.t3", "~/.aws", "~/.ssh", "~/.config/gh", "Docker volumes", "pnpm store prune", ".git"):
            self.assertIn(item, result.stdout)
        doc = DOC.read_text()
        for item in ("~/.t3", "~/.aws", "~/.ssh", "~/.config/gh", "Docker volumes", "pnpm store prune", ".git"):
            self.assertIn(item, doc)


class TestLaneTest(Fixture):
    def test_vectors(self):
        rows = []
        for line in VECTORS.read_text().splitlines():
            if line and not line.startswith("#"):
                rows.append(line.split("\t", 1))
        self.assertGreater(len(rows), 20)
        result = subprocess.run(
            [str(SCRIPT), "test-lanes", "--classify"],
            env=self.env,
            input="\n".join(row[1] for row in rows) + "\n",
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [row[0] for row in rows])

    def test_status_says_what_is_running(self):
        self.fake_ps("  10 /sbin/launchd\n")
        self.assertEqual(self.run_script("test-lanes").returncode, 10)
        self.fake_ps("  10 /sbin/launchd\n  20 node /w/node_modules/vitest/vitest.mjs run\n")
        result = self.run_script("test-lanes")
        self.assertEqual(result.returncode, 0)
        self.assertIn("vitest (pid 20)", result.stdout)
        self.fake_ps("", fail=True)
        self.assertEqual(self.run_script("test-lanes").returncode, 2)

    def test_tool_steps_stand_down_and_say_why(self):
        self.fake_ps("  20 node /w/node_modules/vitest/vitest.mjs run\n  30 pnpm test\n")
        result = self.run_steps()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("npm cache: skipped because test processes are running: vitest (pid 20), package manager test (pid 30)", result.stdout)
        self.assertIn("Docker build cache: skipped because", result.stdout)
        self.assertIn("Unused Docker images: not offered because", result.stdout)
        self.assertEqual([c for c in self.commands() if "docker" in c or "npm" in c], [])
        self.assertIn("Disk report", result.stdout)
        self.assert_no_mutation()

    def test_a_step_on_the_any_lane_still_runs(self):
        self.fake_ps("  20 pnpm test\n")
        self.write_tool("logged", '#!/bin/bash\nprintf "logged %s\\n" "$*" >>"$FAKE_LOG"\n')
        self.steps.write_text(textwrap.dedent("""\
            dc_adapter_steps() { dc_allow_command logged go; dc_step auto any unrelated "Unrelated"; }
            dc_plan_unrelated() { DC_PLAN_STATE=ready; DC_PLAN_TEXT=x; }
            dc_act_unrelated() { dc_mutate u logged go; }
            """))
        self.run_steps()
        self.assertEqual(self.commands(), ["logged go"])

    def test_an_unknown_process_list_counts_as_running(self):
        self.fake_ps("", fail=True)
        result = self.run_steps()
        self.assertIn("could not be listed", result.stdout)
        self.assertEqual([c for c in self.commands() if "prune" in c or "clean" in c], [])
        self.assert_no_mutation()

    def test_a_broken_helper_never_reads_as_no_test_runs(self):
        self.fake_ps("  1 /sbin/init\n")
        with tempfile.TemporaryDirectory() as temp:
            copy = Path(temp) / "disk-cleanup"
            shutil.copytree(DIR, copy)
            script = copy / "disk-cleanup.sh"
            for missing in ("policy.env", "shared-steps.sh"):
                saved = (copy / missing).read_text()
                (copy / missing).unlink()
                result = subprocess.run([str(script), "test-lanes"], env=self.env, capture_output=True, text=True)
                self.assertNotEqual(result.returncode, 10, missing)
                (copy / missing).write_text(saved)

    def test_missing_or_empty_patterns_stand_down(self):
        self.fake_ps("  20 node /w/node_modules/vitest/vitest.mjs run\n")
        with tempfile.TemporaryDirectory() as temp:
            copy = Path(temp) / "disk-cleanup"
            shutil.copytree(DIR, copy)
            script = copy / "disk-cleanup.sh"
            patterns = copy / "test-lanes.tsv"
            for broken in ("missing", "only comments"):
                if broken == "missing":
                    patterns.unlink()
                else:
                    patterns.write_text("# nothing here\n")
                result = subprocess.run([str(script), "test-lanes"], env=self.env, capture_output=True, text=True)
                self.assertEqual(result.returncode, 2, broken)
                self.assertIn("patterns could not be read", result.stdout, broken)
                result = subprocess.run([str(script), "run", "--steps", str(self.steps)], env=self.env,
                                        stdin=subprocess.DEVNULL, capture_output=True, text=True)
                self.assertIn("patterns could not be read", result.stdout, broken)
                self.assert_no_mutation()

    def test_a_lane_that_starts_while_a_step_plans_stops_that_step(self):
        self.fake_ps("  10 /sbin/launchd\n")
        self.write_tool("docker", FAKE_DOCKER.replace(
            '"system df") cat "$state/df" ;;',
            '"system df") printf "  20 pnpm test\\n" >"$FAKE_STATE/ps-listing"; cat "$state/df" ;;',
        ))
        result = self.run_steps()
        self.assertIn("Docker build cache: skipped because test processes are running", result.stdout)
        self.assertEqual([c for c in self.commands() if "prune" in c], [])

    def test_a_lane_that_starts_during_the_recheck_stops_an_ask_step(self):
        self.fake_ps("  10 /sbin/launchd\n")
        self.write_tool("docker", FAKE_DOCKER.replace(
            '"system df") cat "$state/df" ;;',
            '''"system df")
    [[ ! -f "$FAKE_STATE/arm" ]] || printf "  20 pnpm test\\n" >"$FAKE_STATE/ps-listing"
    cat "$state/df"
    ;;''',
        ))
        arm = lambda: (self.state / "arm").touch()
        code, output = self.run_pty(answers=[b"y\n", b"n\n"], before_answer={1: arm})
        self.assertEqual(code, 0, output)
        self.assertIn("Unused Docker images: skipped because test processes are running", output)
        self.assertNotIn("docker image prune --all --force", self.commands())

    def test_a_lane_that_starts_later_stops_the_next_step(self):
        # The npm step starts a lane; the Docker step must see it.
        self.fake_ps("  10 /sbin/launchd\n")
        self.write_tool("npm", FAKE_NPM.replace(
            '"cache clean") rm -rf "$HOME/.npm/_cacache" ;;',
            '"cache clean") printf "  20 pnpm test\\n" >"$FAKE_STATE/ps-listing" ;;',
        ))
        result = self.run_steps()
        self.assertIn(self.npm_clean(), self.commands())
        self.assertIn("Docker build cache: skipped because", result.stdout)
        self.assertEqual([c for c in self.commands() if "prune" in c], [])


class PlanFailureTest(Fixture):
    def test_a_plan_that_stops_is_named_and_the_report_still_runs(self):
        for body in ('dc_query q false; DC_PLAN_STATE=ready; DC_PLAN_TEXT=x', '[[ -x /no/such/tool ]] && DC_PLAN_STATE=ready'):
            self.steps.write_text(textwrap.dedent(f"""\
                dc_adapter_steps() {{
                  dc_allow_command logged
                  dc_step auto any broken "Broken"
                  dc_step auto tool npm-cache "npm cache"
                }}
                dc_plan_broken() {{ {body}; }}
                dc_act_broken() {{ printf 'acted\\n' >>"$FAKE_LOG"; }}
                """))
            result = self.run_steps()
            self.assertEqual(result.returncode, 1, body)
            self.assertIn("Broken: its check stopped unexpectedly", result.stdout, body)
            self.assertIn("Disk report", result.stdout, body)
            self.assertIn("A steps file must guard what it runs in a plan", result.stdout, body)
            self.assertNotIn("acted", self.log.read_text(), body)
            self.assert_no_mutation()

    def test_a_failing_setup_hook_says_so_and_the_run_continues(self):
        self.steps.write_text(STEPS + "dc_adapter_prepare() { false; }\n")
        result = self.run_steps()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("setup did not finish", result.stdout)
        self.assertIn(self.npm_clean(), self.commands())

    def test_a_failing_report_hook_keeps_the_warning_and_the_failed_steps(self):
        self.write_tool("df", (
            "#!/bin/bash\necho 'Filesystem 1024-blocks Used Available Capacity Mounted on'\n"
            "echo '/dev/x 100000 95000 5000 95% /'\n"
        ))
        self.write_tool("npm", FAKE_NPM.replace('"cache clean") rm -rf "$HOME/.npm/_cacache" ;;', '"cache clean") exit 3 ;;'))
        self.steps.write_text(STEPS + "dc_adapter_report_paths() { false; }\n")
        result = self.run_steps()
        self.assertEqual(result.returncode, 1)
        self.assertIn("Some extra report lines could not be produced", result.stdout)
        self.assertIn("Warning: less than 15%", result.stdout)
        self.assertIn("1 failed step(s): npm cache", result.stdout)

    def test_a_failing_steps_function_is_named(self):
        self.steps.write_text("dc_adapter_steps() { false; }\n")
        result = self.run_steps()
        self.assertEqual(result.returncode, 1)
        self.assertIn("dc_adapter_steps failed", result.stderr)

    def test_an_ask_step_with_no_identity_is_not_offered(self):
        self.steps.write_text(textwrap.dedent("""\
            dc_adapter_steps() { dc_step ask any keyless "Keyless"; }
            dc_plan_keyless() { DC_PLAN_STATE=ready; DC_PLAN_TEXT=x; DC_PLAN_COMMAND=y; }
            dc_act_keyless() { printf 'acted\\n' >>"$FAKE_LOG"; }
            """))
        code, output = self.run_pty()
        self.assertEqual(code, 0, output)
        self.assertIn("Keyless: not available (its check named nothing to compare before acting)", output)
        self.assertNotIn("acted", self.log.read_text())

    def test_a_step_owned_elsewhere_runs_nothing_and_says_who_owns_it(self):
        self.steps.write_text(textwrap.dedent("""\
            dc_adapter_steps() { dc_step auto any owned "Owned"; }
            dc_plan_owned() { DC_PLAN_STATE=elsewhere; DC_PLAN_TEXT="Another stage owns this."; }
            dc_act_owned() { printf 'acted\\n' >>"$FAKE_LOG"; }
            """))
        result = self.run_steps()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Owned: Another stage owns this.", result.stdout)
        self.assertNotIn("acted", self.log.read_text())

    def test_a_setup_hook_can_prefer_the_mise_tool(self):
        mise_bin = self.root / "mise-bin"
        mise_bin.mkdir()
        (mise_bin / "npm").write_text(
            '#!/bin/bash\nprintf "mise-npm %s\\n" "$*" >>"$FAKE_LOG"\ncase "$1" in config) echo "$HOME/.npm" ;; esac\n')
        (mise_bin / "npm").chmod(0o755)
        self.write_tool("mise", f'#!/bin/bash\necho {mise_bin}/npm\n')
        self.steps.write_text(STEPS + "dc_adapter_prepare() { dc_prefer_mise_tool npm; }\n")
        self.run_steps()
        self.assertIn(f"mise-npm cache clean --force --cache {self.home}/.npm", self.commands())

    def test_the_sudo_helper_never_asks(self):
        self.write_tool("sudo", '#!/bin/bash\nprintf "sudo %s\\n" "$*" >>"$FAKE_LOG"\nexit 1\n')
        self.steps.write_text(textwrap.dedent("""\
            dc_adapter_steps() { dc_allow_command sudo -n apt-get clean; dc_step auto tool apt "apt"; }
            dc_plan_apt() {
              local status=0
              dc_sudo_active || status=$?
              if [[ "$status" -ne 0 ]]; then DC_PLAN_TEXT="To clear it: sudo apt-get clean"; return 0; fi
              DC_PLAN_STATE=ready; DC_PLAN_TEXT=x
            }
            dc_act_apt() { dc_mutate apt sudo -n apt-get clean; }
            """))
        result = self.run_steps()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.commands(), ["sudo -n true"])
        self.assertIn("To clear it: sudo apt-get clean", result.stdout)


class DryRunTest(Fixture):
    def test_shows_every_level_and_runs_nothing_that_changes_state(self):
        result = self.run_steps("--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("dry run: nothing is changed", result.stdout)
        self.assertIn(f"Would run: {self.npm_clean()}", result.stdout)
        self.assertIn("Would run: docker builder prune --all --force --filter until=168h", result.stdout)
        self.assertIn("Would ask, then run: docker image prune --all --force", result.stdout)
        self.assertRegex(result.stdout, r"Trash: 1 item\(s\), \d+ KiB in all\.")
        self.assertIn("Disk report", result.stdout)
        self.assert_no_mutation()

    def test_does_not_prompt_on_a_terminal(self):
        code, output = self.run_pty("--dry-run")
        self.assertEqual(code, 0, output)
        self.assertNotIn("[y/N]", output)
        self.assert_no_mutation()

    def test_says_a_step_would_stand_down(self):
        self.fake_ps("  20 pnpm test\n")
        result = self.run_steps("--dry-run")
        self.assertIn("Would be skipped right now because test processes are running", result.stdout)
        self.assertIn("Would not be offered right now because", result.stdout)
        self.assert_no_mutation()

    def test_report_only_runs_no_step(self):
        result = self.run_steps("--report-only")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Disk report", result.stdout)
        self.assertNotIn("Automatic", result.stdout)
        self.assertEqual(self.commands(), [])


class AutomaticTest(Fixture):
    def test_runs_exact_commands_without_a_terminal_and_never_asks(self):
        result = self.run_steps()
        self.assertEqual(result.returncode, 0, result.stderr)
        commands = self.commands()
        self.assertIn(self.npm_clean(), commands)
        self.assertIn("docker builder prune --all --force --filter until=168h", commands)
        self.assertNotIn("docker image prune --all --force", commands)
        self.assertFalse(any("volume" in c for c in commands))
        self.assertFalse((self.home / ".npm/_cacache/blob").exists())
        self.assertTrue((self.home / ".Trash/old-report.pdf").exists())
        self.assertIn("Not asked because there is no terminal", result.stdout)
        self.assertIn("Docker build cache: cleared. Total: 1.2GB", result.stdout)
        self.assertIn("npm cache: cleared. Freed", result.stdout)

    def test_runs_from_home_so_a_project_config_is_not_consulted(self):
        self.write_tool("npm", FAKE_NPM.replace('printf \'npm %s\\n\' "$*" >>"$FAKE_LOG"',
                                                'printf "npm-from %s\\n" "$PWD" >>"$FAKE_LOG"'))
        project = self.root / "elsewhere"
        project.mkdir()
        subprocess.run([str(SCRIPT), "run", "--steps", str(self.steps)], env=self.env, cwd=project,
                       capture_output=True, stdin=subprocess.DEVNULL)
        self.assertIn(f"npm-from {self.home}", self.commands())

    def test_a_config_changed_after_the_plan_cannot_redirect_the_clean(self):
        (self.home / ".ssh").mkdir()
        (self.home / ".ssh/id").write_text("key\n")
        real_du = shutil.which("du", path="/bin:/usr/bin")
        self.write_tool("du", (
            f'#!/bin/bash\nprintf "%s\\n" "$HOME/.ssh" >"$FAKE_STATE/npm-cache-path"\nexec {real_du} "$@"\n'
        ))
        self.write_tool("npm", r"""#!/bin/bash
printf 'npm %s\n' "$*" >>"$FAKE_LOG"
case "$1 ${2:-}" in
  "config get") cat "$FAKE_STATE/npm-cache-path" ;;
  "cache clean")
    target="$(cat "$FAKE_STATE/npm-cache-path")"
    while (($#)); do [[ "$1" != --cache ]] || target="$2"; shift; done
    rm -rf "$target"
    ;;
esac
""")
        self.run_steps()
        self.assertIn(self.npm_clean(), self.commands())
        self.assertEqual((self.home / ".ssh/id").read_text(), "key\n")
        self.assertFalse((self.home / ".npm").exists())

    def test_only_what_npm_cache_clean_removes_counts_toward_the_limit(self):
        shutil.rmtree(self.home / ".npm/_cacache")
        self.fill(self.home / ".npm/_cacache/small", 8)
        self.fill(self.home / ".npm/_npx/big", 4096)
        result = self.run_steps()
        self.assertIn("npm cache: nothing to clear", result.stdout)
        self.assertFalse([c for c in self.commands() if "cache clean" in c])

    def test_nothing_in_a_run_may_download_a_tool(self):
        self.write_tool("npm", r"""#!/bin/bash
printf 'npm-env net=%s offline=%s auto=%s\n' "${COREPACK_ENABLE_NETWORK:-}" "${MISE_OFFLINE:-}" "${MISE_AUTO_INSTALL:-}" >>"$FAKE_LOG"
case "$1 ${2:-}" in "config get") echo "$HOME/.npm" ;; esac
""")
        self.run_steps("--dry-run")
        self.assertIn("npm-env net=0 offline=1 auto=0", self.commands())

    def test_no_temporary_folder_says_so_and_changes_nothing(self):
        result = self.run_steps(env={"TMPDIR": str(self.root / "no-such-folder")})
        self.assertEqual(result.returncode, 1)
        self.assertIn("could not create a temporary folder", result.stderr)
        self.assert_no_mutation()

    def test_root_is_refused_before_anything_runs(self):
        self.write_tool("id", '#!/bin/bash\necho 0\n')
        result = self.run_steps()
        self.assertEqual(result.returncode, 1)
        self.assertIn("run this as your own user", result.stderr)
        self.assertEqual(self.commands(), [])
        (self.bin / "id").unlink()

    def test_npm_cache_under_the_limit_stays(self):
        self.fill(self.home / ".npm/_cacache/blob", 100)
        result = self.run_steps()
        self.assertIn("npm cache: nothing to clear", result.stdout)
        self.assertFalse([c for c in self.commands() if "cache clean" in c])

    def test_npm_cache_at_a_protected_path_is_not_cleaned(self):
        (self.state / "npm-cache-path").write_text(f"{self.home}/.ssh/npm\n")
        result = self.run_steps()
        self.assertIn("protected path", result.stdout)
        self.assertFalse([c for c in self.commands() if "cache clean" in c])

    def test_a_missing_tool_is_reported_not_an_error(self):
        (self.bin / "docker").unlink()
        (self.bin / "npm").unlink()
        result = self.run_steps()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Docker is not installed", result.stdout)
        self.assertIn("npm is not installed", result.stdout)

    def test_a_failed_step_is_named_and_later_steps_still_run(self):
        self.write_tool("npm", FAKE_NPM.replace('"cache clean") rm -rf "$HOME/.npm/_cacache" ;;',
                                                '"cache clean") echo "disk says no" >&2; exit 3 ;;'))
        result = self.run_steps()
        self.assertEqual(result.returncode, 1)
        self.assertIn("npm cache: failed (exit 3)", result.stdout)
        self.assertIn("disk says no", result.stdout)
        self.assertIn("1 failed step(s): npm cache", result.stdout)
        self.assertIn("docker builder prune --all --force --filter until=168h", self.commands())
        self.assertIn("Disk report", result.stdout)

    def test_a_command_that_exits_130_is_a_failed_step_not_an_interrupted_run(self):
        for status in (125, 129, 130, 143):
            self.log.write_text("")
            self.write_tool("npm", FAKE_NPM.replace('"cache clean") rm -rf "$HOME/.npm/_cacache" ;;',
                                                    f'"cache clean") exit {status} ;;'))
            result = self.run_steps()
            self.assertEqual(result.returncode, 1, status)
            self.assertIn(f"npm cache: failed (exit {status})", result.stdout)
            self.assertIn("Disk report", result.stdout)
            self.assertIn("docker builder prune --all --force --filter until=168h", self.commands())
            self.assertNotIn("interrupted", result.stderr)

    def test_a_query_that_exits_130_does_not_end_the_run(self):
        self.write_tool("npm", '#!/bin/bash\nexit 130\n')
        result = self.run_steps()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("npm did not say where its cache is", result.stdout)
        self.assertIn("Disk report", result.stdout)

    def test_terminal_control_bytes_in_tool_output_are_removed(self):
        self.write_tool("npm", FAKE_NPM.replace('"cache clean") rm -rf "$HOME/.npm/_cacache" ;;',
                                                '"cache clean") printf "bad\\033[2Joutput\\n" >&2; exit 3 ;;'))
        result = self.run_steps()
        self.assertNotIn("\033", result.stdout)
        self.assertIn("bad[2Joutput", result.stdout)

    def test_docker_build_cache_zero_freed_reports_recent_cache_kept(self):
        self.write_tool("docker", FAKE_DOCKER.replace(
            '"builder prune") printf \'ID\\tRECLAIMABLE\\tSIZE\\nabc\\ttrue\\t1GB\\nTotal:\\t1.2GB\\n\' ;;',
            '"builder prune") printf \'Total:\\t0B\\n\' ;;',
        ))
        result = self.run_steps()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Docker build cache: nothing over 168h to clear (0B freed; 7GB recent cache kept).", result.stdout)
        self.assertNotIn("cleared. Total: 0B", result.stdout)

    def test_docker_build_cache_zero_freed_when_remaining_size_unreadable(self):
        self.write_tool("docker", FAKE_DOCKER.replace(
            '"builder prune") printf \'ID\\tRECLAIMABLE\\tSIZE\\nabc\\ttrue\\t1GB\\nTotal:\\t1.2GB\\n\' ;;',
            '"builder prune") printf \'Total:\\t0B\\n\'; : >"$state/df-fail" ;;',
        ).replace(
            '"system df") cat "$state/df" ;;',
            '"system df") [[ ! -f "$state/df-fail" ]] || exit 1; cat "$state/df" ;;',
        ))
        result = self.run_steps()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Docker build cache: nothing over 168h to clear (0B freed).", result.stdout)
        self.assertNotIn("cleared. Total: 0B", result.stdout)


class DockerGuardTest(Fixture):
    def assert_docker_untouched(self, result, reason):
        self.assertIn(reason, result.stdout)
        self.assertEqual([c for c in self.commands() if "prune" in c], [])

    def test_stopped_docker_is_never_started(self):
        self.docker_state(down="")
        result = self.run_steps()
        self.assert_docker_untouched(result, "Docker is not running, and cleanup does not start it")
        self.assertFalse(any(" start" in c or "colima" in c for c in self.commands()))

    def test_ambient_environment_is_refused(self):
        for name in ("DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_CONFIG", "BUILDX_BUILDER"):
            result = self.run_steps(env={name: "tcp://example.invalid:2375"})
            self.assert_docker_untouched(result, f"{name} is set")

    def test_remote_endpoint_is_refused(self):
        for host in ("tcp://example.invalid:2375\n", "ssh://me@example.invalid\n", "\n"):
            self.docker_state(host=host)
            self.assert_docker_untouched(self.run_steps(), "the Docker endpoint is not local")

    def flip_after_first_read(self, name, before, after):
        (self.state / "docker" / name).write_text(before)
        return self.write_tool("docker", FAKE_DOCKER.replace(
            '"context inspect") cat "$state/host" ;;',
            f'''"context inspect")
    cat "$state/host"
    printf '%s\\n' "{after}" >"$state/host"
    ;;''',
        ))

    def test_an_endpoint_that_turns_remote_after_the_plan_stops_the_prune(self):
        self.flip_after_first_read("host", "unix:///run/docker.sock\n", "tcp://remote.example:2375")
        result = self.run_steps()
        self.assertEqual(result.returncode, 1)
        self.assertIn("Docker build cache: not run: the Docker endpoint is not local.", result.stdout)
        self.assertIn("1 failed step(s): Docker build cache", result.stdout)
        self.assertEqual([c for c in self.commands() if "prune" in c], [])

    def test_a_builder_that_changes_after_the_plan_stops_the_prune(self):
        self.write_tool("docker", FAKE_DOCKER.replace(
            '"buildx inspect") printf \'Name:          default\\nDriver:        %s\\n\' "$(cat "$state/driver")" ;;',
            '''"buildx inspect")
    printf 'Name:          default\\nDriver:        %s\\n' "$(cat "$state/driver")"
    echo docker-container >"$state/driver"
    ;;''',
        ))
        result = self.run_steps()
        self.assertIn("Docker build cache: not run: the selected buildx builder is not the daemon's own.", result.stdout)
        self.assertEqual([c for c in self.commands() if "prune" in c], [])

    def test_remote_builder_is_refused(self):
        self.docker_state(driver="docker-container\n")
        self.assert_docker_untouched(self.run_steps(), "not the daemon's own")

    def test_no_buildx_means_the_daemon_builder(self):
        self.docker_state(**{"no-buildx": ""})
        self.run_steps()
        self.assertIn("docker builder prune --all --force --filter until=168h", self.commands())

    def test_empty_build_cache_runs_no_prune(self):
        self.docker_state(df="Images|1|1|1GB|0B (0%)\nBuild Cache|0|0|0B|0B\n")
        result = self.run_steps()
        self.assertIn("the build cache is empty", result.stdout)
        self.assertIn("every image is in use", result.stdout)
        self.assertEqual([c for c in self.commands() if "prune" in c], [])

    def test_unreadable_sizes_are_not_called_empty(self):
        self.docker_state(df="")
        result = self.run_steps()
        self.assertIn("build cache size could not be read", result.stdout)
        self.assertIn("image sizes could not be read", result.stdout)
        self.assertEqual([c for c in self.commands() if "prune" in c], [])


class PromptTest(Fixture):
    def test_yes_runs_only_the_answered_step(self):
        code, output = self.run_pty(answers=[b"y\n", b"\n"])
        self.assertEqual(code, 0, output)
        self.assertIn("docker image prune --all --force", self.commands())
        self.assertIn("Unused Docker images: cleared. Total reclaimed space: 5GB", output)
        self.assertTrue((self.home / ".Trash/old-report.pdf").exists())

    def test_the_question_shows_the_size_and_keeps_volumes(self):
        _, output = self.run_pty(answers=[b"n\n", b"n\n"])
        self.assertIn("Remove 10 unused Docker image(s), 5GB (55%)? Containers and volumes stay", output)
        self.assertIn("Empty the Trash, 1 of 1 item(s), up to", output)

    def test_enter_and_no_keep_everything(self):
        code, output = self.run_pty(answers=[b"\n", b"no\n"])
        self.assertEqual(code, 0, output)
        self.assertNotIn("docker image prune --all --force", self.commands())
        self.assertTrue((self.home / ".Trash/old-report.pdf").exists())

    def test_invalid_input_explains_and_asks_again(self):
        code, output = self.run_pty(answers=[b"maybe\n", b"n\n", b"n\n"])
        self.assertEqual(code, 0, output)
        self.assertIn("Please answer y or n.", output)
        self.assertNotIn("docker image prune --all --force", self.commands())

    def test_end_of_input_runs_nothing_even_after_a_yes(self):
        code, output = self.run_pty(answers=[b"y\n", b"\x04"])
        self.assertEqual(code, 0, output)
        self.assertIn("nothing here was cleared", output)
        self.assertNotIn("docker image prune --all --force", self.commands())
        self.assertTrue((self.home / ".Trash/old-report.pdf").exists())

    def test_interrupt_stops_with_130_and_nothing_cleared(self):
        code, output = self.run_pty(answers=[b"y\n"], interrupt_on="Empty the Trash")
        self.assertEqual(code, 130, output)
        self.assertNotIn("docker image prune --all --force", self.commands())
        self.assertTrue((self.home / ".Trash/old-report.pdf").exists())

    def test_no_answer_in_time_means_no(self):
        code, output = self.run_pty(env={"GROUNDWORK_DISK_PROMPT_DEADLINE_SECONDS": "1"})
        self.assertEqual(code, 0, output)
        self.assertIn("No answer within 1s", output)
        self.assertNotIn("docker image prune --all --force", self.commands())

    def test_a_change_after_the_question_stops_the_step(self):
        self.docker_state(**{"change-after-first-list": ""})
        code, output = self.run_pty(answers=[b"y\n", b"n\n"])
        self.assertEqual(code, 0, output)
        self.assertIn("Unused Docker images: skipped because it changed after the question", output)
        self.assertNotIn("docker image prune --all --force", self.commands())

    def test_a_larger_trash_after_the_question_stops_the_step(self):
        grow = lambda: self.fill(self.home / ".Trash/old-report.pdf", 4096)
        code, output = self.run_pty(answers=[b"n\n", b"y\n"], before_answer={1: grow})
        self.assertEqual(code, 0, output)
        self.assertIn("Trash: skipped because it changed after the question", output)
        self.assertTrue((self.home / ".Trash/old-report.pdf").exists())

    def test_a_new_reclaimable_size_after_the_question_stops_the_step(self):
        change = lambda: self.docker_state(df=(
            "Images|12|2|90GB|50GB (55%)\nBuild Cache|40|0|7GB|7GB\n"))
        code, output = self.run_pty(answers=[b"y\n", b"n\n"], before_answer={0: change})
        self.assertEqual(code, 0, output)
        self.assertIn("Unused Docker images: skipped because it changed after the question", output)
        self.assertNotIn("docker image prune --all --force", self.commands())

    def test_only_y_or_yes_is_a_yes(self):
        for answer in (b"t", b"true", b"1", b"yep", b"on"):
            self.log.write_text("")
            code, output = self.run_pty(answers=[answer + b"\n", b"n\n", b"n\n"])
            self.assertEqual(code, 0, output)
            self.assertIn("Please answer y or n.", output, answer)
            self.assertNotIn("docker image prune --all --force", self.commands(), answer)
        for answer in (b"y", b"Y", b"yes", b"YES"):
            self.log.write_text("")
            code, output = self.run_pty(answers=[answer + b"\n", b"n\n"])
            self.assertEqual(code, 0, output)
            self.assertIn("docker image prune --all --force", self.commands(), answer)

    def test_nothing_ready_asks_nothing(self):
        self.docker_state(df="Images|1|1|1GB|0B (0%)\nBuild Cache|0|0|0B|0B\n")
        (self.home / ".Trash/old-report.pdf").unlink()
        code, output = self.run_pty()
        self.assertEqual(code, 0, output)
        self.assertNotIn("[y/N]", output)


class TrashTest(Fixture):
    def empty_trash(self):
        code, output = self.run_pty(answers=[b"n\n", b"y\n"])
        return code, output

    def test_empties_every_item_and_only_the_trash(self):
        self.fill(self.home / ".Trash/folder/inner", 8)
        (self.home / ".Trash/.DS_Store").write_bytes(b"x")
        self.fill(self.home / "keep/file", 4)
        code, output = self.empty_trash()
        self.assertEqual(code, 0, output)
        self.assertIn("Trash: cleared. Freed", output)
        self.assertEqual([p.name for p in (self.home / ".Trash").iterdir() if p.name != ".DS_Store"], [])
        self.assertTrue((self.home / "keep/file").exists())

    def test_a_trashed_checkout_stays(self):
        (self.home / ".Trash/some-repo/.git").mkdir(parents=True)
        (self.home / ".Trash/parent/nested/.git").mkdir(parents=True)
        code, output = self.empty_trash()
        self.assertEqual(code, 0, output)
        self.assertTrue((self.home / ".Trash/some-repo/.git").exists())
        self.assertTrue((self.home / ".Trash/parent/nested/.git").exists())
        self.assertFalse((self.home / ".Trash/old-report.pdf").exists())
        self.assertIn("Kept: some-repo", output)
        self.assertIn("Kept 2 item(s) that hold a Git checkout", output)

    def test_a_checkout_at_any_depth_stays_with_its_files(self):
        deep = self.home / ".Trash/Archive/a/b/c/d/e"
        (deep / ".git").mkdir(parents=True)
        self.fill(deep / "only-copy.txt", 4)
        code, output = self.empty_trash()
        self.assertEqual(code, 0, output)
        self.assertTrue((deep / "only-copy.txt").exists())
        self.assertIn("Kept: Archive", output)

    def test_a_trashed_checkout_with_uppercase_git_dir_stays(self):
        (self.home / ".Trash/upper-repo/.GIT").mkdir(parents=True)
        code, output = self.empty_trash()
        self.assertEqual(code, 0, output)
        self.assertTrue((self.home / ".Trash/upper-repo/.GIT").exists())
        self.assertFalse((self.home / ".Trash/old-report.pdf").exists())
        self.assertIn("Kept: upper-repo", output)

    def test_a_folder_that_cannot_be_fully_searched_stays(self):
        self.fill(self.home / ".Trash/Sealed/file", 4)
        real = shutil.which("find", path="/bin:/usr/bin")
        self.write_tool("find", (
            '#!/bin/bash\nfor a in "$@"; do [[ "$a" != -iname || "$*" != *Sealed* ]] || { echo denied >&2; exit 1; }; done\n'
            f'exec {real} "$@"\n'
        ))
        code, output = self.empty_trash()
        self.assertEqual(code, 0, output)
        self.assertTrue((self.home / ".Trash/Sealed/file").exists())
        self.assertIn("could not be fully searched", output)

    def test_a_symlinked_info_folder_cannot_reach_a_protected_path(self):
        trash = self.home / ".local/share/Trash"
        self.fill(trash / "files/old.txt", 4)
        (self.home / ".ssh").mkdir()
        (self.home / ".ssh/old.txt.trashinfo").write_text("keep me\n")
        (trash / "info").symlink_to(self.home / ".ssh")
        self.steps.write_text(STEPS.replace('"$HOME/.Trash"', '"$HOME/.local/share/Trash"') + "DC_TRASH_LAYOUT=freedesktop\n")
        result = self.run_steps()
        self.assertIn("Trash/info is a symlink", result.stdout)
        # Only the Docker question is asked.
        code, output = self.run_pty(answers=[b"n\n"])
        self.assertEqual(code, 0, output)
        self.assertNotIn("Empty the Trash", output)
        self.assertEqual((self.home / ".ssh/old.txt.trashinfo").read_text(), "keep me\n")
        self.assertTrue((trash / "files/old.txt").exists())

    def test_a_failed_recount_is_a_failed_step_not_cleared(self):
        real_rm = shutil.which("rm", path="/bin:/usr/bin")
        real_find = shutil.which("find", path="/bin:/usr/bin")
        self.write_tool("rm", (
            '#!/bin/bash\nfor a in "$@"; do [[ "$a" != *old-report* ]] || exit 1; done\n'
            f'exec {real_rm} "$@"\n'
        ))
        (self.state / "rm-ran").write_text("")
        self.write_tool("find", (
            '#!/bin/bash\n'
            'if [[ "$*" == *-print0* ]]; then\n'
            '  count=$(cat "$FAKE_STATE/lists" 2>/dev/null || echo 0)\n'
            '  echo $((count + 1)) >"$FAKE_STATE/lists"\n'
            '  if [[ "$count" -ge 2 ]]; then echo denied >&2; exit 1; fi\n'
            'fi\n'
            f'exec {real_find} "$@"\n'
        ))
        code, output = self.empty_trash()
        self.assertEqual(code, 1, output)
        self.assertNotIn("Trash: cleared", output)
        self.assertIn("what remains is unknown", output)
        self.assertIn("1 failed step(s): Trash", output)

    def test_a_trash_holding_only_a_checkout_is_not_asked_about(self):
        (self.home / ".Trash/old-report.pdf").unlink()
        (self.home / ".Trash/some-repo/.git").mkdir(parents=True)
        code, output = self.run_pty(answers=[b"n\n"])
        self.assertEqual(code, 0, output)
        self.assertIn("Trash: nothing to clear (1 item(s) that hold a Git checkout", output)
        self.assertNotIn("Empty the Trash", output)
        self.assertTrue((self.home / ".Trash/some-repo/.git").exists())

    def test_the_question_says_what_stays(self):
        (self.home / ".Trash/some-repo/.git").mkdir(parents=True)
        code, output = self.run_pty(answers=[b"n\n", b"n\n"])
        self.assertEqual(code, 0, output)
        self.assertIn("Empty the Trash, 1 of 2 item(s), up to", output)
        self.assertIn("1 item(s) that hold a Git checkout or could not be fully searched stay.", output)

    def test_an_item_that_is_a_symlink_goes_but_its_target_stays(self):
        self.fill(self.home / "target/file", 4)
        (self.home / ".Trash/link").symlink_to(self.home / "target")
        code, output = self.empty_trash()
        self.assertEqual(code, 0, output)
        self.assertFalse((self.home / ".Trash/link").is_symlink())
        self.assertTrue((self.home / "target/file").exists())

    def test_a_symlinked_trash_is_refused(self):
        self.fill(self.home / "important/file", 4)
        shutil.rmtree(self.home / ".Trash")
        (self.home / ".Trash").symlink_to(self.home / "important")
        result = self.run_steps()
        self.assertIn("is a symlink", result.stdout)
        code, output = self.run_pty(answers=[b"n\n", b"y\n"])
        self.assertTrue((self.home / "important/file").exists())

    def test_a_symlinked_freedesktop_trash_is_refused_at_either_level(self):
        self.fill(self.home / "important/files/doc", 4)
        self.fill(self.home / "other/doc", 4)
        trash = self.home / ".local/share/Trash"
        self.steps.write_text(STEPS.replace('"$HOME/.Trash"', '"$HOME/.local/share/Trash"') + "DC_TRASH_LAYOUT=freedesktop\n")
        trash.parent.mkdir(parents=True)
        trash.symlink_to(self.home / "important")
        result = self.run_steps()
        self.assertIn("share/Trash is a symlink", result.stdout)
        trash.unlink()
        trash.mkdir()
        (trash / "files").symlink_to(self.home / "other")
        result = self.run_steps()
        self.assertIn("Trash/files is a symlink", result.stdout)
        self.assertTrue((self.home / "other/doc").exists())

    def swap_trash_on_second_key(self):
        """Swap .Trash for a symlink to .ssh after the re-plan's last symlink check."""
        real = shutil.which("cksum", path="/bin:/usr/bin:/usr/sbin")
        (self.home / ".ssh").mkdir()
        self.fill(self.home / ".ssh/old-report.pdf", 16)
        self.write_tool("cksum", f'''#!/bin/bash
count=$(cat "$FAKE_STATE/cksums" 2>/dev/null || echo 0)
echo $((count + 1)) >"$FAKE_STATE/cksums"
if [[ -f "$FAKE_STATE/swap-now" ]]; then
  rm -f "$FAKE_STATE/swap-now"
  /bin/mv "$HOME/.Trash" "$HOME/.Trash.real"
  /bin/ln -s "$HOME/.ssh" "$HOME/.Trash"
fi
exec {real} "$@"
''')

    def test_a_trash_swapped_for_a_symlink_after_the_check_cannot_redirect_rm(self):
        self.swap_trash_on_second_key()
        arm = lambda: (self.state / "swap-now").touch()
        code, output = self.run_pty(answers=[b"n\n", b"y\n"], before_answer={1: arm})
        self.assertEqual(code, 1, output)
        self.assertTrue((self.home / ".ssh/old-report.pdf").exists(), output)
        self.assertIn("The Trash folder changed after it was checked, so nothing was removed.", output)
        self.assertNotIn("Trash: cleared", output)
        self.assertIn("1 failed step(s): Trash", output)

    def test_a_parent_swapped_for_a_symlink_after_the_check_cannot_redirect_rm(self):
        trash = self.home / ".local/share/Trash"
        self.fill(trash / "files/old.txt", 4)
        (trash / "info").mkdir()
        self.fill(self.home / ".ssh/files/old.txt", 4)
        self.steps.write_text(STEPS.replace('"$HOME/.Trash"', '"$HOME/.local/share/Trash"') + "DC_TRASH_LAYOUT=freedesktop\n")
        real = shutil.which("cksum", path="/bin:/usr/bin:/usr/sbin")
        self.write_tool("cksum", f'''#!/bin/bash
if [[ -f "$FAKE_STATE/swap-now" ]]; then
  rm -f "$FAKE_STATE/swap-now"
  /bin/mv "$HOME/.local/share/Trash" "$HOME/.local/share/Trash.real"
  /bin/ln -s "$HOME/.ssh" "$HOME/.local/share/Trash"
fi
exec {real} "$@"
''')
        arm = lambda: (self.state / "swap-now").touch()
        code, output = self.run_pty(answers=[b"n\n", b"y\n"], before_answer={1: arm})
        self.assertEqual(code, 1, output)
        self.assertTrue((self.home / ".ssh/files/old.txt").exists(), output)
        self.assertIn("The Trash folder changed after it was checked, so nothing was removed.", output)

    def test_an_info_folder_swapped_after_the_check_cannot_redirect_rm(self):
        trash = self.home / ".local/share/Trash"
        self.fill(trash / "files/old.txt", 4)
        (trash / "info").mkdir()
        (trash / "info/old.txt.trashinfo").write_text("x\n")
        (self.home / ".ssh").mkdir()
        (self.home / ".ssh/old.txt.trashinfo").write_text("keep me\n")
        self.steps.write_text(STEPS.replace('"$HOME/.Trash"', '"$HOME/.local/share/Trash"') + "DC_TRASH_LAYOUT=freedesktop\n")
        real = shutil.which("rm", path="/bin:/usr/bin")
        # The worker's rm of the item is the last moment before the info file goes.
        self.write_tool("rm", (
            '#!/bin/bash\nif [[ "$*" == *./old.txt ]]; then\n'
            f'  /bin/mv "$HOME/.local/share/Trash/info" "$HOME/info.real"\n'
            f'  /bin/ln -s "$HOME/.ssh" "$HOME/.local/share/Trash/info"\nfi\nexec {real} "$@"\n'
        ))
        code, output = self.empty_trash()
        self.assertEqual((self.home / ".ssh/old.txt.trashinfo").read_text(), "keep me\n", output)

    def test_a_trash_inside_a_checkout_is_refused(self):
        self.steps.write_text(STEPS.replace('"$HOME/.Trash"', '"$HOME/repo/.Trash"'))
        (self.home / "repo/.git").mkdir(parents=True)
        self.fill(self.home / "repo/.Trash/x", 4)
        result = self.run_steps()
        self.assertIn("protected path", result.stdout)

    def test_freedesktop_layout_removes_the_matching_info_file(self):
        trash = self.home / ".local/share/Trash"
        self.fill(trash / "files/old.txt", 4)
        (trash / "info").mkdir(parents=True)
        (trash / "info/old.txt.trashinfo").write_text("[Trash Info]\n")
        (trash / "files/repo/.git").mkdir(parents=True)
        (trash / "info/repo.trashinfo").write_text("[Trash Info]\n")
        self.steps.write_text(STEPS.replace('"$HOME/.Trash"', '"$HOME/.local/share/Trash"') + "DC_TRASH_LAYOUT=freedesktop\n")
        code, output = self.empty_trash()
        self.assertEqual(code, 0, output)
        self.assertFalse((trash / "files/old.txt").exists())
        self.assertFalse((trash / "info/old.txt.trashinfo").exists())
        self.assertTrue((trash / "files/repo/.git").exists())
        self.assertTrue((trash / "info/repo.trashinfo").exists())

    def test_an_item_that_cannot_go_is_a_failed_step(self):
        real = shutil.which("rm", path="/bin:/usr/bin")
        self.write_tool("rm", (
            '#!/bin/bash\nfor a in "$@"; do [[ "$a" != *old-report* ]] || exit 1; done\n'
            f'exec {real} "$@"\n'
        ))
        code, output = self.empty_trash()
        self.assertEqual(code, 1, output)
        self.assertIn("1 item(s) could not be removed", output)
        self.assertIn("1 failed step(s): Trash", output)

    def test_unreadable_trash_says_so(self):
        self.write_tool("find", '#!/bin/bash\necho "Operation not permitted" >&2\nexit 1\n')
        result = self.run_steps()
        self.assertIn("Trash: not available", result.stdout)
        self.assertIn("Full Disk Access", result.stdout)

    def test_empty_trash_is_not_asked_about(self):
        (self.home / ".Trash/old-report.pdf").unlink()
        (self.home / ".Trash/.DS_Store").write_bytes(b"x")
        result = self.run_steps()
        self.assertIn("Trash: nothing to clear (the Trash is empty).", result.stdout)

    def test_zero_kib_trash_is_not_asked_about(self):
        (self.home / ".Trash/old-report.pdf").unlink()
        (self.home / ".Trash/empty-file").write_bytes(b"")
        real_du = shutil.which("du", path="/bin:/usr/bin")
        self.write_tool("du", (
            '#!/bin/bash\n'
            'if [[ "$*" == *"/.Trash" ]]; then printf "0\\t%s/.Trash\\n" "$HOME"; exit 0; fi\n'
            f'exec {real_du} "$@"\n'
        ))
        # Only the Docker images question is asked; Trash must not prompt.
        code, output = self.run_pty(answers=[b"n\n"])
        self.assertEqual(code, 0, output)
        self.assertIn("Trash: nothing to clear (1 item(s), 0 KiB to free).", output)
        self.assertNotIn("Empty the Trash", output)
        self.assertTrue((self.home / ".Trash/empty-file").exists())


class ReportTest(Fixture):
    def fake_df(self, total, avail, device="/dev/disk1"):
        self.write_tool("df", (
            "#!/bin/bash\necho 'Filesystem 1024-blocks Used Available Capacity Mounted on'\n"
            f"echo '{device} {total} {total - avail} {avail} 50% /'\n"
        ))

    def report(self, **env):
        result = self.run_steps("--report-only", env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_warning_threshold_boundary(self):
        self.fake_df(100000, 15000)
        output = self.report()
        self.assertIn("(15%)", output)
        self.assertNotIn("Warning: less than", output)
        self.fake_df(100000, 14999)
        output = self.report()
        self.assertIn("(14%)", output)
        self.assertIn("Warning: less than 15% of this volume is free. Try the hint.", output)

    def test_threshold_can_be_overridden_for_one_run(self):
        self.fake_df(100000, 25000)
        self.assertIn("Warning: less than 30%", self.report(GROUNDWORK_DISK_LOW_FREE_PERCENT="30"))

    def test_device_names_with_spaces_parse(self):
        self.fake_df(100000, 50000, device="//me@server/My Share")
        self.assertIn("(50%)", self.report())

    def test_unmeasured_free_space_is_never_called_healthy(self):
        self.write_tool("df", "#!/bin/bash\nexit 1\n")
        self.assertIn("could not be measured", self.report())
        self.write_tool("df", "#!/bin/bash\necho garbage\necho more garbage\n")
        self.assertIn("could not be measured", self.report())

    def test_ten_biggest_folders_under_home_and_code(self):
        for index in range(12):
            self.fill(self.home / f"dir-{index:02d}/f", 8 * (index + 1))
        for index in range(12):
            self.fill(self.home / f"code/app-{index:02d}/f", 8 * (index + 1))
        output = self.report()
        home_part = output.split("Biggest folders under ~:")[1].split("Biggest folders under ~/code:")[0]
        code_part = output.split("Biggest folders under ~/code:")[1]
        self.assertEqual(len(home_part.strip().splitlines()), 10)
        self.assertEqual(len([line for line in code_part.splitlines() if "~/code/" in line]), 10)
        self.assertNotIn("dir-00", home_part)
        self.assertIn("~/code/app-11", code_part)
        self.assertNotIn("~/code/app-00", code_part)
        # The biggest comes first, and a nested folder is not listed under home.
        self.assertIn("~/.npm", home_part.strip().splitlines()[0])
        self.assertIn("~/code\n", home_part)
        self.assertNotIn("~/code/app", home_part)
        self.assertIn("~/code/app-11", code_part.strip().splitlines()[0])

    def test_many_folders_cannot_end_the_run(self):
        # One fake du prints enough rows that sort outlives a head that stops reading.
        (self.home / "code/one").mkdir(parents=True)
        long_name = "a-long-folder-name-so-the-rows-outgrow-a-pipe-buffer-" * 2
        self.write_tool("du", (
            '#!/bin/bash\nfor ((i = 0; i < 2000; i++)); do\n'
            f'  printf "8\\t%s/code/{long_name}%d\\n" "$HOME" "$i"\ndone\n'
        ))
        result = self.run_steps("--report-only")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len([line for line in result.stdout.splitlines() if f"~/code/{long_name}" in line]), 10)

    def test_no_pipe_into_head_under_pipefail(self):
        # A reader that stops early would end the run with 141.
        for script in (SCRIPT, DIR / "shared-steps.sh"):
            for number, line in enumerate(script.read_text().splitlines(), 1):
                self.assertNotRegex(line, r"\|\s*head\b", f"{script.name}:{number}")

    def test_many_unfinished_folders_cannot_end_the_run(self):
        for index in range(600):
            (self.home / f"huge-{index:04d}").mkdir()
        self.write_tool("du", '#!/bin/bash\nexec sleep 60\n')
        result = self.run_steps("--report-only", env={"GROUNDWORK_DISK_REPORT_DEADLINE_SECONDS": "1"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Did not finish in time", result.stdout)
        unfinished = result.stdout.split("Did not finish in time")[1]
        self.assertEqual(len([line for line in unfinished.splitlines() if "~/" in line]), 5)

    def test_a_scan_where_nothing_finished_still_names_folders(self):
        (self.home / "huge").mkdir()
        self.write_tool("du", '#!/bin/bash\nexec sleep 60\n')
        output = self.report(GROUNDWORK_DISK_REPORT_DEADLINE_SECONDS="1")
        self.assertIn("~/huge", output.split("Did not finish in time")[1])

    def test_a_folder_list_that_fails_says_so(self):
        real = shutil.which("find", path="/bin:/usr/bin")
        self.write_tool("find", (
            '#!/bin/bash\nif [[ "$*" == *"-type d"* ]]; then echo denied >&2; exit 1; fi\n'
            f'exec {real} "$@"\n'
        ))
        self.assertIn("A folder could not be listed, so these lists can be incomplete", self.report())

    def test_no_code_folder(self):
        self.assertIn("Biggest folders under ~/code:\n    none measured", self.report())

    def test_folder_names_cannot_steer_the_terminal(self):
        self.fill(self.home / "bad\033[2Jname/f", 8)
        output = self.report()
        self.assertNotIn("\033", output)
        self.assertIn("~/bad[2Jname", output)

    def test_scan_limit_keeps_finished_folders_and_names_the_rest(self):
        real = shutil.which("du", path="/bin:/usr/bin")
        self.fill(self.home / "quick/f", 8)
        self.fill(self.home / "code/fast-app/f", 8)
        (self.home / "huge").mkdir()
        (self.home / "code/huge-app").mkdir()
        self.write_tool("du", (
            '#!/bin/bash\nfor a in "$@"; do case "$a" in\n'
            '  *huge*) echo $$ >>"$FAKE_STATE/du.pid"; exec sleep 300 ;;\n'
            f'esac; done\nexec {real} "$@"\n'
        ))
        started = time.monotonic()
        output = self.report(GROUNDWORK_DISK_REPORT_DEADLINE_SECONDS="1")
        self.assertLess(time.monotonic() - started, 20)
        self.assertIn("stopped at its 1s limit, so these lists are incomplete", output)
        self.assertRegex(output, r"KiB  ~/quick\n")
        self.assertRegex(output, r"KiB  ~/code/fast-app\n")
        unfinished = output.split("Did not finish in time")[1]
        self.assertIn("~/huge\n", unfinished)
        self.assertIn("~/code/huge-app\n", unfinished)
        for pid in (self.state / "du.pid").read_text().split():
            self.assert_process_gone(int(pid))

    def test_a_symlinked_code_folder_is_measured_where_it_lives(self):
        real_code = self.root / "work-disk/code"
        self.fill(real_code / "app/f", 8)
        (self.home / "code").symlink_to(real_code)
        output = self.report()
        code_part = output.split("Biggest folders under ~/code:")[1]
        self.assertIn(f"{real_code}/app", code_part)

    def test_cache_children_are_measured_in_parallel_and_rolled_up_into_home(self):
        self.fill(self.home / ".cache/alpha/f", 16)
        self.fill(self.home / ".cache/.dotdir/f", 32)
        self.fill(self.home / ".cache/loose.bin", 24)
        real_du = shutil.which("du", path="/bin:/usr/bin")
        self.write_tool("du", (
            '#!/bin/bash\n'
            'printf "du %s\\n" "$*" >>"$FAKE_LOG"\n'
            f'exec {real_du} "$@"\n'
        ))
        output = self.report()
        du_lines = [line for line in self.commands() if line.startswith("du ")]
        # ~/.cache itself is not walked as one monolithic du job; its children are.
        self.assertFalse(any(line.endswith(f" {self.home}/.cache") for line in du_lines), du_lines)
        self.assertTrue(any(f"{self.home}/.cache/alpha" in line for line in du_lines), du_lines)
        self.assertTrue(any(f"{self.home}/.cache/.dotdir" in line for line in du_lines), du_lines)
        self.assertTrue(any(f"{self.home}/.cache/loose.bin" in line for line in du_lines), du_lines)
        home_part = output.split("Biggest folders under ~:")[1].split("Biggest folders under ~/code:")[0]
        self.assertIn("~/.cache\n", home_part)
        self.assertNotIn("~/.cache/alpha", home_part)
        self.assertNotIn("Biggest folders under ~/.cache:", output)

    def test_cache_breakdown_threshold_below_and_at_five_gib(self):
        for index in range(11):
            (self.home / f".cache/sub-{index:02d}").mkdir(parents=True)
        (self.home / ".cache/.dot-big").mkdir(parents=True)
        (self.home / ".cache/loose.bin").write_bytes(b"x")
        # Below 5 GiB (5242879 KiB total): no ~/.cache breakdown section.
        self.write_tool("du", textwrap.dedent(f"""\
            #!/bin/bash
            for arg in "$@"; do
              case "$arg" in
                -*) continue ;;
                {self.home}/.cache/.dot-big) printf '5000000\\t%s\\n' "$arg" ;;
                {self.home}/.cache/loose.bin) printf '242868\\t%s\\n' "$arg" ;;
                {self.home}/.cache/sub-*) printf '1\\t%s\\n' "$arg" ;;
                *) printf '8\\t%s\\n' "$arg" ;;
              esac
            done
            """))
        output = self.report()
        home_part = output.split("Biggest folders under ~:")[1].split("Biggest folders under ~/code:")[0]
        self.assertIn("~/.cache\n", home_part)
        self.assertNotIn("Biggest folders under ~/.cache:", output)

        # At 5 GiB (5242880 KiB total): breakdown section is printed, top 10, dot-dir included, loose file excluded.
        self.write_tool("du", textwrap.dedent(f"""\
            #!/bin/bash
            for arg in "$@"; do
              case "$arg" in
                -*) continue ;;
                {self.home}/.cache/.dot-big) printf '5000000\\t%s\\n' "$arg" ;;
                {self.home}/.cache/loose.bin) printf '242805\\t%s\\n' "$arg" ;;
                {self.home}/.cache/sub-00) printf '1\\t%s\\n' "$arg" ;;
                {self.home}/.cache/sub-01) printf '2\\t%s\\n' "$arg" ;;
                {self.home}/.cache/sub-*) printf '8\\t%s\\n' "$arg" ;;
                *) printf '8\\t%s\\n' "$arg" ;;
              esac
            done
            """))
        output = self.report()
        home_part = output.split("Biggest folders under ~:")[1].split("Biggest folders under ~/code:")[0]
        self.assertIn("5.0 GiB  ~/.cache\n", home_part)
        self.assertIn("Biggest folders under ~/.cache:", output)
        cache_part = output.split("Biggest folders under ~/.cache:")[1]
        cache_lines = [line for line in cache_part.splitlines() if "~/.cache/" in line]
        self.assertEqual(len(cache_lines), 10)
        self.assertIn("~/.cache/.dot-big", cache_lines[0])
        self.assertNotIn("~/.cache/sub-00", cache_part)
        self.assertNotIn("~/.cache/sub-01", cache_part)
        self.assertNotIn("loose.bin", cache_part)

    def test_missing_cache_folder_reports_cleanly(self):
        self.assertFalse((self.home / ".cache").exists())
        output = self.report()
        self.assertNotIn("~/.cache", output)
        self.assertNotIn("Biggest folders under ~/.cache:", output)

    def test_symlinked_cache_folder_is_measured_where_it_lives(self):
        real_cache = self.root / "ext-disk/cache"
        (real_cache / "big").mkdir(parents=True)
        (real_cache / ".dot").mkdir(parents=True)
        (self.home / ".cache").symlink_to(real_cache)
        self.write_tool("du", textwrap.dedent(f"""\
            #!/bin/bash
            for arg in "$@"; do
              case "$arg" in
                -*) continue ;;
                {real_cache}/big) printf '3000000\\t%s\\n' "$arg" ;;
                {real_cache}/.dot) printf '2500000\\t%s\\n' "$arg" ;;
                *) printf '8\\t%s\\n' "$arg" ;;
              esac
            done
            """))
        output = self.report()
        home_part = output.split("Biggest folders under ~:")[1].split("Biggest folders under ~/code:")[0]
        self.assertNotIn("~/.cache", home_part)
        self.assertIn("Biggest folders under ~/.cache:", output)
        cache_part = output.split("Biggest folders under ~/.cache:")[1]
        self.assertIn(f"{real_cache}/big", cache_part)
        self.assertIn(f"{real_cache}/.dot", cache_part)

    def test_cache_scan_deadline_keeps_finished_children_and_names_unfinished(self):
        real = shutil.which("du", path="/bin:/usr/bin")
        self.fill(self.home / ".cache/fast/f", 16)
        (self.home / ".cache/huge-cache").mkdir(parents=True)
        self.write_tool("du", (
            '#!/bin/bash\nfor a in "$@"; do case "$a" in\n'
            '  *huge-cache*) echo $$ >>"$FAKE_STATE/du.pid"; exec sleep 300 ;;\n'
            f'esac; done\nexec {real} "$@"\n'
        ))
        started = time.monotonic()
        output = self.report(GROUNDWORK_DISK_REPORT_DEADLINE_SECONDS="1")
        self.assertLess(time.monotonic() - started, 20)
        self.assertIn("stopped at its 1s limit, so these lists are incomplete", output)
        home_part = output.split("Biggest folders under ~:")[1].split("Biggest folders under ~/code:")[0]
        self.assertIn("~/.cache\n", home_part)
        unfinished = output.split("Did not finish in time")[1]
        self.assertIn("~/.cache/huge-cache\n", unfinished)
        for pid in (self.state / "du.pid").read_text().split():
            self.assert_process_gone(int(pid))

    def test_home_behind_parent_symlink_still_rolls_up_code_and_cache(self):
        real_parent = self.root / "real-parent"
        real_home = real_parent / "home"
        (real_home / "code/app").mkdir(parents=True)
        (real_home / ".cache/big").mkdir(parents=True)
        sym_parent = self.root / "sym-parent"
        sym_parent.symlink_to(real_parent)
        sym_home = sym_parent / "home"
        self.write_tool("du", textwrap.dedent(f"""\
            #!/bin/bash
            for arg in "$@"; do
              case "$arg" in
                -*) continue ;;
                {sym_home}/.cache/big) printf '5300000\\t%s\\n' "$arg" ;;
                {sym_home}/code/app) printf '128\\t%s\\n' "$arg" ;;
                *) printf '8\\t%s\\n' "$arg" ;;
              esac
            done
            """))
        output = self.report(HOME=str(sym_home))
        home_part = output.split("Biggest folders under ~:")[1].split("Biggest folders under ~/code:")[0]
        code_part = output.split("Biggest folders under ~/code:")[1].split("Biggest folders under ~/.cache:")[0]
        cache_part = output.split("Biggest folders under ~/.cache:")[1]
        self.assertIn("~/code\n", home_part)
        self.assertIn("~/.cache\n", home_part)
        self.assertIn("~/code/app\n", code_part)
        self.assertIn("~/.cache/big\n", cache_part)
        self.assertNotIn(str(real_parent), cache_part)

    def test_cache_symlink_to_home_does_not_steal_home_folders(self):
        self.fill(self.home / "docs/f", 16)
        (self.home / ".cache").symlink_to(self.home)
        output = self.report()
        home_part = output.split("Biggest folders under ~:")[1].split("Biggest folders under ~/code:")[0]
        self.assertIn("~/docs\n", home_part)
        self.assertNotIn("Biggest folders under ~/.cache:", output)

    @unittest.skipIf(os.geteuid() == 0, "root can read chmod 000 directories")
    def test_unreadable_cache_folder_reports_incomplete_list(self):
        cache_dir = self.home / ".cache"
        self.fill(cache_dir / "secret/f", 16)
        cache_dir.chmod(0o000)
        self.addCleanup(lambda: cache_dir.chmod(0o700))
        output = self.report()
        self.assertIn("A folder could not be listed, so these lists can be incomplete.", output)

    def test_a_home_with_no_folders_measures_nothing(self):
        shutil.rmtree(self.home / ".npm")
        shutil.rmtree(self.home / ".Trash")
        self.write_tool("du", '#!/bin/bash\nprintf "du %s\\n" "$*" >>"$FAKE_LOG"\n')
        output = self.report()
        self.assertIn("Biggest folders under ~:\n    none measured", output)
        self.assertEqual(self.commands(), [])

    def assert_process_gone(self, pid):
        for _ in range(50):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return
            time.sleep(0.1)
        self.fail(f"pid {pid} is still running")

    def test_unreadable_folders_say_the_sizes_can_be_low(self):
        real = shutil.which("du", path="/bin:/usr/bin")
        self.write_tool("du", (
            f'#!/bin/bash\n{real} "$@"\necho "du: x: Operation not permitted" >&2\nexit 1\n'
        ))
        self.assertIn("Some folders could not be read", self.report())

    def test_folder_scan_runs_in_parallel_within_bounded_pool(self):
        for name in ("par-a", "par-b", "par-c", "par-d", "par-e"):
            (self.home / name).mkdir()
        active_dir = self.state / "active"
        active_dir.mkdir()
        self.write_tool("du", textwrap.dedent(f"""\
            #!/bin/bash
            target="${{@: -1}}"
            case "$target" in
              */par-*)
                mark="{active_dir}/$$"
                : >"$mark"
                sleep 0.35
                shopt -s nullglob
                marks=("{active_dir}"/*)
                printf '%s\\n' "${{#marks[@]}}" >>"{self.state}/concurrency.log"
                rm -f "$mark"
                ;;
            esac
            printf '64\\t%s\\n' "$target"
            """))
        started = time.monotonic()
        output = self.report(GROUNDWORK_DISK_SCAN_JOBS="3")
        elapsed = time.monotonic() - started
        counts = [int(x) for x in (self.state / "concurrency.log").read_text().split()]
        self.assertGreaterEqual(max(counts), 2, f"expected concurrent du workers, saw {counts}")
        self.assertLessEqual(max(counts), 3, f"exceeded bounded pool of 3, saw {counts}")
        # 5 jobs * 0.35s serialized would be >=1.75s; with P=3 it overlaps cleanly.
        self.assertLess(elapsed, 5.0, output)

    def test_hard_linked_siblings_are_deduplicated_matching_du_xsk(self):
        # Finding 1: hard-linked files across sibling subdirs inside one top-level
        # folder must be deduplicated by a single `du -xsk <top_folder>`, not 5x.
        src = self.home / "shared-links/a/blob"
        self.fill(src, 128)
        for sub in ("b", "c", "d", "e"):
            dst = self.home / "shared-links" / sub / "blob"
            dst.parent.mkdir(parents=True, exist_ok=True)
            os.link(src, dst)
        real_du = shutil.which("du", path="/bin:/usr/bin")
        exact_kib = int(
            subprocess.check_output([real_du, "-xsk", "--", str(self.home / "shared-links")], text=True)
            .split("\t", 1)[0]
        )
        self.write_tool("du", (
            '#!/bin/bash\n'
            'printf "du %s\\n" "$*" >>"$FAKE_LOG"\n'
            f'exec {real_du} "$@"\n'
        ))
        output = self.report()
        du_lines = [line for line in self.commands() if line.startswith("du ")]
        # Exactly one du -xsk on ~/shared-links (never sharded into subdirs).
        self.assertEqual(
            [line for line in du_lines if f"{self.home}/shared-links" in line],
            [f"du -xsk -- {self.home}/shared-links"],
        )
        home_part = output.split("Biggest folders under ~:")[1].split("Biggest folders under ~/code:")[0]
        self.assertIn(f"{exact_kib} KiB  ~/shared-links\n", home_part)

    def test_code_or_cache_symlink_inside_home_not_double_counted(self):
        # Finding 2: ~/code or ~/.cache symlinked to a folder inside $HOME must not
        # double-enqueue children or drop the enclosing ~/work folder from ~.
        self.fill(self.home / "work/code/app/f", 64)
        self.fill(self.home / "work/cache/sub/f", 32)
        (self.home / "code").symlink_to(self.home / "work/code")
        (self.home / ".cache").symlink_to(self.home / "work/cache")
        real_du = shutil.which("du", path="/bin:/usr/bin")
        self.write_tool("du", (
            '#!/bin/bash\n'
            'printf "du %s\\n" "$*" >>"$FAKE_LOG"\n'
            f'exec {real_du} "$@"\n'
        ))
        output = self.report()
        du_lines = [line for line in self.commands() if line.startswith("du ")]
        app_calls = [line for line in du_lines if line.endswith("/work/code/app")]
        sub_calls = [line for line in du_lines if line.endswith("/work/cache/sub")]
        self.assertEqual(len(app_calls), 1, du_lines)
        self.assertEqual(len(sub_calls), 1, du_lines)
        home_part = output.split("Biggest folders under ~:")[1].split("Biggest folders under ~/code:")[0]
        code_part = output.split("Biggest folders under ~/code:")[1]
        self.assertIn("~/work\n", home_part)
        self.assertIn("/work/code/app\n", code_part)

    def test_nested_subdirectories_are_never_passed_as_du_operands(self):
        # Finding 3: nested subdirs (potential mount points at depth 2..4) are never
        # passed as direct operands to du -xsk, preserving -x filesystem boundaries.
        self.fill(self.home / "nested/lvl2/lvl3/mountpoint/f", 16)
        real_du = shutil.which("du", path="/bin:/usr/bin")
        self.write_tool("du", (
            '#!/bin/bash\n'
            'printf "du %s\\n" "$*" >>"$FAKE_LOG"\n'
            f'exec {real_du} "$@"\n'
        ))
        self.report()
        du_lines = [line for line in self.commands() if line.startswith("du ")]
        nested_calls = [line for line in du_lines if f"{self.home}/nested" in line]
        self.assertEqual(nested_calls, [f"du -xsk -- {self.home}/nested"])

    def test_folder_report_ordering_is_deterministic_on_equal_sizes(self):
        for name in ("tie-d", "tie-b", "tie-a", "tie-c"):
            (self.home / name).mkdir()
        # Deliberately finish tie-d first and tie-a last with identical sizes.
        self.write_tool("du", textwrap.dedent("""\
            #!/bin/bash
            target="${@: -1}"
            case "$target" in
              */tie-a) sleep 0.25; printf '512\\t%s\\n' "$target" ;;
              */tie-b) sleep 0.15; printf '512\\t%s\\n' "$target" ;;
              */tie-c) sleep 0.05; printf '512\\t%s\\n' "$target" ;;
              */tie-d) printf '512\\t%s\\n' "$target" ;;
              *) printf '8\\t%s\\n' "$target" ;;
            esac
            """))
        output = self.report(GROUNDWORK_DISK_SCAN_JOBS="4")
        home_part = output.split("Biggest folders under ~:")[1].split("Biggest folders under ~/code:")[0]
        ties = [line.strip().split()[-1] for line in home_part.splitlines() if "~/tie-" in line]
        self.assertEqual(ties, ["~/tie-a", "~/tie-b", "~/tie-c", "~/tie-d"])

    def test_parallel_folder_scan_timeout_reaps_entire_process_group(self):
        (self.home / "slow-a").mkdir()
        (self.home / "slow-b").mkdir()
        self.write_tool("du", textwrap.dedent(f"""\
            #!/bin/bash
            target="${{@: -1}}"
            case "$target" in
              */slow-*)
                sleep 300 &
                child=$!
                printf '%s\\n%s\\n' "$$" "$child" >>"{self.state}/pgid-pids.log"
                wait "$child"
                ;;
              *)
                printf '8\\t%s\\n' "$target"
                ;;
            esac
            """))
        output = self.report(GROUNDWORK_DISK_REPORT_DEADLINE_SECONDS="1", GROUNDWORK_DISK_SCAN_JOBS="4")
        self.assertIn("stopped at its 1s limit, so these lists are incomplete", output)
        pids = [int(p) for p in (self.state / "pgid-pids.log").read_text().split()]
        self.assertGreaterEqual(len(pids), 2)
        for pid in pids:
            self.assert_process_gone(pid)

    def test_extra_report_paths(self):
        backup = self.home / "Library/Application Support/MobileSync/Backup"
        self.fill(backup / "one/Manifest.db", 16)
        self.steps.write_text(STEPS + textwrap.dedent("""\
            dc_adapter_report_paths() {
              dc_report_path "iPhone backups" "$HOME/Library/Application Support/MobileSync/Backup" "Manage them in Finder."
              dc_report_path "Absent" "$HOME/not-here" "Never printed."
            }
            """))
        output = self.report()
        self.assertIn("iPhone backups: ", output)
        self.assertIn("at ~/Library/Application Support/MobileSync/Backup. Manage them in Finder.", output)
        self.assertNotIn("Absent", output)

    def test_report_writes_nothing_under_home(self):
        before = sorted(str(p) for p in self.home.rglob("*"))
        self.report()
        self.assertEqual(sorted(str(p) for p in self.home.rglob("*")), before)


class BoundedTest(Fixture):
    def hang_steps(self):
        self.write_tool("hang", (
            '#!/bin/bash\ntrap "" TERM\nsleep 300 &\n'
            'echo "$$ $!" >"$FAKE_STATE/hang.pids"\nwait\nsleep 300\n'
        ))
        self.steps.write_text(textwrap.dedent("""\
            dc_adapter_steps() {
              dc_allow_command hang
              dc_step auto any stuck "Stuck"
              dc_step auto any after "After"
            }
            dc_plan_stuck() { DC_PLAN_STATE=ready; DC_PLAN_TEXT=x; }
            dc_act_stuck() { dc_mutate stuck hang; }
            dc_plan_after() { DC_PLAN_STATE=ready; DC_PLAN_TEXT=x; }
            dc_act_after() { dc_mutate after npm cache clean --force --cache "$HOME/.npm"; }
            """))

    def assert_gone(self):
        for pid in (self.state / "hang.pids").read_text().split():
            for _ in range(60):
                try:
                    os.kill(int(pid), 0)
                except ProcessLookupError:
                    break
                time.sleep(0.1)
            else:
                self.fail(f"pid {pid} survived")

    def test_a_stuck_step_stops_with_its_whole_tree_and_later_steps_run(self):
        self.hang_steps()
        started = time.monotonic()
        result = self.run_steps(env={"GROUNDWORK_DISK_STEP_DEADLINE_SECONDS": "1"})
        self.assertLess(time.monotonic() - started, 20)
        self.assertEqual(result.returncode, 1)
        self.assertIn("Stuck: stopped at its time limit", result.stdout)
        self.assertIn(self.npm_clean(), self.commands())
        self.assert_gone()

    def cannot_signal_steps(self):
        """A command through sudo belongs to root, so kill fails while it runs."""
        self.write_tool("asroot", '#!/bin/bash\necho $$ >"$FAKE_STATE/hang.pids"\nexec sleep 20\n')
        self.addCleanup(self.kill_recorded_pids)
        self.steps.write_text(textwrap.dedent("""\
            kill() { return 1; }
            dc_adapter_steps() {
              dc_allow_command asroot
              dc_step auto any stuck "Stuck"
              dc_step auto any later "Later"
            }
            dc_plan_stuck() { DC_PLAN_STATE=ready; DC_PLAN_TEXT=x; }
            dc_act_stuck() { dc_mutate stuck asroot; }
            dc_plan_later() { DC_PLAN_STATE=ready; DC_PLAN_TEXT=later; }
            dc_act_later() { printf 'later ran\\n' >>"$FAKE_LOG"; }
            """))

    def kill_recorded_pids(self):
        pids = self.state / "hang.pids"
        if pids.exists():
            for pid in pids.read_text().split():
                try:
                    os.kill(int(pid), signal.SIGKILL)
                except (ProcessLookupError, ValueError):
                    pass

    def test_a_process_that_cannot_be_signalled_keeps_its_deadline_and_says_so(self):
        self.cannot_signal_steps()
        started = time.monotonic()
        result = self.run_steps(env={"GROUNDWORK_DISK_STEP_DEADLINE_SECONDS": "1"})
        self.assertLess(time.monotonic() - started, 15)
        self.assertEqual(result.returncode, 125, result.stdout + result.stderr)
        self.assertNotIn("Stuck: cleared", result.stdout)
        self.assertIn("may still be running", result.stderr)
        self.assertNotIn("later ran", self.log.read_text())

    def test_a_ctrl_c_during_one_says_it_may_still_be_running(self):
        self.cannot_signal_steps()
        pids = self.state / "hang.pids"
        started = time.monotonic()
        code, output = self.run_pty(interrupt_when=pids.exists)
        self.assertEqual(code, 125, output)
        self.assertIn("may still be running", output)
        self.assertLess(time.monotonic() - started, 15)

    def test_a_ps_that_fails_proves_nothing_so_the_deadline_still_runs(self):
        real = shutil.which("ps", path="/bin:/usr/bin")
        self.cannot_signal_steps()
        # Every leader check is killed, as a Ctrl-C can kill it, so it never says gone.
        self.write_tool("ps", (
            '#!/bin/bash\nfor a in "$@"; do [[ "$a" != stat= ]] || kill -INT $$; done\n'
            f'exec {real} "$@"\n'
        ))
        started = time.monotonic()
        result = self.run_steps(env={"GROUNDWORK_DISK_STEP_DEADLINE_SECONDS": "1"})
        self.assertLess(time.monotonic() - started, 15)
        self.assertNotIn("Stuck: cleared", result.stdout)

    def test_a_step_stopped_at_its_limit_prints_no_raw_shell_lines(self):
        self.hang_steps()
        result = self.run_steps(env={"GROUNDWORK_DISK_STEP_DEADLINE_SECONDS": "1"})
        for raw in ("Killed", "Terminated", "setpgid", "line "):
            self.assertNotIn(raw, result.stderr, raw)

    def test_a_signal_to_the_run_stops_its_step(self):
        for signum, status in ((signal.SIGTERM, 143), (signal.SIGHUP, 129)):
            self.hang_steps()
            pids = self.state / "hang.pids"
            pids.unlink(missing_ok=True)
            self.log.write_text("")
            # Non-interactive shells cannot trap a signal inherited as SIG_IGN.
            process = subprocess.Popen(
                [str(SCRIPT), "run", "--steps", str(self.steps)],
                env=self.env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                start_new_session=True,
                preexec_fn=lambda s=signum: signal.signal(s, signal.SIG_DFL),
            )
            try:
                deadline = time.monotonic() + 20
                while not pids.exists():
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(0.05)
                process.send_signal(signum)
                stdout, stderr = process.communicate(timeout=30)
            finally:
                self._kill_process_group(process.pid)
                if process.poll() is None:
                    process.kill()
                    process.communicate(timeout=5)
            self.assertEqual(process.returncode, status, stdout + stderr)
            self.assertIn("interrupted", stderr)
            self.assertFalse([c for c in self.commands() if "cache clean" in c])
            self.assert_gone()

    def test_a_slow_step_says_it_is_still_running(self):
        self.write_tool("slowly", '#!/bin/bash\nexec sleep 3\n')
        self.steps.write_text(textwrap.dedent("""\
            dc_adapter_steps() { dc_allow_command slowly; dc_step auto any slow "Slow"; }
            dc_plan_slow() { DC_PLAN_STATE=ready; DC_PLAN_TEXT=x; }
            dc_act_slow() { dc_mutate slow slowly; }
            """))
        result = self.run_steps(env={"GROUNDWORK_DISK_HEARTBEAT_SECONDS": "1"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Still running: slow", result.stderr)

    def test_interrupting_a_step_stops_its_tree_and_exits_130(self):
        self.hang_steps()
        pids = self.state / "hang.pids"
        code, output = self.run_pty(interrupt_when=pids.exists)
        self.assertEqual(code, 130, output)
        self.assertFalse([c for c in self.commands() if "cache clean" in c])
        self.assert_gone()

    def test_a_slow_query_cannot_hang_the_run(self):
        self.write_tool("npm", '#!/bin/bash\nexec sleep 300\n')
        started = time.monotonic()
        result = self.run_steps(env={"GROUNDWORK_DISK_OBSERVE_DEADLINE_SECONDS": "1"})
        self.assertLess(time.monotonic() - started, 20)
        self.assertIn("npm did not say where its cache is", result.stdout)
        self.assertIn("Disk report", result.stdout)

    def test_a_process_left_behind_does_not_count_as_success(self):
        self.write_tool("leaky", '#!/bin/bash\nsleep 300 &\necho $! >"$FAKE_STATE/hang.pids"\nexit 0\n')
        self.steps.write_text(textwrap.dedent("""\
            dc_adapter_steps() { dc_allow_command leaky; dc_step auto any leaky "Leaky"; }
            dc_plan_leaky() { DC_PLAN_STATE=ready; DC_PLAN_TEXT=x; }
            dc_act_leaky() { dc_mutate leaky leaky; }
            """))
        result = self.run_steps()
        self.assertEqual(result.returncode, 1)
        self.assertIn("left a background process", result.stdout + result.stderr)
        self.assertIn("Leaky: failed (exit 70)", result.stdout)
        self.assert_gone()

    def test_a_vanished_path_mid_run_exits_125_instead_of_spinning(self):
        self.hang_steps()
        self.addCleanup(self.kill_recorded_pids)
        pids = self.state / "hang.pids"
        process = subprocess.Popen(
            [str(SCRIPT), "run", "--steps", str(self.steps)],
            env=self.env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        try:
            deadline = time.monotonic() + 15
            while not pids.exists():
                self.assertLess(time.monotonic(), deadline, "hang step did not start in time")
                time.sleep(0.05)
            started = time.monotonic()
            self.bin.rename(self.root / "bin-gone")
            stdout, stderr = process.communicate(timeout=15)
        finally:
            self._kill_process_group(process.pid)
            if process.poll() is None:
                process.kill()
                process.communicate(timeout=5)
        self.assertLess(time.monotonic() - started, 10)
        self.assertEqual(process.returncode, 125, stdout + stderr)
        self.assert_gone()

    def test_a_broken_date_or_sleep_in_bounded_loop_exits_125(self):
        real_date = shutil.which("date", path="/bin:/usr/bin")
        real_sleep = shutil.which("sleep", path="/bin:/usr/bin")
        self.addCleanup(self.kill_recorded_pids)

        self.hang_steps()
        self.write_tool("date", (
            '#!/bin/bash\n'
            'if [[ -f "$FAKE_STATE/hang.pids" ]]; then echo "not-a-number"; exit 0; fi\n'
            f'exec {real_date} "$@"\n'
        ))
        started = time.monotonic()
        result = self.run_steps(timeout=15)
        self.assertLess(time.monotonic() - started, 10)
        self.assertEqual(result.returncode, 125, result.stdout + result.stderr)
        self.assert_gone()

        (self.bin / "date").unlink()
        (self.bin / "date").symlink_to(real_date)
        (self.state / "hang.pids").unlink(missing_ok=True)
        self.write_tool("sleep", (
            '#!/bin/bash\n'
            'if [[ -f "$FAKE_STATE/hang.pids" && "${1:-}" != 300 ]]; then exit 127; fi\n'
            f'exec {real_sleep} "$@"\n'
        ))
        started = time.monotonic()
        result = self.run_steps(timeout=15)
        self.assertLess(time.monotonic() - started, 10)
        self.assertEqual(result.returncode, 125, result.stdout + result.stderr)
        self.assert_gone()

    def test_ctrl_c_during_date_in_bounded_loop_exits_130(self):
        real_date = shutil.which("date", path="/bin:/usr/bin")
        real_sleep = shutil.which("sleep", path="/bin:/usr/bin")
        self.hang_steps()
        self.addCleanup(self.kill_recorded_pids)
        in_date = self.state / "in-date"
        self.write_tool("date", (
            '#!/bin/bash\n'
            'if [[ -f "$FAKE_STATE/hang.pids" ]]; then\n'
            '  : >"$FAKE_STATE/in-date"\n'
            f'  exec {real_sleep} 30\n'
            'fi\n'
            f'exec {real_date} "$@"\n'
        ))
        started = time.monotonic()
        code, output = self.run_pty(interrupt_when=in_date.exists, timeout=15)
        self.assertLess(time.monotonic() - started, 10)
        self.assertEqual(code, 130, output)
        self.assertIn("interrupted", output)
        self.assertNotIn("may still be running", output)
        self.assert_gone()

    def test_temporary_files_are_removed(self):
        self.run_steps()
        self.assertEqual(list(self.tmp.iterdir()), [])


class LockTest(Fixture):
    def locked_steps(self, acquire):
        self.steps.write_text(STEPS + textwrap.dedent(f"""\
            dc_adapter_lock_acquire() {{ printf 'lock acquire\\n' >>"$FAKE_LOG"; {acquire}; }}
            dc_adapter_lock_release() {{ printf 'lock release\\n' >>"$FAKE_LOG"; }}
            """))

    def test_a_held_lock_skips_every_change_but_still_reports(self):
        self.locked_steps("return 1")
        result = self.run_steps()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("skipped because another Groundwork maintenance run holds the lock", result.stdout)
        self.assertIn("Disk report", result.stdout)
        self.assert_no_mutation()

    def test_the_lock_is_held_around_changes_and_not_during_questions(self):
        self.locked_steps("return 0")
        code, output = self.run_pty(answers=[b"y\n", b"n\n"])
        self.assertEqual(code, 0, output)
        commands = self.commands()
        first_release = commands.index("lock release")
        self.assertLess(commands.index(self.npm_clean()), first_release)
        self.assertLess(first_release, commands.index("docker image prune --all --force"))
        second_acquire = len(commands) - 1 - commands[::-1].index("lock acquire")
        self.assertLess(first_release, second_acquire)
        self.assertLess(second_acquire, commands.index("docker image prune --all --force"))
        self.assertEqual(commands[-1], "lock release")

    def test_a_dry_run_and_a_report_never_take_the_lock(self):
        self.locked_steps("return 0")
        self.run_steps("--dry-run")
        self.run_steps("--report-only")
        self.assertNotIn("lock acquire", self.commands())


class T3ScratchAndAgentReportTest(Fixture):
    T3_STEPS = """\
dc_adapter_steps() {
  dc_step auto any t3-scratch "T3 scratch"
}
"""

    def setUp(self):
        super().setUp()
        self.steps.write_text(self.T3_STEPS)

    def age_tree(self, path, days):
        stamp = time.time() - (days * 86400)
        if path.is_symlink():
            os.utime(path, (stamp, stamp), follow_symlinks=False)
            return
        if path.is_dir():
            for root, dirs, files in os.walk(path, topdown=False, followlinks=False):
                for name in files:
                    p = Path(root) / name
                    os.utime(p, (stamp, stamp), follow_symlinks=False)
                for name in dirs:
                    p = Path(root) / name
                    os.utime(p, (stamp, stamp), follow_symlinks=False)
                os.utime(root, (stamp, stamp), follow_symlinks=False)
        else:
            os.utime(path, (stamp, stamp), follow_symlinks=False)

    def link_git(self):
        real_git = shutil.which("git", path="/usr/bin:/usr/local/bin:/opt/homebrew/bin:/bin")
        self.assertIsNotNone(real_git, "git is required for git-safety tests")
        (self.bin / "git").symlink_to(real_git)
        return real_git

    def run_git(self, *args, cwd):
        env = {
            "HOME": str(self.home),
            "PATH": str(self.bin),
            "GIT_AUTHOR_NAME": "Test User",
            "GIT_AUTHOR_EMAIL": "test@example.com",
            "GIT_COMMITTER_NAME": "Test User",
            "GIT_COMMITTER_EMAIL": "test@example.com",
        }
        return subprocess.run(
            ["git", *args],
            cwd=cwd,
            env=env,
            check=True,
            capture_output=True,
            text=True,
        )

    def test_missing_or_empty_t3_scratch_reports_nothing(self):
        result = self.run_steps()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("T3 scratch: nothing to clear (no T3 scratch folder here).", result.stdout)

        scratch = self.home / ".t3/scratch"
        scratch.mkdir(parents=True)
        (scratch / ".DS_Store").write_text("finder")
        result = self.run_steps()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("T3 scratch: nothing to clear (the T3 scratch folder is empty).", result.stdout)

    def test_stale_scratch_pruned_and_recent_preserved(self):
        scratch = self.home / ".t3/scratch"
        stale_dir = scratch / "stale-session"
        recent_dir = scratch / "active-session"
        stale_file = scratch / "stale.log"
        self.fill(stale_dir / "nested/blob.bin", 32)
        self.fill(recent_dir / "old.txt", 8)
        self.fill(recent_dir / "nested/fresh.txt", 8)
        self.fill(stale_file, 16)

        self.age_tree(stale_dir, 10)
        self.age_tree(stale_file, 10)
        self.age_tree(recent_dir, 10)
        # Only one deeply nested file is recent: the whole top-level entry must stay.
        now = time.time() - 3600
        os.utime(recent_dir / "nested/fresh.txt", (now, now))

        dry = self.run_steps("--dry-run")
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertIn("2 of 3 entry(s) older than 7d", dry.stdout)
        self.assertTrue(stale_dir.exists())
        self.assertTrue(stale_file.exists())
        self.assertTrue(recent_dir.exists())

        result = self.run_steps()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("T3 scratch: cleared. Removed 2 entry(s)", result.stdout)
        self.assertFalse(stale_dir.exists())
        self.assertFalse(stale_file.exists())
        self.assertTrue((recent_dir / "nested/fresh.txt").exists())

    def test_retention_window_override_respected_and_validated(self):
        scratch = self.home / ".t3/scratch"
        entry = scratch / "four-days-old"
        self.fill(entry / "data.txt", 16)
        self.age_tree(entry, 4)

        default_run = self.run_steps()
        self.assertEqual(default_run.returncode, 0, default_run.stderr)
        self.assertIn("nothing to clear", default_run.stdout)
        self.assertTrue(entry.exists())

        for bad in ("0", "-1", "abc", "9999"):
            bad_run = self.run_steps(env={"GROUNDWORK_T3_SCRATCH_MAX_AGE_DAYS": bad})
            self.assertEqual(bad_run.returncode, 64, bad)
            self.assertTrue(entry.exists())

        short_run = self.run_steps(env={"GROUNDWORK_T3_SCRATCH_MAX_AGE_DAYS": "3"})
        self.assertEqual(short_run.returncode, 0, short_run.stderr)
        self.assertIn("T3 scratch: cleared. Removed 1 entry(s)", short_run.stdout)
        self.assertFalse(entry.exists())

    def test_git_checkouts_dirty_ahead_stashed_or_local_preserved_clean_pushed_pruned(self):
        self.link_git()
        scratch = self.home / ".t3/scratch"
        scratch.mkdir(parents=True)
        remote = self.root / "remote.git"
        self.run_git("init", "--bare", str(remote), cwd=self.root)

        seed = self.root / "seed"
        self.run_git("clone", str(remote), str(seed), cwd=self.root)
        (seed / "README.md").write_text("hello\n")
        self.run_git("add", "README.md", cwd=seed)
        self.run_git("commit", "-m", "init", cwd=seed)
        self.run_git("push", "origin", "HEAD", cwd=seed)

        # 1. Clean and pushed -> eligible to prune.
        clean_repo = scratch / "clean-pushed"
        self.run_git("clone", str(remote), str(clean_repo), cwd=scratch)

        # 2. Dirty working tree -> must be preserved.
        dirty_repo = scratch / "dirty-tree"
        self.run_git("clone", str(remote), str(dirty_repo), cwd=scratch)
        (dirty_repo / "untracked.txt").write_text("wip\n")

        # 3. Ahead of upstream (unpushed commit) -> must be preserved.
        ahead_repo = scratch / "ahead-commit"
        self.run_git("clone", str(remote), str(ahead_repo), cwd=scratch)
        (ahead_repo / "README.md").write_text("changed\n")
        self.run_git("commit", "-am", "local unpushed", cwd=ahead_repo)

        # 4. Local-only repo with no remote -> must be preserved.
        local_repo = scratch / "no-remote"
        local_repo.mkdir()
        self.run_git("init", cwd=local_repo)
        (local_repo / "notes.txt").write_text("local only\n")
        self.run_git("add", "notes.txt", cwd=local_repo)
        self.run_git("commit", "-m", "local init", cwd=local_repo)

        # 5. Clean working tree with stashed work -> must be preserved.
        stash_repo = scratch / "stashed-work"
        self.run_git("clone", str(remote), str(stash_repo), cwd=scratch)
        (stash_repo / "README.md").write_text("stashed\n")
        self.run_git("stash", "push", "-m", "wip", cwd=stash_repo)

        for repo in (clean_repo, dirty_repo, ahead_repo, local_repo, stash_repo):
            self.age_tree(repo, 10)

        result = self.run_steps()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("T3 scratch: cleared. Removed 1 entry(s)", result.stdout)
        self.assertFalse(clean_repo.exists())
        self.assertTrue(dirty_repo.exists())
        self.assertTrue(ahead_repo.exists())
        self.assertTrue(local_repo.exists())
        self.assertTrue(stash_repo.exists())

    def test_git_checkout_fails_closed_when_git_unavailable(self):
        scratch = self.home / ".t3/scratch"
        repo = scratch / "has-git-dir"
        (repo / ".git").mkdir(parents=True)
        self.fill(repo / "file.txt", 8)
        self.age_tree(repo, 10)
        # git is not in self.bin by default.
        result = self.run_steps()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("nothing to clear", result.stdout)
        self.assertTrue(repo.exists())

    def test_live_process_open_handle_preserved_via_lsof(self):
        scratch = self.home / ".t3/scratch"
        busy = scratch / "in-use-dir"
        idle = scratch / "idle-dir"
        self.fill(busy / "a.txt", 16)
        self.fill(idle / "b.txt", 16)
        self.age_tree(busy, 10)
        self.age_tree(idle, 10)

        self.write_tool("lsof", textwrap.dedent("""\
            #!/bin/bash
            for arg in "$@"; do
              case "$arg" in
                *in-use-dir*)
                  printf 'COMMAND PID USER FD TYPE DEVICE SIZE/OFF NODE NAME\\n'
                  printf 'bash 4242 user cwd DIR 1,1 64 1 %s\\n' "$arg"
                  exit 0
                  ;;
              esac
            done
            exit 1
            """))

        result = self.run_steps()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("T3 scratch: cleared. Removed 1 entry(s)", result.stdout)
        self.assertTrue(busy.exists())
        self.assertFalse(idle.exists())

        # Unexpected lsof error fails closed and keeps entries.
        self.fill(idle / "c.txt", 16)
        self.age_tree(idle, 10)
        self.write_tool("lsof", "#!/bin/bash\nexit 2\n")
        err_run = self.run_steps()
        self.assertEqual(err_run.returncode, 0, err_run.stderr)
        self.assertIn("nothing to clear", err_run.stdout)
        self.assertTrue(idle.exists())

    def test_symlink_traversal_blocked_outside_t3_scratch(self):
        outside = self.home / "outside-important"
        self.fill(outside / "secret.txt", 16)
        self.age_tree(outside, 10)

        scratch = self.home / ".t3/scratch"
        scratch.mkdir(parents=True)
        top_link = scratch / "link-out"
        top_link.symlink_to(outside)

        stale_with_inner_link = scratch / "stale-with-link"
        self.fill(stale_with_inner_link / "local.txt", 16)
        (stale_with_inner_link / "escape").symlink_to(outside)
        self.age_tree(stale_with_inner_link, 10)

        result = self.run_steps()
        self.assertEqual(result.returncode, 0, result.stderr)
        # Top-level symlink stays untouched; stale dir with internal symlink is removed
        # without ever touching the external target.
        self.assertTrue(top_link.is_symlink())
        self.assertFalse(stale_with_inner_link.exists())
        self.assertTrue((outside / "secret.txt").exists())

        # Symlinked ~/.t3/scratch itself is refused.
        shutil.rmtree(scratch)
        scratch.symlink_to(outside)
        refused_scratch = self.run_steps()
        self.assertEqual(refused_scratch.returncode, 0, refused_scratch.stderr)
        self.assertIn("not available (~/.t3/scratch is a symlink)", refused_scratch.stdout)
        self.assertTrue((outside / "secret.txt").exists())

        # Symlinked ~/.t3 itself is refused.
        shutil.rmtree(self.home / ".t3")
        (self.home / ".t3").symlink_to(outside)
        refused_t3 = self.run_steps()
        self.assertEqual(refused_t3.returncode, 0, refused_t3.stderr)
        self.assertIn("not available (~/.t3 is a symlink)", refused_t3.stdout)
        self.assertTrue((outside / "secret.txt").exists())

    def test_t3_scratch_works_as_ask_step_and_rechecks_before_act(self):
        self.steps.write_text('dc_adapter_steps() { dc_step ask any t3-scratch "T3 scratch"; }\n')
        scratch = self.home / ".t3/scratch"
        entry = scratch / "stale-ask"
        self.fill(entry / "a.txt", 16)
        self.age_tree(entry, 10)

        # Touch the entry right before answering y: re-check detects change and skips.
        code, output = self.run_pty(
            answers=[b"y\n"],
            before_answer={0: lambda: (entry / "new.txt").write_text("just arrived\n")},
        )
        self.assertEqual(code, 0, output)
        self.assertIn("skipped because it changed after the question", output)
        self.assertTrue(entry.exists())

        # Age again and confirm cleanly.
        self.age_tree(entry, 10)
        code, output = self.run_pty(answers=[b"y\n"])
        self.assertEqual(code, 0, output)
        self.assertIn("T3 scratch: cleared. Removed 1 entry(s)", output)
        self.assertFalse(entry.exists())

    def test_agent_footprint_report_is_read_only_and_preserves_worktrees_and_transcripts(self):
        # Absent by default -> zero noise in report.
        empty_report = self.run_steps("--report-only")
        self.assertEqual(empty_report.returncode, 0, empty_report.stderr)
        self.assertNotIn("T3 worktrees:", empty_report.stdout)
        self.assertNotIn("T3 scratch:", empty_report.stdout)
        self.assertNotIn("Claude project sessions:", empty_report.stdout)

        wt_file = self.home / ".t3/worktrees/lane-1/app.txt"
        scratch_file = self.home / ".t3/scratch/recent/tmp.txt"
        stale_scratch_file = self.home / ".t3/scratch/old-session/tmp.txt"
        log_file = self.home / ".t3/logs/session.log"
        claude_file = self.home / ".claude/projects/demo/session.jsonl"
        self.fill(wt_file, 24)
        self.fill(scratch_file, 16)
        self.fill(stale_scratch_file, 16)
        self.age_tree(self.home / ".t3/scratch/old-session", 10)
        self.fill(log_file, 12)
        self.fill(claude_file, 32)

        report = self.run_steps("--report-only")
        self.assertEqual(report.returncode, 0, report.stderr)
        self.assertIn("T3 worktrees:", report.stdout)
        self.assertIn("at ~/.t3/worktrees.", report.stdout)
        self.assertIn("T3 scratch:", report.stdout)
        self.assertIn("at ~/.t3/scratch.", report.stdout)
        self.assertIn("1 stale entry(s) older than 7d can be pruned by the t3-scratch step.", report.stdout)
        self.assertIn("T3 logs:", report.stdout)
        self.assertIn("at ~/.t3/logs.", report.stdout)
        self.assertIn("Claude project sessions:", report.stdout)
        self.assertIn("at ~/.claude/projects.", report.stdout)
        self.assertTrue(wt_file.exists())
        self.assertTrue(scratch_file.exists())
        self.assertTrue(stale_scratch_file.exists())
        self.assertTrue(log_file.exists())
        self.assertTrue(claude_file.exists())
        # ~/.t3/worktrees and ~/.t3/state/db remain protected by never-touch.
        self.assertEqual(self.run_script("check-path", "~/.t3/worktrees").returncode, 1)
        self.assertEqual(self.run_script("check-path", "~/.t3/state/db").returncode, 1)

    def test_stray_git_checkouts_in_cache_warn_read_only(self):
        # Clean cache without .git emits no warning.
        self.fill(self.home / ".cache/pip/wheel.whl", 16)
        clean_report = self.run_steps("--report-only")
        self.assertEqual(clean_report.returncode, 0, clean_report.stderr)
        self.assertNotIn("stray Git checkout", clean_report.stdout)

        # Top-level and one-level nested stray Git checkouts under ~/.cache.
        top_repo = self.home / ".cache/stray-top"
        nested_repo = self.home / ".cache/group/stray-nested"
        (top_repo / ".git").mkdir(parents=True)
        self.fill(top_repo / "README.md", 4)
        (nested_repo / ".git").mkdir(parents=True)
        self.fill(nested_repo / "README.md", 4)

        # Symlink pointing to an external repo must not be followed.
        external_repo = self.home / "external-repo"
        (external_repo / ".git").mkdir(parents=True)
        (self.home / ".cache/link-to-repo").symlink_to(external_repo)

        # Separate XDG_CACHE_HOME with its own stray repo.
        xdg_cache = self.home / "alt-cache"
        xdg_repo = xdg_cache / "xdg-stray"
        (xdg_repo / ".git").mkdir(parents=True)
        self.fill(xdg_repo / "README.md", 4)

        report = self.run_steps("--report-only", env={"XDG_CACHE_HOME": str(xdg_cache)})
        self.assertEqual(report.returncode, 0, report.stderr)
        self.assertIn("Warning: stray Git checkout(s) found under ~/.cache", report.stdout)
        self.assertIn("~/.cache/stray-top", report.stdout)
        self.assertIn("~/.cache/group/stray-nested", report.stdout)
        self.assertNotIn("link-to-repo", report.stdout)
        self.assertIn("Warning: stray Git checkout(s) found under ~/alt-cache", report.stdout)
        self.assertIn("~/alt-cache/xdg-stray", report.stdout)
        # Strictly read-only: nothing is removed.
        self.assertTrue((top_repo / "README.md").exists())
        self.assertTrue((nested_repo / "README.md").exists())
        self.assertTrue((xdg_repo / "README.md").exists())

        # When XDG_CACHE_HOME points to ~/.cache, do not duplicate the warning.
        same_xdg = self.run_steps("--report-only", env={"XDG_CACHE_HOME": str(self.home / ".cache")})
        self.assertEqual(same_xdg.returncode, 0, same_xdg.stderr)
        self.assertEqual(same_xdg.stdout.count("Warning: stray Git checkout(s) found under ~/.cache"), 1)

        # Trailing slash on a symlinked XDG_CACHE_HOME must not dereference the symlink.
        xdg_link = self.home / "xdg-cache-link"
        xdg_link.symlink_to(xdg_cache)
        trailing_link = self.run_steps("--report-only", env={"XDG_CACHE_HOME": f"{xdg_link}/"})
        self.assertEqual(trailing_link.returncode, 0, trailing_link.stderr)
        self.assertNotIn("xdg-stray", trailing_link.stdout)

        # Nested XDG_CACHE_HOME inside ~/.cache must not double-warn on the same repo.
        nested_xdg = self.run_steps("--report-only", env={"XDG_CACHE_HOME": str(self.home / ".cache/group")})
        self.assertEqual(nested_xdg.returncode, 0, nested_xdg.stderr)
        self.assertEqual(nested_xdg.stdout.count("stray-nested"), 1)

        # Directory name containing a newline is flattened to one line and does not split output.
        nl_repo = self.home / ".cache" / "line1\nline2"
        (nl_repo / ".git").mkdir(parents=True)
        nl_report = self.run_steps("--report-only")
        self.assertEqual(nl_report.returncode, 0, nl_report.stderr)
        self.assertIn("~/.cache/line1 line2", nl_report.stdout)
        self.assertNotIn("\n    line2\n", nl_report.stdout)

        # When ~/.cache is a symlink to a real XDG_CACHE_HOME, XDG_CACHE_HOME is still scanned.
        shutil.rmtree(self.home / ".cache")
        (self.home / ".cache").symlink_to(xdg_cache)
        sym_default = self.run_steps("--report-only", env={"XDG_CACHE_HOME": str(xdg_cache)})
        self.assertEqual(sym_default.returncode, 0, sym_default.stderr)
        self.assertIn("Warning: stray Git checkout(s) found under ~/alt-cache", sym_default.stdout)
        self.assertIn("~/alt-cache/xdg-stray", sym_default.stdout)

    def test_known_tool_cache_roots_excluded_from_stray_git_scan(self):
        excluded_roots = (
            "yay", "paru", "uv", "pip", "pre-commit",
            "cargo", "go", "Homebrew", "nvim", "tmux",
        )
        xdg_cache = self.home / "xdg-tool-cache"
        for root_name in excluded_roots:
            (self.home / ".cache" / root_name / "pkg/.git").mkdir(parents=True)
            (xdg_cache / root_name / "pkg/.git").mkdir(parents=True)
        # Lowercase variant of Homebrew is also pruned case-insensitively.
        (self.home / ".cache/homebrew/tap-clone/.git").mkdir(parents=True)
        (xdg_cache / "homebrew/tap-clone/.git").mkdir(parents=True)

        # Only tool-owned caches exist -> zero stray Git warnings.
        clean = self.run_steps("--report-only", env={"XDG_CACHE_HOME": str(xdg_cache)})
        self.assertEqual(clean.returncode, 0, clean.stderr)
        self.assertNotIn("stray Git checkout", clean.stdout)

        # Real stray agent checkouts under both ~/.cache and $XDG_CACHE_HOME still warn,
        # including a stray checkout nested under a non-tool parent whose child happens to be named nvim.
        stray_default = (
            "wt-10902",
            "sr-123",
            "review-1/head",
            "issue-11829-scratch/wt",
            "scratch-11827/repo",
            "scratch-11827/nvim",
        )
        for rel in stray_default:
            (self.home / ".cache" / rel / ".git").mkdir(parents=True)
        (xdg_cache / "wt-xdg/.git").mkdir(parents=True)
        (xdg_cache / "review-2/head/.git").mkdir(parents=True)

        report = self.run_steps("--report-only", env={"XDG_CACHE_HOME": str(xdg_cache)})
        self.assertEqual(report.returncode, 0, report.stderr)
        self.assertIn("Warning: stray Git checkout(s) found under ~/.cache", report.stdout)
        for rel in stray_default:
            self.assertIn(f"~/.cache/{rel}", report.stdout)
        self.assertIn("Warning: stray Git checkout(s) found under ~/xdg-tool-cache", report.stdout)
        self.assertIn("~/xdg-tool-cache/wt-xdg", report.stdout)
        self.assertIn("~/xdg-tool-cache/review-2/head", report.stdout)
        self.assertNotIn("tap-clone", report.stdout)
        for root_name in excluded_roots:
            self.assertNotIn(f"~/.cache/{root_name}/", report.stdout)
            self.assertNotIn(f"~/xdg-tool-cache/{root_name}/", report.stdout)

    def test_t3_scratch_report_distinguishes_prunable_and_kept_old_entries(self):
        self.link_git()
        scratch = self.home / ".t3/scratch"
        scratch.mkdir(parents=True)

        # 0 eligible, 0 kept_old -> clean static summary without claiming stale entries exist.
        recent = scratch / "recent-only"
        self.fill(recent / "note.txt", 8)
        empty_old = self.run_steps("--report-only")
        self.assertEqual(empty_old.returncode, 0, empty_old.stderr)
        self.assertIn(
            "Entries older than 7d with no active handles or unpushed Git work are pruned by the t3-scratch step.",
            empty_old.stdout,
        )
        self.assertNotIn("can be pruned by the t3-scratch step", empty_old.stdout)

        # Mixed case: 1 prunable >7d entry + 1 kept >7d dirty Git entry + 1 kept >7d symlink.
        prunable = scratch / "old-prunable"
        self.fill(prunable / "tmp.txt", 16)
        self.age_tree(prunable, 10)

        dirty_repo = scratch / "old-dirty-repo"
        dirty_repo.mkdir()
        self.run_git("init", cwd=dirty_repo)
        (dirty_repo / "wip.txt").write_text("uncommitted\n")
        self.age_tree(dirty_repo, 10)

        outside = self.home / "outside-target"
        self.fill(outside / "keep.txt", 8)
        old_link = scratch / "old-symlink"
        old_link.symlink_to(outside)
        self.age_tree(old_link, 10)

        mixed_report = self.run_steps("--report-only")
        self.assertEqual(mixed_report.returncode, 0, mixed_report.stderr)
        self.assertIn(
            "1 stale entry(s) older than 7d can be pruned by the t3-scratch step; "
            "2 kept (active, symlinked, unreadable, or dirty/unpushed Git work).",
            mixed_report.stdout,
        )

        # Run t3-scratch: prunes the 1 eligible entry and keeps the 2 protected >7d entries.
        # The post-prune Disk report must NOT claim t3-scratch can prune the kept entries.
        run_after = self.run_steps()
        self.assertEqual(run_after.returncode, 0, run_after.stderr)
        self.assertIn("T3 scratch: cleared. Removed 1 entry(s)", run_after.stdout)
        self.assertFalse(prunable.exists())
        self.assertTrue(dirty_repo.exists())
        self.assertTrue(old_link.is_symlink())
        report_section = run_after.stdout.split("Disk report", 1)[1]
        self.assertIn(
            "2 entry(s) older than 7d kept (active, symlinked, unreadable, or dirty/unpushed Git work).",
            report_section,
        )
        self.assertNotIn("can be pruned by the t3-scratch step", report_section)

    @unittest.skipIf(os.geteuid() == 0, "root bypasses chmod 000")
    def test_t3_scratch_report_counts_only_old_unreadable_entries(self):
        scratch = self.home / ".t3/scratch"
        recent_unreadable = scratch / "recent-unreadable"
        stale_unreadable = scratch / "stale-unreadable"
        (recent_unreadable / "locked").mkdir(parents=True)
        (stale_unreadable / "locked").mkdir(parents=True)
        self.fill(recent_unreadable / "locked/file.txt", 4)
        self.fill(stale_unreadable / "locked/file.txt", 4)
        self.age_tree(stale_unreadable, 10)

        for locked in (recent_unreadable / "locked", stale_unreadable / "locked"):
            self.addCleanup(lambda p=locked: p.exists() and p.chmod(0o700))
            locked.chmod(0o000)

        report = self.run_steps("--report-only")
        self.assertEqual(report.returncode, 0, report.stderr)
        self.assertIn(
            "1 entry(s) older than 7d kept (active, symlinked, unreadable, or dirty/unpushed Git work).",
            report.stdout,
        )
        self.assertNotIn("can be pruned by the t3-scratch step", report.stdout)


class MiseCacheTest(Fixture):
    MISE_STEPS = """\
dc_adapter_steps() {
  dc_step auto tool mise-cache "mise cache"
}
"""

    def setUp(self):
        super().setUp()
        self.steps.write_text(self.MISE_STEPS)

    def default_mise_cache(self):
        if os.uname().sysname == "Darwin":
            return self.home / "Library/Caches/mise"
        return self.home / ".cache/mise"

    def write_mise(self, body=None):
        if body is None:
            body = textwrap.dedent("""\
                #!/bin/bash
                resolve_cache() {
                  if [[ -n "${MISE_CACHE_DIR:-}" ]]; then
                    printf '%s\\n' "$MISE_CACHE_DIR"
                  elif [[ -n "${XDG_CACHE_HOME:-}" ]]; then
                    printf '%s\\n' "${XDG_CACHE_HOME%/}/mise"
                  elif [[ "${OSTYPE:-}" == darwin* ]]; then
                    printf '%s\\n' "$HOME/Library/Caches/mise"
                  else
                    printf '%s\\n' "$HOME/.cache/mise"
                  fi
                }
                case "$1 ${2:-}" in
                  "cache path")
                    resolve_cache
                    ;;
                  "cache clear")
                    printf 'mise %s offline=%s auto=%s cache_dir=%s\\n' \
                      "$*" "${MISE_OFFLINE:-}" "${MISE_AUTO_INSTALL:-}" "${MISE_CACHE_DIR:-}" >>"$FAKE_LOG"
                    target="$(resolve_cache)"
                    rm -rf "$target"
                    ;;
                  *) echo "fake mise: unexpected: $*" >&2; exit 99 ;;
                esac
                """)
        self.write_tool("mise", body)

    def test_missing_tool_or_empty_cache_or_failed_query(self):
        result = self.run_steps()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("mise cache: not available (mise is not installed).", result.stdout)

        self.write_mise()
        result = self.run_steps()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("mise cache: nothing to clear (there is no cache yet).", result.stdout)
        self.assertEqual(self.commands(), [])

        # Failed or multi-line mise cache path fails closed.
        for bad_body in (
            "#!/bin/bash\nexit 1\n",
            "#!/bin/bash\nprintf '/a\\n/b\\n'\n",
        ):
            self.write_mise(bad_body)
            bad = self.run_steps("--dry-run")
            self.assertEqual(bad.returncode, 0, bad.stderr)
            self.assertIn("mise cache: not available", bad.stdout)
            self.assertEqual(self.commands(), [])

    def test_dry_run_and_act_reclaim_cache_without_touching_runtimes(self):
        self.write_mise()
        cache_dir = self.default_mise_cache()
        runtime_file = self.home / ".local/share/mise/installs/node/22.0.0/bin/node"
        shim_file = self.home / ".local/share/mise/shims/node"
        self.fill(cache_dir / "node/22.0.0/archive.tar.gz", 64)
        self.fill(runtime_file, 16)
        self.fill(shim_file, 4)

        dry = self.run_steps("--dry-run")
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertIn("Would run: mise cache clear", dry.stdout)
        self.assertTrue((cache_dir / "node/22.0.0/archive.tar.gz").exists())
        self.assertEqual(self.commands(), [])

        result = self.run_steps()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("mise cache: cleared. Freed", result.stdout)
        self.assertIn(f"mise cache clear offline=1 auto=0 cache_dir={cache_dir}", self.commands())
        self.assertFalse(cache_dir.exists())
        self.assertTrue(runtime_file.exists())
        self.assertTrue(shim_file.exists())

    def test_env_precedence_and_runtime_overlap_refusal(self):
        self.write_mise()
        xdg_cache = self.home / "xdg-cache"
        custom_cache = self.home / "custom-mise-cache"
        self.fill(xdg_cache / "mise/blob.tgz", 32)
        self.fill(custom_cache / "blob.tgz", 48)

        # MISE_CACHE_DIR wins over XDG_CACHE_HOME.
        dry = self.run_steps("--dry-run", env={"XDG_CACHE_HOME": str(xdg_cache), "MISE_CACHE_DIR": str(custom_cache)})
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertIn("in ~/custom-mise-cache; unused download archives go.", dry.stdout)

        # XDG_CACHE_HOME/mise is used when MISE_CACHE_DIR is unset.
        dry_xdg = self.run_steps("--dry-run", env={"XDG_CACHE_HOME": str(xdg_cache)})
        self.assertEqual(dry_xdg.returncode, 0, dry_xdg.stderr)
        self.assertIn("in ~/xdg-cache/mise; unused download archives go.", dry_xdg.stdout)

        # Overlapping ~/.local/share/mise, case variants, ~-prefixed, relative, and symlinked data dirs are refused.
        runtime_dir = self.home / ".local/share/mise"
        self.fill(runtime_dir / "installs/node/bin", 16)
        real_data = self.home / "real-data"
        self.fill(real_data / "installs/python/bin", 16)
        link_data = self.home / "link-data"
        link_data.symlink_to(real_data)

        for label, extra_env in (
            ("default runtime child", {"MISE_CACHE_DIR": str(runtime_dir / "downloads")}),
            ("case-mismatched child", {"MISE_CACHE_DIR": str(self.home / ".local/share/MISE/downloads")}),
            ("case-mismatched symlinked MISE_DATA_DIR", {
                "MISE_DATA_DIR": str(link_data),
                "MISE_CACHE_DIR": str(self.home / "REAL-DATA/sub"),
            }),
            ("tilde MISE_DATA_DIR", {
                "MISE_DATA_DIR": "~/real-data",
                "MISE_CACHE_DIR": str(real_data / "downloads"),
            }),
            ("relative MISE_DATA_DIR", {
                "MISE_DATA_DIR": "real-data",
                "MISE_CACHE_DIR": str(real_data / "downloads"),
            }),
            ("tilde XDG_DATA_HOME", {
                "XDG_DATA_HOME": "~/custom-xdg-data",
                "MISE_CACHE_DIR": str(self.home / "custom-xdg-data/mise/sub"),
            }),
            ("relative XDG_DATA_HOME", {
                "XDG_DATA_HOME": "rel-xdg-data",
                "MISE_CACHE_DIR": str(self.home / "rel-xdg-data/mise/sub"),
            }),
        ):
            overlap = self.run_steps(env=extra_env)
            self.assertEqual(overlap.returncode, 0, (label, overlap.stderr))
            self.assertIn("overlaps installed mise runtimes or shims", overlap.stdout, label)
            self.assertEqual(self.commands(), [], label)

        # Protected path (~/.ssh) is refused.
        (self.home / ".ssh").mkdir(exist_ok=True)
        prot = self.run_steps(env={"MISE_CACHE_DIR": str(self.home / ".ssh")})
        self.assertEqual(prot.returncode, 0, prot.stderr)
        self.assertIn("protected path", prot.stdout)
        self.assertEqual(self.commands(), [])

    def test_refuses_if_mise_cache_path_changes_between_plan_and_act(self):
        cache_a = self.home / "mise-a"
        cache_b = self.home / "mise-b"
        self.fill(cache_a / "a.tgz", 32)
        self.fill(cache_b / "b.tgz", 32)
        marker = self.state / "mise-path-switched"
        self.write_mise(textwrap.dedent(f"""\
            #!/bin/bash
            case "$1 ${{2:-}}" in
              "cache path")
                if [[ -f "{marker}" ]]; then
                  printf '%s\\n' "{cache_b}"
                else
                  : >"{marker}"
                  printf '%s\\n' "{cache_a}"
                fi
                ;;
              "cache clear")
                printf 'mise cache clear\\n' >>"$FAKE_LOG"
                ;;
            esac
            """))
        result = self.run_steps()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("mise cache path changed after it was checked", result.stdout)
        self.assertEqual(self.commands(), [])

    def test_stands_down_during_tests_or_active_mise_install(self):
        self.write_mise()
        cache_dir = self.default_mise_cache()
        self.fill(cache_dir / "archive.tgz", 32)

        # Running test lane stands down mise-cache.
        self.fake_ps("  20 node /w/node_modules/vitest/vitest.mjs run\n")
        test_run = self.run_steps()
        self.assertEqual(test_run.returncode, 0, test_run.stderr)
        self.assertIn("mise cache: skipped because test processes are running", test_run.stdout)
        self.assertTrue((cache_dir / "archive.tgz").exists())

        # Active mise install stands down mise-cache.
        self.fake_ps("  55 /opt/homebrew/bin/mise install node@22\n")
        busy_run = self.run_steps()
        self.assertEqual(busy_run.returncode, 0, busy_run.stderr)
        self.assertIn("mise is actively installing or updating (pid 55)", busy_run.stdout)
        self.assertTrue((cache_dir / "archive.tgz").exists())
        self.assertEqual(self.commands(), [])


class PnpmStoreTest(Fixture):
    PNPM_STEPS = """\
dc_adapter_steps() {
  dc_step auto tool pnpm-store "pnpm store"
}
"""

    def setUp(self):
        super().setUp()
        self.steps.write_text(self.PNPM_STEPS)

    def write_pnpm(self, store_path, prune_body=""):
        body = textwrap.dedent(f"""\
            #!/bin/bash
            printf 'pnpm %s net=%s offline=%s\\n' "$*" "${{COREPACK_ENABLE_NETWORK:-}}" "${{MISE_OFFLINE:-}}" >>"$FAKE_LOG"
            case "$1 ${{2:-}}" in
              "store path") printf '%s\\n' {store_path!r} ;;
              "store prune")
                {prune_body}
                ;;
              *) echo "fake pnpm: unexpected: $*" >&2; exit 99 ;;
            esac
            """)
        self.write_tool("pnpm", body)

    def test_missing_tool_or_missing_store_or_failed_query(self):
        result = self.run_steps()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("pnpm store: not available (pnpm is not installed).", result.stdout)

        store = self.home / ".local/share/pnpm/store/v10"
        self.write_pnpm(str(store))
        result = self.run_steps()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("pnpm store: nothing to clear (there is no pnpm store yet).", result.stdout)

        # Failed store path query fails closed and never runs prune.
        self.write_tool("pnpm", '#!/bin/bash\nprintf "pnpm %s\\n" "$*" >>"$FAKE_LOG"\nexit 1\n')
        failed = self.run_steps()
        self.assertEqual(failed.returncode, 0, failed.stderr)
        self.assertIn("pnpm store: not available (pnpm's store location could not be read).", failed.stdout)
        self.assertFalse([c for c in self.commands() if "prune" in c])

    def test_protected_or_symlinked_store_path_is_refused(self):
        (self.home / ".t3").mkdir(parents=True)
        (self.home / ".ssh").mkdir(parents=True)
        self.fill(self.home / ".t3/state.db", 16)
        self.fill(self.home / ".ssh/id_ed25519", 4)
        store_link = self.home / "Library/pnpm/store/v11"
        store_link.parent.mkdir(parents=True)
        store_link.symlink_to(self.home / ".t3")

        for target in (store_link, self.home / ".ssh"):
            self.write_pnpm(str(target), prune_body='echo "should not run" >&2; exit 1')
            result = self.run_steps()
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("its store is at a protected path", result.stdout, target)
            self.assertFalse([c for c in self.commands() if "prune" in c], target)

    def test_refuses_if_pnpm_store_path_changes_between_plan_and_act(self):
        store_a = self.home / ".local/share/pnpm/store/v10"
        store_b = self.home / ".local/share/pnpm/store/v11"
        self.fill(store_a / "files/00/a.bin", 32)
        self.fill(store_b / "files/00/b.bin", 32)
        counter = self.state / "pnpm-path-count"
        self.write_tool("pnpm", textwrap.dedent(f"""\
            #!/bin/bash
            printf 'pnpm %s\\n' "$*" >>"$FAKE_LOG"
            case "$1 ${{2:-}}" in
              "store path")
                n=0
                [[ ! -f "{counter}" ]] || n="$(cat "{counter}")"
                n=$((n + 1))
                printf '%s\\n' "$n" >"{counter}"
                # Call 1: dc_load_pnpm_store, Call 2: dc_plan_pnpm_store, Call 3: dc_act_pnpm_store
                if [[ "$n" -ge 3 ]]; then
                  printf '%s\\n' "{store_b}"
                else
                  printf '%s\\n' "{store_a}"
                fi
                ;;
              "store prune")
                echo "should not run" >&2
                exit 1
                ;;
            esac
            """))
        result = self.run_steps()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("pnpm store path changed after it was checked", result.stdout)
        self.assertFalse([c for c in self.commands() if "prune" in c])

    def test_dry_run_act_and_zero_freed_reporting(self):
        store = self.home / ".local/share/pnpm/store/v10"
        orphan = store / "files/00/orphan.bin"
        kept = store / "files/00/referenced.bin"
        self.fill(orphan, 64)
        self.fill(kept, 32)

        self.write_pnpm(str(store), prune_body=f'rm -f "{orphan}"')
        dry = self.run_steps("--dry-run")
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertIn("Would run: pnpm store prune", dry.stdout)
        self.assertTrue(orphan.exists())
        self.assertFalse([c for c in self.commands() if "prune" in c])

        result = self.run_steps()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("pnpm store: cleared. Freed", result.stdout)
        self.assertIn("pnpm store prune net=0 offline=1", self.commands())
        self.assertFalse(orphan.exists())
        self.assertTrue(kept.exists())

        # Second run with nothing unreferenced reports nothing unreferenced to prune.
        second = self.run_steps()
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertIn("pnpm store: nothing unreferenced to prune", second.stdout)
        self.assertTrue(kept.exists())

    def test_stands_down_during_tests_or_active_pnpm_install(self):
        store = self.home / "Library/pnpm/store/v10"
        self.fill(store / "files/00/blob.bin", 64)
        self.write_pnpm(str(store), prune_body='echo "should not run" >&2; exit 1')

        # Running test lane stands down pnpm-store.
        self.fake_ps("  20 pnpm test\n")
        test_run = self.run_steps()
        self.assertEqual(test_run.returncode, 0, test_run.stderr)
        self.assertIn("pnpm store: skipped because test processes are running", test_run.stdout)
        self.assertFalse([c for c in self.commands() if "prune" in c])

        # Active pnpm / pnpx store-mutating commands stand down pnpm-store.
        for pid, cmd in (
            ("77", "/opt/node/bin/pnpm install --frozen-lockfile"),
            ("78", "/opt/node/bin/pnpx create-vite"),
            ("79", "/opt/node/bin/pnpm create next-app"),
            ("80", "/opt/node/bin/pnpm dedupe"),
            ("81", "node /opt/node/lib/pnpm.cjs install-test"),
        ):
            self.fake_ps(f"  {pid} {cmd}\n")
            busy_run = self.run_steps()
            self.assertEqual(busy_run.returncode, 0, (cmd, busy_run.stderr))
            self.assertIn(f"pnpm is actively running (pid {pid})", busy_run.stdout, cmd)
            self.assertFalse([c for c in self.commands() if "prune" in c], cmd)

    def test_legacy_pnpm_store_report_is_read_only_and_skips_when_active(self):
        legacy = self.home / ".pnpm-store"
        active = self.home / ".local/share/pnpm/store/v11"
        self.fill(legacy / "v3/files/00/old.bin", 32)
        self.fill(active / "files/00/cur.bin", 32)

        # Coexisting ~/.pnpm-store with active pnpm at ~/.local/share/pnpm/store/v11 -> report hint.
        self.write_pnpm(str(active))
        report = self.run_steps("--report-only")
        self.assertEqual(report.returncode, 0, report.stderr)
        self.assertIn("Legacy pnpm store:", report.stdout)
        self.assertIn("at ~/.pnpm-store.", report.stdout)
        self.assertIn("~/.local/share/pnpm/store/v11", report.stdout)
        self.assertIn("verify no older worktrees still hardlink or symlink into ~/.pnpm-store", report.stdout)
        self.assertTrue((legacy / "v3/files/00/old.bin").exists())
        self.assertFalse([c for c in self.commands() if "prune" in c])

        # Also works without pnpm installed via standard XDG/macOS store fallback.
        (self.bin / "pnpm").unlink()
        fallback = self.run_steps("--report-only")
        self.assertEqual(fallback.returncode, 0, fallback.stderr)
        self.assertIn("Legacy pnpm store:", fallback.stdout)
        self.assertIn("at ~/.pnpm-store.", fallback.stdout)

        # When ~/.pnpm-store IS the active pnpm store path (exact or child v3), do NOT print the hint.
        for active_legacy in (legacy, legacy / "v3"):
            self.write_pnpm(str(active_legacy))
            same = self.run_steps("--report-only")
            self.assertEqual(same.returncode, 0, same.stderr)
            self.assertNotIn("Legacy pnpm store:", same.stdout, active_legacy)

        # Symlinked ~/.pnpm-store is never reported as a legacy store.
        target = self.home / "real-legacy-store"
        shutil.move(str(legacy), str(target))
        legacy.symlink_to(target)
        self.write_pnpm(str(active))
        sym = self.run_steps("--report-only")
        self.assertEqual(sym.returncode, 0, sym.stderr)
        self.assertNotIn("Legacy pnpm store:", sym.stdout)

    def test_legacy_pnpm_store_report_fails_closed_and_honors_env_overrides(self):
        legacy = self.home / ".pnpm-store"
        default_active = self.home / ".local/share/pnpm/store/v11"
        self.fill(legacy / "v3/files/00/old.bin", 32)
        self.fill(default_active / "files/00/cur.bin", 32)

        # (a) pnpm on PATH whose `pnpm store path` fails under --report-only:
        # offline env vars are set and Legacy pnpm store is suppressed (fail closed).
        self.write_tool(
            "pnpm",
            '#!/bin/bash\n'
            'printf "pnpm %s net=%s offline=%s\\n" "$*" "${COREPACK_ENABLE_NETWORK:-}" "${MISE_OFFLINE:-}" >>"$FAKE_LOG"\n'
            'exit 1\n',
        )
        failed = self.run_steps("--report-only")
        self.assertEqual(failed.returncode, 0, failed.stderr)
        self.assertIn("pnpm store path net=0 offline=1", self.commands())
        self.assertNotIn("Legacy pnpm store:", failed.stdout)

        # (b) pnpm absent: env overrides overlapping ~/.pnpm-store suppress the hint
        # even when ~/.local/share/pnpm/store exists on disk.
        (self.bin / "pnpm").unlink()
        for label, extra_env in (
            ("NPM_CONFIG_STORE_DIR", {"NPM_CONFIG_STORE_DIR": str(legacy)}),
            ("npm_config_store_dir", {"npm_config_store_dir": str(legacy / "v3")}),
            ("PNPM_HOME", {"PNPM_HOME": str(legacy)}),
            ("XDG_DATA_HOME", {"XDG_DATA_HOME": str(legacy)}),
        ):
            suppressed = self.run_steps("--report-only", env=extra_env)
            self.assertEqual(suppressed.returncode, 0, (label, suppressed.stderr))
            self.assertNotIn("Legacy pnpm store:", suppressed.stdout, label)

        # XDG_DATA_HOME pointing to an existing custom store takes precedence over stale default paths.
        custom_xdg = self.home / "custom-xdg-data"
        custom_store = custom_xdg / "pnpm/store"
        self.fill(custom_store / "v11/files/00/a.bin", 16)
        xdg_report = self.run_steps("--report-only", env={"XDG_DATA_HOME": str(custom_xdg)})
        self.assertEqual(xdg_report.returncode, 0, xdg_report.stderr)
        self.assertIn("Legacy pnpm store:", xdg_report.stdout)
        self.assertIn("Active pnpm uses ~/custom-xdg-data/pnpm/store;", xdg_report.stdout)

    def test_legacy_pnpm_store_pnpm_home_requires_store_subdir_and_fails_closed_on_overlap(self):
        legacy = self.home / ".pnpm-store"
        default_active = self.home / ".local/share/pnpm/store/v11"
        self.fill(legacy / "v3/files/00/old.bin", 32)
        self.fill(default_active / "files/00/cur.bin", 32)
        if (self.bin / "pnpm").exists():
            (self.bin / "pnpm").unlink()

        # PNPM_HOME overlapping ~/.pnpm-store with a store/ subdir suppresses the hint.
        self.fill(legacy / "store/v11/files/00/nested.bin", 16)
        overlap_with_store = self.run_steps("--report-only", env={"PNPM_HOME": str(legacy)})
        self.assertEqual(overlap_with_store.returncode, 0, overlap_with_store.stderr)
        self.assertNotIn("Legacy pnpm store:", overlap_with_store.stdout)
        shutil.rmtree(legacy / "store")

        # Separate existing PNPM_HOME with a store/ subdir uses PNPM_HOME/store.
        custom_home = self.home / "custom-pnpm-home"
        self.fill(custom_home / "store/v11/files/00/a.bin", 16)
        with_store = self.run_steps("--report-only", env={"PNPM_HOME": str(custom_home)})
        self.assertEqual(with_store.returncode, 0, with_store.stderr)
        self.assertIn("Legacy pnpm store:", with_store.stdout)
        self.assertIn("Active pnpm uses ~/custom-pnpm-home/store;", with_store.stdout)

        # Separate existing PNPM_HOME without a store/ subdir falls through to the real default store
        # instead of treating bare PNPM_HOME as an active store.
        shutil.rmtree(custom_home / "store")
        without_store = self.run_steps("--report-only", env={"PNPM_HOME": str(custom_home)})
        self.assertEqual(without_store.returncode, 0, without_store.stderr)
        self.assertIn("Legacy pnpm store:", without_store.stdout)
        self.assertIn("Active pnpm uses ~/.local/share/pnpm/store;", without_store.stdout)
        self.assertNotIn("Active pnpm uses ~/custom-pnpm-home;", without_store.stdout)

        # Separate existing PNPM_HOME without a store/ subdir and no other store on disk
        # suppresses the hint rather than fabricating PNPM_HOME as an active store.
        shutil.rmtree(self.home / ".local/share/pnpm/store")
        no_store_anywhere = self.run_steps("--report-only", env={"PNPM_HOME": str(custom_home)})
        self.assertEqual(no_store_anywhere.returncode, 0, no_store_anywhere.stderr)
        self.assertNotIn("Legacy pnpm store:", no_store_anywhere.stdout)

        # PNPM_HOME/store symlinking to ~/.pnpm-store fails closed even if another store exists.
        self.fill(default_active / "files/00/cur.bin", 32)
        (custom_home / "store").symlink_to(legacy)
        symlink_overlap = self.run_steps("--report-only", env={"PNPM_HOME": str(custom_home)})
        self.assertEqual(symlink_overlap.returncode, 0, symlink_overlap.stderr)
        self.assertNotIn("Legacy pnpm store:", symlink_overlap.stdout)


class DocsTest(unittest.TestCase):
    def test_contract_states_the_thresholds_the_policy_uses(self):
        policy = (DIR / "policy.env").read_text()
        doc = DOC.read_text()
        self.assertIn("DC_LOW_FREE_PERCENT=15", policy)
        self.assertIn("15%", doc)
        self.assertIn("DC_NPM_CACHE_CLEAN_MIB=3072", policy)
        self.assertIn("3 GiB", doc)
        self.assertIn("DC_DOCKER_BUILD_CACHE_AGE=168h", policy)
        self.assertIn("168 hours", doc)
        self.assertIn("DC_T3_SCRATCH_MAX_AGE_DAYS=7", policy)
        self.assertIn("7 days", doc)
        self.assertIn("DC_CACHE_BREAKDOWN_MIB=5120", policy)
        self.assertIn("5 GiB", doc)
        self.assertIn("DC_SCAN_JOBS=8", policy)
        self.assertIn("8 folders at once", doc)

    def test_every_policy_value_has_a_reason(self):
        lines = (DIR / "policy.env").read_text().splitlines()
        for index, line in enumerate(lines):
            if line.startswith("DC_"):
                self.assertTrue(lines[index - 1].startswith("#"), line)

    def test_the_contract_is_linked(self):
        self.assertIn("disk-cleanup.md", (ROOT / "docs/README.md").read_text())
        self.assertIn("disk-cleanup", (ROOT / "README.md").read_text())
        self.assertIn("disk-cleanup", (ROOT / "AGENTS.md").read_text())


if __name__ == "__main__":
    unittest.main()
