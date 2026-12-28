# GitHub over HTTPS, one gh account per owner

Reference scripts that route GitHub HTTPS credentials to a gh account by
repository owner. Environment repos call them from the `core` pin. This
directory holds no account names; the installer passes the map in, and it
lives in a Groundwork-owned git config file.

- `owner-credential-helper.sh`: the git credential helper.
- `gh-owner-wrapper.sh`: lightweight owner-routed wrapper for the `gh` CLI.
- `setup-github-https.sh`: idempotent setup. Installers call it.
- `check-github-https.sh`: read-only doctor with `ok:`, `FAIL:` and `fix:`
  lines; exits 1 on any failure.
- `github-https-lib.sh`: shared by setup and the doctor; not run directly.

## Why

On 2026-11-04 SSH to GitHub failed on all three machines while HTTPS through
gh kept working, so HTTPS is the agent default. Some machines keep more than
one gh account logged in on purpose, and `gh auth git-credential` only serves
the active one; a username in the remote URL does not pick the account, and
GitHub's redirect drops it anyway. The owner helper picks the account from who
owns the repository, wherever the clone lives.

## What the helper answers

| Request | Result |
|---|---|
| github.com (any case, with or without `:443`), owner mapped, gh has a token for the account | `username=<account>`, `password=<token>` |
| github.com, owner mapped, no token (logged out, gh missing), or git cannot read the config | `quit=1`: git stops with "credential helper ... told us to quit", and one stderr line names the owner, the account and the fix |
| github.com, owner not mapped (or starts with a digit), `ghaccount.default` set | the default account's token, failing closed with `quit=1` exactly like a mapped owner |
| github.com, owner not mapped, or not mappable, no `ghaccount.default` | nothing; gh's helper answers with the active account |
| another host, or an empty or missing `path=` | nothing |

A mapped owner fails closed on purpose: falling through would fetch or push as
whichever account happens to be active. The token goes only to the protocol's
stdout. `store` and `erase` do nothing.

The helper reads `ghaccount.*` and `groundwork.ghPath` with
`git config --global --includes`, run from outside any repository, so neither a
repository's own config nor an `includeIf` for its directory can choose an
account.

## What setup writes

```sh
core/git-credential/setup-github-https.sh \
  --map jasondockery=jasondockery --map example-org=work-account
```

Setup writes exactly two things:

1. **Its own file**, `${XDG_CONFIG_HOME:-~/.config}/groundwork/github-https.gitconfig`,
   regenerated from the arguments alone (so the installer passes the whole map
   every time):

   ```ini
   # Written by groundwork-core git-credential/setup-github-https.sh; rerun it to change.
   [credential "https://github.com"]
   	useHttpPath = true
   	helper =
   	helper = /home/me/.local/share/groundwork/git-credential/owner-credential-helper.sh
   	helper = !/home/me/.local/share/mise/shims/gh auth git-credential
   [ghaccount]
   	jasondockery = jasondockery
   	example-org = work-account
   ```

   The content is staged to a temp file and renamed over the target only when
   the bytes differ, while a single hard-linked `<file>.lock` guards the whole
   run (file writes and the `include.path` update). Ctrl+C or SIGTERM stops
   before the rename and cleans up only its own lock, so the old file stays
   whole and no stale lock is left behind. A second concurrent setup that finds
   the lock stops and prints the `rm -f` for a stale one, so concurrent runs
   cannot duplicate the include line.
2. **One include line**, `include.path = <that file>`, added with
   `git config --global --add` (git's own locked writer) only when the global
   config does not already include it. When the global file is a symlink or
   managed by chezmoi, setup does not touch it: it prints the `[include]` lines
   to add to the source and exits 1.

It also installs the helper to
`${XDG_DATA_HOME:-~/.local/share}/groundwork/git-credential/owner-credential-helper.sh`
(mode 0755, skipped when the bytes match; `--helper PATH` uses another one),
optionally installs `gh-owner-wrapper.sh` to `<DIR>/gh` when
`--install-gh-wrapper DIR` is passed (mode 0755, atomic, idempotent, and
refuses to overwrite a non-Groundwork `gh` file or symlink),
sets `gh config set git_protocol https` only when `git_protocol` is not already
`https`, and verifies that no later `[credential "https://github.com"]` block
after the include shadows the owned file and that every mapped owner passes the
nonce probe. A second run with the same arguments writes nothing and says so.
Run the doctor to verify repositories too.

The empty `helper =` resets the helper list, so a helper from a wider scope
cannot answer first. On macOS that is the `osxkeychain` helper Apple's and
Homebrew's git configure system-wide; without the reset it could serve a cached
token for the wrong account.

gh is found in this order: `GROUNDWORK_GH` (absolute path only), the global
`groundwork.ghPath` (absolute path only), the mise shim
`~/.local/share/mise/shims/gh`, trusted system locations
(`/opt/homebrew/bin/gh`, `/home/linuxbrew/.linuxbrew/bin/gh`,
`/usr/local/bin/gh`, `/usr/bin/gh`), and finally absolute `PATH` entries
appearing strictly after the wrapper's own directory (relative and empty
`PATH` entries are ignored). When the resolved `gh` is a mise shim
(`*/mise/shims/gh`), lookup prefers the underlying installed binary (e.g.
`.../mise/installs/gh/latest/.mise-bins/gh` or `mise which gh`, falling back
to the shim only if no direct binary is found) so a directory's `mise.toml`
cannot re-inject `GH_TOKEN` and override the wrapper's chosen token.
To pin a non-shim binary, set `GROUNDWORK_GH` or
`git config --global groundwork.ghPath /path/to/gh`.

### Managed gitconfigs

When `~/.gitconfig` is generated (groundwork-mac renders it from
`home/dot_gitconfig.tmpl`) or is a symlink, add the include to the source and
drop the template's own github.com helper chain, which would otherwise override
this one:

```ini
[include]
	path = ~/.config/groundwork/github-https.gitconfig
```

Then rerun setup; it finds the include and has nothing more to do.

## Map keys

`ghaccount.<owner>` is a git config key, so the owner must start with a letter
and hold only letters, digits and hyphens; git compares it without regard to
case, as GitHub does. Setup rejects other owners, and an owner that starts with
a digit falls through to gh's active account (or to `ghaccount.default`).

## Default account for unmapped owners

`ghaccount.default` is a reserved key, off unless set. On a machine where
gh's active account may be an employer account, set it to the account that
should read public and third-party repositories and run ownerless commands:

```sh
core/git-credential/setup-github-https.sh \
  --map personal-user=personal-user --map work-org=work-user \
  --map default=personal-user
```

or `git config --global ghaccount.default personal-user`. With it set:

- an explicit `ghaccount.<owner>` still wins and never falls back to the
  default, even when its own token is missing;
- an unmapped github.com owner (`oss-org/project`, or a leading-digit owner
  that cannot be mapped) uses the default account, in both the credential
  helper and the `gh` wrapper;
- ownerless `gh` commands (`gh search ...`, `gh status`, bare `gh repo list`,
  or `gh api user` outside any repository) use the default account, unless
  the caller already set `GH_TOKEN` or `GITHUB_TOKEN`;
- the wrapper never falls back to gh's active account for a github.com
  target: a mapped or default account with no token, an account value that is
  not an account name, a global config git cannot read, or one command naming
  two GitHub owners exits 4 with one stderr line and the fix, and the helper
  answers `quit=1`;
- non-github.com targets (`GH_HOST`, `--hostname`, `-R ghe.example.com/...`,
  a GitLab `origin`) and `gh auth ...` still pass through untouched.

Unset or empty, behavior is unchanged: unmapped owners and ownerless commands
use gh's active account, and the wrapper passes through when a mapped
account has no token. Because the key is reserved, a GitHub owner literally
named `default` always uses the default account. The doctor probes `default`
like any mapped owner; in-repository checks still report unmapped owners as
skipped.

## Rotate or replace a token

gh holds the token, so rotating it in gh is enough. `gh auth refresh` acts on
the active account and has no `-u` flag (gh 2.103), so either sign in again as
that account (`gh auth login -h github.com --git-protocol https`), or
`gh auth switch -h github.com -u <account>`, `gh auth refresh -h github.com`,
and switch back. To add an account, log in, add `--map <owner>=<account>` to
the installer's call, and rerun it.

## Doctor

```sh
core/git-credential/check-github-https.sh --root ~/code ~/worktrees/repo/lane
```

The doctor asks git instead of modelling git's config rules. It checks:

- the owned file is included from the global config, and no later
  `[credential "https://github.com"]` block after the include shadows it;
- the helper the owned file names exists and is executable;
- every mapped account is logged in to gh (only account names are read from
  `gh auth status`; its text is never printed);
- routing: `git credential fill` in nonce-probe mode
  (`GROUNDWORK_CREDENTIAL_PROBE=<nonce>`, with `GIT_TERMINAL_PROMPT=0`,
  `GIT_ASKPASS=true`, and `GCM_INTERACTIVE=never`) must return the mapped
  account and the exact probe nonce. In probe mode the owner helper answers
  without calling `gh`, so a fallback helper cannot pass even when the mapped
  account is also the active `gh` account. Outside any repository, the doctor
  probes every mapped owner (`https://github.com/<owner>/groundwork-doctor-probe.git`).
  Inside each repository given or found up to three levels under each
  `--root`, the doctor inspects the repository's GitHub remote URLs (both
  HTTPS and SSH forms) and probes only the mapped account(s) for the GitHub
  owner(s) that repository actually points to, using the repository's real
  remote paths so URL-specific overrides are caught. If a repository has
  GitHub remotes for several mapped owners, each distinct mapped owner is
  checked. Repositories with no GitHub remote or only unmapped GitHub owners
  are not asserted against another owner's account; the doctor prints an
  informational `ok: ... (skipped)` line and exits 0. Only usernames matching
  `^[A-Za-z0-9-]+$` are ever printed; any other username is redacted, and any
  real password from a fallback helper is never stored or printed. `fill`
  stores nothing, and the doctor never calls `approve` or `reject`. It does
  run the configured helpers, which may have side effects such as a keychain
  prompt; the reset in the chain keeps earlier helpers out.

Anything that overrides the owned file, such as a later `useHttpPath = false`
or a leftover chain from `gh auth setup-git`, shows up as the wrong username,
with a fix line that lists the credential and map config and where each value
comes from.

## Owner-routed `gh` CLI wrapper

`owner-credential-helper.sh` routes `git` over HTTPS, but bare `gh` commands
(`gh pr`, `gh issue`, `gh repo`, etc.) use whichever `gh` account is currently
active unless `GH_TOKEN` is set. `gh-owner-wrapper.sh` closes that gap without
changing `gh`'s active account:

1. **Real `gh` resolution and re-entry circuit breaker (never recurses)**:
   both `gh-owner-wrapper.sh` and `owner-credential-helper.sh` fail closed
   with exit 127 and zero child spawns if `GROUNDWORK_GH_WRAPPER_SEEN=1` is
   set on entry. Internal probes (`real_gh auth token`, `mise which gh`) run
   with `GROUNDWORK_GH_WRAPPER_SEEN=1` so they can never re-enter the wrapper,
   while the final `exec` of `real_gh` leaves `GROUNDWORK_GH_WRAPPER_SEEN`
   unset (so legitimate nested `gh` calls and `git` credential lookups keep
   working) and instead increments a bounded `GROUNDWORK_GH_WRAPPER_DEPTH`
   counter (fail closed at depth 5). Lookup checks `GROUNDWORK_GH` (absolute
   only), global `groundwork.ghPath` (absolute only), the mise shim
   `~/.local/share/mise/shims/gh`, trusted system locations
   (`/opt/homebrew/bin/gh`, `/home/linuxbrew/.linuxbrew/bin/gh`,
   `/usr/local/bin/gh`, `/usr/bin/gh`), and then absolute `PATH` entries
   strictly after `dirname "$self"` (or after the first Groundwork wrapper on
   `PATH` when invoked outside `PATH`), rejecting relative and empty `PATH`
   entries and skipping any Groundwork `gh` wrapper (by inode identity and by
   the `# groundwork-gh-owner-wrapper` marker in its first two lines,
   including symlinks and separate copies). When the resolved `gh` is a mise
   shim (`*/mise/shims/gh`), it prefers the underlying installed binary
   (falling back to the shim only if no direct binary is found) so `mise.toml`
   cannot override `GH_TOKEN`. `owner-credential-helper.sh gh-path` and
   `setup-github-https.sh` apply the same wrapper, trusted-path, and
   mise-shim resolution so setup always records the real `gh` binary.
2. **Environment tokens and non-`github.com` hosts win**: if `GH_TOKEN` or
   `GITHUB_TOKEN` is already set and non-empty, or if `GH_HOST` or
   `--hostname` targets a host other than `github.com` (case-insensitive), the
   wrapper leaves the environment untouched and `exec`s the real `gh`.
3. **`gh auth ...` always passes through**: `gh auth status`, `gh auth login`,
   `gh auth token`, `gh auth switch`, etc. are always `exec`d directly to the
   real `gh` with no token injection.
4. **Owner resolution**: follows precedence
   `-R`/`--repo` > `GH_REPO` > explicit target in argv > (repo-scoped commands
   only) the current repository's `origin` remote (HTTPS, `ssh://`/`git+ssh://`,
   `git://`, or SCP-like SSH; non-`github.com` SSH host aliases matching
   `[A-Za-z0-9._-]` without a leading `-` are resolved offline with `ssh -G` and
   accepted when their effective `hostname` is `github.com`):
   - `-R`/`--repo` accepts `[HOST/]OWNER/REPO` or a GitHub HTTPS/SSH URL
     (including `-R=OWNER/REPO`, stopping at `--` and consuming values of
     subcommand-specific and globally unambiguous value-taking flags so
     boolean short flags like `-s`/`-a`/`-f` are never misread on commands
     where they are boolean).
   - Explicit argv targets recognized before falling back to `origin`:
     positional GitHub URLs (without whitespace) on target-URL commands (`pr`,
     `issue`, `browse`, and `repo` target subcommands), `gh api
     [/]repos/<owner>/...`, `/orgs/<owner>/...`, `/users/<owner>/...`, `gh
     repo <subcmd> <owner>/<repo>` (`view`, `clone`, `fork`, `edit`, `delete`,
     `archive`, `unarchive`, `sync`, `set-default`, `create`/`new`), `gh repo
     list|ls <owner>`, and `--owner <owner>` / `--owner=<owner>`. If multiple
     explicit targets disagree on owner, or an explicit target is unmapped or
     non-`github.com`, the wrapper passes through without falling back to
     `origin`.
   - Global and authenticated-user commands (`gh search`, `gh gist`, `gh
     status`, `gh org`, `gh project`, `gh ssh-key`, `gh gpg-key`, bare `gh
     repo list|ls`, `gh repo create|new` without `OWNER/`, and `gh repo
     gitignore|license`) never fall back to the current directory's `origin`
     remote when no explicit owner/repo/URL is given; they pass through
     unchanged.
5. **Global-only map lookup**: looks up `ghaccount.<owner>` (case-insensitive)
   with `git config --global --includes` from outside any repository, so a
   repository's local `.git/config` or `includeIf` cannot choose the account.
6. **Token injection and pass-through**: resolves the token via
   `real_gh auth token --hostname github.com --user <account>` and `exec`s the
   real `gh` with `GH_TOKEN` set, preserving argv, stdin/stdout/stderr, exit
   code, and signal semantics, and never printing tokens. When not in a git
   repo and no `-R` is given, when the target is not `github.com`, when the
   owner is unmapped, when `gh` has no token for the mapped account, or on any
   parsing doubt, it passes through cleanly to the real `gh` without setting
   `GH_TOKEN`. With `ghaccount.default` set, unmapped owners and ownerless
   commands use that account and an unresolvable github.com account fails
   closed instead (see [Default account for unmapped
   owners](#default-account-for-unmapped-owners)).

### Installing the wrapper

Platform repos can either:

- pass `--install-gh-wrapper <dir>` to `setup-github-https.sh` (for example,
  `~/.local/bin` or another directory earlier on `PATH` than the real `gh`);
  setup installs `gh-owner-wrapper.sh` atomically as `<dir>/gh` (mode 0755),
  refuses to overwrite an existing non-Groundwork `gh` file or symlink, and
  still records the real `gh` binary in `github-https.gitconfig`; or
- copy or symlink `core/git-credential/gh-owner-wrapper.sh` to `<dir>/gh`
  directly in the platform repo's own installer.

## Calling it from a platform repo

The installer runs `setup-github-https.sh` with its owner map after gh is
installed and logged in, and its doctor runs `check-github-https.sh --root
<code dirs>`. Account names stay in the platform repo or on the machine.
Removing the setup means deleting the owned file, its `include.path` line
(`git config --global --unset include.path <file>`), and the installed helper.

## Testing

`tests/test_git_credential.py` runs real git and these scripts with a temp
HOME and config, a fake gh, and a fake keychain helper. Credential tests never
reach the network: every proxy setting points at a closed local port, and one
assertion proves a real `git ls-remote` fails there.

## Follow-ups

Left out to keep this to routing plus the doctor:

- rewriting SSH remotes to HTTPS (`insteadOf`, SSH host aliases) and checking
  for SSH remotes and `pushInsteadOf`;
- a static check for helpers that run after gh's and would be sent tokens on
  approve, which `fill` cannot show;
- warning when a rerun drops an owner from the map;
- a configurable location for the owned file.
