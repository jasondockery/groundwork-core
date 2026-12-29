# Commit identity

One contract for every Groundwork environment: commits carry no agent
attribution and no alternate-account identity. Core owns the contract, the
reference checker ([`commit-guard/commit-identity-guard.sh`](../commit-guard/commit-identity-guard.sh)),
and the canonical cross-platform installer and verifier
([`commit-guard/install-commit-guard.sh`](../commit-guard/install-commit-guard.sh)).
Each environment repo calls the installer with its own owners and identity
settings (see the core boundary below).

## Rules

1. Reject any `Co-authored-by:` line in a commit message, in any letter case.
2. Reject a commit whose author or committer matches the local denylist.
3. Allow an optional `Agent-Session: <id>` trailer for audit.
4. Apply the same rules to every commit in a pushed range (`pre-push`), so a
   commit made with hooks off, or by a tool that bypassed them, is caught.

Not rules: the personal email address is not rejected, and a global noreply
`user.email` is not forced.

## Denylist

A plain text file outside every repository, never committed:

- default path `~/.config/groundwork/commit-denylist` (honors `XDG_CONFIG_HOME`);
- override with `GROUNDWORK_COMMIT_DENYLIST`;
- one case-insensitive substring per line, matched against `Name <email>` of the
  author and of the committer; blank lines and `#` lines are ignored;
- a missing or empty file turns the identity rule off in passive git hook modes
  (`commit-msg`, `pre-push`) so unconfigured machines are not blocked, while
  explicit CLI modes (`check-commit`, `check-range`) fail closed (exit `1`) if
  the denylist is missing, unreadable, or has zero active rules. `doctor`
  reports the denylist state.

The repo holds only the format ([`commit-denylist.example`](../commit-guard/commit-denylist.example)).
Alternate account names and organization names stay in the local file.

## Hooks and standalone checks

`commit-identity-guard.sh commit-msg "$1"` as the `commit-msg` hook; also checks
the identity git would record. `commit-identity-guard.sh pre-push "$@"` as the
`pre-push` hook. `commit-identity-guard.sh doctor` verifies the settings below
where they can be read.

For manual verification, code review, and pre-PR checks -- especially in
upstream OSS clones before an owned remote is configured or when pushing to a
transient fork URL -- two standalone modes run the same commit check without
requiring hooks to be installed:

- `commit-identity-guard.sh check-commit [<rev>]`: resolves `<rev>` (default
  `HEAD`) to a commit and verifies its message (no `Co-authored-by:` line) and
  both its `Author` and `Committer` headers against the local denylist. Fails
  closed (exit `1`) if the denylist is missing, unreadable, or has zero active
  rules, or if `<rev>` does not resolve to a commit.
- `commit-identity-guard.sh check-range <rev-list-arg>...`: checks every commit
  returned by `git rev-list <rev-list-arg>...` (for example
  `commit-identity-guard.sh check-range origin/main..HEAD`). Fails closed
  (exit `1`) if the denylist is missing, unreadable, or has zero active rules,
  or if `git rev-list` fails. To prevent accidental full-history walks or
  flag-smuggling in deep upstream repositories, `check-range` rejects `--`,
  any `-*` option other than exact `--not`, and unbounded single-tip arguments
  (such as `HEAD`, `HEAD^`, `HEAD~1`, `HEAD^@`, or `HEAD^{/a..b}`) with exit
  `64`; pass an explicit bounded range or exclusion (`A..B`, `A...B`,
  `^base tip`, `tip --not base`, or `rev^!`), or use `check-commit <rev>` for
  one commit.

For every pushed ref, `pre-push` checks the commits that the pushed-to remote
does not already have: the local tip, minus the remote's old tip when it is
known locally, minus that remote's tracking refs (`git rev-list <local> ^<old>
--not --remotes=<remote>`). The same rule covers a new branch, an update, and a
force-push. Commits already on that remote are not checked again. That matters
when a PR branch merges `main`: GitHub squash merges can add a
`Co-authored-by:` trailer to commits on `main`, and the guard must not block a
branch for carrying them. Deleting a ref checks nothing.

Only the pushed-to remote's tracking refs count. A commit fetched from another
remote (a work remote, an upstream, a fork) is still checked when it is pushed
here, so the denylist keeps another identity's commits off the owner's
remotes.

The check fails closed. Missing remote-tracking refs (never fetched, or
deleted) mean more commits are checked, not fewer. A commit that is on the
remote but not fetched yet is checked as well. That is stricter than needed
and accepted: run `git fetch` and push again. If git cannot compute the list,
the push is refused.

Pushing straight to a URL, such as `git push https://example.com/repo.git main`,
gives the hook no remote name. Git has no remote-tracking refs for a bare URL,
so a new ref there checks all reachable history, and an old commit that matches
the denylist or carries a co-author trailer blocks every such push. Push to a
named remote instead (`git remote add origin <url>`, then `git push origin`),
which checks only commits not already on that remote.

## Repository scope

Environment repos scope the hooks to the owner's own repositories with
`includeIf "hasconfig:remote.*.url:<pattern>"` entries (git 2.36 or newer),
one per line of [`owner-remote-patterns`](../commit-guard/owner-remote-patterns):

```
https://github.com/<owner>/**
git@github.com:<owner>/**
ssh://git@github.com/<owner>/**
*:<owner>/**
ssh://*/<owner>/**
```

Each owner letter is written as a case class (`[jJ]`), so either case
matches, and the `/` after the owner keeps a look-alike such as `<owner>2`
out. In these patterns `*` never matches `/`. That is why `*:<owner>/**`
covers any scp-style host alias (`git@github-personal:<owner>/repo`), and
also why none of the first four patterns covers an ssh:// URL with a port.
`ssh://*/<owner>/**` closes that gap. It covers `ssh://git@github.com:22/<owner>/...`,
`ssh://git@ssh.github.com:443/<owner>/...` and ssh:// host aliases. It accepts
any host, the same way `*:` already does. Running the guard on a non-GitHub
remote is harmless, because it only checks. It makes
`ssh://git@github.com/<owner>/**` redundant, but that line stays so an
environment that only adds the new pattern does not need to remove anything.

Accepted gaps, still unguarded: `https://` with a port or with userinfo
(`https://user@github.com/<owner>/...`), and `git+ssh://` or `ssh+git://`
schemes. Git does not write these forms itself. A remote set to one of them
does not get the hooks.

## Multi-account personal and OSS routing

On a machine whose global `user.email` defaults to a work account (`work-org`),
passing `git commit --author="Personal Name <personal@example.com>"` alone is
not enough: `--author` sets only the `Author` header and leaves the `Committer`
header on the global `user.email`. The guard checks both `Author` and
`Committer`, so a commit made with `--author` alone still leaks the work email
and fails `commit-msg`, `pre-push`, `check-commit`, and `check-range`.

Environment repos that scope hooks with `owner-remote-patterns` can solve this
at the git config layer by pairing `[user] email = <personal_email>` alongside
`[core] hooksPath` in `commit-guard.gitconfig`, and generating the
`includeIf "hasconfig:remote.*.url:..."` rules across both:

- the personal `<owner>` (for example `personal-user`), and
- any GitHub owners mapped to the personal account in
  `github-https-accounts.conf` (for example an upstream `oss-org`).

With both `[core] hooksPath` and `[user] email` in `commit-guard.gitconfig`:

- personal repositories (`personal-user/*`), Fork-and-Pull clones that have a
  personal fork remote, and clones of mapped upstream OSS organizations
  (`oss-org/*`) automatically bind both `Author` and `Committer` to the
  personal identity and activate the guard hooks;
- work repositories (`work-org/*`) do not match any of those patterns and keep
  their global work identity untouched.

For one-off upstream clones whose owner is not mapped yet (and before a
personal fork remote is added), set both `GIT_AUTHOR_EMAIL` and
`GIT_COMMITTER_EMAIL` (or local `git config user.email`) and verify with
`commit-identity-guard.sh check-range origin/main..HEAD` before pushing.

## Agent attribution settings

Turn attribution off at the source and let the hooks be the backstop.

- Claude Code, `~/.claude/settings.json` (checked against the settings
  reference on 2026-10-30): `"attribution": {"commit": "", "pr": ""}`. This
  replaces the deprecated `includeCoAuthoredBy`. A separate
  `attribution.sessionUrl` key controls the claude.ai session link on cloud and
  Remote Control commits. Reports exist of trailers surviving empty values, so
  the hooks matter.
- Cursor: turn commit and PR attribution off in its settings. This is a UI
  setting; `doctor` cannot read it.
- Codex: uses the configured git identity. Confirm `git config user.name` and
  `user.email` are set; `doctor` checks that.

## Installer and verifier

[`commit-guard/install-commit-guard.sh`](../commit-guard/install-commit-guard.sh)
is the canonical Bash 3.2+ installer and read-only verifier for macOS, Linux,
and WSL2:

```sh
commit-guard/install-commit-guard.sh \
  --owner example-user \
  --accounts-file ~/.config/groundwork/github-https-accounts.conf \
  --account example-user \
  --user-email alice@example.com \
  --user-name "Alice Example"
```

Key options and behavior:

- `--owner OWNER` (repeatable): validates the GitHub owner, deduplicates
  case-insensitively, and expands `<owner>` across every pattern in
  `owner-remote-patterns`.
- `--accounts-file PATH --account ACCOUNT`: parses `OWNER=ACCOUNT` lines
  (ignoring `#` comments and whitespace) and adds every owner mapped to
  `ACCOUNT` to the guarded owner set.
- `--guard PATH`: overrides the path to `commit-identity-guard.sh` (defaults to
  the canonical physical path of the sibling script).
- `--user-email EMAIL` / `--user-name NAME`: writes `[user]` alongside
  `[core] hooksPath` in `~/.config/groundwork/commit-guard.gitconfig` so
  matched repositories automatically set both `Author` and `Committer`.
- `--claude-attribution` / `--no-claude-attribution`: defaults to configuring
  missing `attribution.commit=""` and `attribution.pr=""` in
  `${CLAUDE_CONFIG_DIR:-~/.claude}/settings.json` (backing up an existing file
  to `.bak.N` before modifying it).
- `--doctor` / `--check`: read-only verification of git >= 2.36,
  `owner-remote-patterns`, `hooks/dispatch` and all 28 standard git hook
  symlinks, `commit-guard.gitconfig`, global `includeIf` entries (including
  stale-entry detection and ordering after `[user]`), absence of unconditional
  global `core.hooksPath`, Claude Code attribution settings (unless
  `--no-claude-attribution`), and denylist status. Exits `0` when healthy and
  `1` on broken wiring without mutating any files.
- Idempotent and safe: silent exit `0` when nothing changed, forwards all 28
  standard git hooks to repo-local hooks after running `commit-msg` and
  `pre-push` through `commit-identity-guard.sh`, prunes stale Groundwork
  `includeIf` entries when owners change, and honors the
  `${XDG_CONFIG_HOME:-~/.config}/groundwork/commit-guard-off` opt-out flag.

## Core boundary

Core owns the contract, the read-only checker (`commit-identity-guard.sh`), and
the canonical cross-platform installer/verifier (`install-commit-guard.sh`) so
environment repos do not duplicate hook dispatch or `includeIf` wiring logic.
Each environment repo supplies its machine-specific owners, optional `[user]`
identity, and local denylist (which always stays outside every repository).
