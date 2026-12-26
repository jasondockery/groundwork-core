# cliamp provider defaults

Groundwork sets no cliamp provider config. YouTube, SoundCloud, and Mixcloud work login-free through `yt-dlp` (`cliamp search`, `cliamp search-sc`, and direct URLs). Podcasts and radio stay at cliamp's own defaults. Native provider plugins are optional and installed manually by the user. This page is the contract. [The decision record](decisions/cliamp-provider-defaults.md) explains why Groundwork ships no config or plugin setup. [`cliamp/README.md`](../cliamp/README.md) holds the directory status note.

Environment repos install `cliamp` and the runtime tools below (`yt-dlp` and `ffmpeg`). They do not write `config.toml` and do not install or trust cliamp plugins. This repository does not install software and does not write into a home directory.

Reviewed on 2026-11-09 against cliamp v2.4.0, commit `a8386f83cf0d3a0c71cda7b3cf1288eea1e3aaef`.

Rechecked on 2026-12-25 against cliamp v3.1.0, commit `a10f10f5f08225dd9b38bc88b64eb6b4b26215da` (tagged 2026-12-20). Starting in cliamp v3.0, upstream moved SoundCloud, Mixcloud, and YouTube Music out of core into standalone WebAssembly plugins (`cliamp/provider-soundcloud`, `cliamp/provider-mixcloud`, `cliamp/provider-ytmusic`), ignores legacy `[soundcloud]` and `[mixcloud]` sections in `config.toml` without warning, and reads plugin settings from `[plugins.soundcloud]` and `[plugins.mixcloud]` after `cliamp plugins install`.

Updated on 2026-12-26 (Option A): dropped the dead v2 `[soundcloud]` and `[mixcloud]` defaults (`cliamp/defaults.toml`) and the unused merge helper (`cliamp/apply-defaults.sh`). Direct URLs, public `yt-dlp` search, podcasts, radio, and the config directory search order remain unchanged in v3.1.0.

## What Groundwork configures

Nothing. Any config Groundwork ships must list only settings that differ from upstream defaults, each with a stated reason. No cliamp setting differs from upstream defaults now, so Groundwork ships no `defaults.toml` and no merge helper.

Environment repos install the runtime tools that login-free playback uses:

- `yt-dlp` on `PATH` for YouTube, SoundCloud, and Mixcloud search and URL playback.
- `ffmpeg` on `PATH` for Mixcloud playback.

## Login-free playback and search via yt-dlp

YouTube, SoundCloud, and Mixcloud playback and search work without an account through `yt-dlp`, from [yt-dlp.md](https://github.com/bjarneo/cliamp/blob/v3.1.0/docs/yt-dlp.md):

- `cliamp search "..."` searches YouTube.
- `cliamp search-sc "..."` searches SoundCloud.
- `cliamp` followed by a YouTube, SoundCloud, or Mixcloud URL plays that URL.
- A 24/7 YouTube live stream can be a station in the person's own `radios.toml`.

cliamp reads custom stations from `~/.config/cliamp/radios.toml`. One station looks like this:

```toml
[[station]]
name = "A 24/7 YouTube live stream"
url = "https://www.youtube.com/watch?v=VIDEO_ID"
```

This repository does not ship `radios.toml`. That file belongs to the person, and a stream URL goes stale.

Anonymous YouTube playback can be blocked. `yt-dlp` then reports `Sign in to confirm you're not a bot`. That limit is accepted. Strict login-free YouTube rule: Groundwork never adds YouTube sign-in, browser cookies (`cookies_from`), `cookies_file`, or OAuth anywhere.

## Native provider plugins and what stays off

Native WebAssembly provider plugins (`cliamp/provider-soundcloud`, `cliamp/provider-mixcloud`, `cliamp/provider-ytmusic`) are optional. A user who wants in-app catalog browsing for SoundCloud or Mixcloud can run `cliamp plugins install` manually and approve permissions themselves. Groundwork must not install, enable, or trust plugins.

YouTube and YouTube Music stay off. In cliamp v3.1.0, `cliamp/provider-ytmusic` uses `cookies_from` or Google Desktop OAuth (`client_id` and `client_secret`, stored in the plugin's own credential store) for personal library browsing. Groundwork never adds `[ytmusic]`, `[plugins.ytmusic]`, browser cookies (`cookies_from`), `cookies_file`, or OAuth credentials.

These standalone Wasm provider plugins also stay unconfigured:

| Provider | Why it is left out |
| --- | --- |
| NetEase (`cliamp/provider-netease`) | Standalone Wasm plugin (`[plugins.netease]` uses `user_id` and `cookies_from`, not `cookies_file`). Optional manual install via `cliamp plugins install`. |
| Yandex (`cliamp/provider-yandex`) | Standalone Wasm plugin. It needs a personal OAuth `token` in the plugin credential store (`cliamp setup yandex`). |
| Audiobookshelf (`cliamp/provider-audiobookshelf`) | Standalone Wasm plugin for a self-hosted server. It needs a server `url` plus `token`, or `user` and `password` (and `allowed_private_addresses` for a local server). |

`[podcast]` is left at upstream defaults (podcasts are always on, `country` defaults to `"us"`). `[radio] country` is left unset. Audio settings (`sample_rate`, `buffer_ms`, `resample_quality`, `bit_depth`) are left unset.

## Podcasts, radio, and LibriVox

Podcasts and the Radio Browser directory are always on. Their config sections only tune them. Groundwork does not tune them.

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

cliamp looks for its config directory in this order, from [configuration.md](https://github.com/bjarneo/cliamp/blob/v3.1.0/docs/configuration.md):

| Order | Directory |
| --- | --- |
| 1 | `CLIAMP_CONFIG_DIR`, when it is set |
| 2 | `$XDG_CONFIG_HOME/cliamp`, when `XDG_CONFIG_HOME` is set |
| 3 | On Windows, `%APPDATA%\cliamp`, unless `HOME` names a directory other than the profile. If `%APPDATA%\cliamp` has no `config.toml` and `HOME/.config/cliamp` has one, cliamp keeps that existing directory. |
| 4 | `HOME/.config/cliamp` |

On macOS, Linux, and WSL, the usual file is `~/.config/cliamp/config.toml`. On Windows outside WSL, the usual file is `%APPDATA%\cliamp\config.toml`. Groundwork does not create or edit either file.
