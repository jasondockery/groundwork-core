# Clipboard over Tailscale SSH

One contract for copying and pasting text between Groundwork machines over a
personal tailnet without a remote-desktop session, independently of whichever
terminal or viewer is in use. Core owns the contract and a reference helper,
[`clipboard/gw-clip.sh`](../clipboard/gw-clip.sh). Environment repos install it
on `PATH` as `gw-clip` (or source/vendor it from the `core` pin) and own any
OS package installs (`wl-clipboard` on Omarchy/Hyprland, OpenSSH/Tailscale
setup).

## Commands

```bash
gw-clip push <host>
gw-clip pull <host>
```

- `gw-clip push <host>` reads this machine's clipboard and writes it to
  `<host>`'s clipboard.
- `gw-clip pull <host>` reads `<host>`'s clipboard and writes it to this
  machine's clipboard.
- `<host>` may be a peer's MagicDNS short name, its full MagicDNS name, or
  `<user>@<host>` when the remote login name differs from the local user.

## Payload rules

- **Text only, UTF-8:** payloads must be valid UTF-8 text with no NUL bytes.
  Binary data (images, archives, invalid byte sequences) is rejected before
  writing to the destination clipboard.
- **Size cap:** payloads are capped at `1048576` bytes (1 MiB) by default.
  `GW_CLIP_MAX_BYTES` may override the limit with a positive integer byte count
  (no leading zeros). Oversized payloads fail cleanly without modifying the
  destination clipboard.
- **Non-empty payloads:** an empty source clipboard is refused with a clear
  message on both macOS and Linux rather than clearing the destination
  clipboard.
- **Exact text preservation:** trailing newlines are preserved as-is; neither
  `push` nor `pull` adds or strips a final newline.

## Transport

- **SSH over Tailscale only:** `gw-clip` uses ordinary `ssh -T` (and `-n` with
  detached stdin on `pull`) to the peer's verified MagicDNS name from
  `tailscale status --json`, inheriting stderr so Tailscale SSH check-mode
  reauthentication prompts stream live.
- **No new daemon, no new port, no cloud service:** it rides on the existing
  SSH and Tailscale policy documented in [Tailscale](tailscale.md).
- **Tailnet peer verification:** before invoking `ssh`, `gw-clip` checks
  `tailscale status --json`, verifies Tailscale is running, and confirms that
  `<host>` matches a peer in the local tailnet. Non-tailnet hostnames, raw IP
  addresses, public domains, and the local machine itself are refused.

## Per-OS clipboard access

| Environment | Write / Read tools | Session requirements |
|---|---|---|
| macOS | `pbcopy` / `pbpaste` | Runs with `LC_CTYPE=UTF-8` so UTF-8 survives SSH sessions without forwarded locale variables. |
| Omarchy / Hyprland (Wayland Linux) | `wl-copy` / `wl-paste` | Uses `wl-copy --type "text/plain;charset=utf-8"` (with stdout/stderr redirected to `/dev/null` so the background clipboard owner does not keep SSH open) and `wl-paste --no-newline`. |

### Finding the Wayland session over SSH

An inbound SSH session on Omarchy/Hyprland normally starts without
`WAYLAND_DISPLAY` (and sometimes without `XDG_RUNTIME_DIR`). On Linux, both the
local and remote sides resolve the Wayland session in this order:

1. Use `XDG_RUNTIME_DIR` if set; otherwise fall back to `/run/user/$(id -u)`
   when that directory exists. If neither is available, fail with a clear error.
2. If `WAYLAND_DISPLAY` is set, verify that its Unix socket exists (relative to
   `XDG_RUNTIME_DIR`, or absolute if starting with `/`). Fail clearly if missing.
3. If `WAYLAND_DISPLAY` is unset, scan `$XDG_RUNTIME_DIR/wayland-*` for Unix
   sockets (`-S`, ignoring `.lock` files):
   - If exactly one socket exists, export its basename as `WAYLAND_DISPLAY`.
   - If zero sockets exist, fail clearly (no active Wayland session).
   - If more than one socket exists, fail clearly and instruct the user to set
     `WAYLAND_DISPLAY` (on the remote side, since SSH does not forward it) or
     remove stale sockets.

## Safety

- **Never log clipboard contents:** error messages describe only the failure
  condition (size cap, invalid UTF-8, missing Wayland session, non-tailnet host)
  and never echo clipboard bytes.
- **Never write clipboard contents to disk:** payloads stay in memory and pipes.
  No temporary files, caches, or history files are created.
- **Fail before clobbering on validation failures:** `push` validates the local
  clipboard (non-empty, UTF-8, within size cap) before opening SSH; `pull`
  validates the remote clipboard before invoking the local clipboard writer. A
  validation failure leaves the destination clipboard intact. (A dropped SSH
  connection mid-`push` can still leave a truncated remote clipboard.)
- **Fail closed on peer checks:** if `tailscale` is unavailable, not running, or
  does not list `<host>` as a peer, `gw-clip` refuses the transfer.

## Out of scope

Automatic background clipboard sync is out of scope for this contract. Manual
`push` and `pull` keep clipboard transfers explicit and avoid unintended data
movement between machines; revisit only after real-world use.

## Core boundary

Core owns the contract, the reference helper in [`clipboard/`](../clipboard/README.md),
and its fake-backed tests. Core does not install `gw-clip`, `wl-clipboard`,
Tailscale, or SSH configuration. Environment repos (`groundwork-mac` and
`groundwork-omarchy-mac-arm64`) pin this repo and wire `gw-clip` into their
user `PATH`.
