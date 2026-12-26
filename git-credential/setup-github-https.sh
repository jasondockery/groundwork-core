#!/usr/bin/env bash
# Target: bash 3.2+ (stock macOS). Idempotent setup for GitHub over HTTPS with
# per-owner gh accounts. Platform installers call it; see README.md.
#
#   setup-github-https.sh [--map OWNER=ACCOUNT]... [--helper PATH]
#                         [--install-gh-wrapper DIR]
#
# Writes exactly two things: the Groundwork-owned file
# ${XDG_CONFIG_HOME:-~/.config}/groundwork/github-https.gitconfig, regenerated
# from the arguments (staged to a temp file and renamed atomically while a
# single lock guards the whole run), and one include.path line in the global
# config through `git config --global --add`, only when it is not already
# included. It also installs the helper to a stable path, optionally installs
# gh-owner-wrapper.sh as DIR/gh when --install-gh-wrapper DIR is given, sets
# gh's git_protocol to https when it is not already https, and verifies that no
# later github.com credential block shadows the owned file and that every
# mapped owner passes the nonce probe. A second run with the same arguments
# writes nothing. Verify repos with check-github-https.sh.
set -eu -o pipefail

here=$(cd "$(dirname "$0")" && pwd -P)
# shellcheck source-path=SCRIPTDIR source=github-https-lib.sh
. "$here/github-https-lib.sh"
install_dir=${XDG_DATA_HOME:-$HOME/.local/share}/groundwork/git-credential
file=$(owned_file)
helper=
wrapper_dir=
wrapper_target=
maps=()

usage() { echo "usage: ${0##*/} [--map OWNER=ACCOUNT]... [--helper PATH] [--install-gh-wrapper DIR]" >&2; exit 64; }
die() { printf 'setup-github-https: %s\n' "$1" >&2; exit "${2:-1}"; }

while [ $# -gt 0 ]; do
  case "$1" in
    --map) [ $# -ge 2 ] || usage; maps+=("$2"); shift 2 ;;
    --helper) [ $# -ge 2 ] || usage; helper=$2; shift 2 ;;
    --install-gh-wrapper) [ $# -ge 2 ] || usage; wrapper_dir=$2; shift 2 ;;
    *) usage ;;
  esac
done

# Values are written unquoted and helpers run through the shell; keep them safe.
check_path() {
  case "$1" in /*) ;; *) die "not an absolute path: $1" "$2" ;; esac
  case "$1" in *[!A-Za-z0-9/._+@~-]*) die "path has characters git would split: $1" "$2" ;; esac
}

# Validate every argument before the first write.
owners=' '
for m in ${maps[@]+"${maps[@]}"}; do
  case "$m" in *=*) ;; *) die "--map needs OWNER=ACCOUNT: $m" 64 ;; esac
  owner=$(lower "${m%%=*}") account=${m#*=}
  case "$owner" in [a-z]*) ;; *) die "owner must start with a letter (git config key): $owner" 64 ;; esac
  case "$owner$account" in *[!A-Za-z0-9-]*) die "owner and account are letters, digits and hyphens: $m" 64 ;; esac
  [ -n "$account" ] && [ "${account#-}" = "$account" ] || die "bad account in $m" 64
  case "$owners" in *" $owner "*) die "owner given twice: $owner" 64 ;; esac
  owners="$owners$owner "
done
if [ -n "$helper" ]; then
  check_path "$helper" 64
  [ -x "$helper" ] || die "helper not executable: $helper"
else
  helper=$install_dir/owner-credential-helper.sh
  check_path "$helper" 1
fi
check_path "$file" 1
if [ -n "$wrapper_dir" ]; then
  check_path "$wrapper_dir" 64
  wrapper_target=$wrapper_dir/gh
  if [ -e "$wrapper_target" ] || [ -L "$wrapper_target" ]; then
    if [ -L "$wrapper_target" ] || ! grep -q '^# groundwork-gh-owner-wrapper$' "$wrapper_target" 2>/dev/null; then
      die "refusing to overwrite existing non-Groundwork file: $wrapper_target" 1
    fi
  fi
fi
gh=$("$here/owner-credential-helper.sh" gh-path) || die "gh not found; install it or set GROUNDWORK_GH"
if [ -n "$wrapper_target" ] && [ -e "$wrapper_target" ] && [ "$gh" -ef "$wrapper_target" ]; then
  gh=
  rest=${PATH:-}
  while [ -n "$rest" ]; do
    case "$rest" in
      *:*) pdir=${rest%%:*}; rest=${rest#*:} ;;
      *)   pdir=$rest; rest= ;;
    esac
    [ -n "$pdir" ] || continue
    cand="$pdir/gh"
    if [ ! -d "$cand" ] && [ -x "$cand" ] && ! [ "$cand" -ef "$wrapper_target" ]; then
      gh=$cand
      break
    fi
  done
  [ -n "$gh" ] || die "real gh not found (only wrapper at $wrapper_target); install gh or set GROUNDWORK_GH"
fi
check_path "$gh" 1

changed=0
note() { printf 'setup-github-https: %s\n' "$*"; changed=1; }
lock=
lock_token=
tmp=
cleanup() {
  [ -n "$tmp" ] && rm -f "$tmp"
  if [ -n "$lock" ] && [ -n "$lock_token" ] && [ "$lock" -ef "$lock_token" ]; then
    rm -f "$lock"
  fi
  [ -n "$lock_token" ] && rm -f "$lock_token"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# Acquire a single lock for the whole setup run (file write + include.path)
# using an atomic hard link to a per-run token file. Because cleanup checks
# inode identity (-ef), a signal at any point removes our own lock and can
# never remove a lock owned by another process.
take_lock() {
  local dir
  dir=$(dirname "$1")
  mkdir -p "$dir"
  lock_token=$(mktemp "$dir/.setup-lock.XXXXXX")
  lock=$1.lock
  if ! ln "$lock_token" "$lock" 2>/dev/null; then
    lock=
    die "$1.lock exists: another setup is running; if none is, run: rm -f $(q "$1.lock")"
  fi
}

# stage_replace TARGET: compare $tmp against TARGET; rename atomically if different.
stage_replace() {
  local t=$tmp
  if cmp -s "$t" "$1"; then
    rm -f "$t"
    tmp=
  else
    mv -f "$t" "$1"
    tmp=
    note "wrote $1"
  fi
}

take_lock "$file"

if [ "$helper" = "$install_dir/owner-credential-helper.sh" ] \
   && ! { cmp -s "$here/owner-credential-helper.sh" "$helper" && [ -x "$helper" ]; }; then
  mkdir -p "$install_dir"
  tmp=$(mktemp "$install_dir/.owner-credential-helper.XXXXXX")
  cat "$here/owner-credential-helper.sh" > "$tmp"
  chmod 0755 "$tmp"
  stage_replace "$helper"
fi

if [ -n "$wrapper_target" ] \
   && ! { cmp -s "$here/gh-owner-wrapper.sh" "$wrapper_target" && [ -x "$wrapper_target" ]; }; then
  mkdir -p "$wrapper_dir"
  tmp=$(mktemp "$wrapper_dir/.gh-owner-wrapper.XXXXXX")
  cat "$here/gh-owner-wrapper.sh" > "$tmp"
  chmod 0755 "$tmp"
  stage_replace "$wrapper_target"
fi

# Chain: empty reset (drops osxkeychain or store from wider scopes), the owner
# helper, then gh's helper for owners with no mapping.
tmp=$(mktemp "$(dirname "$file")/.github-https.gitconfig.XXXXXX")
{
  printf '# Written by groundwork-core git-credential/setup-github-https.sh; rerun it to change.\n'
  printf '[credential "https://github.com"]\n\tuseHttpPath = true\n\thelper =\n\thelper = %s\n' "$helper"
  printf '\thelper = !%s auth git-credential\n' "$gh"
  if [ ${#maps[@]} -gt 0 ]; then
    printf '[ghaccount]\n'
    for m in "${maps[@]}"; do printf '\t%s = %s\n' "$(lower "${m%%=*}")" "${m#*=}"; done
  fi
} > "$tmp"
stage_replace "$file"

cur_proto=$(GH_PROMPT_DISABLED=1 "$gh" config get git_protocol </dev/null 2>/dev/null || true)
if [ "$cur_proto" != https ]; then
  GH_PROMPT_DISABLED=1 "$gh" config set git_protocol https </dev/null
  note "set gh git_protocol to https"
fi

if ! included "$file"; then
  # The file `git config --global` writes: ~/.gitconfig unless only the XDG one exists.
  g=${GIT_CONFIG_GLOBAL:-$HOME/.gitconfig} xdg=${XDG_CONFIG_HOME:-$HOME/.config}/git/config
  [ -n "${GIT_CONFIG_GLOBAL:-}" ] || [ -e "$g" ] || [ ! -e "$xdg" ] || g=$xdg
  if [ -L "$g" ] || { command -v chezmoi >/dev/null && chezmoi source-path "$g" </dev/null >/dev/null 2>&1; }; then
    printf 'setup-github-https: %s is managed (symlink or chezmoi), so it is not edited here.\n' "$g" >&2
    printf 'Add this to its source (see "Managed gitconfigs" in the README):\n[include]\n\tpath = %s\n' "$file" >&2
    exit 1
  fi
  git config --global --add include.path "$file"
  note "included $file from the global git config"
fi

if shadow=$(shadowed_after_include "$file"); then
  die "a later github.com credential block in $shadow shadows $file; move [include] after it or remove the later block" 1
fi

for m in ${maps[@]+"${maps[@]}"}; do
  owner=$(lower "${m%%=*}") account=${m#*=}
  got=$(probe "" "$owner/groundwork-doctor-probe.git" "$account")
  if [ "$got" != ok ]; then
    case "$got" in
      "fallback "*) why="another helper answered with username ${got#fallback } instead of the owner helper" ;;
      "user "*) why="git credential fill returned username ${got#user } instead of $account" ;;
      redacted) why="git credential fill returned a non-account username (redacted) instead of $account" ;;
      quit) why="the owner helper stopped git" ;;
      *) why="git credential fill returned no username" ;;
    esac
    die "verification failed for $owner -> $account: $why; run check-github-https.sh for details" 1
  fi
done

[ "$changed" = 1 ] || echo "setup-github-https: nothing changed"
