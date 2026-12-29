#!/usr/bin/env python3
"""Behavior checks for commit-guard/commit-identity-guard.sh on temp repos."""

import json
import os
import signal
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

GUARD = Path(__file__).resolve().parents[1] / "commit-guard" / "commit-identity-guard.sh"
INSTALLER = Path(__file__).resolve().parents[1] / "commit-guard" / "install-commit-guard.sh"


class GuardTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        t = Path(self.tmp.name)
        self.repo = t / "repo"
        self.repo.mkdir()
        self.deny = t / "denylist"
        self.deny.write_text("# comment\n\nalt-account\nexample-org\n")
        self.env = {
            "PATH": os.environ["PATH"], "HOME": str(t),
            "GROUNDWORK_COMMIT_DENYLIST": str(self.deny),
            "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
            "GIT_AUTHOR_NAME": "Test User", "GIT_AUTHOR_EMAIL": "test@example.com",
            "GIT_COMMITTER_NAME": "Test User", "GIT_COMMITTER_EMAIL": "test@example.com",
        }
        self.git("init", "-q", "-b", "main")

    def git(self, *a, env=None, **kw):
        return subprocess.run(["git", *a], cwd=self.repo, env=env or self.env,
                              capture_output=True, text=True, **kw)

    def msg_check(self, text, env=None):
        p = self.repo / "MSG"
        p.write_text(text)
        return subprocess.run([str(GUARD), "commit-msg", str(p)], cwd=self.repo,
                              env=env or self.env, capture_output=True, text=True)

    def commit(self, msg, env=None):
        (self.repo / "f").write_text(msg)
        self.git("add", "f")
        r = self.git("commit", "-q", "-m", msg, "--allow-empty", env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        return self.git("rev-parse", "HEAD").stdout.strip()

    def push_check(self, local, remote="0" * 40):
        return subprocess.run([str(GUARD), "pre-push", "origin", "url"], cwd=self.repo,
                              env=self.env, capture_output=True, text=True,
                              input=f"refs/heads/main {local} refs/heads/main {remote}\n")

    def test_valid_commit(self):
        with self.subTest("plain"):
            self.assertEqual(self.msg_check("feat: x\n").returncode, 0)
        with self.subTest("comment line"):
            self.assertEqual(self.msg_check("feat: x\n# Co-authored-by: a\n").returncode, 0)
        with self.subTest("Agent-Session trailer"):
            self.assertEqual(self.msg_check("feat: x\n\nAgent-Session: abc-123\n").returncode, 0)
        with self.subTest("personal email"):
            env = dict(self.env, GIT_AUTHOR_EMAIL="someone@gmail.com")
            self.assertEqual(self.msg_check("feat: x\n", env=env).returncode, 0)

    def test_bad_trailer_any_case(self):
        for t in ("Co-authored-by: A <a@example.com>", "CO-AUTHORED-BY: A", "  co-Authored-By : A"):
            r = self.msg_check(f"feat: x\n\n{t}\n")
            self.assertEqual(r.returncode, 1, t)
            self.assertIn("Co-authored-by", r.stderr)

    def test_denylisted_author_and_committer(self):
        for key in ("AUTHOR", "COMMITTER"):
            env = dict(self.env, **{f"GIT_{key}_NAME": "Alt-Account"})
            r = self.msg_check("feat: x\n", env=env)
            self.assertEqual(r.returncode, 1, key)
            self.assertIn(key.lower(), r.stderr)
        env = dict(self.env, GIT_AUTHOR_EMAIL="me@Example-Org.test")
        self.assertEqual(self.msg_check("feat: x\n", env=env).returncode, 1)

    def test_missing_denylist_disables_identity_rule(self):
        self.deny.unlink()
        env = dict(self.env, GIT_AUTHOR_NAME="alt-account")
        self.assertEqual(self.msg_check("feat: x\n", env=env).returncode, 0)

    def test_pre_push_valid_and_agent_session(self):
        self.commit("one")
        sha = self.commit("two\n\nAgent-Session: s1")
        self.assertEqual(self.push_check(sha).returncode, 0)

    def test_pre_push_catches_any_commit_in_range(self):
        self.commit("one")
        base = self.git("rev-parse", "HEAD").stdout.strip()
        self.commit("bad\n\nCo-authored-by: A <a@example.com>")
        sha = self.commit("tip")
        r = self.push_check(sha, remote=base)
        self.assertEqual(r.returncode, 1)
        self.assertIn("Co-authored-by", r.stderr)
        # Outside the pushed range is not checked.
        self.assertEqual(self.push_check(base, remote=base).returncode, 0)

    def test_pre_push_denylisted_committer(self):
        env = dict(self.env, GIT_COMMITTER_NAME="example-org bot")
        sha = self.commit("one", env=env)
        r = self.push_check(sha)
        self.assertEqual(r.returncode, 1)
        self.assertIn("committer", r.stderr)

    def test_pre_push_delete_ignored(self):
        self.assertEqual(self.push_check("0" * 40, remote="a" * 40).returncode, 0)

    def test_whitespace_denylist_lines_ignored(self):
        self.deny.write_text("  \n\t\n  alt-account  \n")
        self.assertEqual(self.msg_check("feat: x\n").returncode, 0)
        env = dict(self.env, GIT_AUTHOR_NAME="alt-account")
        self.assertEqual(self.msg_check("feat: x\n", env=env).returncode, 1)

    def test_force_push_over_unfetched_remote_tip(self):
        t = Path(self.tmp.name)
        bare = t / "bare.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
        self.git("remote", "add", "origin", str(bare))
        base = self.commit("base")
        self.git("push", "-q", "origin", "main")
        other = t / "other"
        subprocess.run(["git", "clone", "-q", str(bare), str(other)], env=self.env, check=True)
        (other / "g").write_text("g")
        for c in (["add", "g"], ["commit", "-q", "-m", "unfetched"], ["push", "-q", "origin", "main"]):
            subprocess.run(["git", *c], cwd=other, env=self.env, check=True)
        rsha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=other, env=self.env,
                              capture_output=True, text=True).stdout.strip()
        self.assertNotEqual(self.git("cat-file", "-e", rsha).returncode, 0)
        bad = self.commit("bad\n\nCo-authored-by: A <a@example.com>")
        r = self.push_check(bad, remote=rsha)
        self.assertEqual(r.returncode, 1)
        self.assertIn("Co-authored-by", r.stderr)

    def merged_main_branch(self):
        """Branch already on the remote, then merges a main whose new commit
        carries a GitHub-style co-author trailer. Returns (branch tip, remote tip)."""
        t = Path(self.tmp.name)
        bare = t / "bare.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)],
                       env=self.env, check=True)
        self.git("remote", "add", "origin", str(bare))
        self.commit("base")
        self.git("push", "-q", "origin", "main")
        self.git("checkout", "-q", "-b", "feat")
        rsha = self.commit("feat one")
        self.assertEqual(self.git("push", "-q", "origin", "feat").returncode, 0)
        other = t / "other"
        subprocess.run(["git", "clone", "-q", str(bare), str(other)], env=self.env, check=True)
        (other / "g").write_text("g")
        msg = "squash (#1)\n\nCo-authored-by: someone <1+someone@users.noreply.github.com>"
        for c in (["add", "g"], ["commit", "-q", "-m", msg], ["push", "-q", "origin", "main"]):
            subprocess.run(["git", *c], cwd=other, env=self.env, check=True)
        self.assertEqual(self.git("fetch", "-q", "origin").returncode, 0)
        r = self.git("merge", "-q", "--no-edit", "origin/main")
        self.assertEqual(r.returncode, 0, r.stderr)
        return self.git("rev-parse", "HEAD").stdout.strip(), rsha

    def branch_push_check(self, local, remote):
        return subprocess.run([str(GUARD), "pre-push", "origin", "url"], cwd=self.repo,
                              env=self.env, capture_output=True, text=True,
                              input=f"refs/heads/feat {local} refs/heads/feat {remote}\n")

    def test_branch_merging_published_main_pushes(self):
        tip, rsha = self.merged_main_branch()
        r = self.branch_push_check(tip, rsha)
        self.assertEqual(r.returncode, 0, r.stderr)
        r_new = self.branch_push_check(tip, "0" * 40)
        self.assertEqual(r_new.returncode, 0, r_new.stderr)
        # Also through git itself, with the guard as the pre-push hook.
        hooks = Path(self.tmp.name) / "hooks"
        hooks.mkdir()
        (hooks / "pre-push").write_text(f'#!/bin/sh\nexec "{GUARD}" pre-push "$@"\n')
        (hooks / "pre-push").chmod(0o755)
        self.git("config", "core.hooksPath", str(hooks))
        r = self.git("push", "-q", "origin", "feat")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_new_trailer_commit_after_merge_blocked(self):
        _, rsha = self.merged_main_branch()
        bad = self.commit("mine\n\nCo-authored-by: A <a@example.com>")
        tip = self.commit("tip")
        r = self.branch_push_check(tip, rsha)
        self.assertEqual(r.returncode, 1)
        self.assertIn(f"in commit {bad}", r.stderr)
        self.assertEqual(r.stderr.count("Co-authored-by trailer"), 1, r.stderr)

    def test_missing_remote_tracking_ref_fails_closed(self):
        tip, rsha = self.merged_main_branch()
        self.assertEqual(self.git("update-ref", "-d", "refs/remotes/origin/main").returncode, 0)
        r = self.branch_push_check(tip, rsha)
        self.assertEqual(r.returncode, 1)
        self.assertIn("Co-authored-by", r.stderr)
        self.assertIn("git fetch", r.stderr)
        # No remote-tracking refs at all: a new ref checks all reachable history.
        self.assertEqual(self.git("update-ref", "-d", "refs/remotes/origin/feat").returncode, 0)
        self.assertEqual(self.branch_push_check(tip, "0" * 40).returncode, 1)

    def test_commit_from_other_remote_still_checked(self):
        # A denylisted commit fetched from another remote (work, upstream,
        # fork) is not on origin, so pushing it to origin is blocked.
        tip, rsha = self.merged_main_branch()
        t = Path(self.tmp.name)
        work = t / "work.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(work)],
                       env=self.env, check=True)
        wclone = t / "wclone"
        subprocess.run(["git", "clone", "-q", str(work), str(wclone)], env=self.env, check=True)
        wenv = dict(self.env, GIT_AUTHOR_NAME="Alt-Account")
        (wclone / "w").write_text("w")
        for c in (["add", "w"], ["commit", "-q", "-m", "work"], ["push", "-q", "origin", "main"]):
            subprocess.run(["git", *c], cwd=wclone, env=wenv, check=True)
        self.git("remote", "add", "work", str(work))
        self.assertEqual(self.git("fetch", "-q", "work").returncode, 0)
        r = self.git("checkout", "-q", "-b", "from-work", "work/main")
        self.assertEqual(r.returncode, 0, r.stderr)
        wsha = self.git("rev-parse", "HEAD").stdout.strip()
        r = subprocess.run([str(GUARD), "pre-push", "origin", "url"], cwd=self.repo,
                           env=self.env, capture_output=True, text=True,
                           input=f"refs/heads/from-work {wsha} refs/heads/from-work {'0' * 40}\n")
        self.assertEqual(r.returncode, 1)
        self.assertIn("author matches the local denylist", r.stderr)
        self.assertIn(f"in commit {wsha}", r.stderr)
        # Pushing it to the work remote, which already has it, passes.
        r = subprocess.run([str(GUARD), "pre-push", "work", "url"], cwd=self.repo,
                           env=self.env, capture_output=True, text=True,
                           input=f"refs/heads/copy {wsha} refs/heads/copy {'0' * 40}\n")
        self.assertEqual(r.returncode, 0, r.stderr)
        # A bare-URL push (no remote name) matches no tracking refs: fails closed.
        r = subprocess.run([str(GUARD), "pre-push", str(work), str(work)], cwd=self.repo,
                           env=self.env, capture_output=True, text=True,
                           input=f"refs/heads/feat {tip} refs/heads/feat {'0' * 40}\n")
        self.assertEqual(r.returncode, 1)
        self.assertIn("Co-authored-by", r.stderr)

    def test_rev_list_failure_refuses_push(self):
        r = self.push_check("f" * 40)
        self.assertEqual(r.returncode, 1)
        self.assertIn("refusing push", r.stderr)

    def guard(self, *args, env=None):
        return subprocess.run([str(GUARD), *args], cwd=self.repo,
                              env=env or self.env, capture_output=True, text=True)

    def test_check_commit_default_head_and_explicit_rev(self):
        first = self.commit("feat: first")
        second = self.commit("feat: second\n\nAgent-Session: s1")
        r = self.guard("check-commit")
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self.guard("check-commit", first)
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self.guard("check-commit", "HEAD~1")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.guard("check-commit", second).returncode, 0)

    def test_check_commit_catches_bad_committer_with_clean_author(self):
        # Simulates the `--author` trap: clean Author, denylisted Committer.
        (self.repo / "f").write_text("author-trap")
        self.git("add", "f")
        env = dict(self.env, GIT_COMMITTER_NAME="Test User",
                   GIT_COMMITTER_EMAIL="me@example-org.test")
        r = self.git("commit", "-q", "--author=Clean Author <clean@example.com>",
                     "-m", "feat: clean author bad committer", env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        sha = self.git("rev-parse", "HEAD").stdout.strip()
        r = self.guard("check-commit")
        self.assertEqual(r.returncode, 1)
        self.assertIn("committer matches the local denylist", r.stderr)
        self.assertIn(f"in commit {sha}", r.stderr)
        self.assertNotIn("author matches", r.stderr)

    def test_check_commit_catches_co_authored_by(self):
        bad = self.commit("feat: x\n\nCo-authored-by: Bot <bot@example.com>")
        self.commit("feat: clean tip")
        self.assertEqual(self.guard("check-commit").returncode, 0)
        r = self.guard("check-commit", bad)
        self.assertEqual(r.returncode, 1)
        self.assertIn("Co-authored-by", r.stderr)
        self.assertIn(f"in commit {bad}", r.stderr)

    def test_check_commit_invalid_rev_fails_closed(self):
        self.commit("feat: base")
        for bad_rev in ("no-such-ref", "", "--all"):
            r = self.guard("check-commit", bad_rev)
            self.assertEqual(r.returncode, 1, bad_rev)
        r = self.guard("check-commit", "HEAD", "HEAD")
        self.assertEqual(r.returncode, 2)

    def test_check_range_pass_and_fail(self):
        base = self.commit("feat: base")
        self.commit("feat: one")
        self.commit("feat: two")
        r = self.guard("check-range", f"{base}..HEAD")
        self.assertEqual(r.returncode, 0, r.stderr)
        # Empty range passes.
        self.assertEqual(self.guard("check-range", "HEAD..HEAD").returncode, 0)
        # Bad middle commit (denylisted committer) caught even when tip is clean.
        bad_env = dict(self.env, GIT_COMMITTER_EMAIL="dev@example-org.test")
        bad = self.commit("feat: bad committer", env=bad_env)
        self.commit("feat: clean tip")
        r = self.guard("check-range", f"{base}..HEAD")
        self.assertEqual(r.returncode, 1)
        self.assertIn("committer matches the local denylist", r.stderr)
        self.assertIn(f"in commit {bad}", r.stderr)

    def test_check_range_bad_range_and_missing_args_fail_closed(self):
        self.commit("feat: base")
        r = self.guard("check-range")
        self.assertEqual(r.returncode, 2)
        r = self.guard("check-range", "no-such-base..HEAD")
        self.assertEqual(r.returncode, 1)
        self.assertIn("rev-list failed", r.stderr)

    def test_explicit_cli_modes_fail_closed_on_missing_or_empty_denylist(self):
        base = self.commit("feat: base")
        tip = self.commit("feat: tip")
        # Passive hook modes remain tolerant when denylist is missing or empty.
        self.deny.unlink()
        env_bad = dict(self.env, GIT_AUTHOR_NAME="alt-account")
        self.assertEqual(self.msg_check("feat: x\n", env=env_bad).returncode, 0)
        self.assertEqual(self.push_check(tip, remote=base).returncode, 0)
        # Explicit CLI modes fail closed when denylist is missing.
        for args in (("check-commit",), ("check-range", f"{base}..HEAD")):
            r = self.guard(*args)
            self.assertEqual(r.returncode, 1, args)
            self.assertIn(args[0], r.stderr)
            self.assertIn(str(self.deny), r.stderr)
        # Empty or comment-only denylist: hooks still exit 0, CLI modes fail closed.
        for content in ("", "   \n# just a comment\n\t# another\n"):
            self.deny.write_text(content)
            self.assertEqual(self.msg_check("feat: x\n", env=env_bad).returncode, 0)
            self.assertEqual(self.push_check(tip, remote=base).returncode, 0)
            for args in (("check-commit",), ("check-range", f"{base}..HEAD")):
                r = self.guard(*args)
                self.assertEqual(r.returncode, 1, (args, content))
                self.assertIn(args[0], r.stderr)
                self.assertIn(str(self.deny), r.stderr)

    def test_check_range_rejects_unbounded_and_accepts_bounded(self):
        self.commit("feat: one")
        self.commit("feat: two")
        unbounded_cases = (
            ("HEAD",),
            ("HEAD^",),
            ("HEAD~1",),
            ("HEAD^@",),
            ("HEAD^{/a..b}",),
            ("HEAD^{/fix!}",),
            ("--", "HEAD^..HEAD"),
            ("--all",),
            ("--branches",),
            ("--branches=main",),
            ("--tags",),
            ("--tags=v*",),
            ("--remotes",),
            ("--remotes=origin",),
            ("--glob=refs/heads/*",),
            ("--quiet", "HEAD^..HEAD"),
            ("--count", "HEAD^..HEAD"),
            ("--grep", "c1..ad", "HEAD"),
            ("--not", "--grep", "c1", "--not", "HEAD"),
            ("--reflog",),
            ("--indexed-objects",),
            ("--alternate-refs",),
            ("--stdin",),
            ("--objects", "HEAD^..HEAD"),
            ("--pretty=oneline", "HEAD^..HEAD"),
            ("-n0", "HEAD^..HEAD"),
            ("..",),
            ("...",),
            ("HEAD", "--not"),
            ("HEAD", "--not", "--not", "HEAD"),
            ("--not", "^HEAD"),
            ("HEAD", "--not", "^HEAD~1"),
        )
        for args in unbounded_cases:
            r = self.guard("check-range", *args)
            self.assertEqual(r.returncode, 64, (args, r.stderr))
            self.assertIn("check-commit", r.stderr, args)

        bounded_cases = (
            ("HEAD^..HEAD",),
            ("^HEAD^", "HEAD"),
            ("HEAD", "--not", "HEAD^"),
            ("HEAD^!",),
        )
        for args in bounded_cases:
            r = self.guard("check-range", *args)
            self.assertEqual(r.returncode, 0, (args, r.stderr))

    def test_doctor(self):
        t = Path(self.tmp.name)
        (t / ".claude").mkdir()
        gitcfg = t / "gitconfig"
        gitcfg.write_text("[user]\n\tname = A\n\temail = a@example.com\n")
        env = dict(self.env, GIT_CONFIG_GLOBAL=str(gitcfg))
        run = lambda: subprocess.run([str(GUARD), "doctor"], cwd=self.repo, env=env,
                                     capture_output=True, text=True)
        self.assertEqual(run().returncode, 1)
        (t / ".claude" / "settings.json").write_text('{"attribution": {"commit": "", "pr": ""}}')
        self.assertEqual(run().returncode, 0, run().stdout)


PATTERNS = GUARD.parent / "owner-remote-patterns"
OWNER = "jasondockery"


class ScopeTest(unittest.TestCase):
    """Real git: which remotes turn on core.hooksPath through the patterns."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        t = Path(self.tmp.name)
        include = t / ".config" / "groundwork" / "commit-guard.gitconfig"
        include.parent.mkdir(parents=True)
        include.write_text("[core]\n\thooksPath = /guard/hooks\n")
        self.env = {"PATH": os.environ["PATH"], "HOME": str(t),
                    "XDG_CONFIG_HOME": str(t / ".config"),
                    "GIT_CONFIG_GLOBAL": str(t / "gitconfig"), "GIT_CONFIG_SYSTEM": "/dev/null"}
        glob = "".join(f"[{c}{c.upper()}]" if c.upper() != c else c for c in OWNER)
        for line in PATTERNS.read_text().splitlines():
            if line.strip() and not line.startswith("#"):
                key = f"includeIf.hasconfig:remote.*.url:{line.replace('<owner>', glob)}.path"
                subprocess.run(["git", "config", "--file", self.env["GIT_CONFIG_GLOBAL"],
                                key, str(include)], env=self.env, check=True)
        self.repo = t / "repo"

    def hooks_path(self, url):
        subprocess.run(["rm", "-rf", str(self.repo)], check=True)
        subprocess.run(["git", "init", "-q", str(self.repo)], env=self.env, check=True)
        subprocess.run(["git", "-C", str(self.repo), "remote", "add", "origin", url],
                       env=self.env, check=True)
        r = subprocess.run(["git", "-C", str(self.repo), "config", "--get", "core.hooksPath"],
                           env=self.env, capture_output=True, text=True)
        return r.stdout.strip()

    def test_guarded(self):
        for url in (f"https://github.com/{OWNER}/r.git", f"git@github.com:{OWNER}/r.git",
                    f"ssh://git@github.com/{OWNER}/r.git", f"git@github-personal:{OWNER}/r.git",
                    f"ssh://git@github.com:22/{OWNER}/r.git", "ssh://git@github.com:22/JasonDockery/r",
                    f"ssh://git@ssh.github.com:443/{OWNER}/r.git",
                    f"ssh://git@github-personal/{OWNER}/r.git", f"ssh://github.com:22/{OWNER}/r"):
            self.assertEqual(self.hooks_path(url), "/guard/hooks", url)

    def test_not_guarded(self):
        for url in (f"ssh://git@github.com:22/{OWNER}2/r.git", f"ssh://git@github.com:22/other/{OWNER}/r",
                    "ssh://git@github.com:22/other/r.git", f"https://github.com/{OWNER}2/r",
                    # Accepted gaps (docs/commit-identity.md).
                    f"https://github.com:443/{OWNER}/r.git", f"https://user@github.com/{OWNER}/r",
                    f"git+ssh://git@github.com:22/{OWNER}/r"):
            self.assertEqual(self.hooks_path(url), "", url)

    def test_doc_lists_every_pattern(self):
        doc = (GUARD.parents[1] / "docs" / "commit-identity.md").read_text()
        for line in PATTERNS.read_text().splitlines():
            if line.strip() and not line.startswith("#"):
                self.assertIn(f"\n{line}\n", doc)


class InstallCommitGuardTest(unittest.TestCase):
    """End-to-end tests for commit-guard/install-commit-guard.sh."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.t = Path(self.tmp.name)
        self.xdg = self.t / ".config"
        self.claude = self.t / ".claude"
        self.deny = self.xdg / "groundwork" / "commit-denylist"
        self.env = {
            "PATH": os.environ["PATH"],
            "HOME": str(self.t),
            "XDG_CONFIG_HOME": str(self.xdg),
            "CLAUDE_CONFIG_DIR": str(self.claude),
            "GIT_CONFIG_SYSTEM": "/dev/null",
        }

    def run_installer(self, *args, env=None):
        return subprocess.run(
            [str(INSTALLER), *args],
            env=env or self.env,
            capture_output=True,
            text=True,
        )

    def git(self, repo, *args, env=None):
        return subprocess.run(
            ["git", "-C", str(repo), *args],
            env=env or self.env,
            capture_output=True,
            text=True,
        )

    def test_usage_validation(self):
        self.assertEqual(self.run_installer().returncode, 64)
        self.assertEqual(self.run_installer("--owner", "1bad").returncode, 64)
        self.assertEqual(self.run_installer("--owner", "bad/owner").returncode, 64)
        self.assertEqual(self.run_installer("--account", "example-user").returncode, 64)
        self.assertEqual(self.run_installer("--accounts-file", str(self.t / "a.conf")).returncode, 64)

    def test_fresh_install_idempotency_and_doctor(self):
        r = self.run_installer("--owner", "Example-User", "--no-claude-attribution")
        self.assertEqual(r.returncode, 0, r.stderr)

        hooks = self.xdg / "groundwork" / "hooks"
        self.assertTrue((hooks / "dispatch").is_file())
        self.assertTrue(os.access(hooks / "dispatch", os.X_OK))
        symlinks = [p for p in hooks.iterdir() if p.is_symlink()]
        self.assertEqual(len(symlinks), 28)
        for p in symlinks:
            self.assertEqual(os.readlink(p), "dispatch")

        # Second run with same args is idempotent and silent.
        r2 = self.run_installer("--owner", "example-user", "--no-claude-attribution")
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertEqual(r2.stdout, "")

        # --doctor passes when healthy (notes missing denylist, warns on 0 rules).
        d1 = self.run_installer("--owner", "example-user", "--no-claude-attribution", "--doctor")
        self.assertEqual(d1.returncode, 0, d1.stdout + d1.stderr)
        self.assertIn("note: denylist not found", d1.stdout)

        self.deny.write_text("# comment only\n")
        d2 = self.run_installer("--owner", "example-user", "--no-claude-attribution", "--check")
        self.assertEqual(d2.returncode, 0, d2.stdout + d2.stderr)
        self.assertIn("warn: denylist", d2.stdout)

        self.deny.write_text("work-org\n")
        d3 = self.run_installer("--owner", "example-user", "--no-claude-attribution", "--doctor")
        self.assertEqual(d3.returncode, 0, d3.stdout + d3.stderr)
        self.assertIn("ok: denylist", d3.stdout)

        # Broken wiring: removing a hook symlink makes --doctor fail without mutating.
        (hooks / "pre-push").unlink()
        d_broken = self.run_installer("--owner", "example-user", "--no-claude-attribution", "--doctor")
        self.assertEqual(d_broken.returncode, 1, d_broken.stdout)
        self.assertIn("FAIL: hook symlink missing", d_broken.stdout)
        self.assertFalse((hooks / "pre-push").exists())

        # Conflicting foreign global core.hooksPath makes --doctor fail and install refuse.
        self.run_installer("--owner", "example-user", "--no-claude-attribution")
        (self.t / ".gitconfig").write_text("[core]\n\thooksPath = /tmp/foreign-hooks\n")
        d_conflict = self.run_installer("--owner", "example-user", "--no-claude-attribution", "--doctor")
        self.assertEqual(d_conflict.returncode, 1, d_conflict.stdout)
        self.assertIn("FAIL: conflicting global core.hooksPath", d_conflict.stdout)
        r_conflict = self.run_installer("--owner", "example-user", "--no-claude-attribution")
        self.assertEqual(r_conflict.returncode, 1, r_conflict.stdout + r_conflict.stderr)
        self.assertIn("conflicting global core.hooksPath", r_conflict.stderr)

    def test_accounts_file_and_user_identity_routing(self):
        # Set global work identity in ~/.gitconfig.
        (self.t / ".gitconfig").write_text(
            "[user]\n\tname = Work User\n\temail = work-user@work-org.example\n"
        )
        accounts = self.t / "github-https-accounts.conf"
        accounts.write_text(
            "# mapping file\n"
            "oss-org = example-user\n"
            "work-org = work-user  # ignored for example-user\n"
            "Example-User = example-user\n"
        )
        r = self.run_installer(
            "--owner", "example-user",
            "--accounts-file", str(accounts),
            "--account", "example-user",
            "--user-email", "alice@example.com",
            "--user-name", "Alice Example",
            "--no-claude-attribution",
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.deny.write_text("work-org\n")

        # --doctor validates both owners and [user] email/name.
        d = self.run_installer(
            "--owner", "example-user",
            "--accounts-file", str(accounts),
            "--account", "example-user",
            "--user-email", "alice@example.com",
            "--user-name", "Alice Example",
            "--no-claude-attribution",
            "--doctor",
        )
        self.assertEqual(d.returncode, 0, d.stdout + d.stderr)

        # Matched personal repo and mapped OSS repo get personal Author + Committer.
        for name, url in (
            ("personal-repo", "https://github.com/example-user/demo.git"),
            ("oss-repo", "https://github.com/oss-org/upstream.git"),
        ):
            repo = self.t / name
            repo.mkdir()
            self.assertEqual(self.git(repo, "init", "-q", "-b", "main").returncode, 0)
            self.assertEqual(self.git(repo, "remote", "add", "origin", url).returncode, 0)
            (repo / "f").write_text("hi\n")
            self.assertEqual(self.git(repo, "add", "f").returncode, 0)
            c = self.git(repo, "commit", "-q", "-m", "feat: personal commit")
            self.assertEqual(c.returncode, 0, c.stderr)
            fmt = self.git(repo, "log", "-1", "--format=%an <%ae> | %cn <%ce>").stdout.strip()
            self.assertEqual(fmt, "Alice Example <alice@example.com> | Alice Example <alice@example.com>", name)

        # Unmatched work repo keeps global work identity and no guard hooksPath.
        wrepo = self.t / "work-repo"
        wrepo.mkdir()
        self.assertEqual(self.git(wrepo, "init", "-q", "-b", "main").returncode, 0)
        self.assertEqual(
            self.git(wrepo, "remote", "add", "origin", "https://github.com/work-org/internal.git").returncode,
            0,
        )
        (wrepo / "w").write_text("work\n")
        self.assertEqual(self.git(wrepo, "add", "w").returncode, 0)
        c = self.git(wrepo, "commit", "-q", "-m", "feat: work commit")
        self.assertEqual(c.returncode, 0, c.stderr)
        fmt = self.git(wrepo, "log", "-1", "--format=%an <%ae> | %cn <%ce>").stdout.strip()
        self.assertEqual(fmt, "Work User <work-user@work-org.example> | Work User <work-user@work-org.example>")
        hp = self.git(wrepo, "config", "--get", "core.hooksPath").stdout.strip()
        self.assertEqual(hp, "")

    def test_stale_owner_pruning(self):
        git_cfg = self.xdg / "git" / "config"
        self.assertEqual(
            self.run_installer("--owner", "example-user", "--owner", "old-org", "--no-claude-attribution").returncode,
            0,
        )
        # Add an unrelated includeIf entry to verify it is preserved.
        subprocess.run(
            [
                "git", "config", "--file", str(git_cfg),
                "includeIf.hasconfig:remote.*.url:https://github.com/custom-org/**.path",
                "/tmp/custom.gitconfig",
            ],
            env=self.env,
            check=True,
        )
        self.assertIn("[oO][lL][dD]-[oO][rR][gG]", git_cfg.read_text())

        # Re-run without old-org: old-org entries are pruned, example-user and custom-org remain.
        r = self.run_installer("--owner", "example-user", "--no-claude-attribution")
        self.assertEqual(r.returncode, 0, r.stderr)
        cfg_text = git_cfg.read_text()
        self.assertNotIn("[oO][lL][dD]-[oO][rR][gG]", cfg_text)
        self.assertIn("[eE][xX][aA][mM][pP][lL][eE]-[uU][sS][eE][rR]", cfg_text)
        self.assertIn("/tmp/custom.gitconfig", cfg_text)

    def test_hook_forwarding_and_opt_out(self):
        self.assertEqual(
            self.run_installer(
                "--owner", "example-user",
                "--user-email", "alice@example.com",
                "--user-name", "Alice Example",
                "--no-claude-attribution",
            ).returncode,
            0,
        )
        self.deny.write_text("work-org\n")

        bare = self.t / "bare.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], env=self.env, check=True)
        repo = self.t / "repo"
        repo.mkdir()
        self.assertEqual(self.git(repo, "init", "-q", "-b", "main").returncode, 0)
        self.assertEqual(
            self.git(repo, "remote", "add", "origin", "https://github.com/example-user/demo.git").returncode,
            0,
        )
        self.assertEqual(self.git(repo, "remote", "add", "localbare", str(bare)).returncode, 0)

        marker = self.t / "hook-marker.txt"
        local_hooks = repo / ".git" / "hooks"
        local_hooks.mkdir(parents=True, exist_ok=True)
        for hname in ("commit-msg", "post-commit"):
            p = local_hooks / hname
            p.write_text(f'#!/bin/sh\necho "{hname}" >> "{marker}"\n')
            p.chmod(0o755)
        pre_push = local_hooks / "pre-push"
        pre_push.write_text(f'#!/bin/sh\ncat > "{self.t / "pre-push-stdin.txt"}"\necho "pre-push" >> "{marker}"\n')
        pre_push.chmod(0o755)

        # Clean commit runs guard + forwards commit-msg and post-commit.
        (repo / "a").write_text("a\n")
        self.assertEqual(self.git(repo, "add", "a").returncode, 0)
        c = self.git(repo, "commit", "-q", "-m", "feat: clean")
        self.assertEqual(c.returncode, 0, c.stderr)
        self.assertEqual(marker.read_text().splitlines(), ["commit-msg", "post-commit"])

        # Push runs guard + forwards pre-push with intact stdin.
        p = self.git(repo, "push", "-q", "localbare", "main")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("pre-push", marker.read_text().splitlines())
        self.assertIn("refs/heads/main", (self.t / "pre-push-stdin.txt").read_text())

        # Bad commit message is blocked by guard before local commit-msg runs.
        marker.unlink()
        (repo / "b").write_text("b\n")
        self.assertEqual(self.git(repo, "add", "b").returncode, 0)
        c_bad = self.git(repo, "commit", "-q", "-m", "feat: bad\n\nCo-authored-by: Bot <b@example.com>")
        self.assertNotEqual(c_bad.returncode, 0)
        self.assertFalse(marker.exists())

        # Opt-out flag disables guard in dispatch (still forwarding local hook) and makes installer no-op.
        opt_out = self.xdg / "groundwork" / "commit-guard-off"
        opt_out.write_text("off\n")
        c_opt = self.git(repo, "commit", "-q", "-m", "feat: allowed when off\n\nCo-authored-by: Bot <b@example.com>")
        self.assertEqual(c_opt.returncode, 0, c_opt.stderr)
        self.assertEqual(marker.read_text().splitlines(), ["commit-msg", "post-commit"])

        r_opt = self.run_installer("--owner", "another-owner", "--no-claude-attribution")
        self.assertEqual(r_opt.returncode, 0, r_opt.stderr)
        self.assertEqual(r_opt.stdout, "")
        self.assertNotIn("[aA][nN][oO][tT][hH][eE][rR]", (self.xdg / "git" / "config").read_text())

    def test_claude_attribution_backup_and_idempotency(self):
        self.claude.mkdir(parents=True)
        settings = self.claude / "settings.json"
        settings.write_text('{"theme": "dark"}\n')
        settings.chmod(0o644)
        r = self.run_installer("--owner", "example-user", "--claude-attribution")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(settings.stat().st_mode & 0o777, 0o644)
        data = json.loads(settings.read_text())
        self.assertEqual(data["theme"], "dark")
        self.assertEqual(data["attribution"], {"commit": "", "pr": ""})
        self.assertTrue((self.claude / "settings.json.bak.1").is_file())

        # Re-run does not create another backup or print anything.
        r2 = self.run_installer("--owner", "example-user", "--claude-attribution")
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertEqual(r2.stdout, "")
        self.assertFalse((self.claude / "settings.json.bak.2").exists())

        # --doctor checks Claude attribution when enabled by default.
        d_ok = self.run_installer("--owner", "example-user", "--doctor")
        self.assertEqual(d_ok.returncode, 0, d_ok.stdout + d_ok.stderr)
        self.assertIn("ok: Claude Code attribution", d_ok.stdout)

        settings.write_text('{"attribution": {"commit": "Co-authored-by: x", "pr": ""}}\n')
        d_bad = self.run_installer("--owner", "example-user", "--doctor")
        self.assertEqual(d_bad.returncode, 1, d_bad.stdout)
        self.assertIn("FAIL: Claude Code settings", d_bad.stdout)
        d_skip = self.run_installer("--owner", "example-user", "--no-claude-attribution", "--doctor")
        self.assertEqual(d_skip.returncode, 0, d_skip.stdout + d_skip.stderr)

    def test_gitconfig_special_character_escaping(self):
        special_name = 'Alice "A" #1; \\'
        r = self.run_installer(
            "--owner", "example-user",
            "--user-name", special_name,
            "--user-email", "alice@example.com",
            "--no-claude-attribution",
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        include_file = self.xdg / "groundwork" / "commit-guard.gitconfig"
        parsed = subprocess.run(
            ["git", "config", "--file", str(include_file), "--get", "user.name"],
            env=self.env,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.rstrip("\n")
        self.assertEqual(parsed, special_name)

        # Idempotent re-run and --doctor pass with exact literal match.
        r2 = self.run_installer(
            "--owner", "example-user",
            "--user-name", special_name,
            "--user-email", "alice@example.com",
            "--no-claude-attribution",
        )
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertEqual(r2.stdout, "")
        d = self.run_installer(
            "--owner", "example-user",
            "--user-name", special_name,
            "--user-email", "alice@example.com",
            "--no-claude-attribution",
            "--doctor",
        )
        self.assertEqual(d.returncode, 0, d.stdout + d.stderr)

    def test_includeif_reordered_after_user_section(self):
        git_cfg = self.t / ".gitconfig"
        git_cfg.write_text("[user]\n\tname = Work User\n\temail = work@work-org.example\n")
        r = self.run_installer(
            "--owner", "example-user",
            "--user-name", "Alice Example",
            "--user-email", "alice@example.com",
            "--no-claude-attribution",
        )
        self.assertEqual(r.returncode, 0, r.stderr)

        # Simulate a later [user] block appended after Groundwork includeIf.
        with open(git_cfg, "a", encoding="utf-8") as fh:
            fh.write("\n[user]\n\tname = Late Override\n\temail = late@work-org.example\n")

        # --doctor catches the misordering.
        d_bad = self.run_installer(
            "--owner", "example-user",
            "--user-name", "Alice Example",
            "--user-email", "alice@example.com",
            "--no-claude-attribution",
            "--doctor",
        )
        self.assertEqual(d_bad.returncode, 1, d_bad.stdout)
        self.assertIn("appears after Groundwork includeIf", d_bad.stdout)

        # Re-installing reorders Groundwork includeIf entries after [user].
        r_fix = self.run_installer(
            "--owner", "example-user",
            "--user-name", "Alice Example",
            "--user-email", "alice@example.com",
            "--no-claude-attribution",
        )
        self.assertEqual(r_fix.returncode, 0, r_fix.stderr)
        self.assertIn("reordered Groundwork includeIf", r_fix.stdout)
        d_ok = self.run_installer(
            "--owner", "example-user",
            "--user-name", "Alice Example",
            "--user-email", "alice@example.com",
            "--no-claude-attribution",
            "--doctor",
        )
        self.assertEqual(d_ok.returncode, 0, d_ok.stdout + d_ok.stderr)

        # Matched repo gets Alice Example (not Late Override).
        repo = self.t / "ordered-repo"
        repo.mkdir()
        self.assertEqual(self.git(repo, "init", "-q", "-b", "main").returncode, 0)
        self.assertEqual(
            self.git(repo, "remote", "add", "origin", "https://github.com/example-user/demo.git").returncode,
            0,
        )
        self.assertEqual(self.git(repo, "config", "--get", "user.email").stdout.strip(), "alice@example.com")

    def test_xdg_to_home_migration_and_legacy_hookspath(self):
        # First install writes to XDG git config when ~/.gitconfig does not exist.
        r1 = self.run_installer("--owner", "example-user", "--no-claude-attribution")
        self.assertEqual(r1.returncode, 0, r1.stderr)
        xdg_cfg = self.xdg / "git" / "config"
        hooks = self.xdg / "groundwork" / "hooks"
        self.assertTrue(xdg_cfg.is_file())

        # Create ~/.gitconfig with legacy unconditional core.hooksPath == $hooks.
        home_cfg = self.t / ".gitconfig"
        home_cfg.write_text(f"[core]\n\thooksPath = {hooks}\n")

        # --doctor fails on both unconditional core.hooksPath (even == $hooks) and stale XDG includeIf.
        d_bad = self.run_installer("--owner", "example-user", "--no-claude-attribution", "--doctor")
        self.assertEqual(d_bad.returncode, 1, d_bad.stdout)
        self.assertIn("FAIL: conflicting global core.hooksPath", d_bad.stdout)
        self.assertIn("FAIL: stale Groundwork includeIf entry", d_bad.stdout)

        # Re-install removes legacy core.hooksPath, writes includeIf to ~/.gitconfig, and prunes XDG includeIf.
        r2 = self.run_installer("--owner", "example-user", "--no-claude-attribution")
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertIn("removed legacy global core.hooksPath", r2.stdout)
        self.assertNotIn("commit-guard.gitconfig", xdg_cfg.read_text())

        d_ok = self.run_installer("--owner", "example-user", "--no-claude-attribution", "--doctor")
        self.assertEqual(d_ok.returncode, 0, d_ok.stdout + d_ok.stderr)

    def test_duplicate_stale_multivar_pruning(self):
        git_cfg = self.xdg / "git" / "config"
        self.assertEqual(
            self.run_installer("--owner", "example-user", "--no-claude-attribution").returncode,
            0,
        )
        include_file = self.xdg / "groundwork" / "commit-guard.gitconfig"
        stale_key = "includeIf.hasconfig:remote.*.url:https://github.com/[oO][lL][dD]/**.path"
        for _ in range(2):
            subprocess.run(
                ["git", "config", "--file", str(git_cfg), "--add", stale_key, str(include_file)],
                env=self.env,
                check=True,
            )
        # --doctor flags the stale entry.
        d_bad = self.run_installer("--owner", "example-user", "--no-claude-attribution", "--doctor")
        self.assertEqual(d_bad.returncode, 1, d_bad.stdout)
        self.assertIn("FAIL: stale Groundwork includeIf entry", d_bad.stdout)

        # Re-install prunes duplicate stale multivar entries cleanly without exiting 5.
        r = self.run_installer("--owner", "example-user", "--no-claude-attribution")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("[oO][lL][dD]", git_cfg.read_text())

    def test_dispatch_self_recursion_and_term_signal(self):
        self.assertEqual(
            self.run_installer("--owner", "example-user", "--no-claude-attribution").returncode,
            0,
        )
        self.deny.write_text("work-org\n")
        hooks = self.xdg / "groundwork" / "hooks"
        repo = self.t / "self-rec-repo"
        repo.mkdir()
        self.assertEqual(self.git(repo, "init", "-q", "-b", "main").returncode, 0)
        self.assertEqual(
            self.git(repo, "remote", "add", "origin", "https://github.com/example-user/demo.git").returncode,
            0,
        )
        local_hooks = repo / ".git" / "hooks"
        local_hooks.mkdir(parents=True, exist_ok=True)
        # Symlink repo-local commit-msg back to dispatch: must not recurse infinitely.
        os.symlink(hooks / "dispatch", local_hooks / "commit-msg")
        (repo / "f").write_text("hi\n")
        self.assertEqual(self.git(repo, "add", "f").returncode, 0)
        c = subprocess.run(
            ["git", "-C", str(repo), "commit", "-q", "-m", "feat: no recursion"],
            env={
                **self.env,
                "GIT_AUTHOR_NAME": "Alice",
                "GIT_AUTHOR_EMAIL": "alice@example.com",
                "GIT_COMMITTER_NAME": "Alice",
                "GIT_COMMITTER_EMAIL": "alice@example.com",
            },
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(c.returncode, 0, c.stderr)

        # SIGTERM during pre-push dispatch exits 143 and cleans up temp file.
        tmpdir = self.t / "hook-tmp"
        tmpdir.mkdir()
        local_pre_push = local_hooks / "pre-push"
        local_pre_push.write_text("#!/bin/sh\nsleep 10\n")
        local_pre_push.chmod(0o755)
        proc = subprocess.Popen(
            [str(hooks / "pre-push"), "origin", "https://github.com/example-user/demo.git"],
            cwd=repo,
            env={**self.env, "TMPDIR": str(tmpdir)},
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        try:
            # Wait briefly for dispatch to create its mktemp file and block on stdin/cat.
            deadline = time.time() + 5.0
            while time.time() < deadline and not list(tmpdir.iterdir()):
                time.sleep(0.05)
            os.killpg(proc.pid, signal.SIGTERM)
            rc = proc.wait(timeout=5)
        finally:
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                if stream is not None:
                    stream.close()
        self.assertEqual(rc, 143)
        self.assertEqual(list(tmpdir.iterdir()), [])

    def test_claude_settings_symlinks(self):
        # Valid symlink to dotfiles target stays a symlink; .bak.N respects lexists.
        dotfiles = self.t / "dotfiles"
        dotfiles.mkdir()
        real_settings = dotfiles / "settings.json"
        real_settings.write_text('{"theme": "light"}\n')
        os.symlink(dotfiles / "nonexistent-bak", dotfiles / "settings.json.bak.1")
        self.claude.mkdir(parents=True)
        link_settings = self.claude / "settings.json"
        os.symlink(real_settings, link_settings)

        r = self.run_installer("--owner", "example-user", "--claude-attribution")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(link_settings.is_symlink())
        self.assertEqual(os.path.realpath(link_settings), os.path.realpath(real_settings))
        self.assertEqual(json.loads(real_settings.read_text())["attribution"], {"commit": "", "pr": ""})
        self.assertTrue((dotfiles / "settings.json.bak.2").is_file())

        # Dangling symlink fails closed and is left untouched.
        link_settings.unlink()
        os.symlink(dotfiles / "missing.json", link_settings)
        r_dang = self.run_installer("--owner", "example-user", "--claude-attribution")
        self.assertEqual(r_dang.returncode, 1, r_dang.stdout + r_dang.stderr)
        self.assertIn("dangling symlink", r_dang.stderr)
        self.assertTrue(link_settings.is_symlink())
        self.assertFalse(link_settings.exists())
        d_dang = self.run_installer("--owner", "example-user", "--doctor")
        self.assertEqual(d_dang.returncode, 1, d_dang.stdout)
        self.assertIn("dangling symlink", d_dang.stdout)

    def test_directory_guard_rejected(self):
        guard_dir = self.t / "guard-dir"
        guard_dir.mkdir()
        r = self.run_installer("--owner", "example-user", "--guard", str(guard_dir), "--no-claude-attribution")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("not an executable file", r.stderr)
        d = self.run_installer("--owner", "example-user", "--guard", str(guard_dir), "--no-claude-attribution", "--doctor")
        self.assertEqual(d.returncode, 1, d.stdout)
        self.assertIn("FAIL: guard not an executable file", d.stdout)

    def test_conflicting_hookspath_preflight_does_not_mutate_gitconfig(self):
        self.assertEqual(
            self.run_installer(
                "--owner", "example-user",
                "--user-email", "alice@example.com",
                "--no-claude-attribution",
            ).returncode,
            0,
        )
        include_file = self.xdg / "groundwork" / "commit-guard.gitconfig"
        before = include_file.read_text()
        (self.t / ".gitconfig").write_text("[core]\n\thooksPath = /tmp/foreign-hooks\n")
        r = self.run_installer(
            "--owner", "example-user",
            "--user-email", "mutated@example.com",
            "--no-claude-attribution",
        )
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("conflicting global core.hooksPath", r.stderr)
        self.assertEqual(include_file.read_text(), before)


if __name__ == "__main__":
    unittest.main()
