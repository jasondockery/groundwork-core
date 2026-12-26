# Decision: cliamp provider defaults

Status: accepted
Date: 2026-11-09
Issue: [groundwork-core#65](https://github.com/jasondockery/groundwork-core/issues/65)

The operational contract is [cliamp provider defaults](../cliamp.md). The data and the reference helper are [`cliamp/`](../../cliamp/README.md). This page records why those two settings exist.

Reviewed on 2026-11-09 against cliamp v2.4.0. The tag `v2.4.0` is tag object `da38723b2a49a50c394929352943a51e8c75f619` and peels to commit `a8386f83cf0d3a0c71cda7b3cf1288eea1e3aaef` (committed 2026-11-05). Pages read at that commit: `docs/configuration.md`, `docs/soundcloud.md`, `docs/mixcloud.md`, `docs/yt-dlp.md`, `docs/youtube-music.md`, `docs/podcasts.md`, `docs/radio.md`, `docs/playlists.md`, `docs/netease.md`, `docs/yandex.md`, and `docs/audiobookshelf.md`.

Rechecked on 2026-12-25 against cliamp v3.1.0. The tag `v3.1.0` is tag object `ca28657a27b9fe154625a2c4ebab4864c2e4c350` and peels to commit `a10f10f5f08225dd9b38bc88b64eb6b4b26215da` (tagged 2026-12-20). Pages read at that tag: `docs/upgrading-to-v3.md`, `docs/providers.md`, `docs/soundcloud.md`, `docs/mixcloud.md`, `docs/youtube-music.md`, `docs/yt-dlp.md`, and `docs/configuration.md`, plus the `cliamp/provider-soundcloud` and `cliamp/provider-mixcloud` READMEs. In cliamp v3.0 and v3.1.0, SoundCloud, Mixcloud, and YouTube Music moved to standalone WebAssembly plugins, legacy `[soundcloud]` and `[mixcloud]` sections are silently ignored, and plugin settings live under `[plugins.soundcloud]` and `[plugins.mixcloud]` after `cliamp plugins install` (which prompts to approve content and permissions). Direct links, public `yt-dlp` search, podcasts, radio, and config path resolution remain unchanged. Because issue #65 scopes `defaults.toml` to `[soundcloud] enabled = true` and `[mixcloud] enabled = true`, those two keys remain here while a v3 plugin follow-up is decided.

A later cliamp release needs a new review when it changes an opt-in rule, the config directory search order, or what YouTube requires for sign-in.

## Settings

| Setting | Value | Reason |
| --- | --- | --- |
| `[soundcloud] enabled` | `true` | Opt-in upstream. Search and browse need no account. |
| `[mixcloud] enabled` | `true` | Opt-in upstream. Public catalog browsing needs no account. |

SoundCloud is off unless `enabled = true`. That flag turns on in-app search and the genre browse list. URL playback already works while the provider is off, and it needs `yt-dlp`. Private tracks and SoundCloud Go+ need `cookies_from`. This default does not set `cookies_from` or `user`.

Mixcloud is off unless `enabled = true`. Public discovery (recent releases, popular shows, browsing, and search) needs no account. Playback needs `yt-dlp` and `ffmpeg`. A direct show URL already plays while the provider is off. This default does not set `username`, `access_token`, `cookies_from`, or `styles`.

## YouTube stays login-free

`cliamp search` and playing a YouTube URL use yt-dlp. They do not need the YouTube or YouTube Music provider. A 24/7 live stream can be a `[[station]]` in the person's own `radios.toml`. This repo does not ship that file. It is the person's file, and stream URLs rot.

YouTube and YouTube Music stay off because browsing those libraries needs a sign-in. Upstream offers browser cookies or Google OAuth, and it stores OAuth tokens in `ytmusic_credentials.json`. The owner does not want to sign in to YouTube. There is no `cookies_from` and no OAuth client.

YouTube Music uses the section rule: the `[ytmusic]` header alone turns the provider on, and `enabled = false` turns it off. Omitting the section is required. Shipping `enabled = false` would still leave a header that turns the provider on if that line is later removed.

Anonymous playback can still be blocked. yt-dlp reports `Sign in to confirm you're not a bot`. That limit is accepted. This default does not add cookies to get past it.

## Podcasts, radio, and LibriVox

Radio and podcasts are always on. Their sections only tune them. `[podcast] country` defaults to `"us"` and affects Apple's chart only. `[radio] country`, when set, stores a home country or `"none"`. Both stay unset so cliamp keeps its own default and its own one-time location question.

LibriVox was checked on 2026-11-09:

| Feed | Enclosures | What that means |
| --- | --- | --- |
| `https://librivox.org/rss/47` | 128 | A per-book feed. The channel title is *Count of Monte Cristo, The* by Alexandre Dumas. It has audio and can be played. |
| `https://librivox.org/rss/latest_releases` | 0 | No audio enclosures. It cannot be seeded as a catalog. |

A book feed works as `cliamp <url>`, as a Podcasts `/` search of the RSS URL plus `f` to subscribe, or as a playlist `[[track]]` with `feed = true`. Nothing is seeded. A catalog URL with no enclosures would add a feed that cannot play.

## Left out

| Candidate | Upstream requirement | Decision |
| --- | --- | --- |
| NetEase | A browser session at music.163.com. `cookies_from` or a Netscape `cookies_file`. `cliamp setup` is the usual path. | Omit. It needs a sign-in. |
| Yandex | A personal OAuth token in `token`. | Omit. It needs a token. |
| Audiobookshelf | A self-hosted server URL plus an API token, or a username and password. | Omit. There is no shared server. |
| `[podcast]` options | Podcasts are always registered. `country` defaults to `"us"`. | Omit. The default is already the chart we want. |
| `[radio] country` | Unset means cliamp asks once before reading a country from the timezone and locale. | Omit. Do not answer that question from this repo. |
| Audio settings | `sample_rate`, `buffer_ms`, `resample_quality`, `bit_depth` have upstream defaults. | Omit. No audio change was requested. |

## Helper

One bash script is the merge. Environment repos call it. They do not copy the merge. The script has no Python, because it has to run on stock macOS bash 3.2 and on a minimal WSL install. The tests use the repo's Python unittest runner. The script does not use the network and does not use sudo. It does not install cliamp.

The caller passes `--config` and `--defaults`. The script does not look at `HOME`, `XDG_CONFIG_HOME`, or `CLIAMP_CONFIG_DIR`. Windows-native `%APPDATA%\cliamp\config.toml` and WSL `~/.config/cliamp/config.toml` are different files, and the caller chooses which one.

A new file is mode `0600`. A directory the script creates is mode `0700`. The config file is where tokens would be stored later, so a new file is not world-readable. An existing file or directory keeps its mode.

Writes are a temporary file in the same directory, then `rename`. The temporary file is removed on every exit path. If nothing is missing, the script does not rewrite the file.

A symbolic link fails closed (exit 78). The script does not write through the link and does not replace the link with a regular file. `mv` onto the link would replace it. Following the link can write outside the directory the caller named.

Exit 78 is the distinct code for "left the file byte for byte unchanged". A setup run can warn and continue. Exit 64 (bad arguments) and exit 1 (bad defaults, or a failed write) should stop that run. Exit 0 covers created, updated, already complete, and cliamp missing from `PATH`.

The script does not call `cliamp setup`. Upstream says the wizard drops the comment at the end of a key line that it rewrites, and the wizard configures providers this default is leaving out.

Dotted keys and a `[soundcloud]` header for the same table are invalid TOML, so that file fails closed. A root dotted key, or a `[soundcloud.likes]` subtable with no parent header, is updated with `soundcloud.enabled = true` in front of the first header. Appending a `[soundcloud]` header after dotted keys would redeclare the table.
