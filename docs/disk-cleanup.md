# Disk cleanup

One contract for every Groundwork environment: regular cleanup keeps a machine's disk healthy, and it cannot reach data that matters. Core owns the rules, the never-touch list, the thresholds, the report, and the dry run. The helper is [`disk-cleanup/disk-cleanup.sh`](../disk-cleanup/README.md). Each environment repo calls it in place from the `core` pin at the end of `update-all`, with a steps file for its own commands.

## Three levels

| Level | What it means | Steps |
|---|---|---|
| Automatic | Runs without asking. Removes only what its tool can rebuild, so nothing is lost. | Package-manager caches, `npm cache clean --force` when its `_cacache` is over 3 GiB, pinned to the cache path it checked, `mise cache clear` for download archives (never touching installed runtimes or shims under `~/.local/share/mise`), `pnpm store prune` for unreferenced store packages, `docker builder prune` for cache unused for over 168 hours (a week), stale `~/.t3/scratch` entries older than 7 days with no dirty/unpushed Git work or live processes, and platform steps such as `xcrun simctl delete unavailable` |
| Ask first | Shows the size, defaults to no, and needs a terminal. | `docker image prune --all`, simulator runtimes older than the newest per platform, and emptying the Trash |
| Report only | Reads and prints. | Free space, the 10 biggest folders under `~` and `~/code` (plus `~/.cache` when it is at least 5 GiB), AI-agent workspace/session footprints (`~/.t3/worktrees`, `~/.t3/scratch` distinguishing prunable stale entries from older entries kept for active handles, symlinks, or dirty/unpushed Git work, `~/.t3/logs`, `~/.claude/projects` when present), a read-only `Legacy pnpm store` note when `~/.pnpm-store` coexists with a different active pnpm store, read-only warnings for stray Git checkouts in top-level or one-level nested directories under `~/.cache` or `$XDG_CACHE_HOME` (excluding known package-manager and editor-plugin cache roots: `yay`, `paru`, `uv`, `pip`, `pre-commit`, `cargo`, `go`, `Homebrew`, `nvim`, and `tmux`), and extra paths such as iPhone backups |

Nothing asks without a terminal: an ask-first step prints its size and how to clear it by hand. Only `y` or `yes` is a yes. Nothing runs until every question is answered, and a question nobody answers within 300 seconds means no. A step is checked again just before it acts, and it stops if what the question covered, or the size it stated, has changed.

The report warns when less than 15% of the volume holding the home folder is free. A size that cannot be measured is reported as unknown and is never called healthy.

A failed step is named at the end, and the next run tries again. It does not fail `update-all`. The shared steps' levels are fixed: a steps file cannot make `trash` or `docker-images` automatic, or take a Docker, mise, npm, or pnpm step off the test-run lane.

## Never touched

Cleanup never deletes, moves, or prunes these, or anything inside them:

- `~/.t3`, `~/.aws`, `~/.ssh`, and `~/.config/gh`
- Docker volumes: never `docker volume prune` or `docker system prune --volumes`, and never the VM or data folder that holds them (`~/.colima`, `~/.lima`, Docker Desktop's container, `/var/lib/docker`)
- Any pnpm store: only `pnpm store prune` may change one
- Any tool that can delete container volumes or the VM that holds them, such as `podman`, `docker-compose`, `colima`, or `limactl`, which can never be named as a cleanup command
- The contents of any repo checkout or its `.git`, including `~/code`.

The helper screens every cleanup command against this list before running it. A folder that contains a listed path is refused too, and a symlink cannot hide one. A command runs only when the helper or a steps file names it exactly, so any other subcommand of the same tool is refused. Where a named form takes further arguments, each one is checked when it runs, including a bare word, because cleanup runs from the home folder. A shell, an interpreter, a wrapper such as `env` or `nice`, or a file remover such as `rm` can never be named, because what it would touch cannot be checked. Cleanup goes through the tool that owns the cache. `sudo` is allowed only as `sudo -n COMMAND`, so a step never asks for a password. A step that needs it checks `dc_sudo_active` in its plan, and without active permission it stays not available and says what to run by hand.

Emptying the Trash is one helper-owned exception to going through a cache-owning tool: it asks first (showing the count and size, defaulting to no) and uses the helper's own removal (`rm -rf`) from inside the verified Trash folder, so a path swapped for a symlink afterwards cannot redirect it. When the Trash holds 0 KiB to free, the step reports nothing to clear and does not ask. Any trashed folder that holds a `.git` entry at any depth (matched case-insensitively) or could not be fully searched stays in the Trash, and the run says so. Other items already moved to the Trash — including a trashed pnpm store, credential folder, or Docker data folder — are not recognized by their original paths and are removed if you confirm emptying the Trash.

Pruning stale `~/.t3/scratch` entries (`t3-scratch`) is the other helper-owned exception: `~/.t3` stays on the never-touch list so no arbitrary command can touch `~/.t3` (threads, state, settings, or `~/.t3/worktrees`). Only the helper's own `t3-scratch` step operates inside the verified `~/.t3/scratch` directory, removing top-level entries only when every file inside is older than 7 days (`GROUNDWORK_T3_SCRATCH_MAX_AGE_DAYS`), no `.git` checkout inside is dirty, stashed, or has unpushed commits, no live process has an open file or `cwd` inside it (when `lsof` is available), and the entry is not a symlink. Symlinks inside `~/.t3/scratch` are never followed outside it. `~/.t3/worktrees`, `~/.t3/logs`, and `~/.claude/projects` are reported read-only and never deleted.

For `mise`, only `mise cache clear` is allowed; arbitrary `mise` subcommands (`exec`, `run`, `prune`, `install`) are refused, the cache path is verified not to overlap `~/.local/share/mise` (or `$MISE_DATA_DIR` / `$XDG_DATA_HOME/mise`), and the step stands down while tests run or `mise` is actively installing or updating.

A pnpm store is recognized by its usual paths, by its shape (a `v<major>` folder holding `files`), and by `pnpm store path`, which runs with downloads turned off. When pnpm is installed and that query fails, the run says so. Only `pnpm store prune` is allowed, and `pnpm-store` stands down while tests run or `pnpm` is actively installing or updating. When a legacy `~/.pnpm-store` directory coexists alongside a different active pnpm store, the report prints a read-only `Legacy pnpm store` line advising you to verify no older worktrees still hardlink or symlink into it before removing it manually.

Cleanup that belongs to one work repo is out of scope: worktrees, repo temp folders, Playwright browsers, and test caches. Each work repo cleans up after itself.

## While tests run

Docker and tool-cache steps stand down, and say why, while a test process runs: vitest, jest, Playwright, or a package manager running tests. The check runs again just before each step acts. If the process list or the patterns cannot be read, a test run cannot be ruled out, so the steps stand down then too. The report still runs. [`test-lanes.tsv`](../disk-cleanup/test-lanes.tsv) holds the patterns. They start at the executable, so a shell or agent whose arguments merely mention a test runner does not count, while the runner it starts does. Installing a runner is not running it. A process the patterns do not recognize is not detected.

## Docker

Cleanup never starts Docker. It acts only on a verified local endpoint and the daemon's own builder, checked again immediately before each prune, and it refuses a set `DOCKER_HOST`, `DOCKER_CONTEXT`, `DOCKER_CONFIG`, or `BUILDX_BUILDER`, because `docker builder prune` acts on the selected builder, which can be remote. When `docker builder prune` frees `0B` because all build cache is newer than the age threshold, the step reports that nothing over that age was cleared (and notes the remaining recent cache size when readable) instead of saying `cleared. Total: 0B`.

## Dry run

`--dry-run` shows what each step would clear and the exact command, and whether a running test would stop it. It runs read-only queries, never asks, and changes nothing. `--report-only` prints only the report.

## Thresholds and deadlines

[`policy.env`](../disk-cleanup/policy.env) holds each value with its reason, and it names the `GROUNDWORK_DISK_*` variable for each value that can be overridden for one run.

| Value | Default | Why |
|---|---|---|
| Low free space | under 15% | Updates and builds start failing well before a disk is full. |
| npm cache | over 3 GiB | A small cache saves real download time. |
| Docker build cache | unused for 168 hours | A week keeps what active work reuses. |
| `~/.t3/scratch` retention | older than 7 days | A week keeps recent scratch sessions available; dirty/unpushed Git work and in-use entries always stay. |
| `~/.cache` breakdown | at least 5 GiB | Surfaces large subfolders under `~/.cache` without auto-pruning anything there. |
| One cleanup command | 900 seconds | A large prune can take minutes. |
| One read-only query | 60 seconds | These answer in seconds when healthy. |
| Folder scan | 120 seconds, up to 8 folders at once | Each folder is measured on its own (clamped to CPU count), so a stopped scan keeps what finished and names what did not. |
| One question | 300 seconds | No answer in time means no. |

Every command runs in its own process group with a hard deadline and a heartbeat. At the deadline or on Ctrl-C, the whole group gets TERM, then KILL. A command run through `sudo -n` belongs to root, so the helper cannot signal it: its deadline or a Ctrl-C ends the run with status 125, and the run says it may still be running. A command that merely exits with a status such as 130 is a failed step, and the run continues; only a signal the run itself received stops it.

Cleanup never runs as root, and it never downloads a package manager or a tool. On a Mac, the folder scan reads your home folder, so macOS may ask your terminal for permission the first time, and a folder it cannot read makes the sizes low, which the report says.

## Override configs

An override config written by an environment repo, such as a systemd drop-in, lists only settings that differ from upstream defaults, each with a comment giving the reason. Copying a whole upstream file hides what was changed and goes stale when upstream moves.

## What an environment repo owns

Its steps file (see [`disk-cleanup/README.md`](../disk-cleanup/README.md)), the commands inside it (Homebrew, pacman, apt, simulators), any override config, and the call from `update-all`. Windows hosts have no `update-all`; [`groundwork-windows`](https://github.com/jasondockery/groundwork-windows) says what applies there.
