#!/usr/bin/env bash
# Target: bash 3.2+ (stock macOS, Linux, WSL2). Idempotent installer and
# read-only verifier for the Groundwork commit identity guard.
#
#   install-commit-guard.sh --owner OWNER [--owner OWNER]...
#                           [--accounts-file PATH --account ACCOUNT]
#                           [--guard PATH]
#                           [--user-email EMAIL] [--user-name NAME]
#                           [--claude-attribution | --no-claude-attribution]
#                           [--doctor | --check]
#
# Exit codes: 0 ok, 1 error or failed doctor check, 64 usage error.
set -eu -o pipefail

here=$(cd "$(dirname "$0")" && pwd -P)
patterns_file=$here/owner-remote-patterns
xdg_cfg=${XDG_CONFIG_HOME:-$HOME/.config}
gw=$xdg_cfg/groundwork
hooks=$gw/hooks
include_file=$gw/commit-guard.gitconfig
opt_out_file=$gw/commit-guard-off
denylist=${GROUNDWORK_COMMIT_DENYLIST:-$gw/commit-denylist}
claude_settings=${CLAUDE_CONFIG_DIR:-$HOME/.claude}/settings.json
home_git_cfg=$HOME/.gitconfig
xdg_git_cfg=$xdg_cfg/git/config
if [ -n "${GIT_CONFIG_GLOBAL:-}" ]; then
  git_cfg=$GIT_CONFIG_GLOBAL
  global_git_cfgs=("$GIT_CONFIG_GLOBAL")
elif [ -e "$home_git_cfg" ]; then
  git_cfg=$home_git_cfg
  global_git_cfgs=("$home_git_cfg" "$xdg_git_cfg")
else
  git_cfg=$xdg_git_cfg
  global_git_cfgs=("$home_git_cfg" "$xdg_git_cfg")
fi

ALL_HOOKS=(
  applypatch-msg
  pre-applypatch
  post-applypatch
  pre-commit
  pre-merge-commit
  prepare-commit-msg
  commit-msg
  post-commit
  pre-rebase
  post-checkout
  post-merge
  pre-push
  pre-receive
  update
  proc-receive
  post-receive
  post-update
  reference-transaction
  push-to-checkout
  pre-auto-gc
  post-rewrite
  sendemail-validate
  fsmonitor-watchman
  p4-changelist
  p4-prepare-changelist
  p4-post-changelist
  p4-pre-submit
  post-index-change
)

usage() {
  cat >&2 <<EOF
usage: ${0##*/} [--owner OWNER]... [--accounts-file PATH --account ACCOUNT]
       [--guard PATH] [--user-email EMAIL] [--user-name NAME]
       [--claude-attribution | --no-claude-attribution] [--doctor | --check]
EOF
  exit "${1:-64}"
}

die() {
  printf 'install-commit-guard: %s\n' "$1" >&2
  exit "${2:-1}"
}

lower() {
  printf '%s' "$1" | LC_ALL=C tr '[:upper:]' '[:lower:]'
}

trim() {
  local s=$1
  s=${s%$'\r'}
  s=${s#"${s%%[![:space:]]*}"}
  s=${s%"${s##*[![:space:]]}"}
  printf '%s' "$s"
}

validate_owner() {
  case "$1" in
    [a-zA-Z]*) ;;
    *) return 1 ;;
  esac
  case "$1" in
    *[!a-zA-Z0-9-]*) return 1 ;;
  esac
  return 0
}

validate_account() {
  [ -n "$1" ] || return 1
  case "$1" in
    -*) return 1 ;;
    *[!a-zA-Z0-9-]*) return 1 ;;
  esac
  return 0
}

no_newlines() {
  case "$1" in
    *$'\n'*|*$'\r'*) return 1 ;;
  esac
  return 0
}

sq() {
  printf "'%s'" "$(printf '%s' "$1" | sed "s/'/'\\\\''/g")"
}

owner_case_glob() {
  local s=$1 i=0 len=${#1} ch lo up out=""
  while [ "$i" -lt "$len" ]; do
    ch=${s:$i:1}
    case "$ch" in
      [a-zA-Z])
        lo=$(printf '%s' "$ch" | LC_ALL=C tr '[:upper:]' '[:lower:]')
        up=$(printf '%s' "$ch" | LC_ALL=C tr '[:lower:]' '[:upper:]')
        out="${out}[${lo}${up}]"
        ;;
      *)
        out="${out}${ch}"
        ;;
    esac
    i=$((i + 1))
  done
  printf '%s' "$out"
}

check_git_version() {
  local ver major minor
  ver=$(git --version 2>/dev/null | sed -nE 's/^git version ([0-9]+)\.([0-9]+).*/\1 \2/p')
  [ -n "$ver" ] || return 1
  major=${ver%% *}
  minor=${ver#* }
  if [ "$major" -gt 2 ] || { [ "$major" -eq 2 ] && [ "$minor" -ge 36 ]; }; then
    return 0
  fi
  return 1
}

raw_owners=()
accounts_file=
account=
guard=
user_email=
user_name=
claude_attr=1
doctor=0

while [ $# -gt 0 ]; do
  case "$1" in
    --owner)
      [ $# -ge 2 ] || usage 64
      raw_owners+=("$2")
      shift 2
      ;;
    --accounts-file)
      [ $# -ge 2 ] || usage 64
      accounts_file=$2
      shift 2
      ;;
    --account)
      [ $# -ge 2 ] || usage 64
      account=$2
      shift 2
      ;;
    --guard)
      [ $# -ge 2 ] || usage 64
      guard=$2
      shift 2
      ;;
    --user-email)
      [ $# -ge 2 ] || usage 64
      user_email=$2
      shift 2
      ;;
    --user-name)
      [ $# -ge 2 ] || usage 64
      user_name=$2
      shift 2
      ;;
    --claude-attribution)
      claude_attr=1
      shift
      ;;
    --no-claude-attribution)
      claude_attr=0
      shift
      ;;
    --doctor|--check)
      doctor=1
      shift
      ;;
    -h|--help)
      usage 0
      ;;
    *)
      usage 64
      ;;
  esac
done

if [ -n "$accounts_file" ] && [ -z "$account" ]; then
  die "--accounts-file requires --account" 64
fi
if [ -z "$accounts_file" ] && [ -n "$account" ]; then
  die "--account requires --accounts-file" 64
fi
if [ -n "$account" ]; then
  validate_account "$account" || die "invalid --account value: $account" 64
fi

if [ -n "$user_email" ]; then
  no_newlines "$user_email" || die "--user-email must not contain newlines" 64
fi
if [ -n "$user_name" ]; then
  no_newlines "$user_name" || die "--user-name must not contain newlines" 64
fi

owners=()
seen_owners=" "

add_owner() {
  local raw=$1 o
  validate_owner "$raw" || die "invalid GitHub owner (expected [a-zA-Z][a-zA-Z0-9-]*): $raw" 64
  o=$(lower "$raw")
  case "$seen_owners" in
    *" $o "*) return 0 ;;
  esac
  seen_owners="${seen_owners}${o} "
  owners+=("$o")
}

for o in ${raw_owners[@]+"${raw_owners[@]}"}; do
  add_owner "$o"
done

if [ -n "$accounts_file" ]; then
  [ -f "$accounts_file" ] && [ -r "$accounts_file" ] || die "accounts file not readable: $accounts_file" 1
  while IFS= read -r line || [ -n "$line" ]; do
    line=${line%$'\r'}
    line=${line%%#*}
    line=$(trim "$line")
    [ -n "$line" ] || continue
    case "$line" in
      *=*) ;;
      *) die "invalid line in $accounts_file (expected OWNER=ACCOUNT): $line" 1 ;;
    esac
    a_owner=$(trim "${line%%=*}")
    a_acct=$(trim "${line#*=}")
    if [ "$a_acct" = "$account" ]; then
      add_owner "$a_owner"
    fi
  done < "$accounts_file"
fi

if [ "${#owners[@]}" -eq 0 ]; then
  die "at least one owner is required via --owner or --accounts-file + --account" 64
fi

if [ -z "$guard" ]; then
  guard=$here/commit-identity-guard.sh
else
  no_newlines "$guard" || die "--guard path must not contain newlines" 64
  case "$guard" in
    /*) ;;
    *) die "--guard must be an absolute path: $guard" 64 ;;
  esac
  if [ -e "$guard" ]; then
    guard_dir=$(cd "$(dirname "$guard")" && pwd -P)
    guard=$guard_dir/$(basename "$guard")
  fi
fi

patterns=()
load_patterns() {
  local line
  [ -f "$patterns_file" ] && [ -r "$patterns_file" ] || return 1
  while IFS= read -r line || [ -n "$line" ]; do
    line=$(trim "$line")
    case "$line" in ''|'#'*) continue ;; esac
    case "$line" in
      *'<owner>'*) patterns+=("$line") ;;
      *) return 2 ;;
    esac
  done < "$patterns_file"
  [ "${#patterns[@]}" -gt 0 ] || return 3
  return 0
}

desired_keys=()
desired_keys_lower="|"
build_desired_keys() {
  local o glob pat expanded key key_lo
  for o in "${owners[@]}"; do
    glob=$(owner_case_glob "$o")
    for pat in "${patterns[@]}"; do
      expanded=${pat//<owner>/$glob}
      key="includeIf.hasconfig:remote.*.url:${expanded}.path"
      key_lo="includeif.hasconfig:remote.*.url:${expanded}.path"
      desired_keys+=("$key")
      desired_keys_lower="${desired_keys_lower}${key_lo}|"
    done
  done
}

has_misordered_includeif() {
  local cfg=$1 seen_gw=0 line list_out
  [ -r "$cfg" ] || return 1
  list_out=$(git config --file "$cfg" --list 2>/dev/null || true)
  while IFS= read -r line; do
    [ -n "$line" ] || continue
    case "$line" in
      includeif.*.path="$include_file")
        seen_gw=1
        ;;
      user.name=*|user.email=*|core.hookspath=*)
        if [ "$seen_gw" -eq 1 ]; then
          return 0
        fi
        ;;
    esac
  done <<EOF
$list_out
EOF
  return 1
}

run_doctor() {
  local rc=0 pat_rc=0 h target expected_guard_line actual_guard_line
  local cfg_hooks cfg_email cfg_name key existing foreign_hooks
  local active_rules=0 line cfg existing_all ekey eval_path
  local seen_stale="|" stale_inc=0 conflict=0

  if [ -e "$opt_out_file" ]; then
    printf 'note: commit-guard opt-out active (%s)\n' "$opt_out_file"
    return 0
  fi

  if check_git_version; then
    printf 'ok: %s (>= 2.36)\n' "$(git --version)"
  else
    printf 'FAIL: git 2.36 or newer is required (found: %s)\n' "$(git --version 2>/dev/null || echo none)"
    rc=1
  fi

  if load_patterns; then
    printf 'ok: owner-remote-patterns valid (%d pattern(s))\n' "${#patterns[@]}"
  else
    pat_rc=$?
    printf 'FAIL: owner-remote-patterns invalid or unreadable (%s, code %d)\n' "$patterns_file" "$pat_rc"
    rc=1
  fi

  if [ -f "$guard" ] && [ -x "$guard" ]; then
    printf 'ok: guard executable at %s\n' "$guard"
  else
    printf 'FAIL: guard not an executable file at %s\n' "$guard"
    rc=1
  fi

  if [ -f "$hooks/dispatch" ] && [ -x "$hooks/dispatch" ]; then
    expected_guard_line="guard=$(sq "$guard")"
    actual_guard_line=$(grep -m 1 '^guard=' "$hooks/dispatch" 2>/dev/null || true)
    if [ "$actual_guard_line" = "$expected_guard_line" ]; then
      printf 'ok: %s is executable and targets %s\n' "$hooks/dispatch" "$guard"
    else
      printf 'FAIL: %s does not target %s\n' "$hooks/dispatch" "$guard"
      rc=1
    fi
  else
    printf 'FAIL: %s missing or not an executable file\n' "$hooks/dispatch"
    rc=1
  fi

  local missing_links=0
  for h in "${ALL_HOOKS[@]}"; do
    if [ -L "$hooks/$h" ]; then
      target=$(readlink "$hooks/$h")
      if [ "$target" != "dispatch" ]; then
        printf 'FAIL: hook symlink %s points to %s instead of dispatch\n' "$hooks/$h" "$target"
        missing_links=1
        rc=1
      fi
    else
      printf 'FAIL: hook symlink missing: %s\n' "$hooks/$h"
      missing_links=1
      rc=1
    fi
  done
  if [ "$missing_links" -eq 0 ]; then
    printf 'ok: all %d git hook symlinks point to dispatch\n' "${#ALL_HOOKS[@]}"
  fi

  if [ -r "$include_file" ]; then
    cfg_hooks=$(git config --file "$include_file" --get core.hooksPath 2>/dev/null || true)
    if [ "$cfg_hooks" = "$hooks" ]; then
      printf 'ok: %s sets core.hooksPath = %s\n' "$include_file" "$hooks"
    else
      printf 'FAIL: %s core.hooksPath is %s (expected %s)\n' "$include_file" "${cfg_hooks:-unset}" "$hooks"
      rc=1
    fi
    if [ -n "$user_email" ]; then
      cfg_email=$(git config --file "$include_file" --get user.email 2>/dev/null || true)
      if [ "$cfg_email" = "$user_email" ]; then
        printf 'ok: %s sets user.email = %s\n' "$include_file" "$user_email"
      else
        printf 'FAIL: %s user.email is %s (expected %s)\n' "$include_file" "${cfg_email:-unset}" "$user_email"
        rc=1
      fi
    fi
    if [ -n "$user_name" ]; then
      cfg_name=$(git config --file "$include_file" --get user.name 2>/dev/null || true)
      if [ "$cfg_name" = "$user_name" ]; then
        printf 'ok: %s sets user.name = %s\n' "$include_file" "$user_name"
      else
        printf 'FAIL: %s user.name is %s (expected %s)\n' "$include_file" "${cfg_name:-unset}" "$user_name"
        rc=1
      fi
    fi
  else
    printf 'FAIL: %s missing or not readable\n' "$include_file"
    rc=1
  fi

  if [ "${#patterns[@]}" -gt 0 ]; then
    build_desired_keys
    local missing_inc=0
    for key in "${desired_keys[@]}"; do
      existing=$(git config --file "$git_cfg" --get-all "$key" 2>/dev/null || true)
      if [ "$existing" != "$include_file" ]; then
        printf 'FAIL: %s missing or mismatched %s (expected %s)\n' "$git_cfg" "$key" "$include_file"
        missing_inc=1
        rc=1
      fi
    done
    if [ "$missing_inc" -eq 0 ]; then
      printf 'ok: %s has all %d includeIf entries for %d owner(s)\n' "$git_cfg" "${#desired_keys[@]}" "${#owners[@]}"
    fi

    if [ -r "$git_cfg" ]; then
      existing_all=$(git config --file "$git_cfg" --get-regexp '^includeIf\.hasconfig:remote\.\*\.url:.*\.path$' 2>/dev/null || true)
      while IFS= read -r line; do
        [ -n "$line" ] || continue
        ekey=${line%% *}
        eval_path=${line#* }
        if [ "$eval_path" = "$include_file" ]; then
          case "$desired_keys_lower" in
            *"|${ekey}|"*) ;;
            *)
              case "$seen_stale" in
                *"|${ekey}|"*) continue ;;
              esac
              seen_stale="${seen_stale}${ekey}|"
              printf 'FAIL: stale Groundwork includeIf entry in %s: %s\n' "$git_cfg" "$ekey"
              stale_inc=1
              rc=1
              ;;
          esac
        fi
      done <<EOF
$existing_all
EOF
    fi

    if [ -z "${GIT_CONFIG_GLOBAL:-}" ] && [ "$git_cfg" = "$home_git_cfg" ] \
       && [ -r "$xdg_git_cfg" ] && [ ! "$xdg_git_cfg" -ef "$home_git_cfg" ]; then
      seen_stale="|"
      existing_all=$(git config --file "$xdg_git_cfg" --get-regexp '^includeIf\.hasconfig:remote\.\*\.url:.*\.path$' 2>/dev/null || true)
      while IFS= read -r line; do
        [ -n "$line" ] || continue
        ekey=${line%% *}
        eval_path=${line#* }
        if [ "$eval_path" = "$include_file" ]; then
          case "$seen_stale" in
            *"|${ekey}|"*) continue ;;
          esac
          seen_stale="${seen_stale}${ekey}|"
          printf 'FAIL: stale Groundwork includeIf entry in %s: %s\n' "$xdg_git_cfg" "$ekey"
          stale_inc=1
          rc=1
        fi
      done <<EOF
$existing_all
EOF
    fi
    if [ "$stale_inc" -eq 0 ]; then
      printf 'ok: no stale Groundwork includeIf entries\n'
    fi

    if has_misordered_includeif "$git_cfg"; then
      printf 'FAIL: [user] or core.hooksPath appears after Groundwork includeIf in %s\n' "$git_cfg"
      rc=1
    else
      printf 'ok: Groundwork includeIf ordering in %s is valid\n' "$git_cfg"
    fi
  fi

  for cfg in "${global_git_cfgs[@]}"; do
    [ -r "$cfg" ] || continue
    if [ "$cfg" = "$xdg_git_cfg" ] && [ -r "$home_git_cfg" ] && [ "$xdg_git_cfg" -ef "$home_git_cfg" ]; then
      continue
    fi
    foreign_hooks=$(git config --file "$cfg" --get-all core.hooksPath 2>/dev/null || true)
    if [ -n "$foreign_hooks" ]; then
      while IFS= read -r line; do
        [ -n "$line" ] || continue
        printf 'FAIL: conflicting global core.hooksPath in %s: %s\n' "$cfg" "$line"
        conflict=1
        rc=1
      done <<EOF
$foreign_hooks
EOF
    fi
  done
  if [ "$conflict" -eq 0 ]; then
    printf 'ok: no conflicting global core.hooksPath\n'
  fi

  if [ "$claude_attr" -eq 1 ] && command -v python3 >/dev/null 2>&1; then
    if [ -L "$claude_settings" ] && [ ! -e "$claude_settings" ]; then
      printf 'FAIL: Claude Code settings is a dangling symlink: %s\n' "$claude_settings"
      rc=1
    elif [ -r "$claude_settings" ] && python3 -I - "$claude_settings" <<'PY' >/dev/null 2>&1
import json
import sys

with open(sys.argv[1], "r", encoding="utf-8") as fh:
    data = json.load(fh)
attr = data.get("attribution") if isinstance(data, dict) else None
sys.exit(0 if isinstance(attr, dict) and attr.get("commit") == "" and attr.get("pr") == "" else 1)
PY
    then
      printf 'ok: Claude Code attribution commit and pr are empty (%s)\n' "$claude_settings"
    else
      printf 'FAIL: Claude Code settings missing or attribution not empty (%s)\n' "$claude_settings"
      rc=1
    fi
  fi

  if [ ! -e "$denylist" ]; then
    printf 'note: denylist not found at %s (identity rule inactive until created)\n' "$denylist"
  elif [ ! -f "$denylist" ] || [ ! -r "$denylist" ]; then
    printf 'warn: denylist at %s is not readable\n' "$denylist"
  else
    while IFS= read -r line || [ -n "$line" ]; do
      line=$(trim "$line")
      case "$line" in ''|'#'*) continue ;; esac
      active_rules=$((active_rules + 1))
    done < "$denylist"
    if [ "$active_rules" -eq 0 ]; then
      printf 'warn: denylist at %s has 0 active rules\n' "$denylist"
    else
      printf 'ok: denylist at %s (%d active rule(s))\n' "$denylist" "$active_rules"
    fi
  fi

  return "$rc"
}

if [ "$doctor" -eq 1 ]; then
  run_doctor
  exit $?
fi

# Opt-out flag: do nothing and succeed silently.
if [ -e "$opt_out_file" ]; then
  exit 0
fi

check_git_version || die "git 2.36 or newer is required (found: $(git --version 2>/dev/null || echo none))" 1
[ -f "$guard" ] && [ -x "$guard" ] || die "guard script not an executable file: $guard" 1
load_patterns || die "failed to load valid patterns from $patterns_file" 1
build_desired_keys

changed=0
note() { printf 'install-commit-guard: %s\n' "$*"; changed=1; }
lock=
lock_token=
tmp=
# shellcheck disable=SC2329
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

take_lock() {
  local dir
  dir=$(dirname "$1")
  mkdir -p "$dir"
  lock_token=$(mktemp "$dir/.install-commit-guard-lock.XXXXXX")
  lock=$1.lock
  if ! ln "$lock_token" "$lock" 2>/dev/null; then
    lock=
    die "$1.lock exists: another install is running; if none is, run: rm -f $(sq "$1.lock")" 1
  fi
}

stage_replace() {
  local t=$tmp
  if cmp -s "$t" "$1" && { [ ! -x "$t" ] || [ -x "$1" ]; }; then
    rm -f "$t"
    tmp=
  else
    mv -f "$t" "$1"
    tmp=
    note "wrote $1"
  fi
}

# Preflight: reject any conflicting global core.hooksPath before mutating files.
for cfg in "${global_git_cfgs[@]}"; do
  [ -r "$cfg" ] || continue
  if [ "$cfg" = "$xdg_git_cfg" ] && [ -r "$home_git_cfg" ] && [ "$xdg_git_cfg" -ef "$home_git_cfg" ]; then
    continue
  fi
  existing_hooks=$(git config --file "$cfg" --get-all core.hooksPath 2>/dev/null || true)
  if [ -n "$existing_hooks" ]; then
    while IFS= read -r line; do
      [ -n "$line" ] || continue
      if [ "$line" != "$hooks" ]; then
        die "conflicting global core.hooksPath in $cfg: $line (unset it before installing commit-guard)" 1
      fi
    done <<EOF
$existing_hooks
EOF
  fi
done

take_lock "$include_file"

mkdir -p "$hooks"

# 1. Install dispatch script atomically.
tmp=$(mktemp "$hooks/.dispatch.XXXXXX")
{
  printf '#!/bin/sh\n'
  printf '# Managed by groundwork-core commit-guard/install-commit-guard.sh\n'
  printf 'set -u\n'
  printf 'guard=%s\n' "$(sq "$guard")"
  cat <<'DISPATCH'
name=${0##*/}
here=$(cd "$(dirname "$0")" 2>/dev/null && pwd -P || true)
gw_cfg="${XDG_CONFIG_HOME:-$HOME/.config}/groundwork"
common=$(git rev-parse --git-common-dir 2>/dev/null || true)
local_hook=
if [ -n "$common" ] && [ -f "$common/hooks/$name" ] && [ -x "$common/hooks/$name" ]; then
  cand="$common/hooks/$name"
  cand_dir=$(cd "$(dirname "$cand")" 2>/dev/null && pwd -P || true)
  cand_real="$cand_dir/${cand##*/}"
  if [ "$cand" -ef "$0" ] || { [ -n "$here" ] && [ "$cand" -ef "$here/dispatch" ]; } || { [ -n "$here" ] && [ -n "$cand_dir" ] && [ "$cand_real" = "$here/$name" ]; }; then
    local_hook=
  else
    local_hook="$cand"
  fi
fi
stdin_copy=
if [ ! -e "$gw_cfg/commit-guard-off" ]; then
  case "$name" in
    commit-msg)
      "$guard" commit-msg "$@" || exit $?
      ;;
    pre-push)
      if [ -n "$local_hook" ]; then
        stdin_copy=$(mktemp "${TMPDIR:-/tmp}/groundwork-pre-push.XXXXXX") || exit 1
        trap '[ -n "$stdin_copy" ] && rm -f "$stdin_copy"' EXIT
        trap 'exit 130' INT
        trap 'exit 143' TERM HUP
        cat > "$stdin_copy" || exit 1
        "$guard" pre-push "$@" < "$stdin_copy" || exit $?
        "$local_hook" "$@" < "$stdin_copy"
        rc=$?
        rm -f "$stdin_copy"
        stdin_copy=
        trap - EXIT INT TERM HUP
        exit "$rc"
      fi
      "$guard" pre-push "$@" || exit $?
      ;;
  esac
fi
if [ -n "$local_hook" ]; then
  if [ "$local_hook" -ef "$0" ]; then
    exit 0
  fi
  exec "$local_hook" "$@"
fi
exit 0
DISPATCH
} > "$tmp"
chmod 0755 "$tmp"
stage_replace "$hooks/dispatch"

# 2. Ensure all 28 standard git hook symlinks point to dispatch.
links_updated=0
for h in "${ALL_HOOKS[@]}"; do
  if [ ! -L "$hooks/$h" ] || [ "$(readlink "$hooks/$h")" != "dispatch" ]; then
    ln -sfn dispatch "$hooks/$h"
    links_updated=$((links_updated + 1))
  fi
done
if [ "$links_updated" -gt 0 ]; then
  note "updated $links_updated hook symlink(s) in $hooks"
fi

# 3. Write commit-guard.gitconfig atomically via git config escaping.
tmp=$(mktemp "$gw/.commit-guard.gitconfig.XXXXXX")
printf '# Written by groundwork-core commit-guard/install-commit-guard.sh; rerun it to change.\n' > "$tmp"
git config --file "$tmp" core.hooksPath "$hooks"
if [ -n "$user_name" ]; then
  git config --file "$tmp" user.name "$user_name"
fi
if [ -n "$user_email" ]; then
  git config --file "$tmp" user.email "$user_email"
fi
stage_replace "$include_file"

# 4. Inspect global core.hooksPath, wire includeIf entries, prune stale entries, and enforce ordering.
for cfg in "${global_git_cfgs[@]}"; do
  [ -r "$cfg" ] || continue
  if [ "$cfg" = "$xdg_git_cfg" ] && [ -r "$home_git_cfg" ] && [ "$xdg_git_cfg" -ef "$home_git_cfg" ]; then
    continue
  fi
  existing_hooks=$(git config --file "$cfg" --get-all core.hooksPath 2>/dev/null || true)
  if [ -n "$existing_hooks" ]; then
    has_legacy_hooks=0
    while IFS= read -r line; do
      [ -n "$line" ] || continue
      if [ "$line" != "$hooks" ]; then
        die "conflicting global core.hooksPath in $cfg: $line (unset it before installing commit-guard)" 1
      fi
      has_legacy_hooks=1
    done <<EOF
$existing_hooks
EOF
    if [ "$has_legacy_hooks" -eq 1 ]; then
      git config --file "$cfg" --unset-all core.hooksPath
      note "removed legacy global core.hooksPath from $cfg"
    fi
  fi
done

inc_added=0
for key in "${desired_keys[@]}"; do
  existing=$(git config --file "$git_cfg" --get-all "$key" 2>/dev/null || true)
  if [ "$existing" != "$include_file" ]; then
    mkdir -p "$(dirname "$git_cfg")"
    git config --file "$git_cfg" --replace-all "$key" "$include_file"
    inc_added=$((inc_added + 1))
  fi
done
if [ "$inc_added" -gt 0 ]; then
  note "updated $inc_added includeIf entry/entries in $git_cfg"
fi

inc_pruned=0
seen_prune="|"
if [ -r "$git_cfg" ]; then
  existing_all=$(git config --file "$git_cfg" --get-regexp '^includeIf\.hasconfig:remote\.\*\.url:.*\.path$' 2>/dev/null || true)
  while IFS= read -r line; do
    [ -n "$line" ] || continue
    ekey=${line%% *}
    eval_path=${line#* }
    if [ "$eval_path" = "$include_file" ]; then
      case "$desired_keys_lower" in
        *"|${ekey}|"*) ;;
        *)
          case "$seen_prune" in
            *"|${ekey}|"*) continue ;;
          esac
          seen_prune="${seen_prune}${ekey}|"
          git config --file "$git_cfg" --unset-all "$ekey"
          inc_pruned=$((inc_pruned + 1))
          ;;
      esac
    fi
  done <<EOF
$existing_all
EOF
fi
if [ "$inc_pruned" -gt 0 ]; then
  note "pruned $inc_pruned stale includeIf entry/entries from $git_cfg"
fi

if [ -z "${GIT_CONFIG_GLOBAL:-}" ] && [ "$git_cfg" = "$home_git_cfg" ] \
   && [ -r "$xdg_git_cfg" ] && [ ! "$xdg_git_cfg" -ef "$home_git_cfg" ]; then
  xdg_pruned=0
  seen_prune="|"
  existing_all=$(git config --file "$xdg_git_cfg" --get-regexp '^includeIf\.hasconfig:remote\.\*\.url:.*\.path$' 2>/dev/null || true)
  while IFS= read -r line; do
    [ -n "$line" ] || continue
    ekey=${line%% *}
    eval_path=${line#* }
    if [ "$eval_path" = "$include_file" ]; then
      case "$seen_prune" in
        *"|${ekey}|"*) continue ;;
      esac
      seen_prune="${seen_prune}${ekey}|"
      git config --file "$xdg_git_cfg" --unset-all "$ekey"
      xdg_pruned=$((xdg_pruned + 1))
    fi
  done <<EOF
$existing_all
EOF
  if [ "$xdg_pruned" -gt 0 ]; then
    note "pruned $xdg_pruned stale includeIf entry/entries from $xdg_git_cfg"
  fi
fi

if has_misordered_includeif "$git_cfg"; then
  seen_unset="|"
  existing_all=$(git config --file "$git_cfg" --get-regexp '^includeIf\..*\.path$' 2>/dev/null || true)
  while IFS= read -r line; do
    [ -n "$line" ] || continue
    ekey=${line%% *}
    eval_path=${line#* }
    if [ "$eval_path" = "$include_file" ]; then
      case "$seen_unset" in
        *"|${ekey}|"*) continue ;;
      esac
      seen_unset="${seen_unset}${ekey}|"
      git config --file "$git_cfg" --unset-all "$ekey"
    fi
  done <<EOF
$existing_all
EOF
  for key in "${desired_keys[@]}"; do
    git config --file "$git_cfg" --replace-all "$key" "$include_file"
  done
  note "reordered Groundwork includeIf entries after [user] in $git_cfg"
fi

# 5. Optionally configure Claude Code attribution settings with .bak.N backup.
if [ "$claude_attr" -eq 1 ] && command -v python3 >/dev/null 2>&1; then
  py_out=$(python3 -I - "$claude_settings" <<'PY'
import json
import os
import shutil
import sys
import tempfile

path = sys.argv[1]
if os.path.islink(path) and not os.path.exists(path):
    sys.stderr.write(
        f"install-commit-guard: refusing to clobber dangling symlink: {path}\n"
    )
    sys.exit(1)

target = os.path.realpath(path) if os.path.islink(path) else path
parent = os.path.dirname(target)

if os.path.exists(target):
    with open(target, "r", encoding="utf-8") as fh:
        try:
            data = json.load(fh)
        except Exception as exc:
            sys.stderr.write(f"install-commit-guard: invalid JSON in {target}: {exc}\n")
            sys.exit(1)
    if not isinstance(data, dict):
        sys.stderr.write(f"install-commit-guard: expected JSON object in {target}\n")
        sys.exit(1)
    attr = data.get("attribution")
    if isinstance(attr, dict) and attr.get("commit") == "" and attr.get("pr") == "":
        print("UNCHANGED")
        sys.exit(0)
    if not isinstance(attr, dict):
        attr = {}
        data["attribution"] = attr
    if attr.get("commit") != "":
        attr["commit"] = ""
    if attr.get("pr") != "":
        attr["pr"] = ""
    n = 1
    while os.path.lexists(f"{target}.bak.{n}"):
        n += 1
    shutil.copy2(target, f"{target}.bak.{n}")
else:
    data = {"attribution": {"commit": "", "pr": ""}}
    os.makedirs(parent, exist_ok=True)

fd, tmp_path = tempfile.mkstemp(prefix=".settings.json.", dir=parent)
try:
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
        fh.write("\n")
    if os.path.exists(target):
        shutil.copymode(target, tmp_path)
    os.replace(tmp_path, target)
except Exception:
    try:
        os.unlink(tmp_path)
    except OSError:
        pass
    raise
print("CHANGED")
PY
  )
  if [ "$py_out" = "CHANGED" ]; then
    note "updated Claude Code attribution settings in $claude_settings"
  fi
fi

# Silent exit 0 when nothing changed.
[ "$changed" -ge 0 ] && exit 0
