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
set -u

# Read global git config from outside any repository, so a repo's local config
# or includeIf can never choose the account or gh binary.
gcfg() { (cd / && env -u GIT_DIR -u GIT_WORK_TREE git config --global --includes "$@" 2>/dev/null); }

lower() { LC_ALL=C printf '%s' "$1" | LC_ALL=C tr '[:upper:]' '[:lower:]'; }

self=${BASH_SOURCE[0]:-$0}

# True if FILE (following symlinks) is a Groundwork gh-owner-wrapper script.
# Reads at most 128 bytes so real gh binaries are never scanned.
is_gh_wrapper() {
  local f=$1 l1="" l2=""
  [ -r "$f" ] && [ ! -d "$f" ] || return 1
  {
    IFS= read -r l1 || true
    IFS= read -r l2 || true
  } <<EOF
$(dd if="$f" bs=128 count=1 2>/dev/null | tr -d '\0')
EOF
  [ "$l1" = "# groundwork-gh-owner-wrapper" ] || [ "$l2" = "# groundwork-gh-owner-wrapper" ]
}

is_real_gh() {
  local cand=$1
  [ -n "$cand" ] && [ ! -d "$cand" ] && [ -x "$cand" ] || return 1
  if [ -n "$self" ] && [ "$cand" -ef "$self" ]; then
    return 1
  fi
  ! is_gh_wrapper "$cand"
}

# Resolve real gh in the same order as owner-credential-helper.sh gh-path:
# GROUNDWORK_GH, global groundwork.ghPath, mise shim, then PATH, skipping this
# wrapper and any other Groundwork wrapper copy wherever it appears.
find_real_gh() {
  local p rest dir cand
  for p in "${GROUNDWORK_GH:-}" "$(gcfg --get groundwork.ghPath)" \
           "${HOME:+$HOME/.local/share/mise/shims/gh}"; do
    if is_real_gh "$p"; then
      printf '%s\n' "$p"
      return 0
    fi
  done
  rest=${PATH:-}
  while [ -n "$rest" ]; do
    case "$rest" in
      *:*) dir=${rest%%:*}; rest=${rest#*:} ;;
      *)   dir=$rest; rest= ;;
    esac
    [ -n "$dir" ] || continue
    cand="$dir/gh"
    if is_real_gh "$cand"; then
      printf '%s\n' "$cand"
      return 0
    fi
  done
  return 1
}

# Extract GitHub owner from a github.com URL (HTTPS, SSH URL, git://, or
# SCP-like SSH). Returns 1 for non-github.com or malformed URLs.
owner_from_url() {
  local LC_ALL=C u=$1 proto host rest owner
  case "$u" in
    *://*)
      proto=$(lower "${u%%://*}")
      rest=${u#*://}
      case "$rest" in */*) ;; *) return 1 ;; esac
      host=${rest%%/*}
      rest=${rest#*/}
      host=${host##*@}
      host=$(lower "$host")
      case "$proto" in
        https)
          host=${host%:443}
          ;;
        ssh|git+ssh|git)
          case "$host" in
            *:*)
              case "${host#*:}" in
                ''|*[!0-9]*) return 1 ;;
              esac
              host=${host%%:*}
              ;;
          esac
          ;;
        *) return 1 ;;
      esac
      [ "$host" = github.com ] || return 1
      ;;
    *:*)
      host=${u%%:*}
      rest=${u#*:}
      host=${host##*@}
      host=$(lower "$host")
      [ "$host" = github.com ] || return 1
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

# Respect explicit environment tokens without modification.
if [ -n "${GH_TOKEN:-}" ] || [ -n "${GITHUB_TOKEN:-}" ]; then
  exec "$real_gh" "$@"
fi

# Never inject a github.com token when GH_HOST targets another host.
if [ -n "${GH_HOST:-}" ] && [ "$(lower "$GH_HOST")" != github.com ]; then
  exec "$real_gh" "$@"
fi

# No arguments: pass through cleanly.
if [ $# -eq 0 ]; then
  exec "$real_gh"
fi

# Scan argv for subcommand, -R/--repo, --hostname, --owner, and positional
# arguments, stopping at `--`. Only unambiguous value-taking flags consume
# their next argument; boolean-capable short flags (-a/-f/-l/-m/-n/-p/-r/-s)
# are never treated as value-taking.
first_cmd=
second_pos=
third_pos=
repo_arg=
repo_seen=0
host_arg=
explicit_seen=0
explicit_owner=
explicit_conflict=0
skip_kind=

record_explicit_owner() {
  local cand=$1
  explicit_seen=1
  if [ -z "$cand" ]; then
    explicit_conflict=1
    return 0
  fi
  if [ -z "$explicit_owner" ]; then
    explicit_owner=$cand
  elif [ "$(lower "$explicit_owner")" != "$(lower "$cand")" ]; then
    explicit_conflict=1
  fi
}

for arg in "$@"; do
  if [ -n "$skip_kind" ]; then
    case "$skip_kind" in
      repo) repo_arg=$arg ;;
      host) host_arg=$arg ;;
      owner) record_explicit_owner "$arg" ;;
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
      record_explicit_owner "${arg#--owner=}"
      ;;
    -b|--body|-t|--title|--message|-F|--body-file|--field|--raw-field|--format|-H|--header|-q|--jq|--notes|--notes-file|--template|-X|--method|--json|-L|--limit|--label|-B|--base|--head|--assignee|--author|--state|-S|--search|--reviewer|--project|--milestone|--input)
      skip_kind=value
      ;;
    -*)
      ;;
    *)
      if [ -z "$first_cmd" ]; then
        first_cmd=$arg
      else
        if [ -z "$second_pos" ]; then
          second_pos=$arg
        elif [ -z "$third_pos" ]; then
          third_pos=$arg
        fi
        case "$arg" in
          *://*|*@*:*|[Gg][Ii][Tt][Hh][Uu][Bb].[Cc][Oo][Mm]:*)
            if [ "$first_cmd" != api ]; then
              if url_owner=$(owner_from_url "$arg"); then
                record_explicit_owner "$url_owner"
              else
                record_explicit_owner ""
              fi
            fi
            ;;
        esac
      fi
      ;;
  esac
done

# Always pass through `gh auth ...`, flag-only invocations, trailing
# -R/--repo/--hostname/--owner flags, or explicit non-github.com --hostname.
if [ "$first_cmd" = auth ] || [ -z "$first_cmd" ]; then
  exec "$real_gh" "$@"
fi
case "$skip_kind" in
  repo|host|owner) exec "$real_gh" "$@" ;;
esac
if [ -n "$host_arg" ] && [ "$(lower "$host_arg")" != github.com ]; then
  exec "$real_gh" "$@"
fi

# Extract explicit target owners from command-specific positional arguments.
if [ "$first_cmd" = api ] && [ -n "$second_pos" ]; then
  ep=$second_pos
  case "$(lower "$ep")" in
    https://api.github.com/*) ep=${ep#*://*/} ;;
    *://*)
      if url_owner=$(owner_from_url "$ep"); then
        record_explicit_owner "$url_owner"
      else
        record_explicit_owner ""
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
        list)
          case "$third_pos" in
            */*) ;;
            *) record_explicit_owner "$third_pos" ;;
          esac
          ;;
        view|clone|fork|edit|delete|archive|unarchive|rename|sync|deploy-key|autolink|set-default)
          if repo_pos_owner=$(owner_from_repo_arg "$third_pos"); then
            record_explicit_owner "$repo_pos_owner"
          elif [ "${third_pos#*/}" != "$third_pos" ]; then
            record_explicit_owner ""
          fi
          ;;
      esac
      ;;
  esac
fi

# Precedence: -R/--repo > GH_REPO > explicit target in argv > (repo-scoped only) cwd origin.
owner=
if [ "$repo_seen" = 1 ]; then
  owner=$(owner_from_repo_arg "$repo_arg") || exec "$real_gh" "$@"
elif [ -n "${GH_REPO:-}" ]; then
  owner=$(owner_from_repo_arg "$GH_REPO") || exec "$real_gh" "$@"
elif [ "$explicit_seen" = 1 ]; then
  [ "$explicit_conflict" = 0 ] && [ -n "$explicit_owner" ] || exec "$real_gh" "$@"
  owner=$explicit_owner
else
  case "$first_cmd" in
    search|gist|status) exec "$real_gh" "$@" ;;
  esac
  origin_url=$(git remote get-url origin 2>/dev/null) || exec "$real_gh" "$@"
  owner=$(owner_from_url "$origin_url") || exec "$real_gh" "$@"
fi

valid_owner "$owner" || exec "$real_gh" "$@"

account=$(gcfg --get "ghaccount.$owner") || exec "$real_gh" "$@"
valid_account "$account" || exec "$real_gh" "$@"

token=$(GH_PROMPT_DISABLED=1 "$real_gh" auth token --hostname github.com --user "$account" </dev/null 2>/dev/null) || exec "$real_gh" "$@"
case "$token" in
  ''|*[[:space:]]*) exec "$real_gh" "$@" ;;
esac

GH_TOKEN="$token" exec "$real_gh" "$@"
