# Commit identity guard

Reference implementation and canonical installer for the contract in
[docs/commit-identity.md](../docs/commit-identity.md). Environment repos invoke
`install-commit-guard.sh` from the `core` pin with their own owners and
optional identity settings.

- `commit-identity-guard.sh`: read-only checker supporting `commit-msg`,
  `pre-push`, `check-commit`, `check-range`, and `doctor` modes. Use
  `check-commit [<rev>]` (default `HEAD`) or `check-range <range>` (for example
  `origin/main..HEAD`) to verify both `Author` and `Committer` headers and
  commit messages in any clone, including upstream OSS checkouts before hooks
  or owned remotes are configured. Both explicit CLI modes fail closed if the
  denylist is missing, unreadable, or has zero active rules, and `check-range`
  rejects unbounded single-tip or bulk-selector invocations with exit `64`.
- `install-commit-guard.sh`: idempotent Bash 3.2+ installer and `--doctor` /
  `--check` verifier for macOS, Linux, and WSL2. Installs the 28-hook
  dispatcher, generates `commit-guard.gitconfig` (`core.hooksPath` plus
  optional `[user]` `email`/`name`), manages scoped `includeIf` entries in
  global git config (pruning stale Groundwork entries when owners change), and
  optionally configures Claude Code attribution settings.
- `commit-denylist.example`: the denylist format. The real file lives outside
  every repo.
- `owner-remote-patterns`: the `includeIf hasconfig:remote.*.url` patterns that
  scope `commit-guard.gitconfig` (`core.hooksPath` and, on multi-account
  machines, personal `[user] email`) to the owner's repositories and any
  personal-mapped upstream OSS organizations.
