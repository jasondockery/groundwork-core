#!/usr/bin/env bash
# groundwork-gh-owner-wrapper
# Target: bash 3.2+ (stock macOS). Lightweight owner-routed wrapper for the gh
# CLI. See git-credential/README.md.
#
# Resolves the GitHub owner from -R/--repo (if given) or the current
# repository's origin remote, looks up ghaccount.<owner> in the global git
# config (read outside any repository), resolves the token via the real gh
# (`real_gh auth token --hostname github.com --user <account>`), and execs the
# real gh with GH_TOKEN set. Leaves GH_TOKEN/GITHUB_TOKEN untouched if already
# set, always passes `gh auth ...` through unchanged, and passes through
# cleanly on any unmapped owner, missing token, non-GitHub target, or parsing
# doubt. Never prints tokens.
#
# Optional `ghaccount.default` (a reserved key): when set, unmapped github.com
# owners and ownerless commands use that account instead of gh's active one,
# and any github.com account that cannot be resolved (mapped or default) fails
# closed with exit 4 instead of passing through to gh's active account.
set -u

# Fail-closed re-entry circuit breaker (zero child spawns).
# GROUNDWORK_GH_WRAPPER_SEEN=1 is set on internal probes/lookups (e.g. token
# fetch, mise which) so they can never re-enter the wrapper. Final exec of
# real_gh does NOT export GROUNDWORK_GH_WRAPPER_SEEN=1 (so legitimate nested
# gh calls and git credential lookups continue to work), and instead increments
# GROUNDWORK_GH_WRAPPER_DEPTH to bound any misconfigured wrapper<->shim loop.
if [ "${GROUNDWORK_GH_WRAPPER_SEEN:-}" = "1" ]; then
  printf 'gh-owner-wrapper: re-entry detected (GROUNDWORK_GH_WRAPPER_SEEN=1)\n' >&2
  exit 127
fi
_gw_depth=${GROUNDWORK_GH_WRAPPER_DEPTH:-0}
case "$_gw_depth" in
  0|1|2|3|4) ;;
  *)
    printf 'gh-owner-wrapper: re-entry depth limit reached (GROUNDWORK_GH_WRAPPER_DEPTH=%s)\n' "$_gw_depth" >&2
    exit 127
    ;;
esac

# Read global git config from outside any repository, so a repo's local config
# or includeIf can never choose the account or gh binary.
gcfg() { (cd / && env -u GIT_DIR -u GIT_WORK_TREE git config --global --includes "$@" 2>/dev/null); }

lower() { LC_ALL=C printf '%s' "$1" | LC_ALL=C tr '[:upper:]' '[:lower:]'; }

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

# Resolve real gh in the same order as owner-credential-helper.sh gh-path:
# GROUNDWORK_GH (absolute only), global groundwork.ghPath (absolute only),
# mise shim (preferring its underlying installed binary over the shim),
# trusted system locations, then absolute PATH entries strictly AFTER
# dirname "$self" (or after the first Groundwork wrapper on PATH if self is
# not on PATH), skipping this wrapper and any other Groundwork wrapper copy.
find_real_gh() {
  local p rest dir cand anchor_found=0 anchor_is_self=0 after_anchor=0
  for p in "${GROUNDWORK_GH:-}" "$(gcfg --get groundwork.ghPath)" \
           "${HOME:+$HOME/.local/share/mise/shims/gh}"; do
    if is_real_gh "$p"; then
      resolve_mise_shim "$p"
      return 0
    fi
  done
  rest=${GROUNDWORK_GH_TRUSTED_PATHS-/opt/homebrew/bin/gh:/home/linuxbrew/.linuxbrew/bin/gh:/usr/local/bin/gh:/usr/bin/gh}
  while [ -n "$rest" ]; do
    case "$rest" in
      *:*) p=${rest%%:*}; rest=${rest#*:} ;;
      *)   p=$rest; rest= ;;
    esac
    if is_real_gh "$p"; then
      resolve_mise_shim "$p"
      return 0
    fi
  done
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
    if [ -n "$self_dir" ] && [ "$dir" -ef "$self_dir" ]; then
      anchor_found=1
      anchor_is_self=1
      break
    fi
  done
  if [ "$anchor_found" = 0 ]; then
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
      if is_gh_wrapper "$dir/gh"; then
        anchor_found=1
        break
      fi
    done
  fi
  # Fail closed when no safe anchor (self_dir or a Groundwork wrapper) is on
  # PATH: never scan PATH from the front, which could execute an earlier shim.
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
      if [ "$anchor_is_self" = 1 ]; then
        if [ "$dir" -ef "$self_dir" ]; then
          after_anchor=1
        fi
      elif is_gh_wrapper "$dir/gh"; then
        after_anchor=1
      fi
      continue
    fi
    cand="$dir/gh"
    if is_real_gh "$cand"; then
      resolve_mise_shim "$cand"
      return 0
    fi
  done
  return 1
}

# True if an SSH host alias resolves offline (via ssh -G) to github.com.
# Rejects leading '-' and any character outside ASCII [A-Za-z0-9._-].
ssh_host_is_github() {
  local LC_ALL=C h=$1 resolved
  case "$h" in
    ''|-*|*[!A-Za-z0-9._-]*) return 1 ;;
  esac
  resolved=$(ssh -G -- "$h" </dev/null 2>/dev/null \
    | LC_ALL=C awk '/^hostname / { print tolower($2); exit }') || return 1
  [ "$resolved" = github.com ]
}

# Extract GitHub owner from a github.com URL (HTTPS, SSH URL, git://, or
# SCP-like SSH, including offline SSH host aliases resolving to github.com).
# Returns 1 for non-github.com or malformed URLs.
owner_from_url() {
  local LC_ALL=C u=$1 proto raw_host host rest owner
  case "$u" in
    *://*)
      proto=$(lower "${u%%://*}")
      rest=${u#*://}
      case "$rest" in */*) ;; *) return 1 ;; esac
      raw_host=${rest%%/*}
      rest=${rest#*/}
      raw_host=${raw_host##*@}
      case "$proto" in
        https)
          host=$(lower "$raw_host")
          host=${host%:443}
          [ "$host" = github.com ] || return 1
          ;;
        ssh|git+ssh)
          case "$raw_host" in
            *:*)
              case "${raw_host#*:}" in
                ''|*[!0-9]*) return 1 ;;
              esac
              raw_host=${raw_host%%:*}
              ;;
          esac
          host=$(lower "$raw_host")
          if [ "$host" != github.com ]; then
            ssh_host_is_github "$raw_host" || return 1
          fi
          ;;
        git)
          case "$raw_host" in
            *:*)
              case "${raw_host#*:}" in
                ''|*[!0-9]*) return 1 ;;
              esac
              raw_host=${raw_host%%:*}
              ;;
          esac
          host=$(lower "$raw_host")
          [ "$host" = github.com ] || return 1
          ;;
        *) return 1 ;;
      esac
      ;;
    *:*)
      raw_host=${u%%:*}
      rest=${u#*:}
      raw_host=${raw_host##*@}
      host=$(lower "$raw_host")
      if [ "$host" != github.com ]; then
        ssh_host_is_github "$raw_host" || return 1
      fi
      rest=${rest#/}
      ;;
    *) return 1 ;;
  esac
  case "$rest" in
    */*)
      owner=${rest%%/*}
      [ -n "$owner" ] && [ -n "${rest#*/}" ] || return 1
      printf '%s\n' "$owner"
      return 0
      ;;
    *) return 1 ;;
  esac
}

# Extract GitHub owner from a -R/--repo argument: [HOST/]OWNER/REPO or a
# GitHub URL. Returns 1 for non-github.com hosts or unparseable values.
owner_from_repo_arg() {
  local LC_ALL=C v=$1 first rest owner
  case "$v" in
    ''|*[[:space:]]*) return 1 ;;
    *://*|*:*)
      owner_from_url "$v"
      return $?
      ;;
    */*/*/*)
      return 1
      ;;
    */*/*)
      first=${v%%/*}
      rest=${v#*/}
      [ "$(lower "$first")" = github.com ] || return 1
      owner=${rest%%/*}
      [ -n "$owner" ] && [ -n "${rest#*/}" ] || return 1
      printf '%s\n' "$owner"
      return 0
      ;;
    */*)
      owner=${v%%/*}
      rest=${v#*/}
      [ -n "$owner" ] && [ -n "$rest" ] || return 1
      printf '%s\n' "$owner"
      return 0
      ;;
    *)
      return 1
      ;;
  esac
}

valid_owner() {
  local LC_ALL=C
  case "$1" in [A-Za-z0-9]*) ;; *) return 1 ;; esac
  case "$1" in *[!A-Za-z0-9-]*) return 1 ;; esac
  return 0
}

valid_account() {
  local LC_ALL=C
  case "$1" in ''|-*|*[!A-Za-z0-9-]*) return 1 ;; *) return 0 ;; esac
}

real_gh=$(find_real_gh) || {
  printf 'gh-owner-wrapper: real gh not found\n' >&2
  exit 127
}

exec_real_gh() {
  GROUNDWORK_GH_WRAPPER_DEPTH=$((_gw_depth + 1)) exec "$real_gh" "$@"
}

# Respect explicit environment tokens without modification.
if [ -n "${GH_TOKEN:-}" ] || [ -n "${GITHUB_TOKEN:-}" ]; then
  exec_real_gh "$@"
fi

# Never inject a github.com token when GH_HOST targets another host.
if [ -n "${GH_HOST:-}" ] && [ "$(lower "$GH_HOST")" != github.com ]; then
  exec_real_gh "$@"
fi

# No arguments: pass through cleanly.
if [ $# -eq 0 ]; then
  exec_real_gh
fi

# Scan argv for subcommand, -R/--repo, --hostname, --owner, and positional
# arguments, stopping at `--`. Value-taking flags are matched per-subcommand
# once the command is known (falling back to globally unambiguous value flags),
# so boolean-capable short flags (-a/-f/-l/-m/-n/-p/-r/-s) are never consumed
# on commands where they are boolean.
first_cmd=
second_pos=
third_pos=
repo_arg=
repo_seen=0
host_arg=
explicit_seen=0
explicit_owner=
explicit_conflict=0
explicit_foreign=0
explicit_invalid=0
explicit_me=0
skip_kind=

record_explicit_foreign() {
  explicit_seen=1
  explicit_foreign=1
}

record_explicit_owner() {
  local cand=$1
  explicit_seen=1
  if [ -z "$cand" ] || ! valid_owner "$cand"; then
    explicit_invalid=1
    return 0
  fi
  if [ -z "$explicit_owner" ]; then
    explicit_owner=$cand
  elif [ "$(lower "$explicit_owner")" != "$(lower "$cand")" ]; then
    explicit_conflict=1
  fi
}

record_owner_item() {
  local item=$1
  explicit_seen=1
  if [ -z "$item" ]; then
    explicit_invalid=1
    return 0
  fi
  if [ "$(lower "$item")" = "@me" ]; then
    explicit_me=1
    return 0
  fi
  record_explicit_owner "$item"
}

record_owner_flag() {
  local rest=$1 item
  explicit_seen=1
  if [ -z "$rest" ]; then
    explicit_invalid=1
    return 0
  fi
  while :; do
    case "$rest" in
      *,*)
        item=${rest%%,*}
        rest=${rest#*,}
        record_owner_item "$item"
        ;;
      *)
        record_owner_item "$rest"
        break
        ;;
    esac
  done
}

# Match a positional URL argument only when it has no whitespace. When
# is_primary=1 (or another explicit target was already seen), a non-github.com
# URL marks a non-GitHub target (pass through without falling back to origin,
# or refuse when mixed with a github.com target in strict mode).
check_target_url() {
  local cand=$1 is_primary=$2 url_owner
  case "$cand" in
    ''|*[[:space:]]*) return 0 ;;
    *://*|*@*:*|[Gg][Ii][Tt][Hh][Uu][Bb].[Cc][Oo][Mm]:*)
      if url_owner=$(owner_from_url "$cand"); then
        record_explicit_owner "$url_owner"
      elif [ "$is_primary" = 1 ] || [ "$explicit_seen" = 1 ]; then
        record_explicit_foreign
      fi
      ;;
  esac
}

for arg in "$@"; do
  if [ -n "$skip_kind" ]; then
    case "$skip_kind" in
      repo) repo_arg=$arg ;;
      host) host_arg=$arg ;;
      owner) record_owner_flag "$arg" ;;
    esac
    skip_kind=
    continue
  fi
  case "$arg" in
    --)
      break
      ;;
    -R|--repo)
      repo_seen=1
      skip_kind=repo
      ;;
    --repo=*)
      repo_seen=1
      repo_arg=${arg#--repo=}
      ;;
    -R=*)
      repo_seen=1
      repo_arg=${arg#-R=}
      ;;
    -R*)
      repo_seen=1
      repo_arg=${arg#-R}
      ;;
    --hostname)
      skip_kind=host
      ;;
    --hostname=*)
      host_arg=${arg#--hostname=}
      ;;
    --owner)
      skip_kind=owner
      ;;
    --owner=*)
      record_owner_flag "${arg#--owner=}"
      ;;
    -*)
      # Subcommand-specific value-taking flags (verified against gh).
      case "$first_cmd:$second_pos" in
        api:*)
          case "$arg" in
            -f|--raw-field|-F|--field|-p|--preview|--cache|-H|--header|-q|--jq|-X|--method|--input|-t|--template)
              skip_kind=value; continue ;;
          esac
          ;;
        repo:list|repo:ls)
          case "$arg" in
            -l|--language|--topic|--visibility|-L|--limit|-q|--jq|--json|-t|--template)
              skip_kind=value; continue ;;
          esac
          ;;
        repo:create|repo:new)
          case "$arg" in
            -d|--description|-g|--gitignore|--hash-algorithm|-h|--homepage|-l|--license|-r|--remote|-s|--source|-t|--team|-p|--template)
              skip_kind=value; continue ;;
          esac
          ;;
        repo:edit)
          case "$arg" in
            -d|--description|-h|--homepage|--default-branch|--add-topic|--remove-topic|--visibility|--squash-merge-commit-message)
              skip_kind=value; continue ;;
            --template)
              continue ;;
          esac
          ;;
        release:create|release:edit)
          case "$arg" in
            -n|--notes|--notes-file|-t|--title|--target|--discussion-category)
              skip_kind=value; continue ;;
          esac
          ;;
      esac
      # Globally unambiguous value-taking flags.
      case "$arg" in
        -b|--body|-t|--title|--message|-F|--body-file|--field|--raw-field|--format|-H|--header|-q|--jq|--notes|--notes-file|--template|-X|--method|--json|-L|--limit|--label|-B|--base|--head|--assignee|--author|--state|-S|--search|--reviewer|--project|--milestone|--input)
          skip_kind=value
          ;;
      esac
      ;;
    *)
      if [ -z "$first_cmd" ]; then
        first_cmd=$arg
      else
        pos_is_primary=0
        if [ -z "$second_pos" ]; then
          second_pos=$arg
          [ "$first_cmd" = browse ] && pos_is_primary=1
        elif [ -z "$third_pos" ]; then
          third_pos=$arg
          pos_is_primary=1
        fi
        case "$first_cmd" in
          pr|issue|browse)
            check_target_url "$arg" "$pos_is_primary"
            ;;
          repo)
            case "$second_pos" in
              view|clone|fork|edit|delete|archive|unarchive|sync|set-default)
                [ "$pos_is_primary" = 1 ] && check_target_url "$arg" 1
                ;;
            esac
            ;;
        esac
      fi
      ;;
  esac
done

# Always pass through `gh auth ...`, flag-only invocations, trailing
# -R/--repo/--hostname/--owner flags, or explicit non-github.com --hostname.
if [ "$first_cmd" = auth ] || [ -z "$first_cmd" ]; then
  exec_real_gh "$@"
fi
case "$skip_kind" in
  repo|host|owner) exec_real_gh "$@" ;;
esac
if [ -n "$host_arg" ] && [ "$(lower "$host_arg")" != github.com ]; then
  exec_real_gh "$@"
fi

# refuse MESSAGE: fail closed with one stderr line (never a token), exit 4
# (gh's "authentication required" status).
refuse() {
  printf 'gh-owner-wrapper: %s\n' "$1" >&2
  exit 4
}

# Optional fallback account (`[ghaccount] default = <account>`), read only once
# a github.com target needs an account. Exit 1 means unset; anything higher is
# a config git cannot read, which could be hiding a default, so fail closed
# rather than run as gh's active account. strict=1 means a default is set:
# never fall back to gh's active account for a github.com target.
default_account=
strict=
load_default() {
  local rc=0
  [ -z "$strict" ] || return 0
  default_account=$(gcfg --get ghaccount.default) || rc=$?
  if [ "$rc" -gt 1 ]; then
    refuse "cannot read ghaccount.default; fix: run git config --global --includes --get ghaccount.default to see the error"
  fi
  [ "$rc" -eq 0 ] || default_account=
  strict=0
  [ -z "$default_account" ] || strict=1
}

# run_as ACCOUNT KEY ARGS...: exec real gh with ACCOUNT's token. KEY is the
# ghaccount.* key that chose it, for error messages. Strict mode fails closed
# when the token cannot be resolved; legacy mode passes through unchanged.
run_as() {
  local acct=$1 key=$2 token token_rc=0
  shift 2
  load_default
  if ! valid_account "$acct"; then
    [ "$strict" = 1 ] || exec_real_gh "$@"
    refuse "$key is not a gh account name; fix: git config --global $key <account>"
  fi
  token=$(GROUNDWORK_GH_WRAPPER_SEEN=1 GH_PROMPT_DISABLED=1 "$real_gh" auth token --hostname github.com --user "$acct" </dev/null 2>/dev/null) || token_rc=$?
  if [ "$token_rc" -eq 127 ]; then
    exit 127
  fi
  case "$token_rc:$token" in
    0:|0:*[[:space:]]*|[!0]*)
      [ "$strict" = 1 ] || exec_real_gh "$@"
      refuse "$key maps to gh account $acct, but gh has no token for it; fix: gh auth login -h github.com (sign in as $acct)"
      ;;
  esac
  GH_TOKEN="$token" exec_real_gh "$@"
}

# use_default ARGS...: unmapped owner or ownerless command. Runs as
# ghaccount.default when set, else passes through (legacy behavior).
use_default() {
  load_default
  [ "$strict" = 1 ] || exec_real_gh "$@"
  run_as "$default_account" ghaccount.default "$@"
}

# Extract explicit target owners from command-specific positional arguments.
if [ "$first_cmd" = api ] && [ -n "$second_pos" ]; then
  ep=$second_pos
  case "$(lower "$ep")" in
    https://api.github.com/*) ep=${ep#*://*/} ;;
    *://*)
      if url_owner=$(owner_from_url "$ep"); then
        record_explicit_owner "$url_owner"
      else
        record_explicit_foreign
      fi
      ep=
      ;;
  esac
  if [ -n "$ep" ]; then
    ep=${ep#/}
    ep=${ep%%\?*}
    ep=${ep%%#*}
    case "$ep" in
      repos/*/*)
        api_rest=${ep#repos/}
        api_owner=${api_rest%%/*}
        case "$api_owner" in ''|'{owner}'|':owner') ;; *) record_explicit_owner "$api_owner" ;; esac
        ;;
      orgs/*)
        api_rest=${ep#orgs/}
        api_owner=${api_rest%%/*}
        case "$api_owner" in ''|'{org}'|':org') ;; *) record_explicit_owner "$api_owner" ;; esac
        ;;
      users/*)
        api_rest=${ep#users/}
        api_owner=${api_rest%%/*}
        case "$api_owner" in ''|'{user}'|':user') ;; *) record_explicit_owner "$api_owner" ;; esac
        ;;
    esac
  fi
elif [ "$first_cmd" = repo ] && [ -n "$third_pos" ]; then
  case "$third_pos" in
    *://*|*@*:*|[Gg][Ii][Tt][Hh][Uu][Bb].[Cc][Oo][Mm]:*) ;;
    *)
      case "$second_pos" in
        list|ls)
          case "$third_pos" in
            */*) ;;
            *) record_explicit_owner "$third_pos" ;;
          esac
          ;;
        create|new)
          if repo_pos_owner=$(owner_from_repo_arg "$third_pos"); then
            record_explicit_owner "$repo_pos_owner"
          elif [ "${third_pos#*/}" != "$third_pos" ]; then
            record_explicit_foreign
          fi
          ;;
        view|clone|fork|edit|delete|archive|unarchive|sync|set-default)
          if repo_pos_owner=$(owner_from_repo_arg "$third_pos"); then
            record_explicit_owner "$repo_pos_owner"
          elif [ "${third_pos#*/}" != "$third_pos" ]; then
            record_explicit_foreign
          fi
          ;;
      esac
      ;;
  esac
fi

# Precedence: -R/--repo > GH_REPO > explicit target in argv > (repo-scoped only) cwd origin.
owner=
if [ "$repo_seen" = 1 ]; then
  owner=$(owner_from_repo_arg "$repo_arg") || exec_real_gh "$@"
elif [ -n "${GH_REPO:-}" ]; then
  owner=$(owner_from_repo_arg "$GH_REPO") || exec_real_gh "$@"
elif [ "$explicit_seen" = 1 ]; then
  if [ "$explicit_foreign" = 1 ]; then
    if [ -n "$explicit_owner" ] || [ "$explicit_conflict" = 1 ] || [ "$explicit_me" = 1 ] || [ "$explicit_invalid" = 1 ]; then
      load_default
      [ "$strict" = 1 ] || exec_real_gh "$@"
      refuse "explicit targets mix GitHub and non-GitHub hosts; fix: run one command per host, or pass -R OWNER/REPO"
    fi
    # A non-github.com target is never given a github.com token.
    exec_real_gh "$@"
  fi
  if [ "$explicit_invalid" = 1 ]; then
    load_default
    [ "$strict" = 1 ] || exec_real_gh "$@"
    refuse "explicit target names an invalid GitHub owner; fix: check the owner name or pass -R OWNER/REPO"
  fi
  if [ "$explicit_conflict" = 1 ] || { [ "$explicit_me" = 1 ] && [ -n "$explicit_owner" ]; }; then
    load_default
    [ "$strict" = 1 ] || exec_real_gh "$@"
    refuse "explicit targets name more than one GitHub owner; fix: run one command per owner, or pass -R OWNER/REPO"
  fi
  if [ "$explicit_me" = 1 ]; then
    use_default "$@"
  fi
  [ -n "$explicit_owner" ] || exec_real_gh "$@"
  owner=$explicit_owner
else
  # Global / authenticated-user commands never fall back to cwd origin.
  case "$first_cmd" in
    search|gist|status|org|project|ssh-key|gpg-key) use_default "$@" ;;
  esac
  if [ "$first_cmd" = repo ]; then
    case "$second_pos" in
      list|ls|create|new|gitignore|license) use_default "$@" ;;
    esac
  fi
  # No origin (or not in a repository): ownerless. A non-github.com origin is
  # another host's business: pass through.
  origin_url=$(git remote get-url origin 2>/dev/null) || use_default "$@"
  owner=$(owner_from_url "$origin_url") || exec_real_gh "$@"
fi

if ! valid_owner "$owner"; then
  load_default
  [ "$strict" = 1 ] || exec_real_gh "$@"
  refuse "target names an invalid GitHub owner; fix: check the owner name or pass -R OWNER/REPO"
fi

# A git config key must start with a letter, so an owner such as `1password`
# can never be mapped: treat it as unmapped without asking git.
case "$owner" in
  [A-Za-z]*) ;;
  *) use_default "$@" ;;
esac

# Exit 1 means unmapped; anything higher is a config error (fail closed in
# strict mode). A mapped owner never falls back to ghaccount.default.
map_rc=0
account=$(gcfg --get "ghaccount.$owner") || map_rc=$?
if [ "$map_rc" -eq 1 ]; then
  use_default "$@"
elif [ "$map_rc" -ne 0 ]; then
  load_default
  [ "$strict" = 1 ] || exec_real_gh "$@"
  refuse "cannot read ghaccount.$owner; fix: run git config --global --includes --get ghaccount.$owner to see the error"
fi

run_as "$account" "ghaccount.$owner" "$@"
