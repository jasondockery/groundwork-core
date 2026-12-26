# cliamp provider defaults

SoundCloud and Mixcloud search are on. YouTube stays available without a sign-in. Podcasts and radio stay at cliamp's own defaults. This page is the contract. [The decision record](decisions/cliamp-provider-defaults.md) says why each setting is here and why the others are not. The data is [`cliamp/defaults.toml`](../cliamp/defaults.toml). [`cliamp/README.md`](../cliamp/README.md) is the field reference for the helper.

Environment repos install cliamp, install the runtime tools below, and run the helper. They pass the config path. This repository does not install software and does not write into a home directory.

Reviewed on 2026-11-09 against cliamp v2.4.0, commit `a8386f83cf0d3a0c71cda7b3cf1288eea1e3aaef`.

Rechecked on 2026-12-25 against cliamp v3.1.0, commit `a10f10f5f08225dd9b38bc88b64eb6b4b26215da` (tagged 2026-12-20). Starting in cliamp v3.0, upstream moved SoundCloud, Mixcloud, and YouTube Music out of core into standalone WebAssembly plugins (`cliamp/provider-soundcloud`, `cliamp/provider-mixcloud`, `cliamp/provider-ytmusic`), ignores legacy `[soundcloud]` and `[mixcloud]` sections in `config.toml` without warning, and reads plugin settings from `[plugins.soundcloud]` and `[plugins.mixcloud]` after `cliamp plugins install`. `cliamp/defaults.toml` keeps the v2.x `[soundcloud]` and `[mixcloud]` keys for now; OS repos targeting cliamp v3.x need a follow-up decision on plugin installation and permission approval. Direct URLs, public `yt-dlp` search, podcasts, radio, and the config directory search order are unchanged in v3.1.0.

## What is turned on

`cliamp/defaults.toml` holds two settings. Upstream ships both providers off. `enabled = true` turns on in-app search and browse. A pasted URL still plays when the provider is off. That is upstream behavior, from [soundcloud.md](https://github.com/bjarneo/cliamp/blob/v2.4.0/docs/soundcloud.md) and [mixcloud.md](https://github.com/bjarneo/cliamp/blob/v2.4.0/docs/mixcloud.md).

| Setting | Value | Reason |
| --- | --- | --- |
| `[soundcloud] enabled` | `true` | Opt-in upstream. Search and browse need no account. |
| `[mixcloud] enabled` | `true` | Opt-in upstream. Public catalog browsing needs no account. |

SoundCloud search and playback need `yt-dlp` on `PATH`. Mixcloud playback needs `yt-dlp` and `ffmpeg` on `PATH`. Installing those tools belongs to the environment repo.

The helper adds a missing key. It does not change a key that is already there. `enabled = false` stays false.

## What stays off

YouTube and YouTube Music stay off. Browsing those libraries needs a browser sign-in (`cookies_from`) or Google OAuth. This default does not sign in to YouTube. The file has no `[ytmusic]` section. Upstream's section rule turns YouTube Music on when that header exists, so the section is omitted on purpose. `enabled = false` under `[ytmusic]` is not used, because the header would still be present.

These providers are omitted too:

| Provider | Why it is omitted |
| --- | --- |
| NetEase | It needs a browser session from music.163.com (`cookies_from` or `cookies_file`). The usual path is `cliamp setup`. |
| Yandex | It needs a personal OAuth token. |
| Audiobookshelf | It is a self-hosted server. It needs a server URL plus an API token, or a username and password. |

`[podcast]` is omitted. Podcasts are always on upstream, and there is no `enabled` key. `[podcast] country` stays at cliamp's default, `"us"`. `[radio] country` is also left unset. Audio settings (`sample_rate`, `buffer_ms`, `resample_quality`, `bit_depth`) are left unset.

## YouTube without signing in

YouTube playback goes through yt-dlp, from [yt-dlp.md](https://github.com/bjarneo/cliamp/blob/v2.4.0/docs/yt-dlp.md). These need no YouTube account:

- `cliamp search "..."` searches YouTube.
- `cliamp` followed by a YouTube URL plays that URL.
- A 24/7 YouTube live stream can be a station in the person's own `radios.toml`.

cliamp reads custom stations from `~/.config/cliamp/radios.toml`. One station looks like this:

```toml
[[station]]
name = "A 24/7 YouTube live stream"
url = "https://www.youtube.com/watch?v=VIDEO_ID"
```

This repository does not ship `radios.toml`. That file belongs to the person, and a stream URL goes stale.

Anonymous YouTube playback can be blocked. yt-dlp then reports `Sign in to confirm you're not a bot`. This default still does not add cookies or OAuth.

## Podcasts, radio, and LibriVox

Podcasts and the Radio Browser directory are always on. Their config sections only tune them. This default does not tune them.

A LibriVox book feed has audio enclosures and can be opened in three ways. Checked on 2026-11-09: `https://librivox.org/rss/47` has 128 enclosures (the book *Count of Monte Cristo, The* by Alexandre Dumas). `https://librivox.org/rss/latest_releases` has 0 enclosures, so it cannot be seeded as a catalog. Nothing is seeded by default.

1. Pass the book feed to the player: `cliamp https://librivox.org/rss/47`
2. In Podcasts, press `/`, paste the RSS URL, press Enter, then press `f` to subscribe.
3. Save a playlist entry with `feed = true`:

```toml
[[track]]
path = "https://librivox.org/rss/47"
title = "Count of Monte Cristo, The"
feed = true
```

## Where the config file lives

cliamp looks for its config directory in this order, from [configuration.md](https://github.com/bjarneo/cliamp/blob/v2.4.0/docs/configuration.md):

| Order | Directory |
| --- | --- |
| 1 | `CLIAMP_CONFIG_DIR`, when it is set |
| 2 | `$XDG_CONFIG_HOME/cliamp`, when `XDG_CONFIG_HOME` is set |
| 3 | On Windows, `%APPDATA%\cliamp`, unless `HOME` names a directory other than the profile. If `%APPDATA%\cliamp` has no `config.toml` and `HOME/.config/cliamp` has one, cliamp keeps that existing directory. |
| 4 | `HOME/.config/cliamp` |

On macOS, Linux, and WSL, the usual file is `~/.config/cliamp/config.toml`. On Windows outside WSL, the usual file is `%APPDATA%\cliamp\config.toml`. Those are different files. A bash helper running inside WSL does not edit the Windows file.

The helper does not apply this search. The environment repo computes the path and passes it.

## Running the helper

```bash
core/cliamp/apply-defaults.sh \
  --config "$CLIAMP_CONFIG_FILE" \
  --defaults core/cliamp/defaults.toml
```

`--config` and `--defaults` are both required. There is no default path. `--help` and `-h` print usage and exit 0, even when other arguments are present, and they read no files.

| Exit | Meaning | What a setup run should do |
| --- | --- | --- |
| 0 | Created the file, updated it, left it unchanged, or `cliamp` is not on `PATH`. | Continue. |
| 64 | The arguments are invalid. | Stop. |
| 78 | The file was left byte for byte unchanged because the shape is not safe to merge. | Warn and continue. |
| 1 | The defaults file is missing or not a simple table, the config path is not a regular file, or the write failed. | Stop. |

When `cliamp` is not on `PATH`, the helper changes nothing and exits 0. It checks with `command -v` and does not run `cliamp`. A defaults file it cannot read still exits 1, including when `cliamp` is absent. The same path for `--config` and `--defaults` is exit 1.

A missing config file is created, parent directories included. A new file is mode `0600`, because this same file is where cliamp stores tokens later. A directory the helper creates is mode `0700`. An existing file keeps its mode. An existing directory keeps its mode.

The write is a temporary file in the same directory, then a rename. The temporary file is removed on every exit, including interrupt. A second run that has nothing to add does not rewrite the file, so the modification time stays the same.

A symbolic link is left as a link (exit 78). Replacing it would turn the link into a regular file. Following it could write outside the config directory.

These shapes also exit 78 and leave the bytes unchanged: CR or CRLF, a UTF-8 BOM, a NUL byte, a multi-line string (`"""` or `'''`), an unclosed quote, an unclosed `{` or `[`, a quoted table header, a quoted key, an inline table or other direct value for a managed provider, dotted keys and a `[provider]` header for the same table, an array table such as `[[soundcloud]]`, a header this helper cannot read, or a repeated provider header. The error names the file and the next command. It does not print the line, because a line can hold a token.

The helper does not call `cliamp setup`. The setup wizard drops the comment at the end of a key line that it rewrites.

`[ soundcloud ]` with spaces inside the brackets is the same table as `[soundcloud]`. A missing `enabled` key is added inside that table. A comment, and a one-line string, do not count as the key even when the text mentions it. A root key such as `soundcloud.enabled = false` is left as written. A subtable such as `[soundcloud.likes]` with no `[soundcloud]` header gets the missing key as `soundcloud.enabled = true` before the first header, so the helper does not open a second table.
