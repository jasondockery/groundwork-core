#!/usr/bin/env bash
# Reference implementation of the clipboard contract (docs/clipboard.md).
# Environment repos install or link this file onto PATH as `gw-clip`.
#
#   gw-clip push <host>
#   gw-clip pull <host>
#
# Text only (UTF-8, no NUL bytes), size-capped (default 1 MiB via
# GW_CLIP_MAX_BYTES), over SSH to verified Tailscale peers only.
# Never logs clipboard contents and never writes them to disk.
set -euo pipefail

MAX_BYTES="${GW_CLIP_MAX_BYTES:-1048576}"

fail() {
  printf 'gw-clip: %s\n' "$*" >&2
  exit 1
}

usage() {
  printf 'usage: %s push <host> | pull <host>\n' "${0##*/}" >&2
  exit 2
}

validate_max_bytes() {
  case "$MAX_BYTES" in
    ''|0*|*[!0-9]*)
      printf 'gw-clip: GW_CLIP_MAX_BYTES must be a positive integer\n' >&2
      exit 2
      ;;
  esac
}

# Parse [<user>@]<host> and validate characters to prevent option injection.
SSH_USER=""
TARGET_HOST=""
parse_target() {
  local raw="$1"
  if [ -z "$raw" ]; then
    usage
  fi
  case "$raw" in
    *@*@*)
      printf 'gw-clip: invalid target syntax\n' >&2
      exit 2
      ;;
    *@*)
      SSH_USER="${raw%@*}"
      TARGET_HOST="${raw#*@}"
      if [ -z "$SSH_USER" ] || [ -z "$TARGET_HOST" ]; then
        printf 'gw-clip: invalid target syntax\n' >&2
        exit 2
      fi
      case "$SSH_USER" in
        -*|*[!A-Za-z0-9._-]*)
          printf 'gw-clip: invalid SSH username\n' >&2
          exit 2
          ;;
      esac
      ;;
    *)
      SSH_USER=""
      TARGET_HOST="$raw"
      ;;
  esac
  case "$TARGET_HOST" in
    -*|.*|*[!A-Za-z0-9.-]*)
      printf 'gw-clip: invalid host name\n' >&2
      exit 2
      ;;
  esac
}

# Verify TARGET_HOST is a peer in `tailscale status --json` and print its
# canonical MagicDNS name. Fails closed if tailscale is missing, stopped,
# or the host is not a remote tailnet peer.
resolve_tailnet_peer() {
  local host="$1" status_json
  command -v tailscale >/dev/null 2>&1 || fail "tailscale CLI not found; cannot verify tailnet peer"
  command -v python3 >/dev/null 2>&1 || fail "python3 not found"

  if ! status_json="$(tailscale status --json 2>/dev/null)"; then
    fail "tailscale status failed; cannot verify tailnet peer"
  fi

  printf '%s' "$status_json" | python3 -I -c '
import json, sys

target = sys.argv[1].rstrip(".").lower()
try:
    data = json.load(sys.stdin)
except Exception:
    sys.stderr.write("gw-clip: could not parse tailscale status --json\n")
    sys.exit(1)

state = data.get("BackendState")
if state != "Running":
    sys.stderr.write(f"gw-clip: tailscale is not running (state: {state or '\''unknown'\''})\n")
    sys.exit(1)

peers = data.get("Peer") or {}
matches = []
for peer in peers.values():
    if not isinstance(peer, dict):
        continue
    dns = (peer.get("DNSName") or "").rstrip(".").lower()
    if not dns:
        continue
    short = dns.split(".", 1)[0]
    if target == dns or target == short:
        matches.append(dns)

if len(matches) == 1:
    sys.stdout.write(matches[0])
    sys.exit(0)
if len(matches) > 1:
    sys.stderr.write(f"gw-clip: ambiguous tailnet peer name: {sys.argv[1]}\n")
    sys.exit(1)

self_node = data.get("Self") or {}
self_dns = (self_node.get("DNSName") or "").rstrip(".").lower()
if self_dns and (target == self_dns or target == self_dns.split(".", 1)[0]):
    sys.stderr.write(f"gw-clip: {sys.argv[1]} is this machine, not a remote tailnet peer\n")
    sys.exit(1)

sys.stderr.write(f"gw-clip: {sys.argv[1]} is not a tailnet peer (refusing non-tailnet host)\n")
sys.exit(1)
' "$host"
}

# Resolve local Wayland environment variables on Linux.
ensure_local_wayland() {
  local uid sock s found="" count=0
  if [ -z "${XDG_RUNTIME_DIR:-}" ]; then
    uid="$(id -u)"
    if [ -d "/run/user/$uid" ]; then
      XDG_RUNTIME_DIR="/run/user/$uid"
      export XDG_RUNTIME_DIR
    else
      fail "Wayland runtime directory not found (XDG_RUNTIME_DIR unset and /run/user/$uid missing)"
    fi
  fi
  if [ -n "${WAYLAND_DISPLAY:-}" ]; then
    case "$WAYLAND_DISPLAY" in
      /*) sock="$WAYLAND_DISPLAY" ;;
      *) sock="$XDG_RUNTIME_DIR/$WAYLAND_DISPLAY" ;;
    esac
    [ -S "$sock" ] || fail "Wayland socket not found ($sock)"
  else
    for s in "$XDG_RUNTIME_DIR"/wayland-*; do
      [ -S "$s" ] || continue
      found="${s##*/}"
      count=$((count + 1))
    done
    if [ "$count" -eq 0 ]; then
      fail "no active Wayland session found in $XDG_RUNTIME_DIR"
    elif [ "$count" -gt 1 ]; then
      fail "multiple Wayland displays found in $XDG_RUNTIME_DIR; set WAYLAND_DISPLAY"
    fi
    WAYLAND_DISPLAY="$found"
    export WAYLAND_DISPLAY
  fi
}

# Build a POSIX sh remote command (using double quotes only so sh -c '...' works
# regardless of whether the remote login shell is sh, bash, zsh, or fish).
remote_clipboard_cmd() {
  local mode="$1"
  if [ "$mode" = "write" ]; then
    cat <<'EOF'
sh -c 'set -eu
os=$(uname -s)
if [ "$os" = "Darwin" ]; then
  command -v pbcopy >/dev/null 2>&1 || { printf "%s\n" "gw-clip: remote pbcopy not found" >&2; exit 1; }
  exec env LC_CTYPE=UTF-8 pbcopy
elif [ "$os" = "Linux" ]; then
  command -v wl-copy >/dev/null 2>&1 || { printf "%s\n" "gw-clip: remote wl-copy not found" >&2; exit 1; }
  if [ -z "${XDG_RUNTIME_DIR:-}" ]; then
    uid=$(id -u)
    if [ -d "/run/user/$uid" ]; then
      XDG_RUNTIME_DIR="/run/user/$uid"
      export XDG_RUNTIME_DIR
    else
      printf "%s\n" "gw-clip: remote Wayland runtime directory not found (XDG_RUNTIME_DIR unset and /run/user/$uid missing)" >&2
      exit 1
    fi
  fi
  if [ -n "${WAYLAND_DISPLAY:-}" ]; then
    case "$WAYLAND_DISPLAY" in
      /*) sock="$WAYLAND_DISPLAY" ;;
      *) sock="$XDG_RUNTIME_DIR/$WAYLAND_DISPLAY" ;;
    esac
    [ -S "$sock" ] || { printf "%s\n" "gw-clip: remote Wayland socket not found ($sock)" >&2; exit 1; }
  else
    found=""
    count=0
    for s in "$XDG_RUNTIME_DIR"/wayland-*; do
      [ -S "$s" ] || continue
      found="${s##*/}"
      count=$((count + 1))
    done
    if [ "$count" -eq 0 ]; then
      printf "%s\n" "gw-clip: no active remote Wayland session in $XDG_RUNTIME_DIR" >&2
      exit 1
    elif [ "$count" -gt 1 ]; then
      printf "%s\n" "gw-clip: multiple remote Wayland displays in $XDG_RUNTIME_DIR; set WAYLAND_DISPLAY on the remote side or remove stale sockets" >&2
      exit 1
    fi
    WAYLAND_DISPLAY="$found"
    export WAYLAND_DISPLAY
  fi
  wl-copy --type "text/plain;charset=utf-8" >/dev/null 2>&1 || { printf "%s\n" "gw-clip: remote wl-copy failed" >&2; exit 1; }
else
  printf "%s\n" "gw-clip: unsupported remote OS: $os" >&2
  exit 1
fi'
EOF
  else
    cat <<'EOF'
sh -c 'set -eu
os=$(uname -s)
if [ "$os" = "Darwin" ]; then
  command -v pbpaste >/dev/null 2>&1 || { printf "%s\n" "gw-clip: remote pbpaste not found" >&2; exit 1; }
  exec env LC_CTYPE=UTF-8 pbpaste
elif [ "$os" = "Linux" ]; then
  command -v wl-paste >/dev/null 2>&1 || { printf "%s\n" "gw-clip: remote wl-paste not found" >&2; exit 1; }
  if [ -z "${XDG_RUNTIME_DIR:-}" ]; then
    uid=$(id -u)
    if [ -d "/run/user/$uid" ]; then
      XDG_RUNTIME_DIR="/run/user/$uid"
      export XDG_RUNTIME_DIR
    else
      printf "%s\n" "gw-clip: remote Wayland runtime directory not found (XDG_RUNTIME_DIR unset and /run/user/$uid missing)" >&2
      exit 1
    fi
  fi
  if [ -n "${WAYLAND_DISPLAY:-}" ]; then
    case "$WAYLAND_DISPLAY" in
      /*) sock="$WAYLAND_DISPLAY" ;;
      *) sock="$XDG_RUNTIME_DIR/$WAYLAND_DISPLAY" ;;
    esac
    [ -S "$sock" ] || { printf "%s\n" "gw-clip: remote Wayland socket not found ($sock)" >&2; exit 1; }
  else
    found=""
    count=0
    for s in "$XDG_RUNTIME_DIR"/wayland-*; do
      [ -S "$s" ] || continue
      found="${s##*/}"
      count=$((count + 1))
    done
    if [ "$count" -eq 0 ]; then
      printf "%s\n" "gw-clip: no active remote Wayland session in $XDG_RUNTIME_DIR" >&2
      exit 1
    elif [ "$count" -gt 1 ]; then
      printf "%s\n" "gw-clip: multiple remote Wayland displays in $XDG_RUNTIME_DIR; set WAYLAND_DISPLAY on the remote side or remove stale sockets" >&2
      exit 1
    fi
    WAYLAND_DISPLAY="$found"
    export WAYLAND_DISPLAY
  fi
  exec wl-paste --no-newline
else
  printf "%s\n" "gw-clip: unsupported remote OS: $os" >&2
  exit 1
fi'
EOF
  fi
}

# Transfer in memory: read from src_cmd, enforce size cap and UTF-8 text (no
# NUL bytes), then write to dst_cmd only if valid. Never writes to disk and
# never logs clipboard contents.
transfer_in_memory() {
  local mode="$1" local_os="$2" ssh_target="$3" remote_cmd="$4"
  python3 -I -c '
import os, subprocess, sys

mode, local_os, ssh_target, remote_cmd, max_bytes_s = sys.argv[1:6]
max_bytes = int(max_bytes_s)

env = dict(os.environ)
if local_os == "Darwin":
    env["LC_CTYPE"] = "UTF-8"
    local_read = ["pbpaste"]
    local_write = ["pbcopy"]
else:
    local_read = ["wl-paste", "--no-newline"]
    local_write = ["wl-copy", "--type", "text/plain;charset=utf-8"]

if mode == "push":
    ssh_cmd = ["ssh", "-T", "--", ssh_target, remote_cmd]
    src_cmd, dst_cmd = local_read, ssh_cmd
    src_label, dst_label = "local clipboard", "remote clipboard"
    src_is_ssh, dst_is_ssh = False, True
    dst_detach = False
else:
    ssh_cmd = ["ssh", "-T", "-n", "--", ssh_target, remote_cmd]
    src_cmd, dst_cmd = ssh_cmd, local_write
    src_label, dst_label = "remote clipboard", "local clipboard"
    src_is_ssh, dst_is_ssh = True, False
    dst_detach = (local_os == "Linux")

try:
    proc = subprocess.Popen(
        src_cmd,
        stdin=subprocess.DEVNULL if src_is_ssh else None,
        stdout=subprocess.PIPE,
        stderr=None if src_is_ssh else subprocess.PIPE,
        env=env,
    )
except FileNotFoundError:
    sys.stderr.write(f"gw-clip: command not found: {src_cmd[0]}\n")
    sys.exit(1)

data = proc.stdout.read(max_bytes + 1)
if len(data) > max_bytes:
    proc.stdout.close()
    try:
        proc.terminate()
    except Exception:
        pass
    try:
        proc.wait(timeout=2)
    except Exception:
        proc.kill()
        proc.wait()
    sys.stderr.write(f"gw-clip: {src_label} exceeds size limit ({max_bytes} bytes)\n")
    sys.exit(1)

err = proc.stderr.read() if proc.stderr is not None else b""
rc = proc.wait()
if rc != 0:
    msg = err.decode("utf-8", errors="replace").strip()
    if msg:
        sys.stderr.write(msg + "\n")
    elif not src_is_ssh:
        sys.stderr.write(f"gw-clip: failed to read {src_label}\n")
    sys.exit(1)

if len(data) == 0:
    sys.stderr.write(f"gw-clip: {src_label} is empty\n")
    sys.exit(1)

if b"\x00" in data:
    sys.stderr.write(f"gw-clip: {src_label} is not valid UTF-8 text\n")
    sys.exit(1)
try:
    data.decode("utf-8")
except UnicodeDecodeError:
    sys.stderr.write(f"gw-clip: {src_label} is not valid UTF-8 text\n")
    sys.exit(1)

try:
    if dst_detach:
        res = subprocess.run(dst_cmd, input=data, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, env=env)
    elif dst_is_ssh:
        res = subprocess.run(dst_cmd, input=data, stdout=subprocess.DEVNULL,
                             stderr=None, env=env)
    else:
        res = subprocess.run(dst_cmd, input=data, stdout=subprocess.DEVNULL,
                             stderr=subprocess.PIPE, env=env)
except FileNotFoundError:
    sys.stderr.write(f"gw-clip: command not found: {dst_cmd[0]}\n")
    sys.exit(1)

if res.returncode != 0:
    msg = ""
    if not dst_detach and not dst_is_ssh and res.stderr:
        msg = res.stderr.decode("utf-8", errors="replace").strip()
    if msg:
        sys.stderr.write(msg + "\n")
    elif not dst_is_ssh:
        sys.stderr.write(f"gw-clip: failed to write {dst_label}\n")
    sys.exit(1)
' "$mode" "$local_os" "$ssh_target" "$remote_cmd" "$MAX_BYTES"
}

main() {
  [ $# -eq 2 ] || usage
  local action="$1" raw_target="$2" local_os peer_dns ssh_target remote_cmd
  case "$action" in
    push|pull) ;;
    *) usage ;;
  esac

  validate_max_bytes
  parse_target "$raw_target"

  command -v ssh >/dev/null 2>&1 || fail "ssh not found"

  peer_dns="$(resolve_tailnet_peer "$TARGET_HOST")"
  if [ -n "$SSH_USER" ]; then
    ssh_target="${SSH_USER}@${peer_dns}"
  else
    ssh_target="$peer_dns"
  fi

  local_os="$(uname -s)"
  case "$local_os" in
    Darwin)
      if [ "$action" = "push" ]; then
        command -v pbpaste >/dev/null 2>&1 || fail "pbpaste not found"
      else
        command -v pbcopy >/dev/null 2>&1 || fail "pbcopy not found"
      fi
      ;;
    Linux)
      if [ "$action" = "push" ]; then
        command -v wl-paste >/dev/null 2>&1 || fail "wl-paste not found"
      else
        command -v wl-copy >/dev/null 2>&1 || fail "wl-copy not found"
      fi
      ensure_local_wayland
      ;;
    *)
      fail "unsupported local OS: $local_os"
      ;;
  esac

  if [ "$action" = "push" ]; then
    remote_cmd="$(remote_clipboard_cmd write)"
  else
    remote_cmd="$(remote_clipboard_cmd read)"
  fi

  transfer_in_memory "$action" "$local_os" "$ssh_target" "$remote_cmd"
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  main "$@"
fi
