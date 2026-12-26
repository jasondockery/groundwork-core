#!/usr/bin/env bash
# Target: bash 3.2+ (stock macOS). Read-only doctor check for GitHub over
# HTTPS with per-owner gh accounts. See README.md.
#
#   check-github-https.sh [--root DIR]... [REPO]...
#
# It asks git instead of modelling it. Prerequisites: the owned file is
# included from the global config, no later github.com credential block
# shadows it, the helper it names is executable, and every mapped account is
# logged in to gh. Routing: outside any repository, every mapped owner is
# probed via `git credential fill` in nonce-probe mode (see probe in the lib).
# Inside each repository given or found up to three levels under each --root,
# the doctor inspects the repository's GitHub remote URLs (HTTPS and SSH) and
# probes only the mapped account for each GitHub owner that repository actually
# points to; repositories with no GitHub remote or only unmapped GitHub owners
# are skipped with an informational ok: line. Prints ok:, FAIL: and fix: lines;
# exits 1 when anything fails. Writes nothing and prints no token.
set -u

here=$(cd "$(dirname "$0")" && pwd -P)
# shellcheck source-path=SCRIPTDIR source=github-https-lib.sh
. "$here/github-https-lib.sh"
usage() { echo "usage: ${0##*/} [--root DIR]... [REPO]..." >&2; exit 64; }
file=$(owned_file)
repos=()
while [ $# -gt 0 ]; do
  case "$1" in
    --root) [ $# -ge 2 ] || usage; while IFS= read -r g; do [ -z "$g" ] || repos+=("${g%/.git}"); done <<EOF
$(find "$2" -maxdepth 3 -name .git -prune -print 2>/dev/null)
EOF
      shift 2 ;;
    -*) usage ;;
    *) repos+=("$1"); shift ;;
  esac
done

rc=0
ok() { printf 'ok: %s\n' "$1"; }
fail() { printf 'FAIL: %s\n  fix: %s\n' "$1" "$2"; rc=1; }

# Owner map and helper as setup wrote them; the setup command that rewrites them.
mapped=$(git config --file "$file" --get-regexp '^ghaccount\.' 2>/dev/null || true)
helper=$(git config --file "$file" --get-all credential.https://github.com.helper 2>/dev/null | sed -n 2p)
setup_cmd=$(q "$here/setup-github-https.sh")
case "$helper" in ''|*/groundwork/git-credential/owner-credential-helper.sh) ;; *) setup_cmd="$setup_cmd --helper $(q "$helper")" ;; esac
while read -r k v; do [ -z "$k" ] || setup_cmd="$setup_cmd --map ${k#ghaccount.}=$v"; done <<EOF
$mapped
EOF

if included "$file"; then
  ok "$file is included"
  if shadow=$(shadowed_after_include "$file"); then
    fail "a later github.com credential block in $shadow shadows $file" \
      "move [include] for $(q "$file") after that block, or remove the later github.com credential block"
  else
    ok "no later github.com credential block shadows $file"
  fi
else
  fail "$file is not included from the global git config" "$setup_cmd"
fi
if [ -n "$helper" ] && [ -x "$helper" ]; then ok "owner helper $helper"; else fail "owner helper is missing or not executable: ${helper:-none in $file}" "$setup_cmd"; fi

accounts=
gh=$("$here/owner-credential-helper.sh" gh-path 2>/dev/null) || gh=
# Only account names are taken from the status text; it is never printed.
[ -z "$gh" ] || accounts=$(GH_PROMPT_DISABLED=1 "$gh" auth status --hostname github.com </dev/null 2>&1 \
  | sed -nE 's/.*Logged in to github\.com account ([A-Za-z0-9-]+).*/\1/p')
while read -r k v; do
  [ -n "$k" ] || continue
  case $'\n'"$accounts"$'\n' in
    *$'\n'"$v"$'\n'*) ok "$v is logged in to gh" ;;
    *) fail "${k#ghaccount.} maps to $v, which is not logged in to gh" "gh auth login --hostname github.com --git-protocol https   # sign in as $v" ;;
  esac
done <<EOF
$mapped
EOF

# probe_one DIR OWNER ACCOUNT PATH WHERE: run one nonce probe and report ok/FAIL.
probe_one() {
  local dir=$1 owner=$2 account=$3 path=$4 where=$5 got
  got=$(probe "$dir" "$path" "$account")
  if [ "$got" = ok ]; then
    ok "$owner uses $account ($where)"
  elif [ "$got" = quit ]; then
    fail "$owner: the owner helper stopped git ($where)" "git -C $(q "${dir:-/}") config --global --includes --get ghaccount.$owner   # check config error"
  elif [ "${got#fallback }" != "$got" ]; then
    fail "$owner: git credential fill returned username ${got#fallback } without the owner helper's probe nonce ($where)" \
      "git -C $(q "${dir:-/}") config --show-origin --get-regexp '^(credential|ghaccount)\.'   # find what shadows $(q "$file")"
  else
    case "$got" in
      none) got="no username" ;;
      redacted) got="a non-account username (redacted)" ;;
      *) got="username ${got#user }" ;;
    esac
    fail "$owner: git credential fill returns $got instead of $account ($where)" \
      "git -C $(q "${dir:-/}") config --show-origin --get-regexp '^(credential|ghaccount)\.'   # find what overrides $(q "$file")"
  fi
}

# lookup_mapped OWNER: prints "<mapped-owner> <account>" if OWNER (compared
# case-insensitively) appears in $mapped, else returns 1.
lookup_mapped() {
  local want k v o
  want=$(lower "$1")
  while read -r k v; do
    [ -n "$k" ] || continue
    o=${k#ghaccount.}
    if [ "$(lower "$o")" = "$want" ]; then
      printf '%s %s\n' "$o" "$v"
      return 0
    fi
  done <<EOF
$mapped
EOF
  return 1
}

# check_routing DIR: outside any repository (DIR empty), probes every mapped
# owner. Inside a repository, inspects its GitHub remotes (HTTPS and SSH) and
# probes only the mapped account(s) for the GitHub owner(s) that repo uses;
# unmapped owners and repos without GitHub remotes are reported as skipped.
check_routing() {
  local dir=$1 k v owner where=${1:-outside any repository}
  local line rurl rp rp_owner_raw rp_owner seen_paths seen_unmapped found_gh match m_owner m_account safe_owner
  if [ -z "$dir" ]; then
    while read -r k v; do
      [ -n "$k" ] || continue
      owner=${k#ghaccount.}
      probe_one "" "$owner" "$v" "$owner/groundwork-doctor-probe.git" "$where"
    done <<EOF
$mapped
EOF
    return 0
  fi

  found_gh=0
  seen_paths=$'\n'
  seen_unmapped=$'\n'
  while IFS= read -r line; do
    [ -n "$line" ] || continue
    rurl=${line#* }
    rp=$(github_remote_path "$rurl") || continue
    found_gh=1
    case "$seen_paths" in
      *$'\n'"$rp"$'\n'*) continue ;;
    esac
    seen_paths="${seen_paths}${rp}"$'\n'
    rp_owner_raw=${rp%%/*}
    rp_owner=$(lower "$rp_owner_raw")
    if match=$(lookup_mapped "$rp_owner"); then
      m_owner=${match%% *}
      m_account=${match#* }
      probe_one "$dir" "$m_owner" "$m_account" "$rp" "$where"
    else
      case "$seen_unmapped" in
        *$'\n'"$rp_owner"$'\n'*) continue ;;
      esac
      seen_unmapped="${seen_unmapped}${rp_owner}"$'\n'
      if safe_user "$rp_owner_raw"; then safe_owner=$rp_owner_raw; else safe_owner="(redacted)"; fi
      ok "unmapped GitHub owner $safe_owner (skipped) ($where)"
    fi
  done <<EOF
$(git -C "$dir" config --get-regexp '^remote\..*\.url$' 2>/dev/null || true)
EOF
  if [ "$found_gh" = 0 ]; then
    ok "no GitHub remote (skipped) ($where)"
  fi
}
check_routing ""
for r in ${repos[@]+"${repos[@]}"}; do
  if git -C "$r" rev-parse --git-dir >/dev/null 2>&1; then check_routing "$r"
  else fail "not a git repository: $r" "pass a repository path, or use --root DIR"
  fi
done

exit $rc
