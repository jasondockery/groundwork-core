# cliamp defaults

Status note for the contract in [docs/cliamp.md](../docs/cliamp.md) and the
decision in [docs/decisions/cliamp-provider-defaults.md](../docs/decisions/cliamp-provider-defaults.md).

Reviewed against cliamp v2.4.0 on 2026-11-09, rechecked against cliamp v3.1.0
on 2026-12-25, and updated on 2026-12-26 (Option A).

## No Groundwork config shipped

Groundwork sets no cliamp provider config and ships no `defaults.toml` or
config-merge helper.

Starting in cliamp v3.0, upstream moved SoundCloud, Mixcloud, and YouTube Music
into standalone WebAssembly plugins and ignores legacy `[soundcloud]` and
`[mixcloud]` sections in `config.toml`. Because no setting differs from
upstream defaults anymore, the v2 defaults (`defaults.toml`) and merge helper
(`apply-defaults.sh`) were removed.

- YouTube, SoundCloud, and Mixcloud work login-free through `yt-dlp`:
  `cliamp search`, `cliamp search-sc`, and direct URLs (`ffmpeg` is also needed
  for Mixcloud playback).
- Native provider plugins (`cliamp/provider-soundcloud`,
  `cliamp/provider-mixcloud`, `cliamp/provider-ytmusic`) are optional and
  installed manually by the user with `cliamp plugins install`. Groundwork does
  not install or trust plugins.
- Strict login-free YouTube rule: Groundwork never adds YouTube sign-in,
  browser cookies (`cookies_from`), `cookies_file`, or OAuth.

Environment repos install `cliamp`, `yt-dlp`, and `ffmpeg`. This directory
installs nothing and does not write into a home directory.
