# cliamp provider defaults

Data and one reference merge helper for the contract in
[docs/cliamp.md](../docs/cliamp.md). The decision is
[docs/decisions/cliamp-provider-defaults.md](../docs/decisions/cliamp-provider-defaults.md).
Environment repos install cliamp, put the runtime tools on `PATH`, and run the
helper. This directory installs nothing and does not choose a config path.

Reviewed against cliamp v2.4.0 on 2026-11-09 and rechecked against cliamp v3.1.0
on 2026-12-25. The decision record names the commits, upstream pages read, and
the cliamp v3.x Wasm plugin shift for SoundCloud and Mixcloud.

## defaults.toml

Two opt-in settings. Each line above a table is the reason for that setting.

| Table | Key | Value | Reason |
| --- | --- | --- | --- |
| `soundcloud` | `enabled` | `true` | Opt-in upstream. Search and browse need no account. |
| `mixcloud` | `enabled` | `true` | Opt-in upstream. Public catalog browsing needs no account. |

No other key belongs in this file.

## apply-defaults.sh

Adds keys that are missing from a cliamp config. Both paths are required. The
command does not read `HOME` or `XDG_CONFIG_HOME`.

```bash
core/cliamp/apply-defaults.sh \
  --config "$CLIAMP_CONFIG_FILE" \
  --defaults core/cliamp/defaults.toml
```

| Exit | Meaning |
| --- | --- |
| 0 | The config was created, updated, or already complete, or `cliamp` is not on `PATH`. |
| 64 | The arguments are invalid. Stop the setup run. |
| 78 | The config was left byte for byte unchanged. Merging that shape is not safe. Warn and continue. |
| 1 | Another error, such as a bad defaults file or a failed write. Stop the setup run. |

`--help` and `-h` print usage on standard output and exit 0, even when other
arguments are present. They read no files. Every other message goes to standard
error.

When `cliamp` is not on `PATH`, the command changes nothing and exits 0. A
defaults file that this helper cannot read still exits 1, including when
`cliamp` is absent.

A new config file is mode `0600`. A directory this command creates is mode
`0700`. An existing file keeps its mode. A symbolic link is left unchanged
(exit 78). A second run that has nothing to add does not rewrite the file.
