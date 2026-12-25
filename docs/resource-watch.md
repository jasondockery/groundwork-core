# Machine-layer resource watch

One contract for every Groundwork environment that watches machine resources
outside individual agent lanes. Core owns the finding format, per-machine
rolling baseline and drift rules, bounded sampling limits, report and notify
paths, and the work-repo machine doctor contract in
[`resource-watch/resource_watch.py`](../resource-watch/resource_watch.py). Each
environment repo (`groundwork-mac`, `groundwork-omarchy-mac-arm64`,
`groundwork-linux`, `groundwork-windows`) adds only its OS collectors, its
OS-specific fixes, and its optional OS notification wrapper.

## Observe and advise only

Resource watch **never acts on its own**:

- It never kills processes.
- It never changes OS settings (such as Spotlight, Time Machine, or indexer
  exclusions).
- It never deletes files outside its own atomic state file updates under the
  per-user state directory.

Every finding includes a plain `next_step` for the person at the machine to
verify and run manually.

## Finding format

Shared between Groundwork's own machine layer and any work-repo machine doctor.
Every finding is a JSON object with four required non-empty string fields:

| Field | Meaning |
| --- | --- |
| `finding` | Plain-language summary of what was observed. |
| `evidence` | Concrete measurements relative to the machine and its baseline. |
| `severity` | Machine-relative level: `info`, `warn`, or `high`. |
| `next_step` | Plain next step for the person at the machine. |

Optional fields used by core for grouping and notification deduplication:
`category`, `key`, and `source`.

Validate any finding or list of findings against the contract:

```bash
core/resource-watch/resource_watch.py check-finding path/to/findings.json
```

### Severity relative to the machine

Severity is computed relative to the machine's own capacity rather than one
fixed global number:

- **CPU:** process CPU time over elapsed time normalized per logical CPU
  (`(cpu_seconds / elapsed_seconds) / cpus`) and compared against that
  process's rolling baseline on this machine.
- **Memory (RSS):** process resident memory as a percentage of total machine
  RAM (`rss_bytes / memory_total_bytes`) and its growth above the process's
  rolling baseline.
- **Disk:** filesystem utilization percentage (`fs_used_bytes / fs_total_bytes`)
  and directory growth trend above its rolling baseline.
- **Swap and memory pressure:** available RAM percentage, swap utilization
  percentage, OS memory pressure level, and swap growth trend over the rolling
  window.

## Per-machine baseline and drift

Platform collectors run on a periodic schedule (every few minutes) and feed a
bounded JSON sample to `resource_watch.py record`. Core keeps a rolling history
per machine under `${XDG_STATE_HOME:-$HOME/.local/state}/groundwork/resource-watch/`
(or `GROUNDWORK_RESOURCE_WATCH_STATE_DIR`):

- `baseline.json`: rolling window capped at 72 samples (for example 6 hours at
  5-minute intervals).
- `latest-report.json`: latest structured report read by `groundwork doctor`.
- `notify-state.json`: last-notified timestamps and severities per finding key.

All three files are written atomically inside the state directory.

### Bounded CPU and time

To stay cheap when run every few minutes:

- Each sample is filtered against any excluded work-repo roots first, then
  capped at 200 processes (preserving finished/orphaned lane processes plus the
  union of highest CPU-share and highest RSS processes), 100 git locks, and 64
  disk paths. Excluded roots are also kept out of `baseline.json`.
- Evaluation enforces a wall-clock time budget (default 5 seconds).
- External hooks (work-repo doctor and platform notifier) run with bounded
  timeouts (default 3 seconds).

## What it watches and what each next step means

For repos and processes not covered by a work-repo doctor, core flags:

1. **OS daemon or app above its baseline (`process_cpu_drift`, `process_rss_drift`)**
   - Flags sustained CPU share over elapsed time or RSS growth above the
     machine's own rolling median (after at least 3 baseline samples, or an
     extreme sustained CPU share before a baseline exists).
   - **Next step:** inspect the PID and command line (`ps -p <pid> ...`), confirm
     whether the workload is expected, and pause or restart the daemon/app
     manually if needed.
2. **Leftover processes from finished lanes or threads (`leftover_process`)**
   - Covers test runners, dev servers, watchers, headless browsers, and git
     processes marked `finished` or `orphaned` by the collector.
   - **Next step:** inspect the PID and stop it manually only after confirming
     its lane or thread is finished.
3. **Stale git locks with no live holder (`stale_git_lock`)**
   - Flags `index.lock` and `*.lock` files where the collector reports no live
     holder (`has_live_holder: false`). Severity scales with lock age (`info`
     under 2 minutes, `warn` at 2+ minutes, `high` at 30+ minutes).
   - **Next step:** verify no git process holds the file (for example with
     `lsof` or `fuser`) before removing the lock manually.
4. **Disk use by worktree roots, temp, caches, and images (`disk_usage`)**
   - Tracks filesystem fullness and per-path growth trend across the rolling
     window.
   - **Next step:** inspect the largest entries under that path (`du -sh ...`)
     and prune old worktrees, caches, or container images manually.
5. **Swap and memory pressure trends (`swap_memory_pressure`)**
   - Tracks available RAM percentage, OS memory pressure level, swap usage, and
     sustained swap growth across samples.
   - **Next step:** inspect top memory consumers and close unused apps,
     browsers, or finished lanes manually.

## Report and notify path

- **Groundwork doctor report:** run `resource_watch.py report` (text or
  `--format json`) to display `latest-report.json`.
- **Notifications:** when an environment repo passes `--notify-cmd` (as a
  single shell-quoted command string, parsed via `shlex.split`, for example
  `--notify-cmd "my-notifier --urgency normal"`), `record` selects findings at
  or above the notification bar (default `warn`) and suppresses repeats within
  the cooldown window (default 30 minutes) unless severity escalates (for
  example `warn` to `high`). Core pipes the selected findings JSON to that
  command on stdin with a bounded timeout, records cooldown state only after a
  successful dispatch, and counts only actual sends in `notified_count`. If no
  notifier is configured or the notifier command is missing or fails, cooldown
  state is not updated, `notified_count` stays `0`, and core records a note
  while leaving the report intact.

## Contract with a work-repo machine doctor

Some machines also hold a checkout of a work repo that ships its own read-only,
cross-platform machine view, `./tools/agent doctor --machine --json`.

When such a checkout is present:

- Groundwork reads that doctor's JSON and its published worktree roots. It does
  not inspect that repo's processes, temp, or locks itself (any paths under
  those excluded roots are skipped by core's evaluators).
- Platform repos apply the OS-level exclusions those roots imply (such as
  Spotlight and Time Machine on macOS, or indexer exclusions on Linux and
  Windows) and add their own OS-layer findings alongside.
- Both report in the same finding format above, and neither acts automatically
  on the other's findings.
- Groundwork has no dependency on that repo. Pass the doctor command to
  `record` as a single shell-quoted string, for example
  `--work-repo-doctor-cmd "./tools/agent doctor --machine --json"`. If the
  command is missing, fails, times out, or returns unreadable output,
  Groundwork carries on with its own collectors and notes it once per run.

### Schema status

The work-repo doctor JSON schema is pending publication in `groundwork-core#62`.
Until that schema is published and pinned by a schema version field with a
fixture, `resource_watch.py` does not assume any fields from the doctor's JSON:
it runs the cleanly degrading hook, notes the status once per run, and carries
on with Groundwork's own collectors.

## Core boundary

Core is documentation, contracts, and shared pure logic, not a machine
installer. `resource_watch.py` never inspects the host's live processes,
installs scheduled jobs, edits OS indexer settings, or sends OS notifications
directly. Environment repos wire their OS collectors, periodic timers,
`groundwork doctor` integration, OS fixes, and notification wrappers to this
module from the `core` pin.
