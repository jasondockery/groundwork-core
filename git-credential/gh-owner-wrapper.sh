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

# Resolve an SSH host alias offline (via ssh -G) into ssh_host_kind:
#   github         - resolves to github.com or ssh.github.com
#   github_invalid - resolves to another *.github.com host (e.g. gist.github.com)
#   foreign        - resolves to a non-GitHub host or rejected alias
# Rejects leading '-' and any character outside ASCII [A-Za-z0-9._-].
ssh_host_kind=
classify_ssh_host() {
  local LC_ALL=C h=$1 resolved
  ssh_host_kind=foreign
  case "$h" in
    ''|-*|*[!A-Za-z0-9._-]*) return 0 ;;
  esac
  resolved=$(ssh -G -- "$h" </dev/null 2>/dev/null \
    | LC_ALL=C awk '/^hostname / { print tolower($2); exit }') || return 0
  case "$resolved" in
    github.com|ssh.github.com)
      ssh_host_kind=github
      ;;
    *.github.com)
      ssh_host_kind=github_invalid
      ;;
    *)
      ssh_host_kind=foreign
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

# Parse bare host[:port] (never stripping userinfo) into lowercased norm_host,
# norm_base_host, norm_port (empty when no `:port` is present), and
# norm_host_valid (1 only when norm_base_host is a valid ASCII hostname
# [a-z0-9.-] starting/ending alphanumeric with no empty labels and optional
# :<digits> port).
norm_host=
norm_base_host=
norm_port=
norm_host_valid=0
parse_host() {
  local LC_ALL=C raw=$1
  norm_host=$(lower "$raw")
  norm_host_valid=0
  case "$norm_host" in
    *:*)
      norm_base_host=${norm_host%%:*}
      norm_port=${norm_host#*:}
      case "$norm_port" in
        ''|*[!0-9]*) return 0 ;;
      esac
      ;;
    *)
      norm_base_host=$norm_host
      norm_port=
      ;;
  esac
  case "$norm_base_host" in
    ''|[!a-z0-9]*|*[!a-z0-9]|*[!a-z0-9.-]*|*..*) return 0 ;;
  esac
  norm_host_valid=1
}

# True if bare lowercase hostname is github.com or any *.github.com subdomain
# (matching go-gh auth.NormalizeHostname).
is_github_domain() {
  case "$1" in
    github.com|*.github.com) return 0 ;;
    *) return 1 ;;
  esac
}

# Classify a URL without conflating foreign hosts with malformed github.com or
# *.github.com URLs. Sets url_kind and url_owner:
#   github               - github.com / www.github.com / api.github.com /
#                          uploads.github.com URL with a valid extracted owner
#   github_api_ownerless - ownerless https://api.github.com URL (e.g. /user, /rate_limit)
#   github_api_template  - api/uploads.github.com URL with {owner}/:owner placeholder
#   github_invalid       - github.com or *.github.com URL missing/invalid owner/repo
#                          or unsupported subdomain/port/scheme
#   foreign              - non-github.com host URL
#   invalid              - unparseable or non-URL value
url_kind=
url_owner=
classify_url() {
  local LC_ALL=C u=$1 proto raw_host host base_host port path ep api_rest api_owner api_repo owner rest repo has_user
  url_kind=invalid
  url_owner=
  # Strip #fragment and ?query BEFORE splitting host and path so query/fragment
  # characters (/, :, @) can never corrupt raw_host or path segments.
  u=${u%%#*}
  u=${u%%\?*}
  case "$u" in
    *://*)
      proto=$(lower "${u%%://*}")
      path=${u#*://}
      case "$path" in
        */*)
          raw_host=${path%%/*}
          path=${path#*/}
          ;;
        *)
          raw_host=$path
          path=
          ;;
      esac
      raw_host=${raw_host##*@}
      [ -n "$raw_host" ] || return 0
      parse_host "$raw_host"
      host=$norm_host
      base_host=$norm_base_host
      port=$norm_port
      case "$proto" in
        https)
          if is_github_domain "$base_host"; then
            if [ "$norm_host_valid" != 1 ] || { [ -n "$port" ] && [ "$port" != 443 ]; }; then
              url_kind=github_invalid
              return 0
            fi
            case "$base_host" in
              api.github.com)
                ep=${path#/}
                case "$ep" in
                  repos/*/*)
                    api_rest=${ep#repos/}
                    api_owner=${api_rest%%/*}
                    api_repo=${api_rest#*/}
                    api_repo=${api_repo%%/*}
                    case "$api_owner" in
                      '{owner}'|':owner') url_kind=github_api_template ;;
                      *)
                        if [ -n "$api_owner" ] && [ -n "$api_repo" ] && valid_owner "$api_owner"; then
                          url_kind=github
                          url_owner=$api_owner
                        else
                          url_kind=github_invalid
                        fi
                        ;;
                    esac
                    ;;
                  orgs/*)
                    api_rest=${ep#orgs/}
                    api_owner=${api_rest%%/*}
                    case "$api_owner" in
                      '{org}'|':org') url_kind=github_api_template ;;
                      '') url_kind=github_api_ownerless ;;
                      *)
                        if valid_owner "$api_owner"; then
                          url_kind=github
                          url_owner=$api_owner
                        else
                          url_kind=github_invalid
                        fi
                        ;;
                    esac
                    ;;
                  users/*)
                    api_rest=${ep#users/}
                    api_owner=${api_rest%%/*}
                    case "$api_owner" in
                      '{user}'|':user') url_kind=github_api_template ;;
                      '') url_kind=github_api_ownerless ;;
                      *)
                        if valid_owner "$api_owner"; then
                          url_kind=github
                          url_owner=$api_owner
                        else
                          url_kind=github_invalid
                        fi
                        ;;
                    esac
                    ;;
                  *)
                    url_kind=github_api_ownerless
                    ;;
                esac
                return 0
                ;;
              uploads.github.com)
                ep=${path#/}
                case "$ep" in
                  repos/*/*)
                    api_rest=${ep#repos/}
                    api_owner=${api_rest%%/*}
                    api_repo=${api_rest#*/}
                    api_repo=${api_repo%%/*}
                    case "$api_owner" in
                      '{owner}'|':owner')
                        if [ -n "$api_repo" ]; then
                          url_kind=github_api_template
                        else
                          url_kind=github_invalid
                        fi
                        ;;
                      *)
                        if [ -n "$api_owner" ] && [ -n "$api_repo" ] && valid_owner "$api_owner"; then
                          url_kind=github
                          url_owner=$api_owner
                        else
                          url_kind=github_invalid
                        fi
                        ;;
                    esac
                    ;;
                  *)
                    url_kind=github_invalid
                    ;;
                esac
                return 0
                ;;
              github.com|www.github.com)
                case "$path" in
                  */*)
                    owner=${path%%/*}
                    rest=${path#*/}
                    repo=${rest%%/*}
                    if [ -n "$owner" ] && [ -n "$repo" ] && valid_owner "$owner"; then
                      url_kind=github
                      url_owner=$owner
                    else
                      url_kind=github_invalid
                    fi
                    ;;
                  *)
                    url_kind=github_invalid
                    ;;
                esac
                return 0
                ;;
              *)
                url_kind=github_invalid
                return 0
                ;;
            esac
          fi
          url_kind=foreign
          return 0
          ;;
        ssh|git+ssh)
          if [ -n "$port" ]; then
            case "$port" in
              *[!0-9]*)
                if is_github_domain "$base_host"; then
                  url_kind=github_invalid
                fi
                return 0
                ;;
            esac
          fi
          case "$raw_host" in
            *:)
              if is_github_domain "$base_host"; then
                url_kind=github_invalid
              fi
              return 0
              ;;
          esac
          raw_host=${raw_host%%:*}
          if [ "$base_host" = github.com ] || [ "$base_host" = ssh.github.com ]; then
            if [ "$base_host" = ssh.github.com ] && [ -n "$port" ] && [ "$port" != 22 ] && [ "$port" != 443 ]; then
              url_kind=github_invalid
              return 0
            fi
            case "$path" in
              */*)
                owner=${path%%/*}
                rest=${path#*/}
                repo=${rest%%/*}
                if [ -n "$owner" ] && [ -n "$repo" ] && valid_owner "$owner"; then
                  url_kind=github
                  url_owner=$owner
                else
                  url_kind=github_invalid
                fi
                ;;
              *)
                url_kind=github_invalid
                ;;
            esac
            return 0
          fi
          if is_github_domain "$base_host"; then
            url_kind=github_invalid
            return 0
          fi
          classify_ssh_host "$raw_host"
          case "$ssh_host_kind" in
            github)
              case "$path" in
                */*)
                  owner=${path%%/*}
                  rest=${path#*/}
                  repo=${rest%%/*}
                  if [ -n "$owner" ] && [ -n "$repo" ] && valid_owner "$owner"; then
                    url_kind=github
                    url_owner=$owner
                  else
                    url_kind=github_invalid
                  fi
                  ;;
                *)
                  url_kind=github_invalid
                  ;;
              esac
              ;;
            github_invalid)
              url_kind=github_invalid
              ;;
            *)
              url_kind=foreign
              ;;
          esac
          return 0
          ;;
        git)
          if [ -n "$port" ]; then
            case "$port" in
              *[!0-9]*)
                if is_github_domain "$base_host"; then
                  url_kind=github_invalid
                fi
                return 0
                ;;
            esac
          fi
          case "$raw_host" in
            *:)
              if is_github_domain "$base_host"; then
                url_kind=github_invalid
              fi
              return 0
              ;;
          esac
          if [ "$base_host" = github.com ]; then
            case "$path" in
              */*)
                owner=${path%%/*}
                rest=${path#*/}
                repo=${rest%%/*}
                if [ -n "$owner" ] && [ -n "$repo" ] && valid_owner "$owner"; then
                  url_kind=github
                  url_owner=$owner
                else
                  url_kind=github_invalid
                fi
                ;;
              *)
                url_kind=github_invalid
                ;;
            esac
            return 0
          fi
          if is_github_domain "$base_host"; then
            url_kind=github_invalid
            return 0
          fi
          url_kind=foreign
          return 0
          ;;
        *)
          if is_github_domain "$base_host"; then
            url_kind=github_invalid
          else
            url_kind=foreign
          fi
          return 0
          ;;
      esac
      ;;
    *:*)
      raw_host=${u%%:*}
      path=${u#*:}
      case "$raw_host" in
        */*) return 0 ;;
      esac
      has_user=0
      case "$raw_host" in
        *@*)
          has_user=1
          raw_host=${raw_host##*@}
          ;;
      esac
      [ -n "$raw_host" ] || return 0
      host=$(lower "$raw_host")
      if is_github_domain "$host"; then
        if [ "$has_user" = 0 ]; then
          port=
          case "$path" in
            [0-9]*/*)
              port=${path%%/*}
              case "$port" in
                *[!0-9]*) port= ;;
                *) path=${path#*/} ;;
              esac
              ;;
          esac
          if [ -n "$port" ]; then
            if { [ "$host" = github.com ] || [ "$host" = www.github.com ]; } && [ "$port" = 443 ]; then
              case "$path" in
                */*)
                  owner=${path%%/*}
                  rest=${path#*/}
                  repo=${rest%%/*}
                  if [ -n "$owner" ] && [ -n "$repo" ] && valid_owner "$owner"; then
                    url_kind=github
                    url_owner=$owner
                  else
                    url_kind=github_invalid
                  fi
                  ;;
                *)
                  url_kind=github_invalid
                  ;;
              esac
            else
              url_kind=github_invalid
            fi
            return 0
          fi
        fi
        if [ "$host" != github.com ] && [ "$host" != ssh.github.com ]; then
          url_kind=github_invalid
          return 0
        fi
        path=${path#/}
        case "$path" in
          */*/*)
            url_kind=github_invalid
            ;;
          */*)
            owner=${path%%/*}
            repo=${path#*/}
            if [ -n "$owner" ] && [ -n "$repo" ] && valid_owner "$owner"; then
              url_kind=github
              url_owner=$owner
            else
              url_kind=github_invalid
            fi
            ;;
          *)
            url_kind=github_invalid
            ;;
        esac
        return 0
      fi
      classify_ssh_host "$raw_host"
      case "$ssh_host_kind" in
        github)
          path=${path#/}
          case "$path" in
            */*/*)
              url_kind=github_invalid
              ;;
            */*)
              owner=${path%%/*}
              repo=${path#*/}
              if [ -n "$owner" ] && [ -n "$repo" ] && valid_owner "$owner"; then
                url_kind=github
                url_owner=$owner
              else
                url_kind=github_invalid
              fi
              ;;
            *)
              url_kind=github_invalid
              ;;
          esac
          ;;
        github_invalid)
          url_kind=github_invalid
          ;;
        *)
          url_kind=foreign
          ;;
      esac
      return 0
      ;;
  esac
}

trimmed=
trim_ws() {
  local LC_ALL=C v=$1
  while :; do
    case "$v" in
      [[:space:]]*) v=${v#[[:space:]]} ;;
      *) break ;;
    esac
  done
  while :; do
    case "$v" in
      *[[:space:]]) v=${v%[[:space:]]} ;;
      *) break ;;
    esac
  done
  trimmed=$v
}

# Classify a single -R/--repo/GH_REPO item after trimming leading/trailing
# ASCII whitespace. Sets item_kind (github | foreign | invalid) and item_owner.
item_kind=
item_owner=
classify_repo_item() {
  local LC_ALL=C v first rest owner repo
  item_kind=invalid
  item_owner=
  trim_ws "$1"
  v=$trimmed
  case "$v" in
    ''|*[[:space:]]*) return 0 ;;
    *://*|*@*:*)
      classify_url "$v"
      case "$url_kind" in
        github) item_kind=github; item_owner=$url_owner ;;
        foreign) item_kind=foreign ;;
        *) item_kind=invalid ;;
      esac
      return 0
      ;;
    */*/*/*)
      return 0
      ;;
    */*/*)
      first=${v%%/*}
      rest=${v#*/}
      owner=${rest%%/*}
      repo=${rest#*/}
      parse_host "$first"
      if [ "$norm_host_valid" != 1 ]; then
        return 0
      fi
      if is_github_domain "$norm_base_host"; then
        if { [ "$norm_base_host" = github.com ] || [ "$norm_base_host" = www.github.com ]; } \
           && { [ -z "$norm_port" ] || [ "$norm_port" = 443 ]; } \
           && [ -n "$owner" ] && [ -n "$repo" ]; then
          item_kind=github
          item_owner=$owner
        fi
        return 0
      fi
      case "$first" in
        *.*|*:*)
          if [ -n "$owner" ] && [ -n "$repo" ]; then
            item_kind=foreign
          fi
          ;;
      esac
      return 0
      ;;
    [Gg][Ii][Tt][Hh][Uu][Bb].[Cc][Oo][Mm]:*|*.[Gg][Ii][Tt][Hh][Uu][Bb].[Cc][Oo][Mm]:*)
      classify_url "$v"
      case "$url_kind" in
        github) item_kind=github; item_owner=$url_owner ;;
        foreign) item_kind=foreign ;;
        *) item_kind=invalid ;;
      esac
      return 0
      ;;
    */*)
      owner=${v%%/*}
      repo=${v#*/}
      if [ -n "$owner" ] && [ -n "$repo" ]; then
        item_kind=github
        item_owner=$owner
      fi
      return 0
      ;;
  esac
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
repo_seen=0
repo_owner=
repo_conflict=0
repo_foreign=0
repo_invalid=0
host_arg=
explicit_seen=0
explicit_owner=
explicit_conflict=0
explicit_foreign=0
explicit_invalid=0
explicit_me=0
explicit_api_ownerless=0
skip_kind=

record_repo_item() {
  local item=$1
  classify_repo_item "$item"
  case "$item_kind" in
    github)
      if [ -z "$item_owner" ] || ! valid_owner "$item_owner"; then
        repo_invalid=1
      elif [ -z "$repo_owner" ]; then
        repo_owner=$item_owner
      elif [ "$(lower "$repo_owner")" != "$(lower "$item_owner")" ]; then
        repo_conflict=1
      fi
      ;;
    foreign)
      repo_foreign=1
      ;;
    *)
      repo_invalid=1
      ;;
  esac
}

record_repo_flag() {
  local rest=$1 item
  repo_seen=1
  if [ -z "$rest" ]; then
    repo_invalid=1
    return 0
  fi
  while :; do
    case "$rest" in
      *,*)
        item=${rest%%,*}
        rest=${rest#*,}
        record_repo_item "$item"
        ;;
      *)
        record_repo_item "$rest"
        break
        ;;
    esac
  done
}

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

# Match a positional URL argument only when it has no whitespace. github.com
# and api.github.com URLs are never classified as foreign; a malformed
# github.com URL (e.g. missing <owner>/<repo>) marks explicit_invalid so
# strict mode fails closed rather than passing through to gh's active account.
check_target_url() {
  local cand=$1 is_primary=$2
  case "$cand" in
    ''|*[[:space:]]*) return 0 ;;
    *://*|*@*:*|[Gg][Ii][Tt][Hh][Uu][Bb].[Cc][Oo][Mm]:*|*.[Gg][Ii][Tt][Hh][Uu][Bb].[Cc][Oo][Mm]:*)
      classify_url "$cand"
      case "$url_kind" in
        github)
          record_explicit_owner "$url_owner"
          ;;
        github_invalid|github_api_ownerless|github_api_template)
          explicit_seen=1
          explicit_invalid=1
          ;;
        foreign)
          if [ "$is_primary" = 1 ] || [ "$explicit_seen" = 1 ]; then
            record_explicit_foreign
          fi
          ;;
        *)
          if [ "$is_primary" = 1 ] || [ "$explicit_seen" = 1 ]; then
            explicit_seen=1
            explicit_invalid=1
          fi
          ;;
      esac
      ;;
  esac
}

for arg in "$@"; do
  if [ -n "$skip_kind" ]; then
    case "$skip_kind" in
      repo) record_repo_flag "$arg" ;;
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
      record_repo_flag "${arg#--repo=}"
      ;;
    -R=*)
      record_repo_flag "${arg#-R=}"
      ;;
    -R*)
      record_repo_flag "${arg#-R}"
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

# Always pass through `gh auth ...`, flag-only invocations, or trailing
# -R/--repo/--hostname/--owner flags.
if [ "$first_cmd" = auth ] || [ -z "$first_cmd" ]; then
  exec_real_gh "$@"
fi
case "$skip_kind" in
  repo|host|owner) exec_real_gh "$@" ;;
esac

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

# Evaluate effective host (--hostname overrides GH_HOST).
# - Non-*.github.com hosts: pass through untouched.
# - github.com / api.github.com (default or :443): route as GitHub.
# - Other *.github.com hosts (go-gh normalizes all *.github.com to github.com):
#   under strict=0 pass through; under strict=1 allow unambiguous owner routing
#   for www.github.com / uploads.github.com (api /repos/<owner>/<repo>...), and
#   fail closed for all other subdomains/ports or ambiguous commands.
effective_host=${host_arg:-${GH_HOST:-}}
sub_gh_host=
if [ -n "$effective_host" ]; then
  parse_host "$effective_host"
  if [ "$norm_host_valid" != 1 ]; then
    case "$norm_host" in
      *github.com*)
        refuse "invalid host in GH_HOST/--hostname; fix: use github.com or unset GH_HOST/--hostname"
        ;;
    esac
    load_default
    [ "$strict" = 1 ] || exec_real_gh "$@"
    refuse "invalid host in GH_HOST/--hostname; fix: use github.com or unset GH_HOST/--hostname"
  fi
  if is_github_domain "$norm_base_host"; then
    if { [ "$norm_base_host" = github.com ] || [ "$norm_base_host" = api.github.com ]; } \
       && { [ -z "$norm_port" ] || [ "$norm_port" = 443 ]; }; then
      :
    else
      load_default
      [ "$strict" = 1 ] || exec_real_gh "$@"
      if { [ "$norm_base_host" = www.github.com ] || [ "$norm_base_host" = uploads.github.com ]; } \
         && { [ -z "$norm_port" ] || [ "$norm_port" = 443 ]; }; then
        sub_gh_host=$norm_base_host
        if [ "$sub_gh_host" = uploads.github.com ] && [ "$first_cmd" != api ]; then
          refuse "unsupported GitHub host in GH_HOST/--hostname; fix: use github.com or unset GH_HOST/--hostname"
        fi
      else
        refuse "unsupported GitHub host in GH_HOST/--hostname; fix: use github.com or unset GH_HOST/--hostname"
      fi
    fi
  else
    exec_real_gh "$@"
  fi
fi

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
api_template=0
if [ "$first_cmd" = api ] && [ -n "$second_pos" ]; then
  ep=$second_pos
  case "$ep" in
    *://*)
      classify_url "$ep"
      case "$url_kind" in
        github)
          record_explicit_owner "$url_owner"
          ;;
        github_api_ownerless)
          explicit_seen=1
          explicit_api_ownerless=1
          ;;
        github_api_template)
          api_template=1
          ;;
        github_invalid|invalid)
          explicit_seen=1
          explicit_invalid=1
          ;;
        foreign)
          record_explicit_foreign
          ;;
      esac
      ep=
      ;;
  esac
  if [ -n "$ep" ]; then
    ep=${ep%%#*}
    ep=${ep%%\?*}
    ep=${ep#/}
    case "/$ep/" in
      */'{owner}'/*|*/':owner'/*|*/'{repo}'/*|*/':repo'/*) api_template=1 ;;
    esac
    case "$ep" in
      repos/*/*)
        api_rest=${ep#repos/}
        api_owner=${api_rest%%/*}
        api_repo=${api_rest#*/}
        api_repo=${api_repo%%/*}
        case "$api_owner" in
          '{owner}'|':owner') api_template=1 ;;
          '') explicit_seen=1; explicit_invalid=1 ;;
          *)
            if [ "$sub_gh_host" = uploads.github.com ] && [ -z "$api_repo" ]; then
              explicit_seen=1
              explicit_invalid=1
            else
              record_explicit_owner "$api_owner"
            fi
            ;;
        esac
        ;;
      orgs/*)
        if [ "$sub_gh_host" = uploads.github.com ]; then
          explicit_seen=1
          explicit_invalid=1
        else
          api_rest=${ep#orgs/}
          api_owner=${api_rest%%/*}
          case "$api_owner" in
            '{org}'|':org') api_template=1 ;;
            '') ;;
            *) record_explicit_owner "$api_owner" ;;
          esac
        fi
        ;;
      users/*)
        if [ "$sub_gh_host" = uploads.github.com ]; then
          explicit_seen=1
          explicit_invalid=1
        else
          api_rest=${ep#users/}
          api_owner=${api_rest%%/*}
          case "$api_owner" in
            '{user}'|':user') api_template=1 ;;
            '') ;;
            *) record_explicit_owner "$api_owner" ;;
          esac
        fi
        ;;
      *)
        if [ "$sub_gh_host" = uploads.github.com ]; then
          explicit_seen=1
          explicit_invalid=1
        fi
        ;;
    esac
  fi
elif [ "$first_cmd" = repo ] && [ -n "$third_pos" ]; then
  case "$third_pos" in
    *://*|*@*:*|[Gg][Ii][Tt][Hh][Uu][Bb].[Cc][Oo][Mm]:*|*.[Gg][Ii][Tt][Hh][Uu][Bb].[Cc][Oo][Mm]:*) ;;
    *)
      case "$second_pos" in
        list|ls)
          case "$third_pos" in
            */*) ;;
            *) record_explicit_owner "$third_pos" ;;
          esac
          ;;
        create|new|view|clone|fork|edit|delete|archive|unarchive|sync|set-default)
          if [ "${third_pos#*/}" != "$third_pos" ]; then
            classify_repo_item "$third_pos"
            case "$item_kind" in
              github) record_explicit_owner "$item_owner" ;;
              foreign) record_explicit_foreign ;;
              *) explicit_seen=1; explicit_invalid=1 ;;
            esac
          fi
          ;;
      esac
      ;;
  esac
fi

# Precedence: -R/--repo > GH_REPO > explicit target in argv > (repo-scoped only) cwd origin.
# Under strict=1, -R/GH_REPO never short-circuits past conflicting explicit argv targets.
if [ "$repo_seen" = 0 ] && [ -n "${GH_REPO:-}" ]; then
  record_repo_flag "$GH_REPO"
fi

owner=
if [ "$repo_seen" = 1 ]; then
  any_foreign=0
  any_github=0
  [ "$repo_foreign" = 1 ] && any_foreign=1
  [ -n "$repo_owner" ] || [ "$repo_conflict" = 1 ] || [ "$repo_invalid" = 1 ] && any_github=1
  if [ "$explicit_seen" = 1 ]; then
    [ "$explicit_foreign" = 1 ] && any_foreign=1
    [ -n "$explicit_owner" ] || [ "$explicit_conflict" = 1 ] || [ "$explicit_me" = 1 ] || [ "$explicit_api_ownerless" = 1 ] || [ "$explicit_invalid" = 1 ] && any_github=1
  fi

  if [ "$any_foreign" = 1 ] && [ "$any_github" = 1 ]; then
    load_default
    if [ "$strict" = 1 ]; then
      refuse "explicit targets mix GitHub and non-GitHub hosts; fix: run one command per host, or pass -R OWNER/REPO"
    fi
    if [ "$repo_foreign" = 1 ] || [ "$repo_invalid" = 1 ] || [ "$repo_conflict" = 1 ]; then
      exec_real_gh "$@"
    fi
  elif [ "$any_foreign" = 1 ]; then
    # Purely non-github.com target(s): never inject a github.com token.
    exec_real_gh "$@"
  fi

  if [ "$repo_invalid" = 1 ] || { [ "$explicit_seen" = 1 ] && [ "$explicit_invalid" = 1 ]; }; then
    load_default
    if [ "$strict" = 1 ]; then
      refuse "target names an invalid GitHub owner; fix: check the owner name or pass -R OWNER/REPO"
    fi
    if [ "$repo_invalid" = 1 ]; then
      exec_real_gh "$@"
    fi
  fi

  if [ "$repo_conflict" = 1 ] \
     || { [ "$explicit_seen" = 1 ] && { [ "$explicit_conflict" = 1 ] \
          || [ "$explicit_me" = 1 ] \
          || [ "$explicit_api_ownerless" = 1 ] \
          || { [ -n "$repo_owner" ] && [ -n "$explicit_owner" ] && [ "$(lower "$repo_owner")" != "$(lower "$explicit_owner")" ]; }; }; }; then
    load_default
    if [ "$strict" = 1 ]; then
      refuse "explicit targets name more than one GitHub owner; fix: run one command per owner, or pass -R OWNER/REPO"
    fi
    if [ "$repo_conflict" = 1 ]; then
      exec_real_gh "$@"
    fi
  fi

  if [ "$sub_gh_host" = uploads.github.com ] && [ -z "$explicit_owner" ]; then
    refuse "unsupported GitHub host in GH_HOST/--hostname; fix: use github.com or unset GH_HOST/--hostname"
  fi
  [ -n "$repo_owner" ] || exec_real_gh "$@"
  owner=$repo_owner
elif [ "$explicit_seen" = 1 ]; then
  if [ "$explicit_foreign" = 1 ]; then
    if [ -n "$explicit_owner" ] || [ "$explicit_conflict" = 1 ] || [ "$explicit_me" = 1 ] || [ "$explicit_api_ownerless" = 1 ] || [ "$explicit_invalid" = 1 ]; then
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
  if [ "$explicit_conflict" = 1 ] || { { [ "$explicit_me" = 1 ] || [ "$explicit_api_ownerless" = 1 ]; } && [ -n "$explicit_owner" ]; }; then
    load_default
    [ "$strict" = 1 ] || exec_real_gh "$@"
    refuse "explicit targets name more than one GitHub owner; fix: run one command per owner, or pass -R OWNER/REPO"
  fi
  if [ "$explicit_me" = 1 ] || [ "$explicit_api_ownerless" = 1 ]; then
    if [ -n "$sub_gh_host" ]; then
      refuse "unsupported GitHub host in GH_HOST/--hostname; fix: use github.com or unset GH_HOST/--hostname"
    fi
    use_default "$@"
  fi
  [ -n "$explicit_owner" ] || exec_real_gh "$@"
  owner=$explicit_owner
else
  if [ -n "$sub_gh_host" ]; then
    refuse "unsupported GitHub host in GH_HOST/--hostname; fix: use github.com or unset GH_HOST/--hostname"
  fi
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
  # another host's business for repo-scoped commands, except `gh api` which
  # defaults to api.github.com regardless of cwd origin.
  origin_url=$(git remote get-url origin 2>/dev/null) || use_default "$@"
  classify_url "$origin_url"
  case "$url_kind" in
    github) owner=$url_owner ;;
    foreign)
      if [ "$first_cmd" = api ]; then
        if [ "$api_template" = 1 ]; then
          load_default
          [ "$strict" = 1 ] || exec_real_gh "$@"
          refuse "gh api template endpoint cannot resolve GitHub owner from non-GitHub origin; fix: pass an explicit owner or -R OWNER/REPO"
        fi
        use_default "$@"
      fi
      exec_real_gh "$@"
      ;;
    *)
      if [ "$first_cmd" = api ] && [ "$api_template" = 0 ]; then
        use_default "$@"
      fi
      load_default
      [ "$strict" = 1 ] || exec_real_gh "$@"
      refuse "origin remote names an invalid GitHub repository URL; fix: check git remote get-url origin or pass -R OWNER/REPO"
      ;;
  esac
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
