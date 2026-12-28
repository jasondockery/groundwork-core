#!/usr/bin/env bash
# Target: bash 3.2+ (stock macOS). Git credential helper that picks the gh
# account by repository owner. See git-credential/README.md.
#
#   owner-credential-helper.sh get|store|erase   (git credential protocol)
#   owner-credential-helper.sh gh-path           (print the gh it would run)
#
# On `get` for https://github.com/<owner>/..., it looks up the global
# `ghaccount.<owner>` and prints that account's token from
# `gh auth token -u <account>`. An owner with no mapping, another host, or no
# path prints nothing and exits 0, so the next helper (gh's own) answers. A
# mapped owner whose token cannot be read fails closed: it prints `quit=1`, so
# git stops instead of trying the active gh account, and names the owner and
# account on stderr. With the optional reserved key `ghaccount.default` set, an
# unmapped github.com owner gets that account the same way (and fails closed
# the same way) instead of falling through to gh's active account. The token
# is written only to stdout, in protocol form.
# `store` and `erase` do nothing. Only the global config (with its includes)
# is read, never a repository's own config.
set -u

# Fail-closed re-entry circuit breaker (zero child spawns).
# On `get`, emit `quit=1` so git stops instead of falling through to the next
# credential helper (fail closed). Keep `gh-path` stdout empty on trip.
# Wrapper allows depth 0..4 and execs real_gh at depth 1..5, so the helper
# accepts 0..5 (a git HTTPS lookup inside the 5th nested gh still succeeds).
if [ "${GROUNDWORK_GH_WRAPPER_SEEN:-}" = "1" ]; then
  printf 'owner-credential-helper: re-entry detected (GROUNDWORK_GH_WRAPPER_SEEN=1)\n' >&2
  [ "${1:-}" = get ] && printf 'quit=1\n'
  exit 127
fi
_gw_depth=${GROUNDWORK_GH_WRAPPER_DEPTH:-0}
case "$_gw_depth" in
  0|1|2|3|4|5) ;;
  *)
    printf 'owner-credential-helper: re-entry depth limit reached (GROUNDWORK_GH_WRAPPER_DEPTH=%s)\n' "$_gw_depth" >&2
    [ "${1:-}" = get ] && printf 'quit=1\n'
    exit 127
    ;;
esac

# Read from outside any repository, so includeIf and a repository's own
# config never change the answer; setup and the doctor read the same way.
gcfg() { (cd / && env -u GIT_DIR -u GIT_WORK_TREE git config --global --includes "$@" 2>/dev/null); }

self=${BASH_SOURCE[0]:-$0}
case "$self" in
  */*) self_dir=${self%/*}; [ -n "$self_dir" ] || self_dir=/ ;;
  *)   self_dir=. ;;
esac

# True if FILE (following symlinks) is a Groundwork gh-owner-wrapper script.
# Reads at most 128 bytes so real gh binaries are never scanned.
is_gh_wrapper() {
  local f=$1 l1="" l2=""
  [ -r "$f" ] && [ ! -d "$f" ] || return 1
  {
    IFS= read -r l1 || true
    IFS= read -r l2 || true
  } <<EOF
$(dd if="$f" bs=128 count=1 2>/dev/null | LC_ALL=C tr -d '\0')
EOF
  [ "$l1" = "# groundwork-gh-owner-wrapper" ] || [ "$l2" = "# groundwork-gh-owner-wrapper" ]
}

is_real_gh() {
  local cand=$1
  case "$cand" in
    /*) ;;
    *) return 1 ;;
  esac
  [ ! -d "$cand" ] && [ -x "$cand" ] || return 1
  if [ -n "$self" ] && [ "$cand" -ef "$self" ]; then
    return 1
  fi
  ! is_gh_wrapper "$cand"
}

# If CAND is a mise shim (*/mise/shims/gh), prefer the underlying installed
# binary so mise.toml env vars (such as GH_TOKEN) cannot clobber the token
# selected by the wrapper. Falls back to CAND only if no direct binary is found.
resolve_mise_shim() {
  local cand=$1 mise_root bin
  case "$cand" in
    */mise/shims/gh) ;;
    *) printf '%s\n' "$cand"; return 0 ;;
  esac
  mise_root=${cand%/shims/gh}
  for bin in \
    "$mise_root/installs/gh/latest/.mise-bins/gh" \
    "$mise_root/installs/gh/latest/bin/gh" \
    "$mise_root/installs/gh/latest/gh"; do
    if is_real_gh "$bin"; then
      case "$bin" in
        */mise/shims/gh) ;;
        *) printf '%s\n' "$bin"; return 0 ;;
      esac
    fi
  done
  if command -v mise >/dev/null 2>&1; then
    bin=$(GROUNDWORK_GH_WRAPPER_SEEN=1 mise which gh </dev/null 2>/dev/null) || bin=
    if is_real_gh "$bin"; then
      case "$bin" in
        */mise/shims/gh) ;;
        *) printf '%s\n' "$bin"; return 0 ;;
      esac
    fi
  fi
  printf '%s\n' "$cand"
}

# gh lookup order: GROUNDWORK_GH (absolute only), global `groundwork.ghPath`
# (absolute only), the mise shim (preferring its underlying installed binary
# over the shim), trusted system locations, then absolute PATH entries strictly
# AFTER an anchor directory (--after-dir DIR, dirname "$self", or the first
# Groundwork wrapper on PATH). If no anchor is on PATH, fail closed (return 1)
# rather than scanning PATH from the front.
_dir_matches_anchor() {
  local dir=$1 anchor=$2
  [ -n "$anchor" ] || return 1
  if [ -d "$anchor" ] && [ "$dir" -ef "$anchor" ]; then
    return 0
  fi
  [ "${dir%/}" = "${anchor%/}" ]
}

gh_path() {
  local anchor_dir="" p rest dir cand anchor_found=0 anchor_mode="" after_anchor=0
  if [ "${1:-}" = "--after-dir" ]; then
    anchor_dir=${2:-}
  fi
  for p in "${GROUNDWORK_GH:-}" "$(gcfg --get groundwork.ghPath)" \
           "${HOME:+$HOME/.local/share/mise/shims/gh}"; do
    if is_real_gh "$p"; then resolve_mise_shim "$p"; return 0; fi
  done
  rest=${GROUNDWORK_GH_TRUSTED_PATHS-/opt/homebrew/bin/gh:/home/linuxbrew/.linuxbrew/bin/gh:/usr/local/bin/gh:/usr/bin/gh}
  while [ -n "$rest" ]; do
    case "$rest" in
      *:*) p=${rest%%:*}; rest=${rest#*:} ;;
      *)   p=$rest; rest= ;;
    esac
    if is_real_gh "$p"; then resolve_mise_shim "$p"; return 0; fi
  done
  if [ -n "$anchor_dir" ]; then
    rest=${PATH:-}
    while [ -n "$rest" ]; do
      case "$rest" in
        *:*) dir=${rest%%:*}; rest=${rest#*:} ;;
        *)   dir=$rest; rest= ;;
      esac
      case "$dir" in /*) ;; *) continue ;; esac
      if _dir_matches_anchor "$dir" "$anchor_dir"; then
        anchor_found=1
        anchor_mode=arg
        break
      fi
    done
  fi
  if [ "$anchor_found" = 0 ]; then
    rest=${PATH:-}
    while [ -n "$rest" ]; do
      case "$rest" in
        *:*) dir=${rest%%:*}; rest=${rest#*:} ;;
        *)   dir=$rest; rest= ;;
      esac
      case "$dir" in /*) ;; *) continue ;; esac
      if [ -n "$self_dir" ] && [ "$dir" -ef "$self_dir" ]; then
        anchor_found=1
        anchor_mode=self
        break
      fi
    done
  fi
  if [ "$anchor_found" = 0 ]; then
    rest=${PATH:-}
    while [ -n "$rest" ]; do
      case "$rest" in
        *:*) dir=${rest%%:*}; rest=${rest#*:} ;;
        *)   dir=$rest; rest= ;;
      esac
      case "$dir" in /*) ;; *) continue ;; esac
      if is_gh_wrapper "$dir/gh"; then
        anchor_found=1
        anchor_mode=wrapper
        break
      fi
    done
  fi
  [ "$anchor_found" = 1 ] || return 1
  rest=${PATH:-}
  while [ -n "$rest" ]; do
    case "$rest" in
      *:*) dir=${rest%%:*}; rest=${rest#*:} ;;
      *)   dir=$rest; rest= ;;
    esac
    case "$dir" in
      /*) ;;
      *) continue ;;
    esac
    if [ "$after_anchor" = 0 ]; then
      case "$anchor_mode" in
        arg)     _dir_matches_anchor "$dir" "$anchor_dir" && after_anchor=1 ;;
        self)    [ "$dir" -ef "$self_dir" ] && after_anchor=1 ;;
        wrapper) is_gh_wrapper "$dir/gh" && after_anchor=1 ;;
      esac
      continue
    fi
    cand="$dir/gh"
    if is_real_gh "$cand"; then resolve_mise_shim "$cand"; return 0; fi
  done
  return 1
}

refuse() {
  if [ "${4:-}" = default ]; then
    printf 'owner-credential-helper: owner %s is unmapped and ghaccount.default names gh account %s, but %s; fix: gh auth login -h github.com (sign in as %s)\n' \
      "$1" "$2" "$3" "$2" >&2
  else
    printf 'owner-credential-helper: owner %s maps to gh account %s, but %s; fix: gh auth login -h github.com (sign in as %s)\n' \
      "$1" "$2" "$3" "$2" >&2
  fi
  printf 'quit=1\n'
}

get() {
  local LC_ALL=C line protocol="" host="" path="" owner account gh token key="" via=map rc=1
  while IFS= read -r line; do
    [ -n "$line" ] || break
    case "$line" in
      protocol=*) protocol=${line#protocol=} ;;
      host=*) host=${line#host=} ;;
      path=*) path=${line#path=} ;;
    esac
  done
  # Git applies the github.com chain to GitHub.com and github.com:443 too.
  protocol=$(printf '%s' "$protocol" | tr '[:upper:]' '[:lower:]')
  host=$(printf '%s' "$host" | tr '[:upper:]' '[:lower:]')
  host=${host%:443}
  [ "$protocol" = https ] && [ "$host" = github.com ] && [ -n "$path" ] || return 0
  owner=${path%%/*}
  # A GitHub owner: letters, digits and hyphens. A git config variable name
  # must also start with a letter, so `1password` can never be mapped.
  case "$owner" in ''|*[!A-Za-z0-9-]*) return 0 ;; esac
  case "$owner" in [A-Za-z]*) key="ghaccount.$owner" ;; esac
  # Exit 1 means no mapping; anything higher is a config error: fail closed.
  if [ -n "$key" ]; then
    rc=0
    account=$(gcfg --get "$key") || rc=$?
  fi
  if [ "$rc" -eq 1 ]; then
    # Unmapped: use the optional ghaccount.default, else let the next helper
    # (gh's own) answer with the active account, as before.
    key=ghaccount.default
    via=default
    rc=0
    account=$(gcfg --get "$key") || rc=$?
    [ "$rc" -ne 1 ] || return 0
    [ "$rc" -ne 0 ] || [ -n "$account" ] || return 0
  fi
  if [ "$rc" -ne 0 ]; then
    printf 'owner-credential-helper: cannot read %s; fix: run git config --global --includes --get %s to see the error\n' \
      "$key" "$key" >&2
    printf 'quit=1\n'
    return 0
  fi
  case "$account" in
    ''|-*|*[!A-Za-z0-9-]*)
      printf 'owner-credential-helper: %s is not a gh account name; fix: git config --global %s <account>\n' \
        "$key" "$key" >&2
      printf 'quit=1\n'
      return 0
      ;;
  esac
  # Probe mode: return the mapped account and the caller's nonce without
  # calling gh, so setup and the doctor can prove this helper answered.
  if [ -n "${GROUNDWORK_CREDENTIAL_PROBE:-}" ]; then
    case "$GROUNDWORK_CREDENTIAL_PROBE" in
      *[!A-Za-z0-9_-]*) ;;
      *) printf 'username=%s\npassword=%s\n' "$account" "$GROUNDWORK_CREDENTIAL_PROBE"; return 0 ;;
    esac
  fi
  gh=$(gh_path) || { refuse "$owner" "$account" "gh was not found" "$via"; return 0; }
  token=$(GROUNDWORK_GH_WRAPPER_SEEN=1 GH_PROMPT_DISABLED=1 "$gh" auth token -h github.com -u "$account" </dev/null 2>/dev/null) || token=
  case "$token" in ''|*[[:space:]]*) refuse "$owner" "$account" "gh has no token for it" "$via"; return 0 ;; esac
  printf 'username=%s\npassword=%s\n' "$account" "$token"
}

case "${1:-}" in
  get) get; exit 0 ;;
  store|erase) cat >/dev/null; exit 0 ;;
  gh-path) shift; gh_path "$@" ;;
  *) echo "usage: $0 get|store|erase|gh-path" >&2; exit 64 ;;
esac
