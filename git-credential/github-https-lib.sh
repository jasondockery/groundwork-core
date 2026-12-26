# shellcheck shell=bash
# Target: bash 3.2+. Shared by setup-github-https.sh and check-github-https.sh;
# source it, do not run it.

q() { printf '%q' "$1"; }
lower() { printf '%s' "$1" | tr '[:upper:]' '[:lower:]'; }
# git outside any repository, so a repository's own config never counts.
nrepo() { (cd / && env -u GIT_DIR -u GIT_WORK_TREE git "$@"); }
# The Groundwork-owned file setup regenerates and the global config includes.
owned_file() { printf '%s\n' "${XDG_CONFIG_HOME:-$HOME/.config}/groundwork/github-https.gitconfig"; }

# safe_user VALUE: succeeds iff VALUE matches ^[A-Za-z0-9-]+$ (ASCII).
safe_user() {
  local LC_ALL=C
  case "$1" in ''|*[!A-Za-z0-9-]*) return 1 ;; *) return 0 ;; esac
}

# included FILE: does the global config (with includes) read FILE?
included() {
  local o
  while IFS= read -r o; do
    o=${o#file:}
    [ -n "$o" ] && [ "$o" -ef "$1" ] && return 0
  done <<EOF
$(nrepo config --global --includes --show-origin --list 2>/dev/null | cut -f1 | sort -u)
EOF
  return 1
}

# shadowed_after_include FILE: prints "<origin> (<key>)" and returns 0 if any
# later github.com credential entry appears after FILE in the global config
# (with includes); returns 1 otherwise.
shadowed_after_include() {
  local line origin rest key lkey seen=0 hit=
  while IFS= read -r line; do
    case "$line" in file:*) ;; *) continue ;; esac
    origin=${line%%$'\t'*}
    origin=${origin#file:}
    rest=${line#*$'\t'}
    key=${rest%%=*}
    if [ -n "$origin" ] && [ "$origin" -ef "$1" ]; then
      seen=1
      hit=
    elif [ "$seen" = 1 ]; then
      lkey=$(lower "$key")
      case "$lkey" in
        credential.https://github.com.*|credential.https://github.com:443.*|credential.github.com.*)
          [ -n "$hit" ] || hit="$origin ($key)"
          ;;
      esac
    fi
  done <<EOF
$(nrepo config --global --includes --show-origin --list 2>/dev/null || true)
EOF
  [ -n "$hit" ] || return 1
  printf '%s\n' "$hit"
}

# github_https_path URL: prints "<owner>/<repo...>" for an HTTPS github.com URL
# (with optional user@ and :443), else returns 1.
github_https_path() {
  local u=$1 proto host rest
  case "$u" in *://*) ;; *) return 1 ;; esac
  proto=$(lower "${u%%://*}")
  [ "$proto" = https ] || return 1
  rest=${u#*://}
  case "$rest" in */*) ;; *) return 1 ;; esac
  host=${rest%%/*}
  rest=${rest#*/}
  host=${host##*@}
  host=$(lower "$host")
  host=${host%:443}
  [ "$host" = github.com ] || return 1
  case "$rest" in
    */*)
      [ -n "${rest%%/*}" ] && [ -n "${rest#*/}" ] || return 1
      printf '%s\n' "$rest"
      return 0
      ;;
    *) return 1 ;;
  esac
}

# github_remote_path URL: prints "<owner>/<repo...>" for a github.com remote
# URL in HTTPS (optional user@, optional :443), SSH URL (ssh:// or git+ssh://,
# optional user@, optional :port), git://, or SCP-like SSH ([user@]github.com:
# owner/repo) form; returns 1 otherwise.
github_remote_path() {
  local LC_ALL=C u=$1 proto host rest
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
      [ -n "${rest%%/*}" ] && [ -n "${rest#*/}" ] || return 1
      printf '%s\n' "$rest"
      return 0
      ;;
    *) return 1 ;;
  esac
}

# _probe_filter EXPECTED_ACCOUNT NONCE: reads `git credential fill` stdout,
# checks the exact (username, nonce) pair without storing any real password,
# and emits one __probe:* status line. Kept out of $(...) for bash 3.2.
_probe_filter() {
  local expected=$1 nonce=$2 line u="" u_seen=0 p_ok=0
  while IFS= read -r line; do
    case "$line" in
      username=*)
        u_seen=1
        if safe_user "${line#username=}"; then u=${line#username=}; else u=; fi
        ;;
      "password=$nonce")
        p_ok=1
        ;;
    esac
  done
  if [ "$u_seen" = 1 ] && [ "$u" = "$expected" ] && [ "$p_ok" = 1 ]; then
    echo "__probe:ok"
  elif [ "$u_seen" = 1 ] && [ "$u" = "$expected" ]; then
    printf '__probe:fallback %s\n' "$u"
  elif [ "$u_seen" = 1 ] && [ -n "$u" ]; then
    printf '__probe:user %s\n' "$u"
  elif [ "$u_seen" = 1 ]; then
    echo "__probe:redacted"
  fi
}

# probe DIR PATH EXPECTED_ACCOUNT: asks git itself which helper and account it
# uses for PATH on https://github.com, from DIR (or outside any repository when
# DIR is empty), using a per-call nonce via GROUNDWORK_CREDENTIAL_PROBE so the
# owner helper answers without calling gh and a fallback helper cannot pass.
# Prints "ok", "fallback <name>", "user <name>", "redacted", "quit" or "none".
# Only usernames matching ^[A-Za-z0-9-]+$ are ever returned; any real password
# from a fallback helper is never stored or printed. `git credential fill` only
# asks the helpers; it stores nothing (approve and reject are never called).
probe() {
  local dir=$1 path=$2 expected=$3 nonce out
  nonce=$(od -An -tx1 -N16 /dev/urandom | tr -d ' \n\t')
  [ -n "$nonce" ] || { echo none; return 0; }
  out=$( {
    printf 'protocol=https\nhost=github.com\npath=%s\n\n' "$path" \
      | (cd "${dir:-/}" && env -u GIT_DIR -u GIT_WORK_TREE \
           GIT_TERMINAL_PROMPT=0 GIT_ASKPASS=true GCM_INTERACTIVE=never \
           GROUNDWORK_CREDENTIAL_PROBE="$nonce" \
           git credential fill 2>&3) \
      | _probe_filter "$expected" "$nonce"
  } 3>&1 )
  case $'\n'"$out"$'\n' in
    *$'\n__probe:ok\n'*) echo ok ;;
    *$'\n__probe:fallback '*) printf '%s\n' "$out" | sed -n 's/^__probe:fallback /fallback /p' | sed -n 1p ;;
    *$'\n__probe:user '*) printf '%s\n' "$out" | sed -n 's/^__probe:user /user /p' | sed -n 1p ;;
    *$'\n__probe:redacted\n'*) echo redacted ;;
    *"told us to quit"*) echo quit ;;
    *) echo none ;;
  esac
}
