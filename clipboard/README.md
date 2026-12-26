# Clipboard (`gw-clip`)

Reference implementation for the contract in
[docs/clipboard.md](../docs/clipboard.md). Environment repos install or symlink
`gw-clip.sh` onto `PATH` as `gw-clip` from the `core` pin. This directory
installs nothing and never touches machine configuration.

- `gw-clip.sh`: `gw-clip push <host>` and `gw-clip pull <host>` over Tailscale
  SSH, enforcing UTF-8 text, a size cap, tailnet peer verification, in-memory
  handling, and Wayland session discovery on Linux.
