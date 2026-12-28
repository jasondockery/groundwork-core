#!/usr/bin/env python3
"""Behavior checks for git-credential/: real git and the real scripts, with a
temp HOME, temp system and global git config, and a fake gh on PATH. No test
reaches the network: every proxy points at a closed local port."""

import os
import shutil
import signal
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

DIR = Path(__file__).resolve().parents[1] / "git-credential"
HELPER = DIR / "owner-credential-helper.sh"
WRAPPER = DIR / "gh-owner-wrapper.sh"
SETUP = DIR / "setup-github-https.sh"
CHECK = DIR / "check-github-https.sh"
KEY = "credential.https://github.com.helper"
DEAD = "http://127.0.0.1:9"

# Fake gh: a token per -u/--user account, `auth status` in gh's text form, and
# git_protocol stored in a file. The first account in FAKE_GH_ACCOUNTS is active.
# When FAKE_GH_RECORD is set, non-internal commands record their argv, stdin,
# and whether GH_TOKEN/GITHUB_TOKEN were set (never real tokens, only fake test
# fixtures) to FAKE_GH_RECORD.
FAKE_GH = r"""#!/bin/sh
record_call() {
  [ -n "${FAKE_GH_RECORD:-}" ] || return 0
  {
    printf 'GH_TOKEN_SET=%s\n' "${GH_TOKEN:+1}"
    printf 'GH_TOKEN_VAL=%s\n' "${GH_TOKEN:-}"
    printf 'GITHUB_TOKEN_SET=%s\n' "${GITHUB_TOKEN:+1}"
    printf 'GITHUB_TOKEN_VAL=%s\n' "${GITHUB_TOKEN:-}"
    printf 'ARGC=%s\n' "$#"
    i=1
    for a in "$@"; do
      printf 'ARG%d=%s\n' "$i" "$a"
      i=$((i + 1))
    done
  } > "$FAKE_GH_RECORD"
}
case "$1 $2" in
  "auth token")
    if [ -n "${FAKE_GH_RECORD_AUTH:-}" ]; then record_call "$@"; fi
    u=; while [ $# -gt 0 ]; do
      case "$1" in
        -u|--user) u=$2; shift 2 ;;
        --user=*) u=${1#--user=}; shift ;;
        *) shift ;;
      esac
    done
    case " $FAKE_GH_ACCOUNTS " in *" $u "*) echo "tok-$u" ;; *) exit 1 ;; esac ;;
  "auth status")
    if [ -n "${FAKE_GH_RECORD_AUTH:-}" ]; then record_call "$@"; fi
    for a in $FAKE_GH_ACCOUNTS; do echo "  ✓ Logged in to github.com account $a (keyring)"; done ;;
  "auth git-credential")
    [ "$3" = get ] || exit 0
    cat >/dev/null; set -- $FAKE_GH_ACCOUNTS; printf 'username=%s\npassword=tok-%s\n' "$1" "$1" ;;
  "config get")
    [ "$3" = git_protocol ] && [ -f "$FAKE_GH_STATE/proto" ] && cat "$FAKE_GH_STATE/proto" || exit 1 ;;
  "config set")
    shift 2
    echo "$2" > "$FAKE_GH_STATE/proto"
    echo "$1=$2" >> "$FAKE_GH_STATE/config-set.log" ;;
  "auth login"|"auth switch")
    record_call "$@" ;;
  *)
    if [ -n "${FAKE_GH_RECORD:-}" ]; then
      record_call "$@"
      if [ -n "${FAKE_GH_ECHO_STDIN:-}" ]; then cat; fi
      if [ -n "${FAKE_GH_STDERR:-}" ]; then printf '%s\n' "$FAKE_GH_STDERR" >&2; fi
      exit "${FAKE_GH_EXIT:-0}"
    fi
    exit 2 ;;
esac
"""

# Fake macOS keychain helper, configured system-wide the way Apple's git is.
# It answers every get and logs each call, so any use of it is visible.
FAKE_KEYCHAIN = r"""#!/bin/sh
echo "$1" >> "$FAKE_GH_STATE/keychain.log"
cat >/dev/null
[ "$1" = get ] && printf 'username=keychain\npassword=tok-keychain\n'
exit 0
"""


class GitCredentialTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.t = t = Path(self.tmp.name)
        (t / "bin").mkdir()
        # chezmoi and mise exit 1: neither is active unless a test installs a fake.
        for name, body in (("gh", FAKE_GH), ("git-credential-osxkeychain", FAKE_KEYCHAIN),
                           ("chezmoi", "#!/bin/sh\nexit 1\n"),
                           ("mise", "#!/bin/sh\nexit 1\n")):
            (t / "bin" / name).write_text(body)
            (t / "bin" / name).chmod(0o755)
        (t / "sysconfig").write_text("[credential]\n\thelper = osxkeychain\n")
        self.gitconfig = t / "gitconfig"
        self.installed = t / "data" / "groundwork" / "git-credential" / "owner-credential-helper.sh"
        self.owned = t / "config" / "groundwork" / "github-https.gitconfig"
        self.gh = t / "bin" / "gh"
        host_path = []
        for d in os.environ.get("PATH", "").split(":"):
            if not d or not d.startswith("/"):
                continue
            gh_cand = Path(d) / "gh"
            try:
                if gh_cand.is_file() and b"# groundwork-gh-owner-wrapper" in gh_cand.read_bytes()[:128]:
                    continue
            except OSError:
                pass
            host_path.append(d)
        self.host_path = ":".join(host_path)
        self.env = {
            "PATH": f"{t / 'bin'}:{self.host_path}", "HOME": str(t),
            "XDG_CONFIG_HOME": str(t / "config"), "XDG_DATA_HOME": str(t / "data"),
            "GNUPGHOME": str(t / "gnupg"), "TMPDIR": str(t),
            "GIT_CONFIG_GLOBAL": str(self.gitconfig), "GIT_CONFIG_SYSTEM": str(t / "sysconfig"),
            "GIT_CONFIG_PARAMETERS": f"'http.proxy={DEAD}' 'https.proxy={DEAD}'",
            "HTTPS_PROXY": DEAD, "HTTP_PROXY": DEAD, "ALL_PROXY": DEAD, "NO_PROXY": "",
            "GIT_TERMINAL_PROMPT": "0",
            "GROUNDWORK_GH_TRUSTED_PATHS": str(self.gh),
            "FAKE_GH_STATE": str(t), "FAKE_GH_ACCOUNTS": "personal work-account",
        }

    def run_(self, *cmd, input=None, cwd=None, env=None):
        return subprocess.run([str(c) for c in cmd], env=env or self.env, input=input,
                              cwd=cwd or self.t, capture_output=True, text=True, timeout=30)

    def git(self, *a, **kw):
        return self.run_("git", *a, **kw)

    def setup(self, *extra, rc=0, env=None):
        r = self.run_(SETUP, "--map", "example-org=work-account", *extra, env=env)
        self.assertEqual(r.returncode, rc, r.stdout + r.stderr)
        return r

    def fill(self, path, rc=0, host="github.com", cwd=None):
        r = self.git("credential", "fill", cwd=cwd,
                     input=f"protocol=https\nhost={host}\npath={path}\n\n")
        self.assertEqual(r.returncode, rc, r.stderr)
        return dict(line.split("=", 1) for line in r.stdout.splitlines()) if rc == 0 else r

    def repo(self, name, url):
        r = self.t / "code" / name
        self.git("init", "-q", r)
        self.git("-C", r, "remote", "add", "origin", url)
        return r

    def check(self, *args, rc=None, env=None):
        r = self.run_(CHECK, *args, env=env)
        self.assertNotIn("tok-", r.stdout + r.stderr)  # the doctor never prints a token
        if rc is not None:
            self.assertEqual(r.returncode, rc, r.stdout)
        return r

    def assert_fail_with_fix(self, out, needle):
        lines = out.splitlines()
        hits = [i for i, l in enumerate(lines) if l.startswith("FAIL:") and needle in l]
        self.assertTrue(hits, f"no FAIL with {needle!r} in:\n{out}")
        for i in hits:
            self.assertTrue(i + 1 < len(lines) and lines[i + 1].startswith("  fix: "), out)

    def test_routes_by_owner_and_fails_closed(self):
        # The network guard is on: a real request fails at the dead proxy.
        r = self.git("ls-remote", "https://github.com/example-org/x.git")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("127.0.0.1", r.stderr)
        self.setup()
        got = self.fill("example-org/repo.git")
        self.assertEqual((got["username"], got["password"]), ("work-account", "tok-work-account"))
        # Owner keys are case-insensitive, like GitHub owners.
        self.assertEqual(self.fill("Example-Org/repo.git")["password"], "tok-work-account")
        # Git applies the github.com chain to these spellings too.
        for host in ("GitHub.com", "github.com:443"):
            self.assertEqual(self.fill("example-org/repo.git", host=host)["password"],
                             "tok-work-account", host)
        # Unmapped owner: gh's helper answers with the active account.
        self.assertEqual(self.fill("someone/repo.git")["password"], "tok-personal")
        # The empty reset keeps the system keychain helper out, for get and approve.
        r = self.git("credential", "approve", input="protocol=https\nhost=github.com\n"
                     "path=example-org/repo.git\nusername=work-account\npassword=tok-work-account\n\n")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse((self.t / "keychain.log").exists())
        # A mapped owner whose account is logged out stops git; no other account is tried.
        self.env["FAKE_GH_ACCOUNTS"] = "personal"
        r = self.fill("example-org/repo.git", rc=128)
        self.assertIn("told us to quit", r.stderr)
        self.assertIn("owner example-org maps to gh account work-account", r.stderr)
        self.assertIn("gh auth login -h github.com", r.stderr)
        self.assertNotIn("tok-", r.stdout + r.stderr)
        # The doctor reports the logged-out account, while the nonce probe still
        # proves routing to our helper without calling gh.
        r = self.check(rc=1)
        self.assert_fail_with_fix(r.stdout, "work-account, which is not logged in")
        self.assertIn("ok: example-org uses work-account (outside any repository)", r.stdout)

    def test_helper_falls_through_only_when_unmapped(self):
        self.setup()
        # Neither a repository's own config nor an includeIf for its directory
        # can map an owner: the helper reads from outside any repository.
        local = self.repo("l", "https://github.com/someone/l.git")
        self.git("-C", local, "config", "ghaccount.someone", "work-account")
        (self.t / "map.gitconfig").write_text("[ghaccount]\n\tsomeone = work-account\n")
        self.git("config", "--global", f"includeIf.gitdir:{self.t}/code/.path", str(self.t / "map.gitconfig"))
        self.assertEqual(self.fill("someone/l.git", cwd=local)["password"], "tok-personal")
        for stdin in ("protocol=https\nhost=github.com\npath=someone/r.git\n\n",
                      "protocol=https\nhost=example.com\npath=example-org/r.git\n\n",
                      "protocol=https\nhost=github.com\npath=1digit/r.git\n\n",
                      "protocol=https\nhost=github.com\npath=\n\n",
                      "protocol=https\nhost=github.com\n\n"):
            r = self.run_(self.installed, "get", input=stdin, cwd=local)
            self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""), stdin)
        r = self.run_(self.installed, "get", input="protocol=HTTPS\nhost=github.com\npath=example-org/r\n\n")
        self.assertIn("password=tok-work-account", r.stdout)
        # Probe mode returns the mapped account + nonce without calling gh.
        probe_env = dict(self.env, GROUNDWORK_CREDENTIAL_PROBE="nonce-abc123", FAKE_GH_ACCOUNTS="personal")
        r = self.run_(self.installed, "get", env=probe_env,
                      input="protocol=https\nhost=github.com\npath=example-org/r\n\n")
        self.assertEqual((r.returncode, r.stdout), (0, "username=work-account\npassword=nonce-abc123\n"))
        r = self.run_(self.installed, "store", input="protocol=https\nhost=github.com\npassword=x\n\n")
        self.assertEqual((r.returncode, r.stdout), (0, ""))
        # A config git cannot read fails closed instead of looking unmapped.
        with self.gitconfig.open("a") as f:
            f.write("[broken\n")
        r = self.run_(self.installed, "get", input="protocol=https\nhost=github.com\npath=example-org/r\n\n")
        self.assertEqual((r.returncode, r.stdout), (0, "quit=1\n"))

    def test_setup_owns_its_file_and_doctor_asks_git(self):
        # The user's global file: a comment, identity, an include, and what
        # `gh auth setup-git` leaves behind. Setup only adds one include line.
        seed = ("# mine\n[user]\n\tname = Test User\n"
                '[credential "https://github.com"]\n\thelper =\n'
                "\thelper = !/opt/gh/2.0/bin/gh auth git-credential\n"
                f"[include]\n\tpath = {self.t / 'other.gitconfig'}\n")
        self.gitconfig.write_text(seed)
        self.setup()
        lines = self.gitconfig.read_text().splitlines(keepends=True)
        lines.remove(f"\tpath = {self.owned}\n")
        self.assertEqual("".join(lines), seed)
        self.assertEqual(self.installed.read_bytes(), HELPER.read_bytes())
        self.assertEqual(self.installed.stat().st_mode & 0o777, 0o755)
        self.assertEqual(self.git("config", "--file", self.owned, "--get-all", KEY).stdout.splitlines(),
                         ["", str(self.installed), f"!{self.gh} auth git-credential"])
        self.assertEqual((self.t / "proto").read_text().strip(), "https")
        self.assertEqual((self.t / "config-set.log").read_text().splitlines(), ["git_protocol=https"])
        state = [self.gitconfig.read_bytes(), self.owned.read_bytes(), self.installed.stat().st_mtime_ns]
        # Second run skips gh config set (already https) and writes nothing.
        self.assertIn("nothing changed", self.setup().stdout)
        self.assertEqual([self.gitconfig.read_bytes(), self.owned.read_bytes(),
                          self.installed.stat().st_mtime_ns], state)
        self.assertEqual((self.t / "config-set.log").read_text().splitlines(), ["git_protocol=https"])
        repo = self.repo("a", "https://github.com/example-org/a.git")
        r = self.check(repo, rc=0)
        self.assertIn(f"ok: example-org uses work-account ({repo})", r.stdout)
        # A signal while the new file is being written leaves the old one whole and no stale lock.
        (self.t / "slow").mkdir()
        (self.t / "slow" / "cmp").write_text(
            f'#!/bin/sh\ncase "$3" in *.gitconfig) touch "{self.t}/mark"; sleep 2 ;; esac\n'
            f'exec {shutil.which("cmp")} "$@"\n')
        (self.t / "slow" / "cmp").chmod(0o755)
        env = dict(self.env, PATH=f"{self.t / 'slow'}:{self.env['PATH']}")
        p = subprocess.Popen([str(SETUP), "--map", "example-org=personal"], env=env, cwd=self.t,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(100):
            if (self.t / "mark").exists():
                break
            time.sleep(0.1)
        p.send_signal(signal.SIGTERM)
        self.assertEqual(p.wait(timeout=30), 143)
        self.assertEqual(self.owned.read_bytes(), state[1])
        lock = Path(f"{self.owned}.lock")
        self.assertFalse(lock.exists())
        self.assertEqual(list(self.owned.parent.glob(".*")), [])
        # A held lock stops setup, names the command to clear it, and is kept.
        lock.write_text("")
        self.assertIn(f"rm -f {lock}", self.setup(rc=1).stderr)
        self.assertEqual(self.owned.read_bytes(), state[1])
        lock.unlink()
        # The doctor asks git, so whatever overrides the owned file shows up.
        base = self.gitconfig.read_text()
        for name, extra in (("global useHttpPath", '[credential]\n\tuseHttpPath = false\n'),
                            ("leftover chain", '[credential "github.com"]\n\thelper =\n'
                                               f'\thelper = !{self.gh} auth git-credential\n')):
            self.gitconfig.write_text(base + extra)
            r = self.check(rc=1)
            self.assert_fail_with_fix(r.stdout, "returns username personal instead of work-account")
        self.gitconfig.write_text(base)
        self.git("-C", repo, "config", "credential.useHttpPath", "false")
        r = self.check(repo, rc=1)
        self.assert_fail_with_fix(r.stdout, f"returns username personal instead of work-account ({repo})")
        self.assertIn("ok: example-org uses work-account (outside any repository)", r.stdout)

    def test_nonce_probe_shadowing_sanitization_and_real_remotes(self):
        # H1: mapped account == active gh account, with a gh chain appended after
        # our include (as `gh auth login` does). Both setup and doctor must fail.
        self.env["FAKE_GH_ACCOUNTS"] = "work-account personal"
        self.setup()
        base = self.gitconfig.read_text()
        shadow = ('[credential "https://github.com"]\n\thelper =\n'
                  f'\thelper = !{self.gh} auth git-credential\n')
        self.gitconfig.write_text(base + shadow)
        r = self.check(rc=1)
        self.assert_fail_with_fix(r.stdout, "shadows")
        self.assert_fail_with_fix(r.stdout, "without the owner helper's probe nonce")
        r = self.setup(rc=1)
        self.assertIn("shadows", r.stderr)

        # M1: an earlier [include] section before a later [credential "https://github.com"]
        # block causes `git config --add include.path` to land above the chain.
        # Setup must fail rather than report success.
        self.gitconfig.write_text(
            f"[include]\n\tpath = {self.t / 'other.gitconfig'}\n" + shadow
        )
        r = self.setup(rc=1)
        self.assertIn("shadows", r.stderr)
        r = self.check(rc=1)
        self.assert_fail_with_fix(r.stdout, "shadows")

        # Restore clean global config for remaining checks.
        self.gitconfig.write_text("[user]\n\tname = Test User\n")
        self.env["FAKE_GH_ACCOUNTS"] = "personal work-account"
        self.setup()

        # M2: a helper returning a token-like username (not ^[A-Za-z0-9-]+$)
        # must be redacted by the doctor.
        tok_helper = self.t / "bin" / "tok-user-helper"
        tok_helper.write_text(
            "#!/bin/sh\ncat >/dev/null\n"
            "[ \"$1\" = get ] && printf 'username=ghp_SecretToken123\\npassword=x\\n'\n"
        )
        tok_helper.chmod(0o755)
        bad_repo = self.repo("baduser", "https://github.com/example-org/baduser.git")
        self.git("-C", bad_repo, "config", "credential.https://github.com.helper", "")
        self.git("-C", bad_repo, "config", "--add", "credential.https://github.com.helper", str(tok_helper))
        r = self.check(bad_repo, rc=1)
        self.assertNotIn("ghp_SecretToken123", r.stdout + r.stderr)
        self.assert_fail_with_fix(r.stdout, "non-account username (redacted)")

        # Low: inside a repo, the doctor probes the repo's real GitHub HTTPS remote,
        # catching URL-specific credential overrides that a made-up path would miss.
        real_repo = self.repo("real", "https://github.com/example-org/real-project.git")
        self.git("-C", real_repo, "config", "credential.https://github.com/example-org/real-project.git.helper", "")
        self.git("-C", real_repo, "config", "--add",
                 "credential.https://github.com/example-org/real-project.git.helper",
                 f"!{self.gh} auth git-credential")
        r = self.check(real_repo, rc=1)
        self.assert_fail_with_fix(r.stdout, f"returns username personal instead of work-account ({real_repo})")

        # Low: doctor probe sets GIT_ASKPASS=true so a configured askpass is never invoked.
        askpass = self.t / "bin" / "fake-askpass"
        askpass.write_text(f'#!/bin/sh\necho called >> "{self.t}/askpass.log"\nexit 0\n')
        askpass.chmod(0o755)
        empty_repo = self.repo("ask", "https://github.com/example-org/ask.git")
        self.git("-C", empty_repo, "config", "credential.https://github.com.helper", "")
        self.check(empty_repo, rc=1, env=dict(self.env, GIT_ASKPASS=str(askpass)))
        self.assertFalse((self.t / "askpass.log").exists())

        # Low: concurrent setups do not duplicate include.path.
        self.gitconfig.write_text("[user]\n\tname = Test User\n")
        p1 = subprocess.Popen([str(SETUP), "--map", "example-org=work-account"],
                              env=self.env, cwd=self.t, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        p2 = subprocess.Popen([str(SETUP), "--map", "example-org=work-account"],
                              env=self.env, cwd=self.t, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        p1.communicate(timeout=30)
        p2.communicate(timeout=30)
        self.assertIn(0, (p1.returncode, p2.returncode))
        includes = self.git("config", "--global", "--get-all", "include.path").stdout.splitlines()
        self.assertEqual(includes.count(str(self.owned)), 1, includes)

    def test_managed_global_config(self):
        # A symlinked (stowed or managed) global file is never written.
        dot = self.t / "dotfiles" / "gitconfig"
        dot.parent.mkdir()
        dot.write_text("[user]\n\tname = Test User\n")
        self.gitconfig.symlink_to(dot)
        r = self.setup(rc=1)
        self.assertIn(f"[include]\n\tpath = {self.owned}", r.stderr)
        self.assertEqual(dot.read_text(), "[user]\n\tname = Test User\n")
        self.assert_fail_with_fix(self.check(rc=1).stdout, "is not included")
        # The template adds the include (here with ~); then setup has nothing to do.
        with dot.open("a") as f:
            f.write("[include]\n\tpath = ~/config/groundwork/github-https.gitconfig\n")
        self.assertIn("nothing changed", self.setup().stdout)
        self.check(rc=0)
        # A later map value in the global file wins for the helper.
        with dot.open("a") as f:
            f.write("[ghaccount]\n\texample-org = personal\n")
        self.assertEqual(self.fill("example-org/r.git")["password"], "tok-personal")
        self.assert_fail_with_fix(self.check(rc=1).stdout, "returns username personal")
        # Missing helper.
        self.installed.unlink()
        self.assert_fail_with_fix(self.check(rc=1).stdout, "owner helper is missing")

    def test_setup_rejects_bad_input(self):
        for args in (["--map", "1x=y"], ["--map", "a=b;c"], ["--map", "a=b", "--map", "A=c"],
                     ["--helper", "/p/a b"], ["--helper", "rel/helper.sh"],
                     ["--install-gh-wrapper", "rel/bin"], ["--install-gh-wrapper", "/p/a b"],
                     ["--file", "/tmp/x"], ["--ssh-alias", "x"]):
            r = self.run_(SETUP, *args)
            self.assertEqual(r.returncode, 64, args)
            for f in (self.gitconfig, self.owned, self.installed):
                self.assertFalse(f.exists(), (args, f))

    def test_doctor_checks_each_repo_against_its_own_owner(self):
        # Multi-owner machine: jasondockery + SWORPS + jdocker8.
        self.env["FAKE_GH_ACCOUNTS"] = "jasondockery jdocker8"
        r = self.run_(SETUP, "--map", "jasondockery=jasondockery",
                      "--map", "SWORPS=jdocker8", "--map", "jdocker8=jdocker8")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

        sworps_https = self.repo("sworps-mono", "https://github.com/SWORPS/sworps-mono.git")
        personal_https = self.repo("groundwork-core", "https://github.com/jasondockery/groundwork-core.git")
        sworps_ssh = self.repo("sworps-ssh", "git@github.com:SWORPS/infra.git")
        sworps_ssh_url = self.repo("sworps-ssh-url", "ssh://git@github.com:22/SWORPS/ops.git")
        multi_remote = self.repo("multi-remote", "https://github.com/SWORPS/app.git")
        self.git("-C", multi_remote, "remote", "add", "upstream", "https://github.com/jasondockery/app.git")
        unmapped = self.repo("third-party", "https://github.com/some-unmapped-org/lib.git")
        gitlab_only = self.repo("gitlab-only", "https://gitlab.com/some-org/app.git")
        no_remote = self.t / "code" / "no-remote"
        self.git("init", "-q", no_remote)

        # Every mapped owner is still probed outside any repository (including
        # jdocker8, which has no repo under --root).
        res = self.check("--root", self.t / "code", rc=0)
        for owner, acct in (("jasondockery", "jasondockery"), ("sworps", "jdocker8"), ("jdocker8", "jdocker8")):
            self.assertIn(f"ok: {owner} uses {acct} (outside any repository)", res.stdout)

        # Each repo is probed only against its own mapped owner(s), never another owner.
        self.assertIn(f"ok: sworps uses jdocker8 ({sworps_https})", res.stdout)
        self.assertNotIn(f"jasondockery uses jasondockery ({sworps_https})", res.stdout)
        self.assertIn(f"ok: jasondockery uses jasondockery ({personal_https})", res.stdout)
        self.assertNotIn(f"sworps uses jdocker8 ({personal_https})", res.stdout)
        self.assertIn(f"ok: sworps uses jdocker8 ({sworps_ssh})", res.stdout)
        self.assertIn(f"ok: sworps uses jdocker8 ({sworps_ssh_url})", res.stdout)
        self.assertIn(f"ok: sworps uses jdocker8 ({multi_remote})", res.stdout)
        self.assertIn(f"ok: jasondockery uses jasondockery ({multi_remote})", res.stdout)
        self.assertIn(f"ok: unmapped GitHub owner some-unmapped-org (skipped) ({unmapped})", res.stdout)
        self.assertIn(f"ok: no GitHub remote (skipped) ({gitlab_only})", res.stdout)
        self.assertIn(f"ok: no GitHub remote (skipped) ({no_remote})", res.stdout)

        # A local .git/config override that breaks a repo's own owner is still caught
        # (both HTTPS and SSH remotes), while other repos stay ok.
        self.git("-C", sworps_https, "config", "credential.useHttpPath", "false")
        self.git("-C", sworps_ssh, "config", "credential.useHttpPath", "false")
        res = self.check("--root", self.t / "code", rc=1)
        self.assert_fail_with_fix(res.stdout, f"sworps: git credential fill returns username jasondockery instead of jdocker8 ({sworps_https})")
        self.assert_fail_with_fix(res.stdout, f"sworps: git credential fill returns username jasondockery instead of jdocker8 ({sworps_ssh})")
        self.assertIn(f"ok: jasondockery uses jasondockery ({personal_https})", res.stdout)
        self.assertIn("ok: sworps uses jdocker8 (outside any repository)", res.stdout)

    def _run_wrapper(self, wrapper_path, *args, cwd=None, env=None, input=None):
        rec = self.t / "gh-record.txt"
        if rec.exists():
            rec.unlink()
        run_env = dict(env if env is not None else self.env)
        run_env["FAKE_GH_RECORD"] = str(rec)
        res = self.run_(wrapper_path, *args, cwd=cwd, env=run_env, input=input)
        data = {}
        if rec.exists():
            for line in rec.read_text().splitlines():
                k, v = line.split("=", 1)
                data[k] = v
        return res, data

    def test_gh_owner_wrapper_routing_passthrough_and_no_recursion(self):
        self.env["FAKE_GH_ACCOUNTS"] = "jasondockery jdocker8"
        wrap_dir = self.t / "wrap-bin"
        r = self.run_(SETUP, "--map", "jasondockery=jasondockery",
                      "--map", "SWORPS=jdocker8", "--install-gh-wrapper", wrap_dir)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        installed_wrapper = wrap_dir / "gh"
        self.assertTrue(installed_wrapper.exists())
        self.assertEqual(installed_wrapper.stat().st_mode & 0o777, 0o755)
        self.assertEqual(installed_wrapper.read_bytes(), WRAPPER.read_bytes())

        # Put wrapper dir BEFORE real gh on PATH; second setup run is idempotent
        # and still records the real gh (never the wrapper) in github-https.gitconfig.
        wrap_env = dict(self.env, PATH=f"{wrap_dir}:{self.env['PATH']}")
        r2 = self.run_(SETUP, "--map", "jasondockery=jasondockery",
                       "--map", "SWORPS=jdocker8", "--install-gh-wrapper", wrap_dir, env=wrap_env)
        self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
        self.assertIn("nothing changed", r2.stdout)
        self.assertEqual(
            self.git("config", "--file", self.owned, "--get-all", KEY).stdout.splitlines(),
            ["", str(self.installed), f"!{self.gh} auth git-credential"],
        )

        # Refuses to overwrite an existing non-Groundwork gh binary.
        r_refuse = self.run_(SETUP, "--map", "jasondockery=jasondockery",
                             "--install-gh-wrapper", self.t / "bin")
        self.assertEqual(r_refuse.returncode, 1)
        self.assertIn("refusing to overwrite", r_refuse.stderr)

        sworps_repo = self.repo("sworps-w", "https://github.com/SWORPS/sworps-mono.git")
        personal_ssh = self.repo("personal-w", "git@github.com:jasondockery/groundwork-core.git")
        sworps_ssh_url = self.repo("sworps-ssh-w", "ssh://git@github.com:22/SWORPS/ops.git")
        unmapped_repo = self.repo("unmapped-w", "https://github.com/other-org/lib.git")

        # Routes by current repo's origin remote (HTTPS, SCP SSH, ssh:// URL) without recursion.
        for repo_dir, expected_tok in (
            (sworps_repo, "tok-jdocker8"),
            (personal_ssh, "tok-jasondockery"),
            (sworps_ssh_url, "tok-jdocker8"),
        ):
            res, rec = self._run_wrapper("gh", "pr", "view", "1", cwd=repo_dir, env=wrap_env)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual((rec["GH_TOKEN_SET"], rec["GH_TOKEN_VAL"]), ("1", expected_tok), repo_dir)
            self.assertNotIn("tok-", res.stdout + res.stderr)

        # Routes by -R / --repo in all supported forms, overriding cwd origin.
        for flag_args, expected_tok in (
            (["pr", "list", "-R", "SWORPS/sworps-mono"], "tok-jdocker8"),
            (["pr", "list", "-RSWORPS/sworps-mono"], "tok-jdocker8"),
            (["pr", "list", "-R=SWORPS/sworps-mono"], "tok-jdocker8"),
            (["issue", "list", "--repo", "jasondockery/groundwork-core"], "tok-jasondockery"),
            (["issue", "list", "--repo=github.com/SWORPS/sworps-mono"], "tok-jdocker8"),
            (["repo", "view", "-R", "https://github.com/SWORPS/sworps-mono.git"], "tok-jdocker8"),
            (["repo", "view", "-R", "git@github.com:SWORPS/sworps-mono.git"], "tok-jdocker8"),
        ):
            res, rec = self._run_wrapper("gh", *flag_args, cwd=personal_ssh, env=wrap_env)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual((rec["GH_TOKEN_SET"], rec["GH_TOKEN_VAL"]), ("1", expected_tok), flag_args)

        # Unambiguous value-taking flags consume their value so repo-like text is not parsed as -R/--repo.
        for flag_args in (
            ["pr", "create", "--title", "-R SWORPS/sworps-mono"],
            ["pr", "create", "-b", "--repo=SWORPS/sworps-mono"],
            ["pr", "comment", "--message", "-R=SWORPS/sworps-mono"],
        ):
            res, rec = self._run_wrapper("gh", *flag_args, cwd=personal_ssh, env=wrap_env)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual((rec["GH_TOKEN_SET"], rec["GH_TOKEN_VAL"]), ("1", "tok-jasondockery"), flag_args)

        # Boolean short flags (-s, -a, -f, etc.) must NOT drop routing or swallow -R.
        for bool_args in (
            ["pr", "merge", "79", "-s"],
            ["pr", "review", "79", "-a"],
            ["pr", "create", "-f"],
        ):
            res, rec = self._run_wrapper("gh", *bool_args, cwd=sworps_repo, env=wrap_env)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual((rec["GH_TOKEN_SET"], rec["GH_TOKEN_VAL"]), ("1", "tok-jdocker8"), bool_args)
        res, rec = self._run_wrapper("gh", "pr", "merge", "79", "-s", "-R", "SWORPS/sworps-mono",
                                     cwd=personal_ssh, env=wrap_env)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual((rec["GH_TOKEN_SET"], rec["GH_TOKEN_VAL"]), ("1", "tok-jdocker8"))

        # Cross-repo explicit targets in argv override cwd origin (even from a SWORPS repo),
        # including when subcommand-specific value flags precede the positional target.
        for xrepo_args in (
            ["pr", "view", "https://github.com/jasondockery/roost/pull/103"],
            ["repo", "view", "https://github.com/jasondockery/roost"],
            ["issue", "view", "git@github.com:jasondockery/roost.git"],
            ["api", "repos/jasondockery/roost/pulls"],
            ["api", "/repos/jasondockery/roost/pulls"],
            ["api", "-f", "body=hi", "repos/jasondockery/roost/issues/1/comments"],
            ["api", "-p", "corsair", "--cache", "1h", "repos/jasondockery/roost/pulls"],
            ["api", "/orgs/jasondockery/repos"],
            ["api", "/users/jasondockery"],
            ["repo", "view", "jasondockery/roost"],
            ["repo", "list", "jasondockery"],
            ["repo", "ls", "jasondockery"],
            ["repo", "list", "-l", "Go", "jasondockery"],
            ["repo", "ls", "-l", "Go", "--topic", "cli", "jasondockery"],
            ["repo", "create", "jasondockery/new-repo"],
            ["repo", "new", "jasondockery/new-repo"],
            ["repo", "create", "-d", "desc", "-l", "mit", "-s", ".", "jasondockery/new-repo"],
            ["repo", "new", "-p", "jasondockery/tmpl", "jasondockery/new-repo"],
            ["repo", "edit", "-d", "desc", "--homepage", "https://sworps.utk.edu", "jasondockery/roost"],
            ["repo", "edit", "--template", "jasondockery/roost"],
            ["repo", "clone", "jasondockery/roost"],
            ["repo", "fork", "jasondockery/roost"],
            ["search", "prs", "--owner", "jasondockery"],
            ["search", "prs", "--owner=jasondockery"],
            ["search", "code", "http://localhost:3000", "--owner", "jasondockery"],
            ["project", "list", "--owner", "jasondockery"],
        ):
            res, rec = self._run_wrapper("gh", *xrepo_args, cwd=sworps_repo, env=wrap_env)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual((rec["GH_TOKEN_SET"], rec["GH_TOKEN_VAL"]), ("1", "tok-jasondockery"), xrepo_args)

        # Non-target URLs (release notes, repo homepage) and repo-scoped commands
        # whose positional is not OWNER/REPO still route by cwd origin.
        for cwd_args in (
            ["api", "repos/{owner}/{repo}/pulls"],
            ["release", "create", "v1.0", "-n", "See https://example.com"],
            ["repo", "edit", "--homepage", "https://sworps.utk.edu"],
            ["repo", "deploy-key", "list"],
            ["repo", "rename", "new-name"],
        ):
            res, rec = self._run_wrapper("gh", *cwd_args, cwd=sworps_repo, env=wrap_env)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual((rec["GH_TOKEN_SET"], rec["GH_TOKEN_VAL"]), ("1", "tok-jdocker8"), cwd_args)

        # Conflicting explicit targets, non-github.com primary URL targets, unmapped
        # explicit targets (including leading-digit owners), and global/authenticated-user
        # commands without an explicit owner pass through without falling back to cwd origin.
        for pt_args in (
            ["pr", "view", "https://github.com/jasondockery/a/pull/1", "https://github.com/SWORPS/b/pull/2"],
            ["pr", "view", "https://acme.ghe.com/SWORPS/repo/pull/1"],
            ["repo", "view", "other-org/lib"],
            ["repo", "view", "1password/op"],
            ["repo", "view", "37signals/basecamp"],
            ["search", "prs", "fix"],
            ["gist", "list"],
            ["status"],
            ["repo", "list"],
            ["repo", "ls"],
            ["repo", "list", "-l", "Go"],
            ["repo", "create"],
            ["repo", "create", "my-new-repo"],
            ["repo", "new", "my-new-repo"],
            ["repo", "gitignore", "list"],
            ["org", "list"],
            ["project", "list"],
            ["ssh-key", "list"],
            ["gpg-key", "list"],
        ):
            res, rec = self._run_wrapper("gh", *pt_args, cwd=sworps_repo, env=wrap_env)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(rec["GH_TOKEN_SET"], "", pt_args)

        # GH_HOST and --hostname targeting non-github.com hosts pass through untouched.
        for host in ("acme.ghe.com", "github.localhost"):
            res, rec = self._run_wrapper("gh", "pr", "list", cwd=sworps_repo,
                                         env=dict(wrap_env, GH_HOST=host))
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(rec["GH_TOKEN_SET"], "", host)
            for h_args in (["pr", "list", "--hostname", host], ["pr", "list", f"--hostname={host}"]):
                res, rec = self._run_wrapper("gh", *h_args, cwd=sworps_repo, env=wrap_env)
                self.assertEqual(res.returncode, 0, res.stderr)
                self.assertEqual(rec["GH_TOKEN_SET"], "", h_args)
        # Case-insensitive github.com in GH_HOST / --hostname still routes normally.
        res, rec = self._run_wrapper("gh", "pr", "list", cwd=sworps_repo,
                                     env=dict(wrap_env, GH_HOST="GitHub.com"))
        self.assertEqual(rec["GH_TOKEN_VAL"], "tok-jdocker8")
        res, rec = self._run_wrapper("gh", "pr", "list", "--hostname", "GitHub.com",
                                     cwd=sworps_repo, env=wrap_env)
        self.assertEqual(rec["GH_TOKEN_VAL"], "tok-jdocker8")

        # GH_REPO precedence: -R/--repo > GH_REPO > local origin remote.
        res, rec = self._run_wrapper("gh", "pr", "list", cwd=personal_ssh,
                                     env=dict(wrap_env, GH_REPO="SWORPS/sworps-mono"))
        self.assertEqual((rec["GH_TOKEN_SET"], rec["GH_TOKEN_VAL"]), ("1", "tok-jdocker8"))
        # Unmapped or non-github.com GH_REPO passes through (never falls back to origin).
        for bad_gh_repo in ("other-org/lib", "acme.ghe.com/SWORPS/sworps-mono"):
            res, rec = self._run_wrapper("gh", "pr", "list", cwd=sworps_repo,
                                         env=dict(wrap_env, GH_REPO=bad_gh_repo))
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(rec["GH_TOKEN_SET"], "", bad_gh_repo)
        # Explicit -R wins over GH_REPO.
        res, rec = self._run_wrapper("gh", "pr", "list", "-R", "jasondockery/groundwork-core",
                                     cwd=sworps_repo, env=dict(wrap_env, GH_REPO="SWORPS/sworps-mono"))
        self.assertEqual((rec["GH_TOKEN_SET"], rec["GH_TOKEN_VAL"]), ("1", "tok-jasondockery"))

        # Explicit -R for unmapped owner or non-github.com host passes through (never falls back to origin).
        for flag_args in (
            ["pr", "list", "-R", "other-org/repo"],
            ["pr", "list", "-R", "ghe.example.com/SWORPS/repo"],
            ["pr", "list", "-R", "https://gitlab.com/SWORPS/repo"],
            ["pr", "list", "-R"],
            ["pr", "list", "--", "-R", "SWORPS/sworps-mono"],
        ):
            res, rec = self._run_wrapper("gh", *flag_args, cwd=unmapped_repo, env=wrap_env)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(rec["GH_TOKEN_SET"], "", flag_args)

        # Even inside a mapped repo, -R for an unmapped owner must NOT fall back to origin.
        res, rec = self._run_wrapper("gh", "pr", "list", "-R", "other-org/repo", cwd=sworps_repo, env=wrap_env)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(rec["GH_TOKEN_SET"], "")

        # Local .git/config cannot choose ghaccount.<owner>.
        self.git("-C", unmapped_repo, "config", "ghaccount.other-org", "jdocker8")
        res, rec = self._run_wrapper("gh", "pr", "list", cwd=unmapped_repo, env=wrap_env)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(rec["GH_TOKEN_SET"], "")

        # Existing GH_TOKEN or GITHUB_TOKEN is left untouched.
        res, rec = self._run_wrapper("gh", "pr", "list", cwd=sworps_repo,
                                     env=dict(wrap_env, GH_TOKEN="caller-gh-tok"))
        self.assertEqual((rec["GH_TOKEN_SET"], rec["GH_TOKEN_VAL"]), ("1", "caller-gh-tok"))
        res, rec = self._run_wrapper("gh", "pr", "list", cwd=sworps_repo,
                                     env=dict(wrap_env, GITHUB_TOKEN="caller-github-tok"))
        self.assertEqual((rec["GH_TOKEN_SET"], rec["GITHUB_TOKEN_VAL"]), ("", "caller-github-tok"))

        # `gh auth ...` ALWAYS passes through unchanged (no GH_TOKEN injection).
        auth_env = dict(wrap_env, FAKE_GH_RECORD_AUTH="1")
        for auth_args in (
            ["auth", "status"],
            ["auth", "login"],
            ["auth", "switch"],
            ["auth", "token", "-u", "jasondockery"],
        ):
            res, rec = self._run_wrapper("gh", *auth_args, cwd=sworps_repo, env=auth_env)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(rec["GH_TOKEN_SET"], "", auth_args)

        # Outside any git repo with no -R -> pass through.
        res, rec = self._run_wrapper("gh", "repo", "list", cwd=self.t, env=wrap_env)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(rec["GH_TOKEN_SET"], "")

        # Mapped owner whose account is logged out -> pass through cleanly without GH_TOKEN.
        logged_out_env = dict(wrap_env, FAKE_GH_ACCOUNTS="jasondockery")
        res, rec = self._run_wrapper("gh", "pr", "list", cwd=sworps_repo, env=logged_out_env)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(rec["GH_TOKEN_SET"], "")

        # GROUNDWORK_GH pointing at the wrapper itself does not recurse (falls through to real gh on PATH).
        res, rec = self._run_wrapper("gh", "pr", "list", cwd=sworps_repo,
                                     env=dict(wrap_env, GROUNDWORK_GH=str(installed_wrapper)))
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(rec["GH_TOKEN_VAL"], "tok-jdocker8")

        # Symlinked wrapper on PATH before real gh also skips self without recursing.
        sym_dir = self.t / "sym-bin"
        sym_dir.mkdir()
        (sym_dir / "gh").symlink_to(installed_wrapper)
        sym_env = dict(self.env, PATH=f"{sym_dir}:{wrap_dir}:{self.env['PATH']}")
        res, rec = self._run_wrapper("gh", "pr", "list", cwd=sworps_repo, env=sym_env)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(rec["GH_TOKEN_VAL"], "tok-jdocker8")

        # Two separate copies of the wrapper on PATH before real gh never exec each other.
        copy2_dir = self.t / "wrap-bin-2"
        copy2_dir.mkdir()
        copy2 = copy2_dir / "gh"
        copy2.write_bytes(WRAPPER.read_bytes())
        copy2.chmod(0o755)
        two_copy_env = dict(self.env, PATH=f"{copy2_dir}:{wrap_dir}:{self.env['PATH']}")
        res, rec = self._run_wrapper("gh", "pr", "list", cwd=sworps_repo, env=two_copy_env)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(rec["GH_TOKEN_VAL"], "tok-jdocker8")

        # Rerunning setup WITHOUT --install-gh-wrapper while wrapper is earlier on PATH
        # (and even when GROUNDWORK_GH / groundwork.ghPath points at a wrapper) still
        # selects the real gh (and keeps mise shim precedence).
        r_no_opt = self.run_(SETUP, "--map", "jasondockery=jasondockery",
                             "--map", "SWORPS=jdocker8",
                             env=dict(two_copy_env, GROUNDWORK_GH=str(copy2)))
        self.assertEqual(r_no_opt.returncode, 0, r_no_opt.stdout + r_no_opt.stderr)
        self.assertEqual(
            self.git("config", "--file", self.owned, "--get-all", KEY).stdout.splitlines(),
            ["", str(self.installed), f"!{self.gh} auth git-credential"],
        )
        self.git("config", "--global", "groundwork.ghPath", str(installed_wrapper))
        mise_dir = self.t / ".local" / "share" / "mise" / "shims"
        mise_dir.mkdir(parents=True)
        mise_gh = mise_dir / "gh"
        mise_gh.write_text(FAKE_GH)
        mise_gh.chmod(0o755)
        ghp = self.run_(HELPER, "gh-path", env=two_copy_env)
        self.assertEqual(ghp.returncode, 0, ghp.stderr)
        self.assertEqual(ghp.stdout.strip(), str(mise_gh))
        self.git("config", "--global", "--unset", "groundwork.ghPath")
        mise_gh.unlink()

        # Non-executable wrapper and helper are repaired by setup (not skipped by cmp -s).
        installed_wrapper.chmod(0o644)
        self.installed.chmod(0o644)
        r_repair = self.run_(SETUP, "--map", "jasondockery=jasondockery",
                             "--map", "SWORPS=jdocker8", "--install-gh-wrapper", wrap_dir)
        self.assertEqual(r_repair.returncode, 0, r_repair.stdout + r_repair.stderr)
        self.assertEqual(installed_wrapper.stat().st_mode & 0o777, 0o755)
        self.assertEqual(self.installed.stat().st_mode & 0o777, 0o755)

        # Scrubbed environment with HOME unset does not abort under set -u.
        no_home_env = {k: v for k, v in wrap_env.items() if k != "HOME"}
        ghp_no_home = self.run_(HELPER, "gh-path", env=no_home_env)
        self.assertEqual(ghp_no_home.returncode, 0, ghp_no_home.stderr)
        self.assertEqual(ghp_no_home.stdout.strip(), str(self.gh))
        res, rec = self._run_wrapper(installed_wrapper, "pr", "list", cwd=sworps_repo, env=no_home_env)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(rec["GH_TOKEN_VAL"], "tok-jdocker8")

        # Preserves argv (with spaces), stdin, stdout, stderr, and exit code.
        io_env = dict(wrap_env, FAKE_GH_ECHO_STDIN="1", FAKE_GH_STDERR="err-line", FAKE_GH_EXIT="42")
        res, rec = self._run_wrapper("gh", "pr", "comment", "--body", "hello world",
                                     cwd=sworps_repo, env=io_env, input="stdin payload\n")
        self.assertEqual(res.returncode, 42)
        self.assertEqual(res.stdout, "stdin payload\n")
        self.assertEqual(res.stderr, "err-line\n")
        self.assertEqual((rec["ARGC"], rec["ARG3"], rec["ARG4"]), ("4", "--body", "hello world"))
        self.assertEqual(rec["GH_TOKEN_VAL"], "tok-jdocker8")
        self.assertNotIn("tok-", res.stdout + res.stderr)

    def test_binary_gh_no_tr_illegal_byte_sequence_stderr(self):
        # Simulate a binary with NUL and invalid UTF-8 bytes (e.g. Mach-O header)
        # in the first 128 bytes under a UTF-8 locale; is_gh_wrapper must emit zero stderr.
        invalid_bytes = b"\xcf\xfa\xed\xfe\x00\xff\xfe\x80\x81" * 16
        bin_dir = self.t / "bin-binary"
        bin_dir.mkdir()
        raw_bin = bin_dir / "gh"
        raw_bin.write_bytes(invalid_bytes)
        raw_bin.chmod(0o755)

        exec_bin = self.t / "bin-exec-gh"
        exec_bin.write_bytes(b"#!/bin/sh\nexit 0\n" + invalid_bytes)
        exec_bin.chmod(0o755)

        # Pick an installed UTF-8 locale (en_US.UTF-8 on macOS, C.UTF-8 on Linux).
        loc = "en_US.UTF-8"
        avail = subprocess.run(["locale", "-a"], capture_output=True, text=True, timeout=10)
        if avail.returncode == 0:
            locales = set(avail.stdout.splitlines())
            for cand in ("en_US.UTF-8", "C.UTF-8", "UTF-8"):
                if cand in locales:
                    loc = cand
                    break

        utf8_env = dict(self.env, LC_ALL=loc, LANG=loc, GROUNDWORK_GH=str(raw_bin))
        r_helper = self.run_(HELPER, "gh-path", env=utf8_env)
        self.assertEqual(r_helper.returncode, 0, r_helper.stderr)
        self.assertEqual(r_helper.stdout.strip(), str(raw_bin))
        self.assertEqual(r_helper.stderr, "")

        wrap_env = dict(self.env, LC_ALL=loc, LANG=loc, GROUNDWORK_GH=str(exec_bin))
        r_wrap = self.run_(WRAPPER, "status", env=wrap_env)
        self.assertEqual(r_wrap.returncode, 0, r_wrap.stderr)
        self.assertEqual(r_wrap.stderr, "")

        # setup-github-https.sh --install-gh-wrapper also calls is_gh_wrapper on existing gh.
        r_setup = self.run_(SETUP, "--map", "example-org=work-account",
                            "--install-gh-wrapper", bin_dir,
                            env=dict(self.env, LC_ALL=loc, LANG=loc))
        self.assertEqual(r_setup.returncode, 1)
        self.assertIn("refusing to overwrite", r_setup.stderr)
        self.assertNotIn("Illegal byte sequence", r_setup.stderr)

    def test_gh_owner_wrapper_ssh_host_aliases(self):
        self.env["FAKE_GH_ACCOUNTS"] = "jasondockery jdocker8"
        wrap_dir = self.t / "wrap-ssh"
        r = self.run_(SETUP, "--map", "jasondockery=jasondockery",
                      "--map", "SWORPS=jdocker8", "--install-gh-wrapper", wrap_dir)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

        ssh_cfg = self.t / "ssh_config"
        ssh_cfg.write_text(
            "Host github-personal\n"
            "  HostName github.com\n"
            "  User git\n\n"
            "Host github-jasondockery\n"
            "  HostName GitHub.com\n"
            "  User git\n\n"
            "Host gitlab-work\n"
            "  HostName gitlab.com\n"
            "  User git\n"
        )
        real_ssh = shutil.which("ssh")
        self.assertIsNotNone(real_ssh, "ssh must be installed for ssh -G alias test")
        ssh_log = self.t / "ssh-calls.log"
        ssh_bin = self.t / "ssh-bin"
        ssh_bin.mkdir()
        fake_ssh = ssh_bin / "ssh"
        fake_ssh.write_text(
            f'#!/bin/sh\n'
            f'printf "%s\\n" "$*" >> "{ssh_log}"\n'
            f'exec "{real_ssh}" -F "{ssh_cfg}" "$@"\n'
        )
        fake_ssh.chmod(0o755)
        wrap_env = dict(self.env, PATH=f"{wrap_dir}:{ssh_bin}:{self.env['PATH']}")

        # SCP-like and ssh:// aliases resolving to github.com route to the mapped account.
        personal_alias = self.repo("alias-personal", "git@github-personal:jasondockery/repo.git")
        jason_alias = self.repo("alias-jason", "git@github-jasondockery:jasondockery/repo.git")
        ssh_url_alias = self.repo("alias-ssh-url", "ssh://git@github-personal:22/SWORPS/sworps-mono.git")
        git_ssh_alias = self.repo("alias-git-ssh", "git+ssh://git@github-jasondockery/jasondockery/repo.git")
        for repo_dir, expected_tok in (
            (personal_alias, "tok-jasondockery"),
            (jason_alias, "tok-jasondockery"),
            (ssh_url_alias, "tok-jdocker8"),
            (git_ssh_alias, "tok-jasondockery"),
        ):
            res, rec = self._run_wrapper("gh", "pr", "view", "1", cwd=repo_dir, env=wrap_env)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual((rec["GH_TOKEN_SET"], rec["GH_TOKEN_VAL"]), ("1", expected_tok), repo_dir)

        # -R and positional URL arguments also resolve SSH host aliases.
        for args, expected_tok in (
            (["pr", "list", "-R", "git@github-personal:jasondockery/repo.git"], "tok-jasondockery"),
            (["pr", "list", "-R", "ssh://git@github-jasondockery/SWORPS/sworps-mono.git"], "tok-jdocker8"),
            (["repo", "view", "git@github-personal:jasondockery/repo.git"], "tok-jasondockery"),
        ):
            res, rec = self._run_wrapper("gh", *args, cwd=self.t, env=wrap_env)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual((rec["GH_TOKEN_SET"], rec["GH_TOKEN_VAL"]), ("1", expected_tok), args)

        # Non-GitHub SSH alias must NOT route.
        gitlab_alias = self.repo("alias-gitlab", "git@gitlab-work:jasondockery/repo.git")
        res, rec = self._run_wrapper("gh", "pr", "view", "1", cwd=gitlab_alias, env=wrap_env)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(rec["GH_TOKEN_SET"], "")

        # HTTPS URLs with an SSH alias name must NOT use ssh -G and must NOT route.
        if ssh_log.exists():
            ssh_log.unlink()
        https_alias = self.repo("alias-https", "https://github-personal/jasondockery/repo.git")
        res, rec = self._run_wrapper("gh", "pr", "view", "1", cwd=https_alias, env=wrap_env)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(rec["GH_TOKEN_SET"], "")
        self.assertFalse(ssh_log.exists(), "HTTPS URL must never invoke ssh")

        # Leading-'-' hosts and disallowed characters must be rejected and NEVER passed to ssh.
        for bad_url in (
            "git@-V:jasondockery/repo.git",
            "git@-oProxyCommand=evil:jasondockery/repo.git",
            "ssh://git@-G/jasondockery/repo.git",
            "ssh://git@-oProxyCommand=evil:22/jasondockery/repo.git",
            "git@bad$host:jasondockery/repo.git",
        ):
            bad_repo = self.repo(f"bad-{abs(hash(bad_url))}", bad_url)
            res, rec = self._run_wrapper("gh", "pr", "view", "1", cwd=bad_repo, env=wrap_env)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(rec["GH_TOKEN_SET"], "", bad_url)
        self.assertFalse(ssh_log.exists(), f"rejected hosts must never invoke ssh: {ssh_log}")

    def test_mise_shim_bypass_and_fallback(self):
        self.env["FAKE_GH_ACCOUNTS"] = "jasondockery jdocker8"
        wrap_dir = self.t / "wrap-mise"
        r = self.run_(SETUP, "--map", "jasondockery=jasondockery",
                      "--map", "SWORPS=jdocker8", "--install-gh-wrapper", wrap_dir)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

        personal_repo = self.repo("mise-personal", "https://github.com/jasondockery/roost.git")
        mise_root = self.t / ".local" / "share" / "mise"
        shim_dir = mise_root / "shims"
        shim_dir.mkdir(parents=True)
        shim_gh = shim_dir / "gh"
        # Fake mise shim that clobbers GH_TOKEN (simulating ~/code/utk/mise.toml)
        # before delegating to the real gh binary.
        shim_gh.write_text(
            f'#!/bin/sh\n'
            f'export GH_TOKEN="tok-clobbered-by-mise"\n'
            f'exec "{self.gh}" "$@"\n'
        )
        shim_gh.chmod(0o755)

        latest_bin = mise_root / "installs" / "gh" / "latest" / ".mise-bins" / "gh"
        latest_bin.parent.mkdir(parents=True)
        latest_bin.write_text(FAKE_GH)
        latest_bin.chmod(0o755)

        wrap_env = dict(self.env, PATH=f"{wrap_dir}:{self.env['PATH']}")

        # Both gh-path and gh-owner-wrapper prefer the direct installed binary over the shim,
        # so the wrapper's chosen token is never clobbered by the shim.
        ghp = self.run_(HELPER, "gh-path", env=wrap_env)
        self.assertEqual(ghp.returncode, 0, ghp.stderr)
        self.assertEqual(ghp.stdout.strip(), str(latest_bin))

        res, rec = self._run_wrapper("gh", "repo", "view", "jasondockery/roost",
                                     cwd=personal_repo, env=wrap_env)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual((rec["GH_TOKEN_SET"], rec["GH_TOKEN_VAL"]), ("1", "tok-jasondockery"))

        # Explicit non-shim GROUNDWORK_GH and groundwork.ghPath are respected verbatim.
        ghp_env = self.run_(HELPER, "gh-path", env=dict(wrap_env, GROUNDWORK_GH=str(self.gh)))
        self.assertEqual(ghp_env.stdout.strip(), str(self.gh))
        self.git("config", "--global", "groundwork.ghPath", str(self.gh))
        ghp_cfg = self.run_(HELPER, "gh-path", env=wrap_env)
        self.assertEqual(ghp_cfg.stdout.strip(), str(self.gh))
        self.git("config", "--global", "--unset", "groundwork.ghPath")

        # Explicit GROUNDWORK_GH or groundwork.ghPath pointing at a mise shim resolves to direct binary.
        ghp_env_shim = self.run_(HELPER, "gh-path", env=dict(wrap_env, GROUNDWORK_GH=str(shim_gh)))
        self.assertEqual(ghp_env_shim.stdout.strip(), str(latest_bin))
        self.git("config", "--global", "groundwork.ghPath", str(shim_gh))
        ghp_cfg_shim = self.run_(HELPER, "gh-path", env=wrap_env)
        self.assertEqual(ghp_cfg_shim.stdout.strip(), str(latest_bin))
        self.git("config", "--global", "--unset", "groundwork.ghPath")

        # Without latest/.mise-bins/gh, `mise which gh` is used when executable and non-wrapper.
        latest_bin.unlink()
        ver_bin = mise_root / "installs" / "gh" / "2.63.0" / "bin" / "gh"
        ver_bin.parent.mkdir(parents=True)
        ver_bin.write_text(FAKE_GH)
        ver_bin.chmod(0o755)
        fake_mise = self.t / "bin" / "mise"
        fake_mise.write_text(f'#!/bin/sh\n[ "$1" = which ] && [ "$2" = gh ] && printf "%s\\n" "{ver_bin}" && exit 0\nexit 1\n')
        fake_mise.chmod(0o755)

        ghp_which = self.run_(HELPER, "gh-path", env=wrap_env)
        self.assertEqual(ghp_which.returncode, 0, ghp_which.stderr)
        self.assertEqual(ghp_which.stdout.strip(), str(ver_bin))
        res, rec = self._run_wrapper("gh", "repo", "view", "jasondockery/roost",
                                     cwd=personal_repo, env=wrap_env)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual((rec["GH_TOKEN_SET"], rec["GH_TOKEN_VAL"]), ("1", "tok-jasondockery"))

        # If `mise which gh` returns a Groundwork wrapper, skip it and fall back to the shim (no recursion).
        fake_mise.write_text(f'#!/bin/sh\n[ "$1" = which ] && [ "$2" = gh ] && printf "%s\\n" "{wrap_dir / "gh"}" && exit 0\nexit 1\n')
        ghp_skip_wrap = self.run_(HELPER, "gh-path", env=wrap_env)
        self.assertEqual(ghp_skip_wrap.returncode, 0, ghp_skip_wrap.stderr)
        self.assertEqual(ghp_skip_wrap.stdout.strip(), str(shim_gh))

        # When no direct binary is found at all, fall back to the shim cleanly.
        fake_mise.write_text("#!/bin/sh\nexit 1\n")
        ghp_fb = self.run_(HELPER, "gh-path", env=wrap_env)
        self.assertEqual(ghp_fb.returncode, 0, ghp_fb.stderr)
        self.assertEqual(ghp_fb.stdout.strip(), str(shim_gh))
        # Confirm the fake shim really does clobber GH_TOKEN when it is executed directly,
        # proving the earlier direct-binary assertions actually bypassed the shim.
        res, rec = self._run_wrapper("gh", "repo", "view", "jasondockery/roost",
                                     cwd=personal_repo, env=wrap_env)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(rec["GH_TOKEN_VAL"], "tok-clobbered-by-mise")

    def test_hardening_breaker_relative_path_trusted_and_forward_only(self):
        self.env["FAKE_GH_ACCOUNTS"] = "jasondockery jdocker8"
        wrap_dir = self.t / "wrap-harden"
        r = self.run_(SETUP, "--map", "jasondockery=jasondockery",
                      "--map", "SWORPS=jdocker8", "--install-gh-wrapper", wrap_dir)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        installed_wrapper = wrap_dir / "gh"
        sworps_repo = self.repo("sworps-h", "https://github.com/SWORPS/sworps-mono.git")

        # 1. Fail-closed re-entry circuit breaker: GROUNDWORK_GH_WRAPPER_SEEN=1
        # exits 127 with ZERO child spawns for both gh-owner-wrapper.sh and
        # owner-credential-helper.sh (gh-path stdout empty; get emits quit=1).
        spy_bin = self.t / "spy-bin"
        spy_bin.mkdir()
        (spy_bin / "bash").symlink_to(shutil.which("bash"))
        spy_log = self.t / "spy-spawns.log"
        for tool in ("git", "dd", "tr", "gh", "mise", "ssh", "dirname"):
            p = spy_bin / tool
            p.write_text(f'#!/bin/sh\necho "{tool}" >> "{spy_log}"\nexit 99\n')
            p.chmod(0o755)
        breaker_env = dict(self.env, PATH=str(spy_bin), GROUNDWORK_GH_WRAPPER_SEEN="1")
        for cmd, stdin_val, expected_out in (
            ([installed_wrapper, "pr", "list"], None, ""),
            ([HELPER, "gh-path"], None, ""),
            ([HELPER, "get"], "protocol=https\nhost=github.com\npath=SWORPS/sworps-mono.git\n\n", "quit=1\n"),
        ):
            res = self.run_(*cmd, cwd=sworps_repo, env=breaker_env, input=stdin_val)
            self.assertEqual(res.returncode, 127, (cmd, res.stdout, res.stderr))
            self.assertEqual(res.stdout, expected_out, (cmd, res.stdout))
            self.assertFalse(spy_log.exists(), f"breaker spawned child for {cmd}: {spy_log}")

        # Depth limit and malformed depth also fail closed with 127 and zero child spawns.
        # Wrapper allows 0..4 (execing real gh at 1..5); helper allows 0..5 so a git
        # HTTPS lookup inside the 5th nested gh still works, and rejects 6+ / malformed.
        for bad_depth in ("5", "99", "abc", "08"):
            depth_env = dict(self.env, PATH=str(spy_bin), GROUNDWORK_GH_WRAPPER_DEPTH=bad_depth)
            res = self.run_(installed_wrapper, "pr", "list", cwd=sworps_repo, env=depth_env)
            self.assertEqual(res.returncode, 127, ("wrapper", bad_depth, res.stderr))
            self.assertFalse(spy_log.exists(), f"depth guard spawned child for wrapper/{bad_depth}")
        for bad_depth in ("6", "99", "abc", "08"):
            depth_env = dict(self.env, PATH=str(spy_bin), GROUNDWORK_GH_WRAPPER_DEPTH=bad_depth)
            res_p = self.run_(HELPER, "gh-path", cwd=sworps_repo, env=depth_env)
            self.assertEqual((res_p.returncode, res_p.stdout), (127, ""), ("gh-path", bad_depth))
            res_g = self.run_(HELPER, "get", cwd=sworps_repo, env=depth_env,
                              input="protocol=https\nhost=github.com\npath=SWORPS/sworps-mono.git\n\n")
            self.assertEqual((res_g.returncode, res_g.stdout), (127, "quit=1\n"), ("get", bad_depth))
            self.assertFalse(spy_log.exists(), f"depth guard spawned child for helper/{bad_depth}")

        # Real `git credential fill` stops (rc 128, "told us to quit", no token leaked)
        # under SEEN=1 and depth overflow (6 / malformed), and succeeds at depth 5.
        for label, extra in (
            ("seen=1", {"GROUNDWORK_GH_WRAPPER_SEEN": "1"}),
            ("depth=6", {"GROUNDWORK_GH_WRAPPER_DEPTH": "6"}),
            ("depth=abc", {"GROUNDWORK_GH_WRAPPER_DEPTH": "abc"}),
        ):
            r_fill = self.git("credential", "fill", env=dict(self.env, **extra),
                              input="protocol=https\nhost=github.com\npath=SWORPS/sworps-mono.git\n\n")
            self.assertEqual(r_fill.returncode, 128, (label, r_fill.stdout, r_fill.stderr))
            self.assertIn("told us to quit", r_fill.stderr, label)
            self.assertNotIn("tok-", r_fill.stdout + r_fill.stderr, label)
        r_fill_d5 = self.git("credential", "fill", env=dict(self.env, GROUNDWORK_GH_WRAPPER_DEPTH="5"),
                             input="protocol=https\nhost=github.com\npath=SWORPS/sworps-mono.git\n\n")
        self.assertEqual(r_fill_d5.returncode, 0, r_fill_d5.stderr)
        self.assertIn("password=tok-jdocker8\n", r_fill_d5.stdout)

        # 2. Reject relative and empty PATH entries (., ::, relative/bin) and
        # relative GROUNDWORK_GH / groundwork.ghPath so ./gh is never executed.
        no_trusted_env = dict(self.env, GROUNDWORK_GH_TRUSTED_PATHS="")
        rel_cwd = self.t / "rel-cwd"
        rel_cwd.mkdir()
        rel_hit = self.t / "rel-gh-hit.log"
        for rel_path in (rel_cwd / "gh", rel_cwd / "relbin" / "gh"):
            rel_path.parent.mkdir(parents=True, exist_ok=True)
            rel_path.write_text(f'#!/bin/sh\necho "{rel_path}" >> "{rel_hit}"\nexit 0\n')
            rel_path.chmod(0o755)

        # No valid absolute gh on PATH: only relative and empty entries.
        # Keep system utilities (git/dd/tr) via a clean dir containing symlinks.
        sys_no_gh = self.t / "sys-no-gh"
        sys_no_gh.mkdir()
        for tool in ("git", "dd", "tr", "env", "sh", "bash"):
            found = shutil.which(tool)
            if found:
                (sys_no_gh / tool).symlink_to(found)
        rel_only_env = dict(no_trusted_env, PATH=f".:relbin:::{sys_no_gh}:")
        r_w_rel = self.run_(installed_wrapper, "status", cwd=rel_cwd, env=rel_only_env)
        self.assertEqual(r_w_rel.returncode, 127, r_w_rel.stderr)
        r_h_rel = self.run_(HELPER, "gh-path", cwd=rel_cwd, env=rel_only_env)
        self.assertNotEqual(r_h_rel.returncode, 0)
        self.assertFalse(rel_hit.exists(), "./gh or relbin/gh was executed from relative PATH")

        # Relative entries ahead of valid absolute gh are skipped in favor of absolute gh.
        rel_mixed_env = dict(no_trusted_env, PATH=f".:relbin::{wrap_dir}:{self.t / 'bin'}:{sys_no_gh}:")
        r_h_mix = self.run_(HELPER, "gh-path", cwd=rel_cwd, env=rel_mixed_env)
        self.assertEqual(r_h_mix.returncode, 0, r_h_mix.stderr)
        self.assertEqual(r_h_mix.stdout.strip(), str(self.gh))
        res, rec = self._run_wrapper(installed_wrapper, "pr", "list", cwd=rel_cwd, env=rel_mixed_env)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertFalse(rel_hit.exists(), "./gh or relbin/gh was executed when mixed in PATH")

        # Relative GROUNDWORK_GH and groundwork.ghPath are rejected.
        for bad_rel in ("./gh", "relbin/gh", "gh"):
            r_env_bad = self.run_(HELPER, "gh-path", cwd=rel_cwd,
                                  env=dict(rel_only_env, GROUNDWORK_GH=bad_rel))
            self.assertNotEqual(r_env_bad.returncode, 0, bad_rel)
            r_w_bad = self.run_(installed_wrapper, "status", cwd=rel_cwd,
                                env=dict(rel_only_env, GROUNDWORK_GH=bad_rel))
            self.assertEqual(r_w_bad.returncode, 127, bad_rel)
        self.git("config", "--global", "groundwork.ghPath", "./gh")
        r_cfg_bad = self.run_(HELPER, "gh-path", cwd=rel_cwd, env=rel_only_env)
        self.assertNotEqual(r_cfg_bad.returncode, 0)
        r_w_cfg_bad = self.run_(installed_wrapper, "status", cwd=rel_cwd, env=rel_only_env)
        self.assertEqual(r_w_cfg_bad.returncode, 127)
        self.git("config", "--global", "--unset", "groundwork.ghPath")
        self.assertFalse(rel_hit.exists(), "relative GROUNDWORK_GH or groundwork.ghPath was executed")

        # 3. Trusted system gh chosen before scanning PATH.
        trusted_dir = self.t / "trusted-sys"
        trusted_dir.mkdir()
        trusted_gh = trusted_dir / "gh"
        trusted_hit = self.t / "trusted-hit.log"
        trusted_gh.write_text(f'#!/bin/sh\necho trusted >> "{trusted_hit}"\nexec "{self.gh}" "$@"\n')
        trusted_gh.chmod(0o755)
        path_gh_dir = self.t / "path-later-bin"
        path_gh_dir.mkdir()
        path_gh = path_gh_dir / "gh"
        path_gh_hit = self.t / "path-gh-hit.log"
        path_gh.write_text(f'#!/bin/sh\necho path >> "{path_gh_hit}"\nexit 0\n')
        path_gh.chmod(0o755)

        trusted_env = dict(
            no_trusted_env,
            PATH=f"{wrap_dir}:{path_gh_dir}:{self.t / 'bin'}:{sys_no_gh}",
            GROUNDWORK_GH_TRUSTED_PATHS=f"rel/ignored:{trusted_gh}",
        )
        r_h_tr = self.run_(HELPER, "gh-path", env=trusted_env)
        self.assertEqual(r_h_tr.returncode, 0, r_h_tr.stderr)
        self.assertEqual(r_h_tr.stdout.strip(), str(trusted_gh))
        res, rec = self._run_wrapper(installed_wrapper, "pr", "list", cwd=sworps_repo, env=trusted_env)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(rec["GH_TOKEN_VAL"], "tok-jdocker8")
        self.assertTrue(trusted_hit.exists())
        self.assertFalse(path_gh_hit.exists(), "PATH gh ran ahead of trusted system gh")

        # On hosts where one of the 4 real trusted system paths exists, verify the
        # default (GROUNDWORK_GH_TRUSTED_PATHS unset) picks it ahead of PATH.
        real_trusted = next(
            (p for p in ("/opt/homebrew/bin/gh", "/home/linuxbrew/.linuxbrew/bin/gh",
                         "/usr/local/bin/gh", "/usr/bin/gh")
             if os.path.isfile(p) and os.access(p, os.X_OK)),
            None,
        )
        if real_trusted is not None:
            unset_trusted_env = {k: v for k, v in self.env.items() if k != "GROUNDWORK_GH_TRUSTED_PATHS"}
            r_h_default = self.run_(HELPER, "gh-path", env=unset_trusted_env)
            self.assertEqual(r_h_default.returncode, 0, r_h_default.stderr)
            self.assertEqual(r_h_default.stdout.strip(), real_trusted)

        # 4. PATH scanned only AFTER dirname "$self": earlier shim on PATH is never
        # invoked; simulated ping-pong with earlier shim terminates immediately.
        earlier_dir = self.t / "earlier-shim"
        earlier_dir.mkdir()
        earlier_log = self.t / "earlier-shim.log"
        earlier_shim = earlier_dir / "gh"
        earlier_shim.write_text(
            f'#!/bin/sh\n'
            f'echo call >> "{earlier_log}"\n'
            f'exec "{installed_wrapper}" "$@"\n'
        )
        earlier_shim.chmod(0o755)
        fwd_env = dict(no_trusted_env, PATH=f"{earlier_dir}:{wrap_dir}:{self.t / 'bin'}:{sys_no_gh}")

        # Direct wrapper call: earlier shim is NEVER called (0 invocations).
        res, rec = self._run_wrapper(installed_wrapper, "pr", "list", cwd=sworps_repo, env=fwd_env)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(rec["GH_TOKEN_VAL"], "tok-jdocker8")
        self.assertFalse(earlier_log.exists(), "earlier shim on PATH was invoked by wrapper")

        # owner-credential-helper.sh gh-path also skips the earlier shim ahead of wrap_dir.
        r_h_fwd = self.run_(HELPER, "gh-path", env=fwd_env)
        self.assertEqual(r_h_fwd.returncode, 0, r_h_fwd.stderr)
        self.assertEqual(r_h_fwd.stdout.strip(), str(self.gh))

        # Off-PATH wrapper invocation (neither self_dir nor any Groundwork wrapper on PATH)
        # fails closed with 127 instead of scanning PATH from the front into earlier_shim.
        off_path_env = dict(no_trusted_env, PATH=f"{earlier_dir}:{self.t / 'bin'}:{sys_no_gh}")
        r_off = self.run_(WRAPPER, "status", cwd=sworps_repo, env=off_path_env)
        self.assertEqual(r_off.returncode, 127, r_off.stderr)
        self.assertFalse(earlier_log.exists(), "off-PATH wrapper scanned PATH from the front into earlier shim")

        # First-run `setup-github-https.sh --install-gh-wrapper` before wrapper_dir/gh exists
        # anchors past wrapper_dir so it records real gh, never an earlier shim on PATH.
        fresh_wrap_dir = self.t / "fresh-wrap-bin"
        first_run_env = dict(no_trusted_env, PATH=f"{earlier_dir}:{fresh_wrap_dir}:{self.t / 'bin'}:{self.host_path}")
        r_first = self.run_(SETUP, "--map", "jasondockery=jasondockery",
                            "--map", "SWORPS=jdocker8", "--install-gh-wrapper", fresh_wrap_dir,
                            env=first_run_env)
        self.assertEqual(r_first.returncode, 0, r_first.stdout + r_first.stderr)
        self.assertEqual(
            self.git("config", "--file", self.owned, "--get-all", KEY).stdout.splitlines(),
            ["", str(self.installed), f"!{self.gh} auth git-credential"],
        )
        self.assertFalse(earlier_log.exists(), "first-run setup invoked or recorded earlier shim")

        # Ping-pong simulation: caller invokes earlier shim -> shim calls wrapper ->
        # wrapper scans only AFTER wrap_dir -> invokes self.gh -> terminates in 1 hop.
        res, rec = self._run_wrapper(earlier_shim, "pr", "list", cwd=sworps_repo, env=fwd_env)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(rec["GH_TOKEN_VAL"], "tok-jdocker8")
        self.assertEqual(len(earlier_log.read_text().splitlines()), 1, "earlier shim looped")

        # When no real gh exists AFTER wrap_dir, wrapper exits 127 without calling earlier shim.
        earlier_log.unlink()
        no_after_env = dict(no_trusted_env, PATH=f"{earlier_dir}:{wrap_dir}:{sys_no_gh}")
        r_no_after = self.run_(installed_wrapper, "status", cwd=sworps_repo, env=no_after_env)
        self.assertEqual(r_no_after.returncode, 127, r_no_after.stderr)
        self.assertFalse(earlier_log.exists(), "wrapper fell back to earlier shim when no later gh existed")

        # Pathological ping-pong shim via GROUNDWORK_GH:
        # (a) On a mapped-owner command (`gh pr list`), the `auth token` probe sets
        #     GROUNDWORK_GH_WRAPPER_SEEN=1 and propagates exit 127 immediately (1 hop, no bounce).
        # (b) On a pass-through command (`gh status`), the depth guard bounds it to <=5 hops.
        evil_after = self.t / "evil-after-gh"
        evil_after_log = self.t / "evil-after.log"
        evil_after.write_text(
            f'#!/bin/sh\n'
            f'echo hop >> "{evil_after_log}"\n'
            f'exec "{installed_wrapper}" "$@"\n'
        )
        evil_after.chmod(0o755)
        r_mapped_loop = self.run_(installed_wrapper, "pr", "list", cwd=sworps_repo,
                                  env=dict(fwd_env, GROUNDWORK_GH=str(evil_after)))
        self.assertEqual(r_mapped_loop.returncode, 127, r_mapped_loop.stderr)
        self.assertEqual(len(evil_after_log.read_text().splitlines()), 1,
                         "mapped-owner auth token probe did not fail fast on exit 127")
        evil_after_log.unlink()
        r_loop = self.run_(installed_wrapper, "status", cwd=sworps_repo,
                           env=dict(fwd_env, GROUNDWORK_GH=str(evil_after)))
        self.assertEqual(r_loop.returncode, 127, r_loop.stderr)
        self.assertLessEqual(len(evil_after_log.read_text().splitlines()), 5)

        # 5. Legitimate nested gh use AND git credential lookups still work!
        nested_dir = self.t / "nested-gh-bin"
        nested_dir.mkdir()
        nested_gh = nested_dir / "gh"
        nested_cred_out = self.t / "nested-cred.txt"
        nested_gh.write_text(
            f'#!/bin/sh\n'
            f'if [ "$1" = "nested-test" ]; then\n'
            f'  # 1) Legitimate nested gh call (different owner, clearing outer GH_TOKEN)\n'
            f'  env -u GH_TOKEN "{installed_wrapper}" pr list -R jasondockery/groundwork-core || exit 11\n'
            f'  # 2) Legitimate git credential lookup (invokes owner-credential-helper.sh get)\n'
            f'  printf "protocol=https\\nhost=github.com\\npath=SWORPS/sworps-mono.git\\n\\n" \\\n'
            f'    | git credential fill > "{nested_cred_out}" || exit 12\n'
            f'  exit 0\n'
            f'fi\n'
            f'exec "{self.gh}" "$@"\n'
        )
        nested_gh.chmod(0o755)
        nested_env = dict(no_trusted_env, PATH=f"{wrap_dir}:{nested_dir}:{self.host_path}")
        res, rec = self._run_wrapper(installed_wrapper, "nested-test", cwd=sworps_repo, env=nested_env)
        self.assertEqual(res.returncode, 0, res.stderr)
        # The nested gh call routed to jasondockery!
        self.assertEqual((rec["GH_TOKEN_SET"], rec["GH_TOKEN_VAL"]), ("1", "tok-jasondockery"))
        # The git credential lookup inside gh succeeded and returned jdocker8!
        cred_map = dict(line.split("=", 1) for line in nested_cred_out.read_text().splitlines())
        self.assertEqual((cred_map["username"], cred_map["password"]), ("jdocker8", "tok-jdocker8"))

    # `[ghaccount] default = <account>`: unmapped owners and ownerless gh
    # commands use the default account instead of gh's active one, explicit
    # owner maps still win, and an unresolvable account fails closed.
    # gh's active account (first in FAKE_GH_ACCOUNTS) is work-user throughout,
    # so any pass-through would visibly run as work-user.
    def map_(self, default=None):
        self.env["FAKE_GH_ACCOUNTS"] = "work-user personal-user"
        self.wrap_dir = self.t / "wrap-bin"
        self.wrap_env = dict(self.env, PATH=f"{self.wrap_dir}:{self.env['PATH']}")
        self.oss = self.repo("oss", "https://github.com/oss-org/project.git")
        self.work = self.repo("work", "https://github.com/work-org/app.git")
        args = ["--map", "personal-user=personal-user", "--map", "work-org=work-user",
                "--install-gh-wrapper", self.wrap_dir]
        if default:
            args += ["--map", f"default={default}"]
        r = self.run_(SETUP, *args, env=self.wrap_env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def wgh(self, *args, cwd=None, accounts=None, **extra):
        env = dict(self.wrap_env, **extra)
        if accounts is not None:
            env["FAKE_GH_ACCOUNTS"] = accounts
        res, rec = self._run_wrapper("gh", *args, cwd=cwd or self.oss, env=env)
        self.assertNotIn("tok-", res.stdout + res.stderr)
        return res, rec

    def assert_token(self, args, token, **kw):
        res, rec = self.wgh(*args, **kw)
        self.assertEqual(res.returncode, 0, (args, res.stderr))
        self.assertEqual((rec.get("GH_TOKEN_SET"), rec.get("GH_TOKEN_VAL")), ("1", token), args)

    def assert_passthrough(self, args, **kw):
        res, rec = self.wgh(*args, **kw)
        self.assertEqual(res.returncode, 0, (args, res.stderr))
        self.assertEqual(rec.get("GH_TOKEN_SET"), "", args)
        return rec

    def assert_refused(self, args, needle, **kw):
        res, rec = self.wgh(*args, **kw)
        self.assertEqual(res.returncode, 4, (args, res.stderr))
        self.assertEqual(rec, {}, f"real gh ran for {args}")  # fails before exec
        self.assertIn(needle, res.stderr, args)

    def fill_env(self, path, accounts=None, probe=None):
        env = dict(self.env)
        if accounts is not None:
            env["FAKE_GH_ACCOUNTS"] = accounts
        if probe:
            env["GROUNDWORK_CREDENTIAL_PROBE"] = probe
        return self.git("credential", "fill", env=env,
                        input=f"protocol=https\nhost=github.com\npath={path}\n\n")

    def test_explicit_owner_map_overrides_default(self):
        self.map_(default="personal-user")
        for args in (["pr", "list", "-R", "work-org/app"], ["repo", "view", "Work-Org/app"],
                     ["api", "repos/work-org/app/pulls"],
                     ["pr", "view", "https://github.com/work-org/app/pull/1"]):
            self.assert_token(args, "tok-work-user")
        self.assert_token(["pr", "list"], "tok-work-user", cwd=self.work)
        got = dict(l.split("=", 1) for l in self.fill_env("work-org/app.git").stdout.splitlines())
        self.assertEqual((got["username"], got["password"]), ("work-user", "tok-work-user"))

    def test_explicit_owner_missing_token_fails_closed_despite_default(self):
        self.map_(default="personal-user")
        # work-user is logged out; personal-user (the default) still has a token.
        for args in (["pr", "list", "-R", "work-org/app"], ["api", "repos/work-org/app"]):
            self.assert_refused(args, "ghaccount.work-org maps to gh account work-user, but gh has no token",
                                accounts="personal-user")
        self.assert_refused(["pr", "list"], "gh auth login -h github.com (sign in as work-user)",
                            cwd=self.work, accounts="personal-user")
        r = self.fill_env("work-org/app.git", accounts="personal-user")
        self.assertEqual(r.returncode, 128, r.stdout)
        self.assertIn("owner work-org maps to gh account work-user", r.stderr)
        self.assertNotIn("tok-", r.stdout + r.stderr)

    def test_unmapped_owner_routes_to_default(self):
        self.map_(default="personal-user")
        for args in (["pr", "list", "-R", "oss-org/project"], ["repo", "view", "oss-org/project"],
                     ["repo", "view", "1digit-org/lib"], ["api", "repos/oss-org/project/pulls"],
                     ["issue", "view", "https://github.com/oss-org/project/issues/7"],
                     ["search", "prs", "--owner", "oss-org"]):
            self.assert_token(args, "tok-personal-user", cwd=self.work)
        self.assert_token(["pr", "list"], "tok-personal-user", cwd=self.oss)
        self.assert_token(["pr", "list"], "tok-personal-user", cwd=self.work,
                          GH_REPO="oss-org/project")
        # The reserved key: an owner literally named `default` uses the default account.
        self.assert_token(["repo", "view", "default/repo"], "tok-personal-user")
        # The HTTPS credential helper applies the same default (including probe mode).
        for path in ("oss-org/project.git", "1digit-org/lib.git"):
            got = dict(l.split("=", 1) for l in self.fill_env(path).stdout.splitlines())
            self.assertEqual((got["username"], got["password"]), ("personal-user", "tok-personal-user"), path)
        r = self.run_(self.installed, "get", env=dict(self.env, GROUNDWORK_CREDENTIAL_PROBE="nonce-1"),
                      input="protocol=https\nhost=github.com\npath=oss-org/project\n\n")
        self.assertEqual((r.returncode, r.stdout), (0, "username=personal-user\npassword=nonce-1\n"))
        # Not a GitHub owner at all: still nothing from our helper.
        r = self.run_(self.installed, "get", input="protocol=https\nhost=github.com\npath=a_b/c\n\n")
        self.assertEqual((r.returncode, r.stdout), (0, ""))
        # Setup's nonce probe and the doctor accept the reserved key.
        res = self.check(rc=0)
        self.assertIn("ok: default uses personal-user (outside any repository)", res.stdout)

    def test_ownerless_command_routes_to_default_unless_env_token(self):
        self.map_(default="personal-user")
        for args in (["search", "issues", "fix"], ["status"], ["gist", "list"], ["repo", "list"],
                     ["repo", "create", "new-repo"], ["org", "list"]):
            self.assert_token(args, "tok-personal-user", cwd=self.work)
        # Outside any repository even repo-scoped commands are ownerless.
        self.assert_token(["api", "user"], "tok-personal-user", cwd=self.t)
        self.assert_token(["pr", "list"], "tok-personal-user", cwd=self.t)
        # Caller tokens always win, untouched.
        rec = self.assert_passthrough(["search", "issues", "fix"], GITHUB_TOKEN="caller-tok")
        self.assertEqual(rec["GITHUB_TOKEN_VAL"], "caller-tok")
        res, rec = self.wgh("api", "user", cwd=self.t, GH_TOKEN="caller-tok")
        self.assertEqual(rec["GH_TOKEN_VAL"], "caller-tok")
        # Non-github.com targets and `gh auth` never get a github.com token.
        self.assert_passthrough(["pr", "list", "-R", "ghe.example.com/oss-org/project"])
        self.assert_passthrough(["pr", "view", "https://acme.ghe.com/oss-org/project/pull/1"])
        self.assert_passthrough(["search", "issues", "fix"], GH_HOST="acme.ghe.com")
        self.assert_passthrough(["auth", "status"], FAKE_GH_RECORD_AUTH="1")
        gitlab = self.repo("gitlab", "https://gitlab.com/oss-org/project.git")
        self.assert_passthrough(["pr", "list"], cwd=gitlab)
        # Two GitHub owners in one command: no single account is right.
        self.assert_refused(["pr", "view", "https://github.com/oss-org/a/pull/1",
                             "https://github.com/work-org/b/pull/2"], "more than one GitHub owner")

    def test_default_without_token_fails_closed(self):
        self.map_(default="ghost-user")  # not logged in to gh
        for args, cwd in ((["search", "issues", "fix"], self.work), (["pr", "list"], self.oss),
                          (["pr", "list", "-R", "oss-org/project"], self.work), (["api", "user"], self.t)):
            self.assert_refused(args, "ghaccount.default maps to gh account ghost-user, but gh has no token",
                                cwd=cwd)
        # Explicit maps are unaffected by a broken default.
        self.assert_token(["pr", "list"], "tok-work-user", cwd=self.work)
        r = self.fill_env("oss-org/project.git")
        self.assertEqual(r.returncode, 128, r.stdout)
        self.assertIn("owner oss-org is unmapped and ghaccount.default names gh account ghost-user", r.stderr)
        self.assertNotIn("tok-", r.stdout + r.stderr)
        # A default that is not an account name, or a config git cannot read, fails closed too.
        self.git("config", "--file", self.owned, "ghaccount.default", "-bad")
        self.assert_refused(["search", "issues", "fix"], "ghaccount.default is not a gh account name")
        self.git("config", "--file", self.owned, "ghaccount.default", "personal-user")
        with self.gitconfig.open("a") as f:
            f.write("[broken\n")
        self.assert_refused(["search", "issues", "fix"], "cannot read ghaccount.default")

    def test_unset_default_keeps_legacy_passthrough(self):
        self.map_()
        for args, cwd in ((["pr", "list", "-R", "oss-org/project"], self.work), (["pr", "list"], self.oss),
                          (["search", "issues", "fix"], self.work), (["api", "user"], self.t),
                          (["pr", "view", "https://github.com/oss-org/a/pull/1",
                            "https://github.com/work-org/b/pull/2"], self.oss)):
            self.assert_passthrough(args, cwd=cwd)
        # Legacy: a mapped owner whose account is logged out passes through.
        self.assert_passthrough(["pr", "list"], cwd=self.work, accounts="personal-user")
        self.assert_token(["pr", "list"], "tok-work-user", cwd=self.work)
        # An empty default is the same as unset.
        self.git("config", "--file", self.owned, "ghaccount.default", "")
        self.assert_passthrough(["search", "issues", "fix"])
        got = dict(l.split("=", 1) for l in self.fill_env("oss-org/project.git").stdout.splitlines())
        self.assertEqual(got["password"], "tok-work-user")  # gh's own helper, active account

    def test_strict_owner_flag_invalid_and_mixed_targets(self):
        self.map_(default="personal-user")
        # `@me` (case-insensitive) routes to ghaccount.default when sole target.
        for args in (
            ["search", "prs", "--owner", "@me"],
            ["search", "prs", "--owner=@ME"],
            ["search", "prs", "--owner", "@me,@ME"],
            ["project", "list", "--owner", "@me"],
        ):
            self.assert_token(args, "tok-personal-user", cwd=self.work)

        # Identical comma-separated --owner values resolve cleanly.
        self.assert_token(["search", "prs", "--owner", "oss-org,oss-org"], "tok-personal-user", cwd=self.work)
        self.assert_token(["search", "prs", "--owner=work-org,WORK-ORG"], "tok-work-user", cwd=self.oss)

        # Conflicting --owner values (including @me + explicit owner or comma-separated) fail closed.
        for args in (
            ["search", "prs", "--owner", "@me", "--owner", "work-org"],
            ["search", "prs", "--owner", "@me,work-org"],
            ["search", "prs", "--owner", "oss-org,work-org"],
            ["search", "prs", "--owner=oss-org,work-org"],
        ):
            self.assert_refused(args, "more than one GitHub owner", cwd=self.work)

        # Empty or invalid --owner values and invalid github.com targets fail closed under strict=1.
        for args in (
            ["search", "prs", "--owner", ""],
            ["search", "prs", "--owner="],
            ["search", "prs", "--owner", "oss-org,"],
            ["search", "prs", "--owner", "bad_name"],
            ["search", "prs", "--owner", "oss-org,bad_name"],
            ["pr", "list", "-R", "bad_name/repo"],
            ["pr", "list", "-R", "github.com/bad_name/repo"],
            ["api", "users/bad_name"],
            ["repo", "view", "bad_name/repo"],
        ):
            self.assert_refused(args, "invalid GitHub owner", cwd=self.work)
        self.assert_refused(["pr", "list"], "invalid GitHub owner", cwd=self.work, GH_REPO="bad_name/repo")

        # Mixed foreign-host + github.com explicit targets fail closed under strict=1.
        for args in (
            ["pr", "view", "https://acme.ghe.com/oss-org/a/pull/1", "https://github.com/work-org/b/pull/2"],
            ["pr", "view", "https://github.com/work-org/b/pull/2", "https://acme.ghe.com/oss-org/a/pull/1"],
            ["pr", "view", "https://acme.ghe.com/oss-org/a/pull/1", "--owner", "@me"],
            ["pr", "view", "https://acme.ghe.com/oss-org/a/pull/1", "--owner", "work-org"],
        ):
            self.assert_refused(args, "mix GitHub and non-GitHub hosts", cwd=self.work)

        # Legacy mode (ghaccount.default unset) preserves passthrough for all of these.
        self.git("config", "--file", self.owned, "--unset", "ghaccount.default")
        for args in (
            ["search", "prs", "--owner", "@me"],
            ["search", "prs", "--owner", "@me", "--owner", "work-org"],
            ["search", "prs", "--owner", "oss-org,work-org"],
            ["search", "prs", "--owner", ""],
            ["search", "prs", "--owner="],
            ["pr", "list", "-R", "bad_name/repo"],
            ["api", "users/bad_name"],
            ["pr", "view", "https://acme.ghe.com/oss-org/a/pull/1", "https://github.com/work-org/b/pull/2"],
            ["pr", "view", "https://github.com/work-org/b/pull/2", "https://acme.ghe.com/oss-org/a/pull/1"],
        ):
            self.assert_passthrough(args, cwd=self.work)

    def test_strict_repo_flag_and_github_url_classification(self):
        self.map_(default="personal-user")

        # Whitespace-padded -R and GH_REPO trim ASCII whitespace and route properly.
        self.assert_token(["pr", "list", "-R", " work-org/repo "], "tok-work-user", cwd=self.oss)
        self.assert_token(["pr", "list", "-R", " oss-org/repo "], "tok-personal-user", cwd=self.work)
        self.assert_token(["pr", "list"], "tok-work-user", cwd=self.oss, GH_REPO=" work-org/repo ")
        self.assert_token(["pr", "list", "-R", "github.com:443/work-org/app"], "tok-work-user", cwd=self.oss)

        # Empty GH_REPO="" is treated as unset (falls back to cwd origin or default).
        self.assert_token(["pr", "list"], "tok-work-user", cwd=self.work, GH_REPO="")
        self.assert_token(["search", "prs", "fix"], "tok-personal-user", cwd=self.work, GH_REPO="")

        # Empty or whitespace-only -R and whitespace-only GH_REPO fail closed under strict=1.
        for args in (
            ["pr", "list", "-R", ""],
            ["pr", "list", "--repo="],
            ["pr", "list", "-R="],
            ["pr", "list", "-R", "   "],
            ["pr", "list", "--repo", "   "],
            ["pr", "list", "-R", "oss-org/a b"],
            ["pr", "list", "-R", "foo"],
            ["pr", "list", "-R", "a/b/c/d"],
            ["pr", "list", "-R", "foo/bar/baz"],
            ["search", "prs", "-R", "github.com/oss-org/a,bad_name"],
            ["search", "prs", "-R", "oss-org/a,"],
        ):
            self.assert_refused(args, "invalid GitHub owner", cwd=self.work)
        self.assert_refused(["pr", "list"], "invalid GitHub owner", cwd=self.work, GH_REPO="   ")

        # Comma-separated and repeated -R with matching owners route cleanly.
        self.assert_token(["search", "prs", "-R", "oss-org/a,oss-org/b"], "tok-personal-user", cwd=self.work)
        self.assert_token(["search", "prs", "-R", "work-org/a,WORK-ORG/b"], "tok-work-user", cwd=self.oss)
        self.assert_token(["pr", "list", "-R", "oss-org/a", "-R", "oss-org/b"], "tok-personal-user", cwd=self.work)
        self.assert_token(["search", "prs", "test", "--owner", "work-org", "-R", "work-org/a"],
                          "tok-work-user", cwd=self.oss)

        # Conflicting comma-separated, repeated, or mixed -R + explicit targets fail closed under strict=1.
        for args in (
            ["search", "prs", "-R", "oss-org/a,work-org/b"],
            ["pr", "list", "-R", "oss-org/a", "-R", "work-org/b"],
            ["search", "prs", "test", "--owner", "work-org", "-R", "oss-org/a"],
            ["search", "prs", "test", "--owner", "@me", "-R", "oss-org/a"],
            ["pr", "view", "-R", "oss-org/a", "https://github.com/work-org/b/pull/1"],
        ):
            self.assert_refused(args, "more than one GitHub owner", cwd=self.work)

        # Mixing foreign hosts with github.com targets in -R or positional args fails closed under strict=1.
        for args in (
            ["pr", "list", "-R", "work-org/b", "-R", "ghe.example.com/x/y"],
            ["pr", "view", "-R", "ghe.example.com/x/y", "https://github.com/oss-org/a/pull/1"],
            ["pr", "view", "-R", "oss-org/a", "https://acme.ghe.com/x/y/pull/1"],
        ):
            self.assert_refused(args, "mix GitHub and non-GitHub hosts", cwd=self.work)

        # Purely foreign targets still pass through without a github.com token.
        self.assert_passthrough(["pr", "view", "-R", "ghe.example.com/x/y",
                                 "https://acme.ghe.com/x/y/pull/1"], cwd=self.work)

        # github.com URLs lacking <owner>/<repo> are never treated as foreign; fail closed under strict=1.
        for args in (
            ["pr", "view", "https://github.com/oss-org"],
            ["pr", "view", "https://github.com/"],
            ["pr", "view", "https://github.com/oss-org/"],
            ["pr", "view", "https://github.com:443/oss-org"],
            ["pr", "view", "git@github.com:oss-org"],
            ["api", "https://api.github.com/repos/bad_name/r"],
            ["api", "https://github.com/oss-org"],
        ):
            self.assert_refused(args, "invalid GitHub owner", cwd=self.work)

        # api.github.com URLs (with or without :443 or path) route properly and never pass through as foreign.
        for args in (
            ["api", "https://api.github.com"],
            ["api", "https://api.github.com/"],
            ["api", "https://api.github.com/user"],
            ["api", "https://api.github.com:443/rate_limit"],
        ):
            self.assert_token(args, "tok-personal-user", cwd=self.work)
        for args in (
            ["api", "https://api.github.com:443/repos/work-org/r"],
            ["api", "https://api.github.com/orgs/work-org/repos"],
            ["api", "https://api.github.com/users/work-org"],
        ):
            self.assert_token(args, "tok-work-user", cwd=self.oss)
        self.assert_token(["api", "https://api.github.com/repos/{owner}/{repo}/pulls"],
                          "tok-work-user", cwd=self.work)

        # Legacy mode (ghaccount.default unset) preserves passthrough for empty/invalid/conflicting -R
        # and malformed github.com / ownerless api.github.com URLs.
        self.git("config", "--file", self.owned, "--unset", "ghaccount.default")
        for args in (
            ["pr", "list", "-R", ""],
            ["pr", "list", "--repo="],
            ["search", "prs", "-R", "oss-org/a,work-org/b"],
            ["search", "prs", "-R", "github.com/oss-org/a,bad_name"],
            ["pr", "list", "-R", "oss-org/a", "-R", "work-org/b"],
            ["pr", "list", "-R", "work-org/b", "-R", "ghe.example.com/x/y"],
            ["pr", "view", "https://github.com/oss-org"],
            ["pr", "view", "https://github.com/"],
            ["api", "https://api.github.com"],
            ["api", "https://api.github.com:443/rate_limit"],
        ):
            self.assert_passthrough(args, cwd=self.work)

    def test_helper_redacts_invalid_account_value_on_stderr(self):
        self.map_(default="personal-user")
        secret_pat = "ghp_secret123"
        # Invalid account in ghaccount.default must fail closed and never echo the raw value.
        self.git("config", "--file", self.owned, "ghaccount.default", secret_pat)
        r = self.run_(self.installed, "get",
                      input="protocol=https\nhost=github.com\npath=oss-org/project.git\n\n")
        self.assertEqual((r.returncode, r.stdout), (0, "quit=1\n"))
        self.assertIn("ghaccount.default is not a gh account name", r.stderr)
        self.assertIn("git config --global ghaccount.default <account>", r.stderr)
        self.assertNotIn(secret_pat, r.stdout + r.stderr)

        # Same for an explicit ghaccount.<owner> mapping.
        self.git("config", "--file", self.owned, "ghaccount.work-org", secret_pat)
        r = self.run_(self.installed, "get",
                      input="protocol=https\nhost=github.com\npath=work-org/app.git\n\n")
        self.assertEqual((r.returncode, r.stdout), (0, "quit=1\n"))
        self.assertIn("ghaccount.work-org is not a gh account name", r.stderr)
        self.assertIn("git config --global ghaccount.work-org <account>", r.stderr)
        self.assertNotIn(secret_pat, r.stdout + r.stderr)

    def test_url_query_fragment_subdomains_foreign_api_and_port_without_repo(self):
        self.map_(default="personal-user")
        gitlab = self.repo("gitlab-api", "https://gitlab.com/corp/proj.git")
        local_origin = self.repo("local-origin-api", "/var/tmp/local-bare.git")

        # 1. Strip #fragment and ?query BEFORE splitting host/path in classify_url.
        for args in (
            ["api", "https://api.github.com?q=a/b"],
            ["api", "https://api.github.com#a/b"],
            ["api", "https://api.github.com:443?q=a/b#c/d"],
            ["api", "https://user@api.github.com?x=a@b:1/2"],
        ):
            self.assert_token(args, "tok-personal-user", cwd=self.work)
        for args in (
            ["pr", "view", "https://github.com?x=a/b"],
            ["pr", "view", "https://github.com#x/y"],
            ["pr", "view", "https://www.github.com?x=a/b"],
            ["pr", "list", "-R", "https://github.com?x=a/b"],
            ["pr", "list", "-R", "https://github.com#x/y"],
        ):
            self.assert_refused(args, "invalid GitHub owner", cwd=self.work)

        # 2. Recognize ALL *.github.com hosts (go-gh auth.NormalizeHostname parity).
        # www.github.com and github.com:443 in -R / GH_REPO / URLs:
        for args, tok in (
            (["pr", "list", "-R", "www.github.com/work-org/app"], "tok-work-user"),
            (["pr", "list", "-R", "www.github.com:443/work-org/app"], "tok-work-user"),
            (["pr", "list", "-R", "www.github.com/oss-org/proj"], "tok-personal-user"),
            (["pr", "view", "https://www.github.com/work-org/app/pull/1"], "tok-work-user"),
            (["pr", "view", "https://www.github.com:443/oss-org/proj/pull/1"], "tok-personal-user"),
            (["repo", "view", "www.github.com/work-org/app"], "tok-work-user"),
        ):
            self.assert_token(args, tok, cwd=self.oss)
        self.assert_token(["pr", "list"], "tok-work-user", cwd=self.oss,
                          GH_REPO="www.github.com/work-org/app")
        for args in (
            ["pr", "view", "https://www.github.com/oss-org"],
            ["pr", "list", "-R", "www.github.com/bad_name/proj"],
            ["pr", "list", "-R", "www.github.com:8443/work-org/app"],
        ):
            self.assert_refused(args, "invalid GitHub owner", cwd=self.work)

        # uploads.github.com URLs: /repos/<owner>/<repo>... extracts owner; other paths fail closed.
        self.assert_token(["api", "https://uploads.github.com/repos/work-org/app/releases/1/assets"],
                          "tok-work-user", cwd=self.oss)
        self.assert_token(["api", "https://uploads.github.com:443/repos/oss-org/proj/releases/1/assets"],
                          "tok-personal-user", cwd=self.work)
        self.assert_token(["api", "https://uploads.github.com/repos/{owner}/{repo}/releases/1/assets"],
                          "tok-work-user", cwd=self.work)
        for args in (
            ["api", "https://uploads.github.com/repos/work-org"],
            ["api", "https://uploads.github.com/repos/work-org/"],
            ["api", "https://uploads.github.com/repos/bad_name/app"],
            ["api", "https://uploads.github.com/user"],
            ["api", "https://uploads.github.com/"],
            ["api", "https://uploads.github.com/orgs/work-org"],
            ["api", "https://uploads.github.com/users/work-org"],
        ):
            self.assert_refused(args, "invalid GitHub owner", cwd=self.work)

        # Other *.github.com URLs and -R items fail closed under strict=1 (never foreign).
        for args in (
            ["pr", "view", "https://gist.github.com/oss-org/12345"],
            ["pr", "view", "https://codeload.github.com/oss-org/proj/zip/main"],
            ["pr", "list", "-R", "gist.github.com/oss-org/proj"],
            ["pr", "list", "-R", "codeload.github.com/oss-org/proj"],
            ["pr", "list", "-R", "api.github.com/oss-org/proj"],
            ["pr", "list", "-R", "uploads.github.com/oss-org/proj"],
            ["pr", "list", "-R", "https://gist.github.com/oss-org/12345"],
        ):
            self.assert_refused(args, "invalid GitHub owner", cwd=self.work)

        # --hostname / GH_HOST for api.github.com and other *.github.com hosts:
        self.assert_token(["api", "--hostname", "api.github.com", "/repos/work-org/app"],
                          "tok-work-user", cwd=self.oss)
        self.assert_token(["api", "--hostname", "API.GITHUB.COM:443", "/user"],
                          "tok-personal-user", cwd=self.t)
        self.assert_token(["pr", "list", "-R", "oss-org/proj"],
                          "tok-personal-user", cwd=self.work, GH_HOST="api.github.com")
        self.assert_token(["pr", "list"], "tok-work-user", cwd=self.work, GH_HOST="github.com:443")
        # Unambiguous explicit owners on uploads.github.com and www.github.com:
        self.assert_token(["api", "--hostname", "uploads.github.com", "repos/work-org/app/releases/1/assets"],
                          "tok-work-user", cwd=self.oss)
        self.assert_token(["api", "repos/oss-org/proj/releases/1/assets"],
                          "tok-personal-user", cwd=self.work, GH_HOST="uploads.github.com")
        self.assert_token(["pr", "list", "--hostname", "www.github.com", "-R", "work-org/app"],
                          "tok-work-user", cwd=self.oss)
        self.assert_token(["repo", "view", "oss-org/proj"],
                          "tok-personal-user", cwd=self.work, GH_HOST="www.github.com")
        # Ambiguous/unsupported *.github.com in --hostname / GH_HOST fail closed under strict=1:
        for args, extra in (
            (["api", "--hostname", "uploads.github.com", "/user"], {}),
            (["api", "--hostname", "uploads.github.com", "/orgs/work-org"], {}),
            (["api", "--hostname", "uploads.github.com", "repos/work-org"], {}),
            (["pr", "list", "--hostname", "uploads.github.com", "-R", "work-org/app"], {}),
            (["pr", "list", "--hostname", "www.github.com"], {}),
            (["search", "prs", "fix"], {"GH_HOST": "www.github.com"}),
            (["search", "prs", "--owner", "@me"], {"GH_HOST": "www.github.com"}),
            (["gist", "list"], {"GH_HOST": "gist.github.com"}),
            (["api", "--hostname", "gist.github.com", "/gists"], {}),
            (["pr", "list"], {"GH_HOST": "codeload.github.com"}),
            (["pr", "list"], {"GH_HOST": "github.com:8443"}),
        ):
            res, rec = self.wgh(*args, cwd=self.work, **extra)
            self.assertEqual(res.returncode, 4, (args, extra, res.stderr))
            self.assertEqual(rec, {}, f"real gh ran for {args} {extra}")

        # 3. Relative `gh api` endpoints inside a repo with foreign or invalid origin.
        for repo_dir in (gitlab, local_origin):
            for args in (
                ["api", "user"],
                ["api", "/rate_limit"],
                ["api", "graphql", "-f", "query={ viewer { login } }"],
            ):
                self.assert_token(args, "tok-personal-user", cwd=repo_dir)
            for args in (
                ["api", "repos/{owner}/{repo}/pulls"],
                ["api", "repos/:owner/:repo/issues"],
                ["api", "https://api.github.com/repos/{owner}/{repo}/pulls"],
            ):
                res, rec = self.wgh(*args, cwd=repo_dir)
                self.assertEqual(res.returncode, 4, (repo_dir, args, res.stderr))
                self.assertEqual(rec, {}, f"real gh ran for {repo_dir} {args}")
        # Explicit foreign host on `gh api` still passes through inside gitlab repo.
        self.assert_passthrough(["api", "--hostname", "acme.ghe.com", "user"], cwd=gitlab)
        self.assert_passthrough(["api", "user"], cwd=gitlab, GH_HOST="acme.ghe.com")
        self.assert_passthrough(["api", "https://acme.ghe.com/api/v3/user"], cwd=gitlab)
        self.assert_passthrough(["pr", "list"], cwd=gitlab)

        # 4. github.com:<port>/<owner> without /<repo> must not parse <port> as owner.
        for args in (
            ["pr", "list", "-R", "github.com:443/oss-org"],
            ["pr", "view", "github.com:443/oss-org"],
            ["pr", "list", "-R", "www.github.com:443/oss-org"],
            ["pr", "view", "www.github.com:443/oss-org"],
        ):
            self.assert_refused(args, "invalid GitHub owner", cwd=self.work)
        # Valid leading-digit owner in SCP URL still routes cleanly.
        self.assert_token(["pr", "list", "-R", "git@github.com:1password/op.git"],
                          "tok-personal-user", cwd=self.work)

        # Legacy mode (strict=0, ghaccount.default unset): all of the above pass through cleanly.
        self.git("config", "--file", self.owned, "--unset", "ghaccount.default")
        for args, cwd, extra in (
            (["api", "https://api.github.com?q=a/b"], self.work, {}),
            (["api", "https://api.github.com#a/b"], self.work, {}),
            (["pr", "view", "https://github.com?x=a/b"], self.work, {}),
            (["pr", "list", "-R", "https://github.com?x=a/b"], self.work, {}),
            (["pr", "view", "https://www.github.com/oss-org"], self.work, {}),
            (["api", "https://uploads.github.com/user"], self.work, {}),
            (["pr", "view", "https://gist.github.com/oss-org/12345"], self.work, {}),
            (["pr", "list", "-R", "gist.github.com/oss-org/proj"], self.work, {}),
            (["pr", "list", "--hostname", "www.github.com"], self.work, {}),
            (["api", "--hostname", "uploads.github.com", "/user"], self.work, {}),
            (["gist", "list"], self.work, {"GH_HOST": "gist.github.com"}),
            (["api", "user"], gitlab, {}),
            (["api", "/rate_limit"], gitlab, {}),
            (["api", "graphql"], gitlab, {}),
            (["api", "repos/{owner}/{repo}/pulls"], gitlab, {}),
            (["api", "user"], local_origin, {}),
            (["api", "repos/{owner}/{repo}/pulls"], local_origin, {}),
            (["pr", "list", "-R", "github.com:443/oss-org"], self.work, {}),
            (["pr", "view", "github.com:443/oss-org"], self.work, {}),
        ):
            self.assert_passthrough(args, cwd=cwd, **extra)

    def test_host_validation_ssh_github_and_scp_numeric_owner(self):
        self.map_(default="personal-user")

        # 1. Reject @, /, and malformed characters in GH_HOST, --hostname, and -R HOST/OWNER/REPO.
        for bad_host in (
            "evil.com/@api.github.com",
            "evil.com:443/@api.github.com",
            "evil.com/@API.GITHUB.COM",
            "user@github.com",
            "github.com:",
        ):
            self.assert_refused(["api", "/user"], "invalid host in GH_HOST/--hostname",
                                cwd=self.work, GH_HOST=bad_host)
            self.assert_refused(["api", "--hostname", bad_host, "/user"],
                                "invalid host in GH_HOST/--hostname", cwd=self.work)
            self.assert_refused(["pr", "list", f"--hostname={bad_host}"],
                                "invalid host in GH_HOST/--hostname", cwd=self.work)

        # Malformed non-GitHub hosts fail closed under strict=1.
        for bad_other in ("evil.com/path", "bad host", "evil.com:abc"):
            self.assert_refused(["pr", "list"], "invalid host in GH_HOST/--hostname",
                                cwd=self.work, GH_HOST=bad_other)

        # -R / GH_REPO / positional HOST/OWNER/REPO with @ in HOST fails closed under strict=1.
        for args in (
            ["pr", "list", "-R", "user@github.com/work-org/app"],
            ["repo", "view", "user@github.com/work-org/app"],
            ["pr", "list", "-R", "github.com:/work-org/app"],
        ):
            self.assert_refused(args, "invalid GitHub owner", cwd=self.work)
        self.assert_refused(["pr", "list"], "invalid GitHub owner",
                            cwd=self.work, GH_REPO="user@github.com/work-org/app")

        # 2. Direct ssh.github.com and ssh -G *.github.com alias resolution.
        ssh_gh_scp = self.repo("ssh-gh-scp", "git@ssh.github.com:work-org/app.git")
        ssh_gh_443 = self.repo("ssh-gh-443", "ssh://git@ssh.github.com:443/work-org/app.git")
        ssh_gh_22 = self.repo("ssh-gh-22", "git+ssh://git@ssh.github.com:22/oss-org/proj.git")
        ssh_gh_def = self.repo("ssh-gh-def", "ssh://git@ssh.github.com/work-org/app.git")
        for repo_dir, tok in (
            (ssh_gh_scp, "tok-work-user"),
            (ssh_gh_443, "tok-work-user"),
            (ssh_gh_22, "tok-personal-user"),
            (ssh_gh_def, "tok-work-user"),
        ):
            self.assert_token(["pr", "list"], tok, cwd=repo_dir)
        for args, tok in (
            (["pr", "list", "-R", "git@ssh.github.com:work-org/app.git"], "tok-work-user"),
            (["pr", "list", "-R", "ssh://git@ssh.github.com:443/work-org/app.git"], "tok-work-user"),
            (["pr", "list", "-R", "git+ssh://git@ssh.github.com/oss-org/proj.git"], "tok-personal-user"),
            (["repo", "view", "git@ssh.github.com:work-org/app.git"], "tok-work-user"),
        ):
            self.assert_token(args, tok, cwd=self.oss)

        # Unsupported port, incomplete path, https://, -R host, or GH_HOST on ssh.github.com fail closed.
        for args in (
            ["pr", "list", "-R", "ssh://git@ssh.github.com:2222/work-org/app.git"],
            ["pr", "list", "-R", "git@ssh.github.com:work-org"],
            ["pr", "view", "https://ssh.github.com/work-org/app"],
            ["pr", "list", "-R", "ssh.github.com/work-org/app"],
        ):
            self.assert_refused(args, "invalid GitHub owner", cwd=self.work)
        self.assert_refused(["pr", "list"], "unsupported GitHub host",
                            cwd=self.work, GH_HOST="ssh.github.com")

        # ssh -G alias resolution: ssh.github.com -> GitHub SSH; gist.github.com -> github_invalid; gitlab.com -> foreign.
        ssh_cfg = self.t / "ssh_config_r2d"
        ssh_cfg.write_text(
            "Host gh-443\n"
            "  HostName ssh.github.com\n"
            "  Port 443\n"
            "  User git\n\n"
            "Host gh-gist\n"
            "  HostName gist.github.com\n"
            "  User git\n\n"
            "Host gl-work\n"
            "  HostName gitlab.com\n"
            "  User git\n"
        )
        real_ssh = shutil.which("ssh")
        self.assertIsNotNone(real_ssh, "ssh must be installed for ssh -G alias test")
        ssh_bin = self.t / "ssh-bin-r2d"
        ssh_bin.mkdir()
        fake_ssh = ssh_bin / "ssh"
        fake_ssh.write_text(f'#!/bin/sh\nexec "{real_ssh}" -F "{ssh_cfg}" "$@"\n')
        fake_ssh.chmod(0o755)
        ssh_path = f"{self.wrap_dir}:{ssh_bin}:{self.env['PATH']}"

        alias_443 = self.repo("alias-443", "git@gh-443:work-org/app.git")
        alias_443_url = self.repo("alias-443-url", "ssh://git@gh-443/oss-org/proj.git")
        alias_443_bad = self.repo("alias-443-bad", "git@gh-443:work-org")
        alias_gist = self.repo("alias-gist", "git@gh-gist:work-org/12345.git")
        alias_gist_url = self.repo("alias-gist-url", "ssh://git@gh-gist/work-org/12345.git")
        alias_gl = self.repo("alias-gl", "git@gl-work:work-org/app.git")

        self.assert_token(["pr", "list"], "tok-work-user", cwd=alias_443, PATH=ssh_path)
        self.assert_token(["pr", "list"], "tok-personal-user", cwd=alias_443_url, PATH=ssh_path)
        self.assert_token(["pr", "list", "-R", "git@gh-443:work-org/app.git"],
                          "tok-work-user", cwd=self.oss, PATH=ssh_path)
        self.assert_refused(["pr", "list"], "invalid GitHub repository URL",
                            cwd=alias_443_bad, PATH=ssh_path)
        self.assert_refused(["pr", "list"], "invalid GitHub repository URL",
                            cwd=alias_gist, PATH=ssh_path)
        self.assert_refused(["pr", "list"], "invalid GitHub repository URL",
                            cwd=alias_gist_url, PATH=ssh_path)
        self.assert_refused(["pr", "list", "-R", "git@gh-gist:work-org/12345.git"],
                            "invalid GitHub owner", cwd=self.work, PATH=ssh_path)
        self.assert_passthrough(["pr", "list"], cwd=alias_gl, PATH=ssh_path)

        # 3. SCP user@host:<digits>/<repo> parses <digits> as owner, never <port>;
        #    3-segment git@github.com:443/work-org/repo.git is github_invalid.
        scp_42 = self.repo("scp-42", "git@github.com:42/repo.git")
        scp_443 = self.repo("scp-443", "git@github.com:443/repo.git")
        scp_ssh_42 = self.repo("scp-ssh-42", "git@ssh.github.com:42/repo.git")
        scp_3seg = self.repo("scp-3seg", "git@github.com:443/work-org/repo.git")
        for repo_dir in (scp_42, scp_443, scp_ssh_42):
            self.assert_token(["pr", "list"], "tok-personal-user", cwd=repo_dir)
        for args in (
            ["pr", "list", "-R", "git@github.com:42/repo.git"],
            ["pr", "list", "-R", "git@github.com:443/repo.git"],
            ["pr", "list", "-R", "git@ssh.github.com:42/repo.git"],
            ["repo", "view", "git@github.com:42/repo.git"],
            ["repo", "view", "git@github.com:443/repo.git"],
        ):
            self.assert_token(args, "tok-personal-user", cwd=self.work)

        self.assert_refused(["pr", "list"], "invalid GitHub repository URL", cwd=scp_3seg)
        for args in (
            ["pr", "list", "-R", "git@github.com:443/work-org/repo.git"],
            ["pr", "list", "-R", "git@github.com:443/work-org/repo"],
            ["pr", "list", "-R", "git@ssh.github.com:443/work-org/repo.git"],
            ["repo", "view", "git@github.com:443/work-org/repo.git"],
        ):
            self.assert_refused(args, "invalid GitHub owner", cwd=self.work)

        # Bare host:<port>/<owner>/<repo> (no @) still parses :443 as port.
        self.assert_token(["pr", "list", "-R", "github.com:443/oss-org/proj"],
                          "tok-personal-user", cwd=self.work)
        self.assert_token(["pr", "list", "-R", "github.com:443/work-org/app"],
                          "tok-work-user", cwd=self.oss)
        self.assert_refused(["pr", "list", "-R", "github.com:443/oss-org"],
                            "invalid GitHub owner", cwd=self.work)
        self.assert_refused(["pr", "list", "-R", "github.com:8443/work-org/app"],
                            "invalid GitHub owner", cwd=self.work)

        # Under strict=0 (ghaccount.default unset):
        # - Malformed GH_HOST/--hostname containing github.com STILL fails closed (never injects GH_TOKEN).
        # - Malformed non-GitHub GH_HOST, -R user@github.com/..., gist alias, and 3-segment SCP pass through cleanly.
        self.git("config", "--file", self.owned, "--unset", "ghaccount.default")
        for bad_host in ("evil.com/@api.github.com", "evil.com:443/@api.github.com", "user@github.com"):
            self.assert_refused(["api", "/user"], "invalid host in GH_HOST/--hostname",
                                cwd=self.work, GH_HOST=bad_host)
            self.assert_refused(["api", "--hostname", bad_host, "/user"],
                                "invalid host in GH_HOST/--hostname", cwd=self.work)
        for args, cwd, extra in (
            (["pr", "list"], self.work, {"GH_HOST": "evil.com/path"}),
            (["pr", "list", "-R", "user@github.com/work-org/app"], self.work, {}),
            (["pr", "list"], alias_gist, {"PATH": ssh_path}),
            (["pr", "list", "-R", "git@gh-gist:work-org/12345.git"], self.work, {"PATH": ssh_path}),
            (["pr", "list"], scp_3seg, {}),
            (["pr", "list", "-R", "git@github.com:443/work-org/repo.git"], self.work, {}),
            (["pr", "list", "-R", "git@github.com:42/repo.git"], self.work, {}),
        ):
            self.assert_passthrough(args, cwd=cwd, **extra)


if __name__ == "__main__":
    unittest.main()
