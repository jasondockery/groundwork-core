# Rex terminal multiplexer

[Rex](https://www.superlogical.com/rex) is Superlogical's persistent client-server terminal multiplexer built on `libghostty`. Terminal sessions, tabs, and panes live in a background Rex server, so work survives client disconnects, closed windows, and remote reconnects across the Mac, Linux, Windows/WSL2, and Omarchy.

This page is the shared contract and operational guide. Environment repositories (`groundwork-mac`, `groundwork-omarchy-mac-arm64`, `groundwork-linux`, and `groundwork-windows`) own package installation, service wiring, and `~/.config/rex/init.lua` deployment. They reference this page and do not keep a second copy.

Reviewed on 2026-12-06 against [Rex](https://www.superlogical.com/rex), Superlogical's [Linux and FreeBSD installer](https://pkgs.superlogical.com/rex/install.sh), Superlogical's [WinGet repository](https://pkgs.superlogical.com/rex/winget), the Homebrew cask `rex-app`, and Omarchy's [`omarchy/little-arms`](https://github.com/ryanrhughes/little-arms) package.

## Configuration contract

Rex is configured in Lua through the global `rex` API. The Rex server reads `init.lua` for keybindings, key chords, custom actions, and server settings.

| Platform | Config path |
| --- | --- |
| macOS, Linux, Omarchy, and WSL2 | `$XDG_CONFIG_HOME/rex/init.lua` (defaults to `~/.config/rex/init.lua`) |
| Native Windows host server | `%AppData%\rex\init.lua` |

Editing `init.lua` does not reload a running server automatically. Apply changes with:

```bash
rex config reload
```

Keep personal secrets, MagicDNS hostnames, Tailscale IP addresses, SSH keys, and account identifiers out of shared templates and out of this repository. Environment repositories own personal keymaps and overrides in `init.lua`. On Omarchy, `~/.config/rex/init.lua` stays a user-owned file under Omarchy's dotfiles boundary; never apply `groundwork-mac` or run `chezmoi apply` on an Omarchy machine.

Rex runs alongside tmux and Herdr. Adopting Rex does not remove existing tmux or Herdr configurations or replace Omarchy's desktop shortcuts.

## Persistent server lifecycle

On Linux and WSL2 systems with systemd active, register and start the per-user background Rex server with:

```bash
rex server install
```

`rex server install` sets up a user systemd service without requiring `sudo`, so sessions stay alive across disconnects and logins. On an always-on Linux host such as the Omarchy mini, user lingering (`loginctl enable-linger`) lets the user service start at boot without a graphical login; enabling linger requires administrator permission and follows the same ask-once-or-defer rule as [Syncthing](syncthing.md).

On systems where systemd is not running, such as minimal containers or WSL2 instances without systemd enabled, start a user server manually instead:

```bash
rex server start
```

After upgrading the `rex` package or binary, an already-running server keeps the previous binary until it is restarted.

## Per-OS install conventions

Each environment repository owns its own installer and updater. This repository does not run installers or install packages.

| OS | Environment repo | Preferred install and client convention |
| --- | --- | --- |
| macOS | `groundwork-mac` | Homebrew cask `rex-app` (`brew install --cask rex-app`), providing `Rex.app`, the `rex` CLI, and shell completions, plus `~/.config/rex/init.lua`. |
| Omarchy | `groundwork-omarchy-mac-arm64` | Superlogical's Omarchy-aware installer (`curl -fsSL https://pkgs.superlogical.com/rex/install.sh \| sh`), `rex server install`, native Linux Wayland/Qt6 desktop client `omarchy/little-arms` (`pacman -S --needed little-arms`), and `~/.config/rex/init.lua`. |
| Linux (non-Omarchy) | `groundwork-linux` (via `groundwork-mac`) | Superlogical's Linux package repo installer (`curl -fsSL https://pkgs.superlogical.com/rex/install.sh \| sh`), or `--user` when unprivileged or in a container, plus `rex server install` when systemd is active (or `rex server start` without systemd) and `~/.config/rex/init.lua`. |
| Windows / WSL2 | `groundwork-windows` | Inside WSL2: Linux Rex server and CLI via `https://pkgs.superlogical.com/rex/install.sh`, `rex server install` when systemd is active, and `~/.config/rex/init.lua`. On the Windows host: optional WinGet package `Superlogical.RexServer` from `https://pkgs.superlogical.com/rex/winget` with `%AppData%\rex\init.lua`, and remote attach via SSH over Tailscale. |

### macOS

Install the Homebrew cask `rex-app`:

```bash
brew install --cask rex-app
```

The cask installs `Rex.app`, the `rex` CLI, and shell completions. Homebrew owns upgrades during routine `update-all` maintenance in `groundwork-mac`.

### Omarchy

Install the Rex server and CLI with Superlogical's Omarchy-aware installer:

```bash
curl -fsSL https://pkgs.superlogical.com/rex/install.sh | sh
```

The installer detects Omarchy, adds the Rex package repository, and installs `rex` without upgrading unrelated system packages, so `omarchy update` remains the single owner of system and Rex upgrades. Enable the persistent user service with `rex server install`.

For the native Linux Wayland/Qt6 desktop client, install `little-arms` from the `omarchy` repository:

```bash
pacman -S --needed little-arms
```

`omarchy/little-arms` is a native Qt6/Wayland client for local and SSH-attached Rex servers. Manage `~/.config/rex/init.lua` from `groundwork-omarchy-mac-arm64`; never apply `groundwork-mac` or run `chezmoi apply` on Omarchy.

### Linux (non-Omarchy)

On standard distributions (Debian, Ubuntu, Fedora, RHEL, openSUSE, Alpine, Arch, and derivatives), Superlogical's installer adds the Rex package repository and installs the `rex` package so normal OS updates keep it current:

```bash
curl -fsSL https://pkgs.superlogical.com/rex/install.sh | sh
```

On machines where `sudo` is unavailable, in unprivileged environments, or on read-only image-based systems, use the user-scoped install:

```bash
curl -fsSL https://pkgs.superlogical.com/rex/install.sh | sh -s -- --user
```

`--user` installs `rex` and `rex-open` into `~/.local/bin` without root privileges and runs `rex server install` automatically when systemd is active. When an unattended apply cannot prompt for an administrator password, set aside privileged steps or use the `--user` path according to the environment's privilege rules, and do not mark a partial install as finished.

Re-running `install.sh` without `--channel` preserves whichever channel (`stable`, `preview`, or `snapshot`) was originally installed; first installs default to `stable`.

### Windows and WSL2

WSL2 is the primary Unix development environment for `groundwork-windows`. Inside WSL2, install the Linux `rex` server and CLI using `https://pkgs.superlogical.com/rex/install.sh`, manage `~/.config/rex/init.lua`, and run `rex server install` when systemd is enabled in WSL2 (or `rex server start` when systemd is off).

On the Windows host, `Superlogical.RexServer` is available via WinGet from `https://pkgs.superlogical.com/rex/winget` with configuration at `%AppData%\rex\init.lua`. Remote Linux, Omarchy, or macOS Rex servers are reached from Windows or WSL2 over SSH across the personal Tailscale tailnet.

## Remote hosts over SSH and Tailscale

Rex attaches to remote Rex servers over SSH. Use your personal Tailscale tailnet and MagicDNS names as documented in [Tailscale across Groundwork environments](tailscale.md).

- No additional tailnet port grant is required beyond the existing owner-scoped SSH grant (`tcp:22` plus Tailscale SSH check mode or host SSH).
- Do not bind or expose a raw Rex server socket on `0.0.0.0` or the public internet.
- Keep MagicDNS machine names, Tailscale IP addresses, and SSH credentials local, outside Git.
- Keep repositories and agent credentials on the machine that owns them; attach remotely with Rex over SSH rather than copying secrets between machines.

## Doctor and health verification

Each environment repository's doctor or verification pass checks the Rex pieces it owns:

1. **CLI present:** `rex --version` succeeds and `rex` is on `PATH` (including `~/.local/bin` for `--user` installs).
2. **Configuration valid:** `~/.config/rex/init.lua` (or `%AppData%\rex\init.lua` on a Windows host) exists when managed, and `rex config reload` exits cleanly against a running server.
3. **Server running:** On Linux and WSL2 with systemd, the user systemd service installed by `rex server install` is active; without systemd, the local user server is reachable.
4. **Desktop client present where expected:** On macOS, `Rex.app` is installed via the `rex-app` cask; on Omarchy, `omarchy/little-arms` is installed (`pacman -Q little-arms`) and Rex updates remain managed by `omarchy update`.
5. **Remote attach verified:** Connecting to a remote tailnet host over SSH attaches to persistent Rex sessions and survives disconnect/reconnect without copying credentials.
