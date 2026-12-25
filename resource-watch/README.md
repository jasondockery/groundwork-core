# Resource watch

Shared machine-layer resource watch engine for the contract in
[docs/resource-watch.md](../docs/resource-watch.md). Environment repos supply
their own OS collectors, OS-specific fixes, and optional OS notification
wrappers, and call this module from the `core` pin. This directory installs
nothing, never kills processes, never changes OS settings, and never deletes
user files.

- `resource_watch.py`: Python 3 standard-library CLI and importable module
  providing:
  - `record`: ingests a bounded sample JSON, updates the per-machine rolling
    baseline, evaluates drift and pressure findings, writes
    `latest-report.json`, and gates notifications. Pass hook commands as single
    shell-quoted strings so embedded flags do not collide with CLI options
    (for example `--work-repo-doctor-cmd "./tools/agent doctor --machine --json"`
    and `--notify-cmd "my-notifier --urgency normal"`).
  - `report`: prints the latest persisted report for `groundwork doctor`.
  - `check-finding`: validates findings against the shared finding contract
    (`finding`, `evidence`, `severity`, `next_step`).

## Work-repo doctor hook status

The work-repo machine doctor JSON schema (`./tools/agent doctor --machine --json`)
has not been published yet in `groundwork-core#62`. `run_work_repo_doctor_hook`
implements the cleanly degrading hook without assuming any schema fields:
missing, failing, timed-out, malformed, or not-yet-pinned responses are noted
once per run and core continues with its own collectors. A schema-pinned reader
and fixture will be added once the schema is published.
