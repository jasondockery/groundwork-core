# Decision: cliamp provider defaults

Status: accepted
Date: 2026-11-09 (updated 2026-12-26 for cliamp v3.x)
Issue: [groundwork-core#65](https://github.com/jasondockery/groundwork-core/issues/65)

The operational contract is [cliamp provider defaults](../cliamp.md). The directory status note is [`cliamp/`](../../cliamp/README.md). This page records why Groundwork ships no cliamp provider config in cliamp v3.x.

Reviewed on 2026-11-09 against cliamp v2.4.0. The tag `v2.4.0` is tag object `da38723b2a49a50c394929352943a51e8c75f619` and peels to commit `a8386f83cf0d3a0c71cda7b3cf1288eea1e3aaef` (committed 2026-11-05). Pages read at that commit: `docs/configuration.md`, `docs/soundcloud.md`, `docs/mixcloud.md`, `docs/yt-dlp.md`, `docs/youtube-music.md`, `docs/podcasts.md`, `docs/radio.md`, `docs/playlists.md`, `docs/netease.md`, `docs/yandex.md`, and `docs/audiobookshelf.md`.

Rechecked on 2026-12-25 against cliamp v3.1.0. The tag `v3.1.0` is tag object `ca28657a27b9fe154625a2c4ebab4864c2e4c350` and peels to commit `a10f10f5f08225dd9b38bc88b64eb6b4b26215da` (tagged 2026-12-20). Pages read at that tag: `docs/upgrading-to-v3.md`, `docs/providers.md`, `docs/soundcloud.md`, `docs/mixcloud.md`, `docs/youtube-music.md`, `docs/yt-dlp.md`, and `docs/configuration.md`, plus the `cliamp/provider-soundcloud` and `cliamp/provider-mixcloud` READMEs.

A later cliamp release needs a new review when it changes login-free `yt-dlp` support, the config directory search order, or what YouTube requires for sign-in.

## Decision (Option A, 2026-12-26)

In v0.14.0 (PR #73), Groundwork shipped `cliamp/defaults.toml` (`[soundcloud] enabled = true`, `[mixcloud] enabled = true`) and a bash merge helper (`cliamp/apply-defaults.sh`) against cliamp v2.4.0.

Starting in cliamp v3.0 (verified in v3.1.0), SoundCloud, Mixcloud, and YouTube Music moved out of core into standalone WebAssembly plugins (`cliamp/provider-soundcloud`, `cliamp/provider-mixcloud`, `cliamp/provider-ytmusic`). Legacy `[soundcloud]` and `[mixcloud]` sections in `config.toml` are silently ignored. Plugin settings are read from `[plugins.soundcloud]` and `[plugins.mixcloud]` only after `cliamp plugins install`, which prompts the user to review and approve plugin content and permissions.

On 2026-12-26, the owner chose Option A:

- Remove the dead v2 defaults (`cliamp/defaults.toml`) and the now-unused merge helper (`cliamp/apply-defaults.sh`).
- Set no cliamp provider config from Groundwork. Any config Groundwork ships must list only settings that differ from upstream defaults, each with a stated reason; nothing differs now.
- Rely on login-free `yt-dlp` search and direct links for YouTube, SoundCloud, and Mixcloud (`cliamp search`, `cliamp search-sc`, direct URLs, plus `ffmpeg` for Mixcloud playback).
- Do not install, enable, or trust cliamp Wasm plugins from Groundwork. Users who want the native SoundCloud or Mixcloud plugins can run `cliamp plugins install` manually and review plugin permissions themselves.

## YouTube stays login-free

`cliamp search`, `cliamp search-sc`, and playing a YouTube, SoundCloud, or Mixcloud URL use `yt-dlp`. They do not need any native provider plugin or account. A 24/7 live stream can be a `[[station]]` in the person's own `radios.toml`. This repo does not ship that file. It is the person's file, and stream URLs rot.

YouTube and YouTube Music stay off because browsing personal libraries needs a sign-in. In cliamp v3.1.0, `cliamp/provider-ytmusic` exposes `cookies_from` and Google Desktop OAuth (`client_id` and `client_secret`), storing secrets in a per-plugin credential store (legacy v2.5 `ytmusic_credentials.json` is ignored). The owner does not want to sign in to YouTube. Groundwork never adds YouTube sign-in, browser cookies (`cookies_from`), `cookies_file`, or OAuth anywhere.

Anonymous playback can still be blocked. `yt-dlp` reports `Sign in to confirm you're not a bot`. That limit is accepted. Groundwork does not add cookies or OAuth to get past it.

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
| Native Wasm plugins (`provider-soundcloud`, `provider-mixcloud`, `provider-ytmusic`) | `cliamp plugins install` with interactive permission approval and `[plugins.*]` config. | Omit. Optional manual user install; Groundwork never installs or trusts plugins. |
| NetEase (`cliamp/provider-netease`) | Standalone Wasm plugin; `[plugins.netease]` uses `user_id` and `cookies_from` (does not read `cookies_file`). | Omit. Optional manual plugin install. |
| Yandex (`cliamp/provider-yandex`) | Standalone Wasm plugin; requires a personal OAuth `token` in the plugin credential store (`cliamp setup yandex`). | Omit. It needs a plugin and a personal token. |
| Audiobookshelf (`cliamp/provider-audiobookshelf`) | Standalone Wasm plugin for a self-hosted server; requires `url` plus `token` or `user` and `password` (and `allowed_private_addresses` for a local server). | Omit. There is no shared server. |
| `[podcast]` options | Podcasts are always registered. `country` defaults to `"us"`. | Omit. The default is already the chart we want. |
| `[radio] country` | Unset means cliamp asks once before reading a country from the timezone and locale. | Omit. Do not answer that question from this repo. |
| Audio settings | `sample_rate`, `buffer_ms`, `resample_quality`, `bit_depth` have upstream defaults. | Omit. No audio change was requested. |

## Why the merge helper was removed

The v2 merge helper (`cliamp/apply-defaults.sh`) existed only to merge `[soundcloud]` and `[mixcloud]` keys into `config.toml` without overwriting user edits. With those v2 sections dead in cliamp v3.0+ and no remaining settings to apply, keeping the helper would leave unused code in `groundwork-core`. If a future cliamp setting genuinely needs to differ from upstream defaults, a merge helper can be reintroduced with a new decision record.
