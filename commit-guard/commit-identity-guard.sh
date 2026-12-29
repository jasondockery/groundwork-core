#!/usr/bin/env bash
# Reference implementation of the commit identity contract (docs/commit-identity.md).
# Environment repos vendor or reference this file from the `core` pin and wire
# it into git hooks. This script only checks; it never edits git config.
#
#   commit-identity-guard.sh commit-msg MSG_FILE
#   commit-identity-guard.sh pre-push REMOTE URL   (ref lines on stdin)
#   commit-identity-guard.sh check-commit [REV]
#   commit-identity-guard.sh check-range REV_LIST_ARG...
#   commit-identity-guard.sh doctor
#
# Rules: no Co-authored-by line (any case); author and committer must not
# match a line of the user-level denylist; Agent-Session: is allowed.
set -u

denylist_file() {
  printf '%s\n' "${GROUNDWORK_COMMIT_DENYLIST:-${XDG_CONFIG_HOME:-$HOME/.config}/groundwork/commit-denylist}"
}

fail() { printf 'commit-identity-guard: %s\n' "$*" >&2; }

# check_text MESSAGE_TEXT -> 0 ok, 1 bad
check_message() {
  if printf '%s\n' "$1" | grep -v '^#' | grep -qiE '^[[:space:]]*co-authored-by[[:space:]]*:'; then
    fail "Co-authored-by trailer is not allowed"
    return 1
  fi
}

# check_ident LABEL "Name <email>" -> 0 ok, 1 bad
check_ident() {
  local f line
  f=$(denylist_file)
  [ -r "$f" ] || return 0
  while IFS= read -r line || [ -n "$line" ]; do
    line=${line%$'\r'}
    line=${line#"${line%%[![:space:]]*}"}
    line=${line%"${line##*[![:space:]]}"}
    case "$line" in ''|'#'*) continue ;; esac
    if printf '%s' "$2" | grep -qiF -- "$line"; then
      fail "$1 matches the local denylist ($f)"
      return 1
    fi
  done < "$f"
}

check_commit() {
  local sha=$1 rc=0 msg author committer
  if ! git rev-parse --verify --quiet "${sha}^{commit}" >/dev/null 2>&1; then
    fail "could not verify commit: $sha"
    return 1
  fi
  msg=$(git log -1 --format=%B "$sha") || { fail "git log failed reading message for $sha"; return 1; }
  author=$(git log -1 --format='%an <%ae>' "$sha") || { fail "git log failed reading author for $sha"; return 1; }
  committer=$(git log -1 --format='%cn <%ce>' "$sha") || { fail "git log failed reading committer for $sha"; return 1; }
  check_message "$msg" || { fail "  in commit $sha"; rc=1; }
  check_ident author "$author" || { fail "  in commit $sha"; rc=1; }
  check_ident committer "$committer" || { fail "  in commit $sha"; rc=1; }
  return $rc
}

mode_commit_msg() {
  local rc=0
  [ -f "${1:-}" ] || { fail "commit-msg needs the message file"; return 2; }
  check_message "$(cat "$1")" || rc=1
  check_ident author "$(git var GIT_AUTHOR_IDENT | sed 's/ [0-9]* [+-][0-9]*$//')" || rc=1
  check_ident committer "$(git var GIT_COMMITTER_IDENT | sed 's/ [0-9]* [+-][0-9]*$//')" || rc=1
  return $rc
}

# Checks every commit the push would publish that the pushed-to remote does
# not already have: local tip, minus the remote's old tip when it is known
# locally, minus that remote's tracking refs. Commits already on that remote
# (such as its main merged into a PR branch) are skipped. Commits fetched from
# any other remote are still checked. A push to a bare URL matches no tracking
# refs, and missing or stale ones only widen the check, so it fails closed.
mode_pre_push() {
  local remote=${1:-} lsha rsha sha rc=0 shas old blocked=0
  while read -r _ lsha _ rsha; do
    case "$lsha" in *[!0]*) ;; *) continue ;; esac   # deleting a ref
    old=
    if case "$rsha" in *[!0]*) true ;; *) false ;; esac \
       && git cat-file -e "$rsha^{commit}" 2>/dev/null; then
      old="^$rsha"
    fi
    shas=$(git rev-list "$lsha" ${old:+"$old"} --not "--remotes=${remote:-*}") \
      || { fail "rev-list failed for $lsha; refusing push"; rc=1; continue; }
    for sha in $shas; do
      check_commit "$sha" || { rc=1; blocked=1; }
    done
  done
  if [ "$blocked" = 1 ]; then
    fail "commits already on the remote-tracking refs of ${remote:-the remote} are skipped;"
    fail "if a commit above is already on the remote, run git fetch and push again"
  fi
  return $rc
}

# require_active_denylist MODE -> 0 if denylist exists, is readable, and has >= 1 active rule; 1 otherwise
require_active_denylist() {
  local mode=$1 f line found=0
  f=$(denylist_file)
  if [ ! -e "$f" ]; then
    fail "$mode requires an active denylist, but $f does not exist"
    return 1
  fi
  if [ ! -f "$f" ] || [ ! -r "$f" ]; then
    fail "$mode requires a readable denylist file, but $f is not readable"
    return 1
  fi
  while IFS= read -r line || [ -n "$line" ]; do
    line=${line%$'\r'}
    line=${line#"${line%%[![:space:]]*}"}
    line=${line%"${line##*[![:space:]]}"}
    case "$line" in ''|'#'*) continue ;; esac
    found=1
    break
  done < "$f"
  if [ "$found" -eq 0 ]; then
    fail "$mode requires at least one active rule in denylist ($f), found 0"
    return 1
  fi
  return 0
}

# validate_check_range_args REV_LIST_ARG... -> 0 if bounded, 64 if unbounded/forbidden
validate_check_range_args() {
  local arg bounded=0 in_not=0
  for arg in "$@"; do
    if [ "$arg" = "--not" ]; then
      if [ "$in_not" -eq 0 ]; then
        in_not=1
      else
        in_not=0
      fi
      continue
    fi
    case "$arg" in
      --)
        fail "check-range refuses '--' and rev-list options other than '--not'; pass an explicit bounded range (e.g. origin/main..HEAD) or use check-commit <rev>"
        return 64
        ;;
      -*)
        fail "check-range refuses option '$arg' (only '--not' is allowed); pass an explicit bounded range (e.g. origin/main..HEAD) or use check-commit <rev>"
        return 64
        ;;
      '')
        continue
        ;;
    esac
    if [ "$in_not" -eq 1 ]; then
      case "$arg" in
        ^?*)
          fail "check-range refuses double-negated revision '$arg' after '--not'; pass an explicit bounded range (e.g. origin/main..HEAD, tip --not base) or use check-commit <rev>"
          return 64
          ;;
      esac
      bounded=1
    fi
    case "$arg" in
      ^?*)
        bounded=1
        ;;
      *'^{'*)
        ;;
      ?*'^!'|*[!.]..*|*..[!.]*)
        bounded=1
        ;;
    esac
  done
  if [ "$bounded" -eq 0 ]; then
    fail "check-range requires an explicit bounded range (e.g. origin/main..HEAD, ^base tip, tip --not base, or rev^!); use check-commit <rev> for a single commit"
    return 64
  fi
  return 0
}

mode_check_commit() {
  local rev sha
  if [ "$#" -gt 1 ]; then
    fail "check-commit takes at most one revision"
    return 2
  fi
  if [ "$#" -eq 0 ]; then
    rev=HEAD
  else
    rev=$1
  fi
  case "$rev" in
    ''|-*) fail "invalid commit revision: $rev"; return 1 ;;
  esac
  require_active_denylist "check-commit" || return 1
  sha=$(git rev-parse --verify --quiet "${rev}^{commit}" 2>/dev/null) \
    || { fail "could not resolve commit: $rev"; return 1; }
  check_commit "$sha"
}

mode_check_range() {
  local shas sha rc=0
  if [ "$#" -eq 0 ]; then
    fail "check-range needs at least one rev-list argument"
    return 2
  fi
  validate_check_range_args "$@" || return $?
  require_active_denylist "check-range" || return 1
  shas=$(git rev-list "$@") \
    || { fail "rev-list failed for: $*"; return 1; }
  for sha in $shas; do
    check_commit "$sha" || rc=1
  done
  return $rc
}

mode_doctor() {
  local rc=0 s="${CLAUDE_CONFIG_DIR:-$HOME/.claude}/settings.json" f
  f=$(denylist_file)
  if [ -r "$f" ]; then echo "ok: denylist at $f"; else echo "note: no denylist at $f (identity rule inactive)"; fi
  if [ -n "$(git config user.name)" ] && [ -n "$(git config user.email)" ]; then
    echo "ok: git identity set (Codex and other agents inherit it)"
  else
    echo "FAIL: git user.name or user.email unset"; rc=1
  fi
  if [ -r "$s" ] && python3 -I -c '
import json,sys
a=json.load(open(sys.argv[1])).get("attribution")
sys.exit(0 if isinstance(a,dict) and a.get("commit")=="" and a.get("pr")=="" else 1)' "$s"; then
    echo "ok: Claude Code attribution commit and pr are empty"
  else
    echo "FAIL: $s needs \"attribution\": {\"commit\": \"\", \"pr\": \"\"}"; rc=1
  fi
  echo "manual: Cursor attribution off is a UI setting this script cannot read"
  return $rc
}

case "${1:-}" in
  commit-msg) shift; mode_commit_msg "$@" ;;
  pre-push) shift; mode_pre_push "$@" ;;
  check-commit) shift; mode_check_commit "$@" ;;
  check-range) shift; mode_check_range "$@" ;;
  doctor) mode_doctor ;;
  *) echo "usage: $0 commit-msg FILE | pre-push REMOTE URL | check-commit [REV] | check-range REV_LIST_ARG... | doctor" >&2; exit 2 ;;
esac
