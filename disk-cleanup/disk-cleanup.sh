#!/usr/bin/env bash
# Shared disk cleanup for Groundwork environments. Contract: docs/disk-cleanup.md.
# Target: bash 3.2+ (stock macOS /bin/bash) and GNU or BSD userland.
# shellcheck source-path=SCRIPTDIR
set -euo pipefail

usage() {
  cat <<'EOF'
Shared disk cleanup for Groundwork environments. An environment repo calls this
from update-all with its own steps file. It installs nothing.

Usage:
  disk-cleanup.sh run --steps FILE              clean, ask, then report
  disk-cleanup.sh run --steps FILE --dry-run    show what would be cleared; change nothing
  disk-cleanup.sh run --steps FILE --report-only
                                                print only the disk report
  disk-cleanup.sh never-touch                   print the never-touch list
  disk-cleanup.sh check-path PATH...            exit 1 when a path is on the list
  disk-cleanup.sh check-command [--steps FILE] -- ARG...
                                                exit 1 when a command would be refused
  disk-cleanup.sh test-lanes                    list running test processes; exit 0
                                                when any run, 10 when none, and any
                                                other status means a test run cannot
                                                be ruled out
  disk-cleanup.sh test-lanes --classify         read command lines on stdin and print
                                                the matching label or - for each
  disk-cleanup.sh -h|--help                     show this help

Levels:
  Automatic   runs without asking; removes only what its tool can rebuild.
  Ask first   shows sizes, defaults to no, and needs a terminal.
  Report      only reads: free space, biggest folders, extra paths.

Docker and tool-cache steps are skipped, and say why, while test processes run.
Docker is never started, and a remote endpoint or builder is refused.

Exit status: 0 finished, 1 a step failed or was refused, 64 bad usage,
125 a stopped process could not be confirmed gone, 129/130/143 interrupted.
EOF
}

die_usage() {
  echo "disk-cleanup: $1" >&2
  echo "Run 'disk-cleanup.sh --help' for usage." >&2
  exit 64
}

dc_mode="act"
dc_steps_file=""

parse_run_args() {
  local report_only=0 dry_run=0
  while (($#)); do
    case "$1" in
      --steps)
        [[ "$#" -ge 2 && "$2" != -* ]] || die_usage "--steps needs a file."
        dc_steps_file="$2"
        shift
        ;;
      --dry-run) dry_run=1 ;;
      --report-only) report_only=1 ;;
      -h | --help)
        usage
        exit 0
        ;;
      -*) die_usage "unknown option: $1" ;;
      *) die_usage "unexpected argument: $1" ;;
    esac
    shift
  done
  [[ -n "$dc_steps_file" ]] || die_usage "run needs --steps FILE."
  if [[ "$dry_run" -eq 1 && "$report_only" -eq 1 ]]; then
    die_usage "--dry-run and --report-only cannot be combined."
  fi
  [[ "$dry_run" -eq 0 ]] || dc_mode="dry-run"
  [[ "$report_only" -eq 0 ]] || dc_mode="report-only"
}

# ---- Policy --------------------------------------------------------------------

dc_override() { # policy-name env-name min max
  local name="$1" env_name="$2" min="$3" max="$4" value
  value="${!env_name:-}"
  [[ -n "$value" ]] || return 0
  if [[ ! "$value" =~ ^[0-9]{1,9}$ ]] || ((10#$value < min || 10#$value > max)); then
    die_usage "$env_name must be a whole number from $min through $max."
  fi
  printf -v "$name" '%s' "$((10#$value))"
}

dc_load_policy() {
  # shellcheck source=policy.env
  . "$dc_root/policy.env"
  dc_override DC_LOW_FREE_PERCENT GROUNDWORK_DISK_LOW_FREE_PERCENT 1 99
  dc_override DC_NPM_CACHE_CLEAN_MIB GROUNDWORK_DISK_NPM_CLEAN_MIB 1 1048576
  dc_override DC_STEP_DEADLINE_SECONDS GROUNDWORK_DISK_STEP_DEADLINE_SECONDS 1 3600
  dc_override DC_OBSERVE_DEADLINE_SECONDS GROUNDWORK_DISK_OBSERVE_DEADLINE_SECONDS 1 600
  dc_override DC_REPORT_DEADLINE_SECONDS GROUNDWORK_DISK_REPORT_DEADLINE_SECONDS 1 1800
  dc_override DC_SCAN_JOBS GROUNDWORK_DISK_SCAN_JOBS 1 16
  dc_override DC_PROMPT_DEADLINE_SECONDS GROUNDWORK_DISK_PROMPT_DEADLINE_SECONDS 1 3600
  dc_override DC_HEARTBEAT_SECONDS GROUNDWORK_DISK_HEARTBEAT_SECONDS 1 3600
  dc_override DC_T3_SCRATCH_MAX_AGE_DAYS GROUNDWORK_T3_SCRATCH_MAX_AGE_DAYS 1 3650
}

# ---- Never-touch list ----------------------------------------------------------

dc_expand_home() { # path; sets dc_expanded
  # shellcheck disable=SC2088 # A literal tilde is what these patterns match.
  case "$1" in
    "~") dc_expanded="$HOME" ;;
    "~/"*) dc_expanded="$HOME/${1#\~/}" ;;
    /*) dc_expanded="$1" ;;
    # Cleanup commands run from HOME, so a relative path means one under HOME.
    *) dc_expanded="$HOME/$1" ;;
  esac
}

dc_normalize_slashes() { # path; sets dc_normalized
  local path="$1"
  while [[ "$path" == *//* ]]; do path="${path//\/\///}"; done
  while [[ "$path" != "/" && "$path" == */ ]]; do path="${path%/}"; done
  dc_normalized="$path"
}

# Sets dc_canonical to the path with every symlink resolved, keeping the part
# that does not exist yet as written. Returns 1 when it cannot be resolved.
dc_canonicalize() {
  local path remainder="" parent name link hops=0
  dc_expand_home "$1"
  dc_normalize_slashes "$dc_expanded"
  path="$dc_normalized"
  while :; do
    while [[ -L "$path" ]]; do
      hops=$((hops + 1))
      [[ "$hops" -le 32 ]] || return 1
      link="$(readlink -- "$path")" || return 1
      case "$link" in
        /*) path="$link" ;;
        *) path="${path%/*}/$link" ;;
      esac
      dc_normalize_slashes "$path"
      path="$dc_normalized"
    done
    [[ -e "$path" || "$path" == "/" ]] && break
    name="${path##*/}"
    parent="${path%/*}"
    [[ -n "$parent" ]] || parent="/"
    remainder="/$name$remainder"
    [[ "$parent" != "$path" ]] || return 1
    path="$parent"
  done
  case "$remainder/" in
    */../* | */./*) return 1 ;;
  esac
  # A last name of . or .. is not a name to keep: it means another folder entirely.
  if [[ -d "$path" && ("${path##*/}" == . || "${path##*/}" == ..) ]]; then
    path="$(cd -P -- "$path" 2>/dev/null && pwd -P)" || return 1
  elif [[ "$path" != "/" ]]; then
    # Resolve the parent without entering the path itself, because macOS can ask for
    # permission when a process enters another app's folder.
    parent="${path%/*}"
    [[ -n "$parent" ]] || parent="/"
    name="${path##*/}"
    parent="$(cd -P -- "$parent" 2>/dev/null && pwd -P)" || return 1
    path="${parent%/}/$name"
  fi
  if [[ "$path" == "/" ]]; then
    dc_canonical="${remainder:-/}"
  else
    dc_canonical="$path$remainder"
  fi
}

# An unreadable or empty list protects nothing, so it must stop everything.
dc_never_touch_readable() {
  awk -F '\t' '!/^#/ && $1 != "" { found = 1 } END { exit !found }' "$dc_root/never-touch.tsv" 2>/dev/null
}

# Returns 0 and sets DC_PROTECT_REASON when the path must not be touched.
# When skip_pnpm=1, pnpm-store rules are skipped so pnpm-store can verify its
# own store path against every other never-touch rule.
dc_path_protected_check() { # path skip_pnpm
  local skip_pnpm="$2" entry why canonical home_canonical dir entry_path
  DC_PROTECT_REASON=""
  if ! dc_canonicalize "$1"; then
    DC_PROTECT_REASON="it could not be resolved safely"
    return 0
  fi
  canonical="$dc_canonical"
  if ! dc_canonicalize "$HOME"; then
    DC_PROTECT_REASON="the home folder could not be resolved safely"
    return 0
  fi
  home_canonical="$dc_canonical"
  if [[ "$canonical" == "/" || "$canonical" == "$home_canonical" ]]; then
    DC_PROTECT_REASON="it is the whole disk or home folder"
    return 0
  fi
  # On a case-insensitive volume, the home folder or a parent spelled with different
  # capitals is still the same directory.
  if [[ -e "$home_canonical" && -e "$canonical" ]]; then
    dir="$home_canonical"
    while [[ -n "$dir" && "$dir" != "/" ]]; do
      if [[ "$dir" -ef "$canonical" ]]; then
        DC_PROTECT_REASON="it is the whole disk or home folder"
        return 0
      fi
      dir="${dir%/*}"
    done
  fi
  if ! dc_never_touch_readable; then
    DC_PROTECT_REASON="the never-touch list could not be read"
    return 0
  fi
  while IFS=$'\t' read -r entry why; do
    case "$entry" in "" | \#*) continue ;; esac
    if ! dc_canonicalize "$entry"; then
      DC_PROTECT_REASON="$entry is on the never-touch list and could not be resolved safely"
      return 0
    fi
    entry_path="$dc_canonical"
    case "$canonical/" in
      "$entry_path/"*)
        DC_PROTECT_REASON="$entry is on the never-touch list ($why)"
        return 0
        ;;
    esac
    case "$entry_path/" in
      "$canonical/"*)
        DC_PROTECT_REASON="it contains $entry, which is on the never-touch list ($why)"
        return 0
        ;;
    esac
    # A Mac's default volume ignores case, so ~/.SSH is ~/.ssh under another spelling.
    # Comparing the files themselves catches that wherever the volume does it.
    if [[ -e "$entry_path" ]]; then
      dir="$canonical"
      while [[ -n "$dir" && "$dir" != "/" && "$dir" != "$home_canonical" ]]; do
        if [[ "$dir" -ef "$entry_path" ]]; then
          DC_PROTECT_REASON="$entry is on the never-touch list ($why)"
          return 0
        fi
        dir="${dir%/*}"
      done
      dir="$entry_path"
      while [[ -n "$dir" && "$dir" != "/" ]]; do
        if [[ "$dir" -ef "$canonical" ]]; then
          DC_PROTECT_REASON="it contains $entry, which is on the never-touch list ($why)"
          return 0
        fi
        dir="${dir%/*}"
      done
    fi
  done <"$dc_root/never-touch.tsv"
  shopt -s nocasematch
  case "$canonical/" in
    */.git/*)
      shopt -u nocasematch
      DC_PROTECT_REASON="it is inside a .git directory"
      return 0
      ;;
    */pnpm/store/* | */.pnpm-store/*)
      if [[ "$skip_pnpm" -eq 0 ]]; then
        shopt -u nocasematch
        DC_PROTECT_REASON="it is in a pnpm store, which only pnpm store prune may change"
        return 0
      fi
      ;;
    */docker/volumes/*)
      shopt -u nocasematch
      DC_PROTECT_REASON="it is Docker volume data"
      return 0
      ;;
  esac
  shopt -u nocasematch
  if [[ "$skip_pnpm" -eq 0 && -n "${dc_pnpm_store:-}" ]]; then
    case "$canonical/" in
      "$dc_pnpm_store/"*)
        DC_PROTECT_REASON="it is in the pnpm store, which only pnpm store prune may change"
        return 0
        ;;
    esac
    case "$dc_pnpm_store/" in
      "$canonical/"*)
        DC_PROTECT_REASON="it contains the pnpm store, which only pnpm store prune may change"
        return 0
        ;;
    esac
  fi
  # Any folder holding .git is a checkout. A dotfiles repo at HOME itself does
  # not make everything under HOME a checkout, so the walk stops there. A store
  # generation is a v<major> folder holding files/, wherever it was configured.
  dir="$canonical"
  while [[ "$dir" != "/" && "$dir" != "$home_canonical" && -n "$dir" ]]; do
    if [[ -e "$home_canonical" && "$dir" -ef "$home_canonical" ]]; then
      break
    fi
    if [[ -e "$dir/.git" ]]; then
      DC_PROTECT_REASON="it is inside the repo checkout at $dir"
      return 0
    fi
    if [[ "$skip_pnpm" -eq 0 && "${dir##*/}" =~ ^v[0-9]+$ && -d "$dir/files" ]]; then
      DC_PROTECT_REASON="it is in a pnpm store, which only pnpm store prune may change"
      return 0
    fi
    dir="${dir%/*}"
  done
  return 1
}

dc_path_protected() {
  dc_path_protected_check "$1" 0
}

dc_pnpm_store_path_protected() {
  dc_path_protected_check "$1" 1
}

# A wrapper or interpreter could run anything, and a file remover takes any path, so
# what they would touch cannot be checked. These can never be cleanup commands, even
# if a steps file names one. Cleanup goes through the tool that owns the cache.
dc_tool_can_run_anything() { # tool
  case "$1" in
    *sh | *sh[0-9]* | env | eval | exec | xargs | nohup | nice | ionice | renice | timeout | gtimeout | command | builtin | \
      busybox | toybox | stdbuf | setsid | doas | su | sudo | chroot | script | parallel | watch | find | git | make | \
      npx | pnpx | bunx | bun | deno | osascript | open | python* | pypy* | perl* | ruby* | node* | php* | lua* | \
      tclsh* | awk | gawk | mawk | nawk | sed | gsed | rm | rmdir | unlink | mv | cp | ln | dd | tee | install | shred | \
      truncate | rsync | tar | chmod | chown)
      return 0
      ;;
  esac
  return 1
}

# Everything a command must satisfy, whoever names it. Sets DC_REFUSE_REASON.
dc_command_shape_safe() {
  local start=0 tool arg
  local -a argv
  argv=("$@")
  DC_REFUSE_REASON=""
  if [[ "${#argv[@]}" -eq 0 ]]; then
    DC_REFUSE_REASON="the command is empty"
    return 1
  fi
  for arg in "${argv[@]}"; do
    case "$arg" in
      *$'\n'* | *$'\037'*)
        DC_REFUSE_REASON="an argument holds a newline or a unit separator"
        return 1
        ;;
    esac
  done
  if [[ "${argv[0]}" == sudo ]]; then
    if [[ "${argv[1]:-}" != -n || "${#argv[@]}" -lt 3 || "${argv[2]}" == -* ]]; then
      DC_REFUSE_REASON="a cleanup step may only use sudo -n COMMAND, so it never asks for a password"
      return 1
    fi
    start=2
  fi
  tool="${argv[$start]}"
  case "$tool" in
    */*)
      DC_REFUSE_REASON="a cleanup tool is named without a path: $tool"
      return 1
      ;;
  esac
  if dc_tool_can_run_anything "$tool"; then
    DC_REFUSE_REASON="$tool could run anything or remove any path, so the never-touch list could not be checked"
    return 1
  fi
  for arg in "${argv[@]}"; do
    case "$arg" in
      *volume*)
        DC_REFUSE_REASON="Docker volumes are on the never-touch list"
        return 1
        ;;
    esac
  done
  case "$tool" in
    docker-compose | podman | podman-compose | nerdctl | colima | limactl | lima | crictl | ctr | container)
      DC_REFUSE_REASON="$tool can delete container volumes or the VM that holds them, and no form of it is reviewed here"
      return 1
      ;;
    docker)
      for arg in "${argv[@]}"; do
        case "$arg" in
          -v)
            DC_REFUSE_REASON="Docker volumes are on the never-touch list"
            return 1
            ;;
        esac
      done
      case "${argv[$((start + 1))]:-} ${argv[$((start + 2))]:-}" in
        "builder prune" | "image prune") ;;
        *)
          DC_REFUSE_REASON="the only Docker cleanup commands allowed are builder prune and image prune"
          return 1
          ;;
      esac
      ;;
    mise)
      if [[ "$start" -ne 0 || "${#argv[@]}" -ne 3 || "${argv[1]}" != cache || "${argv[2]}" != clear ]]; then
        DC_REFUSE_REASON="mise can run arbitrary commands or remove runtimes; only mise cache clear is allowed"
        return 1
      fi
      ;;
    pnpm)
      if [[ "$start" -ne 0 || "${#argv[@]}" -ne 3 || "${argv[1]}" != store || "${argv[2]}" != prune ]]; then
        DC_REFUSE_REASON="pnpm stores are on the never-touch list; only pnpm store prune is allowed"
        return 1
      fi
      ;;
  esac
  return 0
}

dc_exact_commands=""
dc_prefix_commands=""

dc_join_argv() { # sets dc_joined; dc_command_shape_safe keeps the separator out of arguments
  local IFS=$'\037'
  dc_joined="$*"
}

# A word in a declaration that names a path has to pass the never-touch check. Other
# words are subcommands, flags, and values such as until=168h or the cluster -Sc, and
# a person reviews them where the steps file names them.
dc_declared_word_safe() { # word
  local value="$1"
  case "$value" in
    *=*) value="${value#*=}" ;;
    --*) return 0 ;;
    -?*) value="${value:2}" ;;
    -*) return 0 ;;
  esac
  case "$value" in
    */* | "~"* | .*) ;;
    *) return 0 ;;
  esac
  if dc_path_protected "$value"; then
    DC_REFUSE_REASON="$value: $DC_PROTECT_REASON"
    return 1
  fi
}

dc_declare_command() { # exact|prefix argv...
  local kind="$1" word
  shift
  if ! dc_command_shape_safe "$@"; then
    dc_invalid_steps "$(dc_quote_argv "$@") cannot be a cleanup command: $DC_REFUSE_REASON."
  fi
  for word in "$@"; do
    if ! dc_declared_word_safe "$word"; then
      dc_invalid_steps "$(dc_quote_argv "$@") cannot be a cleanup command: $DC_REFUSE_REASON."
    fi
  done
  dc_join_argv "$@"
  if [[ "$kind" == exact ]]; then
    dc_exact_commands="$dc_exact_commands$dc_joined"$'\n'
  else
    dc_prefix_commands="$dc_prefix_commands$dc_joined"$'\n'
  fi
}

# Fail closed: a command runs only when the helper or a steps file names it exactly,
# so the whole list stays visible in review.
dc_allow_command() { # argv...
  dc_declare_command exact "$@"
}

# The same, where later arguments vary. Every later argument is checked when it runs.
dc_allow_command_prefix() { # argv...
  dc_declare_command prefix "$@"
}

# Cleanup runs from HOME, so even one relative word can name ~/.ssh or ~/code, and a
# short option takes the rest of its word as its value, so -c.ssh does too.
dc_operand_safe() { # argument
  local value="$1"
  case "$value" in
    *=*) value="${value#*=}" ;;
    --*) return 0 ;;
    -?*) value="${value:2}" ;;
    -*) return 0 ;;
  esac
  [[ -n "$value" ]] || return 0
  if dc_path_protected "$value"; then
    DC_REFUSE_REASON="$value: $DC_PROTECT_REASON"
    return 1
  fi
}

# Returns 0 when argv is an exact form, or a prefix form whose later arguments all pass
# the never-touch check. Otherwise sets DC_REFUSE_REASON.
dc_command_declared() {
  local line prefix_words=0 index
  local -a argv
  argv=("$@")
  dc_join_argv "$@"
  case $'\n'"$dc_exact_commands" in
    *$'\n'"$dc_joined"$'\n'*) return 0 ;;
  esac
  while IFS= read -r line; do
    [[ -n "$line" ]] || continue
    case "$dc_joined"$'\037' in
      "$line"$'\037'*)
        prefix_words="$(printf '%s' "$line" | LC_ALL=C tr -cd '\037' | wc -c | tr -d ' ')"
        prefix_words=$((prefix_words + 1))
        for ((index = prefix_words; index < ${#argv[@]}; index++)); do
          dc_operand_safe "${argv[$index]}" || return 1
        done
        return 0
        ;;
    esac
  done <<<"$dc_prefix_commands"
  DC_REFUSE_REASON="the helper and the steps file do not name this exact command"
  return 1
}

# Returns 0 when a cleanup command may run; otherwise sets DC_REFUSE_REASON.
dc_command_allowed() {
  dc_command_shape_safe "$@" || return 1
  dc_command_declared "$@"
}

cmd_never_touch() {
  local entry why
  echo "Disk cleanup never deletes, moves, or prunes these:"
  while IFS=$'\t' read -r entry why; do
    case "$entry" in "" | \#*) continue ;; esac
    printf '  %s: %s\n' "$entry" "$why"
  done <"$dc_root/never-touch.tsv"
  cat <<'EOF'
  Docker volumes: never docker volume prune or docker system prune --volumes
  Any pnpm store: only pnpm store prune
  Any repo checkout or .git: the contents are never touched
EOF
}

cmd_check_path() {
  local path status=0
  for path in "$@"; do
    if dc_path_protected "$path"; then
      printf 'protected: %s: %s\n' "$path" "$DC_PROTECT_REASON"
      status=1
    fi
  done
  return "$status"
}

cmd_check_command() {
  if [[ "${1:-}" == --steps ]]; then
    [[ "$#" -ge 2 ]] || die_usage "--steps needs a file."
    dc_steps_file="$2"
    shift 2
    dc_load_steps
  fi
  [[ "${1:-}" == "--" ]] || die_usage "check-command needs -- before the command."
  shift
  [[ "$#" -gt 0 ]] || die_usage "check-command needs a command after --."
  if ! dc_command_allowed "$@"; then
    printf 'refused: %s\n' "$DC_REFUSE_REASON"
    return 1
  fi
}

# ---- Text ----------------------------------------------------------------------

# Keep tabs and newlines; drop every other control byte, so a folder name or a
# tool's output cannot steer the terminal.
dc_clean_text() {
  LC_ALL=C tr -d '\000-\010\013-\037\177'
}

dc_format_kib() {
  LC_ALL=C awk -v kib="$1" 'BEGIN {
    split("KiB MiB GiB TiB", unit, " ")
    i = 1
    value = kib + 0
    while (value >= 1024 && i < 4) { value /= 1024; i++ }
    if (i == 1) printf "%d %s", value, unit[i]
    else printf "%.1f %s", value, unit[i]
  }'
}

dc_home_display() { # path; prints it with HOME shown as ~
  # shellcheck disable=SC2088 # A literal tilde is the point of this output.
  case "$1" in
    "$HOME") printf '~' ;;
    "$HOME"/*) printf '~/%s' "${1#"$HOME"/}" ;;
    *) printf '%s' "$1" ;;
  esac
}

dc_quote_argv() {
  local first=1 arg
  for arg in "$@"; do
    if [[ "$first" -eq 1 ]]; then first=0; else printf ' '; fi
    case "$arg" in
      *[!A-Za-z0-9_./=:@%+-]*) printf '%q' "$arg" ;;
      *) printf '%s' "$arg" ;;
    esac
  done
}

dc_indent_tail() { # file lines
  [[ -s "$1" ]] || return 0
  tail -n "$2" "$1" | dc_clean_text | sed 's/^/      /'
}

# ---- Bounded processes ---------------------------------------------------------

# A process run through sudo belongs to root, so this user cannot signal it and kill -0
# fails while it runs. Only ps saying there is no such process (status 1) means gone: a
# ps that was itself interrupted or failed proves nothing, so the deadline keeps running.
# Status 126 or 127 means ps itself cannot be run (for example, PATH vanished), so return 2
# to fail closed instead of spinning.
dc_leader_running() {
  local state status=0
  state="$(ps -o stat= -p "$1" 2>/dev/null)" || status=$?
  [[ "$status" -ne 1 ]] || return 1
  if [[ "$status" -eq 126 || "$status" -eq 127 ]]; then
    return 2
  fi
  [[ "$status" -eq 0 ]] || return 0
  state="${state//[[:space:]]/}"
  [[ "$state" != Z* ]]
}

dc_group_alive() {
  local snapshot answer
  # "No such process" settles it without a full process list, which this runs often. Any
  # other answer, such as a group this user cannot signal, needs ps to say.
  if ! answer="$(LC_ALL=C kill -0 -- "-$1" 2>&1)"; then
    case "$answer" in
      *"No such process"*) return 1 ;;
    esac
  fi
  snapshot="$(LC_ALL=C ps -eo pgid=,stat= 2>/dev/null)" || return 0
  awk -v wanted="$1" '$1 == wanted && $2 !~ /^Z/ { found = 1 } END { exit !found }' <<<"$snapshot"
}

# TERM, a short grace, then STOP -> KILL on the whole process group. Returns 1
# when the group could not be confirmed gone.
dc_stop_group() {
  local group="$1" try
  # Otherwise this shell prints its own raw line about the job it is about to kill.
  disown "$group" 2>/dev/null || true
  kill -TERM -- "-$group" 2>/dev/null || true
  for try in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do
    dc_group_alive "$group" || break
    sleep 0.1 2>/dev/null || /bin/sleep 0.1 2>/dev/null || true
  done
  if dc_group_alive "$group"; then
    # Freeze the entire group before SIGKILL so no member can fork out of the kill wave.
    kill -STOP -- "-$group" 2>/dev/null || true
    kill -KILL -- "-$group" 2>/dev/null || true
    for try in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do
      dc_group_alive "$group" || break
      sleep 0.1 2>/dev/null || /bin/sleep 0.1 2>/dev/null || true
    done
  fi
  : "$try"
  if dc_group_alive "$group"; then
    echo "    The process could not be stopped and may still be running." >&2
    return 1
  fi
}

dc_restore_traps() {
  if [[ -n "$1" ]]; then eval "$1"; else trap - HUP; fi
  if [[ -n "$2" ]]; then eval "$2"; else trap - INT; fi
  if [[ -n "$3" ]]; then eval "$3"; else trap - TERM; fi
}

dc_bounded_fail_closed() { # child saved_hup saved_int saved_term [signal_status]
  local exit_status="${5:-0}"
  [[ "$exit_status" -ne 0 ]] || exit_status=125
  trap '' HUP INT TERM
  dc_stop_group "$1" || exit_status=125
  dc_restore_traps "$2" "$3" "$4"
  exit "$exit_status"
}

# Run argv in its own process group with a hard deadline, a heartbeat, and
# cancellation of the whole group. Output "-" inherits the terminal; a file gets
# stdout, and FILE.err gets stderr. Returns the command's status, or 124 only at
# this deadline. A signal this process saw, or a group that could not be confirmed
# gone, ends the whole run from here: a command that merely exits 130 is a failed
# command, not an interrupted run. A command run through sudo cannot be signalled, so
# its deadline or a Ctrl-C ends the run with 125, and the run says it may still be
# running. Never call this from a command substitution.
dc_bounded() {
  local label="$1" seconds="$2" output="$3"
  shift 3
  local child started now beat status=0 monitor=0 leader_gone=0 leader_status=0 gone_at=0
  local saved_hup saved_int saved_term signal_status=0 pause=0.01
  saved_hup="$(trap -p HUP || true)"
  saved_int="$(trap -p INT || true)"
  saved_term="$(trap -p TERM || true)"
  trap 'signal_status=129' HUP
  trap 'signal_status=130' INT
  trap 'signal_status=143' TERM
  case "$-" in *m*) monitor=1 ;; esac
  set -m
  # The outer redirect only quiets this shell's own rare setpgid race message.
  {
    if [[ "$output" == "-" ]]; then
      "$@" </dev/null 2>&3 3>&- &
    else
      "$@" </dev/null >"$output" 2>"$output.err" 3>&- &
    fi
  } 3>&2 2>/dev/null
  child=$!
  [[ "$monitor" -eq 1 ]] || set +m
  started="$(date +%s 2>/dev/null)" || started=""
  if [[ ! "$started" =~ ^[0-9]+$ ]]; then
    dc_bounded_fail_closed "$child" "$saved_hup" "$saved_int" "$saved_term" "$signal_status"
  fi
  beat=$((started + DC_HEARTBEAT_SECONDS))
  while :; do
    if [[ "$leader_gone" -eq 0 ]]; then
      leader_status=0
      dc_leader_running "$child" || leader_status=$?
      if [[ "$leader_status" -eq 2 ]]; then
        dc_bounded_fail_closed "$child" "$saved_hup" "$saved_int" "$saved_term" "$signal_status"
      elif [[ "$leader_status" -ne 0 ]]; then
        leader_gone=1
        gone_at="$(date +%s 2>/dev/null)" || gone_at=""
        wait "$child" 2>/dev/null || status=$?
        if [[ ! "$gone_at" =~ ^[0-9]+$ ]]; then
          dc_bounded_fail_closed "$child" "$saved_hup" "$saved_int" "$saved_term" "$signal_status"
        fi
      fi
    fi
    if [[ "$leader_gone" -eq 1 ]] && ! dc_group_alive "$child"; then
      break
    fi
    now="$(date +%s 2>/dev/null)" || now=""
    if [[ ! "$now" =~ ^[0-9]+$ ]]; then
      dc_bounded_fail_closed "$child" "$saved_hup" "$saved_int" "$saved_term" "$signal_status"
    fi
    if [[ "$signal_status" -ne 0 ]]; then
      dc_bounded_fail_closed "$child" "$saved_hup" "$saved_int" "$saved_term" "$signal_status"
    fi
    if [[ "$now" -gt $((started + seconds)) ]]; then
      echo "    $label passed its ${seconds}s limit, so it was stopped." >&2
      trap '' HUP INT TERM
      if ! dc_stop_group "$child"; then
        dc_restore_traps "$saved_hup" "$saved_int" "$saved_term"
        exit 125
      fi
      dc_restore_traps "$saved_hup" "$saved_int" "$saved_term"
      return 124
    fi
    if [[ "$leader_gone" -eq 1 && "$now" -gt $((gone_at + 5)) ]]; then
      echo "    $label left a background process behind, so it was stopped." >&2
      trap '' HUP INT TERM
      if ! dc_stop_group "$child"; then
        dc_restore_traps "$saved_hup" "$saved_int" "$saved_term"
        exit 125
      fi
      dc_restore_traps "$saved_hup" "$saved_int" "$saved_term"
      [[ "$status" -ne 0 ]] || status=70
      return "$status"
    fi
    if [[ "$now" -ge "$beat" ]]; then
      echo "    Still running: $label ($((now - started))s elapsed)" >&2
      beat=$((now + DC_HEARTBEAT_SECONDS))
    fi
    # Most queries answer at once; wait a little longer each time up to a tenth.
    if ! sleep "$pause" 2>/dev/null; then
      if [[ "$signal_status" -ne 0 ]]; then
        continue
      fi
      dc_bounded_fail_closed "$child" "$saved_hup" "$saved_int" "$saved_term" "$signal_status"
    fi
    case "$pause" in
      0.01) pause=0.03 ;;
      *) pause=0.1 ;;
    esac
  done
  dc_restore_traps "$saved_hup" "$saved_int" "$saved_term"
  [[ "$signal_status" -eq 0 ]] || exit "$signal_status"
  # 124 means this deadline, so a command's own 124 is an ordinary failure.
  [[ "$status" -ne 124 ]] || status=1
  return "$status"
}

dc_in_home() {
  cd "$HOME"
  exec "$@"
}

dc_temp_counter=0
dc_temp() { # sets dc_tempfile
  dc_temp_counter=$((dc_temp_counter + 1))
  dc_tempfile="$dc_work/t.$dc_temp_counter"
}

# Read-only query from HOME. Leaves stdout in dc_output and returns its status.
dc_query() { # label argv...
  local label="$1" status=0
  shift
  dc_temp
  dc_output="$dc_tempfile"
  dc_bounded "$label" "$DC_OBSERVE_DEADLINE_SECONDS" "$dc_output" dc_in_home "$@" || status=$?
  return "$status"
}

# Sets dc_kib. Returns nonzero when the size could not be measured in full.
dc_measure_kib() { # path
  local value
  dc_kib=""
  dc_query "measure $(dc_home_display "$1")" du -sk -- "$1" || return "$?"
  value="$(awk 'NR == 1 && $1 ~ /^[0-9]+$/ { print $1 }' "$dc_output")"
  [[ -n "$value" ]] || return 1
  dc_kib="$value"
}

# Run a cleanup command after screening it against the never-touch list. Leaves
# output in dc_output. Returns 77 for a refused command.
dc_mutate() { # label argv...
  local label="$1" status=0
  shift
  if ! dc_command_allowed "$@"; then
    DC_ACT_TEXT="refused: $DC_REFUSE_REASON"
    return 77
  fi
  printf '    Running: %s\n' "$(dc_quote_argv "$@")"
  dc_temp
  dc_output="$dc_tempfile"
  dc_bounded "$label" "$DC_STEP_DEADLINE_SECONDS" "$dc_output" dc_in_home "$@" || status=$?
  # 77 means refused, so a command's own 77 is an ordinary failure.
  [[ "$status" -ne 77 ]] || status=1
  return "$status"
}

# Returns 0 when sudo works right now without a password. A step that needs it checks
# this in its plan and, when it fails, says what to run by hand. It never asks.
dc_sudo_active() {
  dc_query "check administrator permission" sudo -n true
}

# Put a tool managed by mise ahead of PATH, so cleanup acts on the copy the user
# works with. A machine without mise keeps its PATH.
dc_prefer_mise_tool() { # tool
  local path
  command -v mise >/dev/null 2>&1 || return 0
  dc_query "mise which $1" mise which "$1" || return 0
  path="$(head -n 1 "$dc_output")"
  case "$path" in
    /*/"$1") PATH="${path%/*}:$PATH" ;;
  esac
}

# ---- Test lanes ----------------------------------------------------------------

# Reads "pid command" lines; prints "label<TAB>pid" for each running test process.
dc_match_lanes() {
  LC_ALL=C awk -F '\t' -v patterns="$dc_root/test-lanes.tsv" '
    BEGIN {
      while ((getline line < patterns) > 0) {
        if (line ~ /^#/ || line == "") continue
        split(line, field, "\t")
        n++
        label[n] = field[1]
        pattern[n] = field[2]
      }
      close(patterns)
    }
    {
      text = $0
      pid = text
      sub(/^[ ]*/, "", pid)
      sub(/[ ].*$/, "", pid)
      sub(/^[ ]*[0-9]+[ ]+/, "", text)
      text = text " "
      for (i = 1; i <= n; i++) {
        if (text ~ pattern[i]) {
          print label[i] "\t" pid
          break
        }
      }
    }'
}

# Sets dc_lanes_active, dc_lanes_unknown, and dc_lane_summary. Unknown counts as
# active: a cleanup that cannot rule a test run out stands down.
dc_refresh_lanes() {
  local listing matches
  dc_lanes_active=0
  dc_lanes_unknown=0
  dc_lane_summary=""
  if ! awk -F '\t' '!/^#/ && $2 != "" { found = 1 } END { exit !found }' "$dc_root/test-lanes.tsv" 2>/dev/null; then
    dc_lanes_active=1
    dc_lanes_unknown=1
    dc_lane_summary="the test-run patterns could not be read, so a test run cannot be ruled out"
    return 0
  fi
  if ! listing="$(ps -eww -o pid=,command= 2>/dev/null)" || [[ -z "$listing" ]]; then
    dc_lanes_active=1
    dc_lanes_unknown=1
    dc_lane_summary="running processes could not be listed, so a test run cannot be ruled out"
    return 0
  fi
  if ! matches="$(dc_match_lanes <<<"$listing" | awk -F '\t' -v self="$$" '$2 != self')"; then
    dc_lanes_active=1
    dc_lanes_unknown=1
    dc_lane_summary="the process list could not be checked, so a test run cannot be ruled out"
    return 0
  fi
  [[ -n "$matches" ]] || return 0
  dc_lanes_active=1
  dc_lane_summary="test processes are running: $(awk -F '\t' '
    NR <= 3 { printf "%s%s (pid %s)", (NR > 1 ? ", " : ""), $1, $2 }
    END { if (NR > 3) printf ", and %d more", NR - 3 }' <<<"$matches")"
}

cmd_test_lanes() {
  local line
  if [[ "${1:-}" == "--classify" ]]; then
    [[ "$#" -eq 1 ]] || die_usage "test-lanes --classify takes no other arguments."
    while IFS= read -r line; do
      printf '1 %s\n' "$line" | dc_match_lanes | cut -f 1 | grep . || echo "-"
    done
    return 0
  fi
  [[ "$#" -eq 0 ]] || die_usage "unexpected argument: $1"
  dc_refresh_lanes
  if [[ "$dc_lanes_active" -eq 0 ]]; then
    echo "No test processes are running."
    return 10
  fi
  printf '%s\n' "$dc_lane_summary"
  [[ "$dc_lanes_unknown" -eq 0 ]] || return 2
}

# ---- Steps ---------------------------------------------------------------------

dc_step_levels=()
dc_step_lanes=()
dc_step_ids=()
dc_step_titles=()

dc_step() { # level lane id title
  [[ "$#" -eq 4 ]] || dc_invalid_steps "dc_step needs a level, lane, id, and title."
  case "$1" in auto | ask) ;; *) dc_invalid_steps "unknown level: $1" ;; esac
  case "$2" in tool | any) ;; *) dc_invalid_steps "unknown lane: $2" ;; esac
  [[ "$3" =~ ^[a-z0-9-]+$ ]] || dc_invalid_steps "bad step id: $3"
  # These rules belong to the shared steps, so one wrong word cannot weaken them.
  case "$3:$1" in
    trash:auto | docker-images:auto)
      dc_invalid_steps "$3 must ask first."
      ;;
  esac
  case "$3:$2" in
    docker-build-cache:any | docker-images:any | npm-cache:any | mise-cache:any | pnpm-store:any)
      dc_invalid_steps "$3 must stand down while test processes run, so its lane is tool."
      ;;
  esac
  dc_step_levels+=("$1")
  dc_step_lanes+=("$2")
  dc_step_ids+=("$3")
  dc_step_titles+=("$4")
}

dc_invalid_steps() {
  echo "disk-cleanup: the steps file is invalid: $1 Nothing was changed." >&2
  exit 1
}

dc_load_steps() {
  local i fn
  [[ -r "$dc_steps_file" && -f "$dc_steps_file" ]] || dc_invalid_steps "$dc_steps_file cannot be read."
  bash -n "$dc_steps_file" 2>/dev/null || dc_invalid_steps "$dc_steps_file has a syntax error."
  # shellcheck source=/dev/null
  . "$dc_steps_file"
  declare -F dc_adapter_steps >/dev/null || dc_invalid_steps "dc_adapter_steps is missing."
  dc_adapter_steps || dc_invalid_steps "dc_adapter_steps failed."
  for ((i = 0; i < ${#dc_step_ids[@]}; i++)); do
    fn="${dc_step_ids[$i]//-/_}"
    declare -F "dc_plan_$fn" >/dev/null || dc_invalid_steps "dc_plan_$fn is missing."
    declare -F "dc_act_$fn" >/dev/null || dc_invalid_steps "dc_act_$fn is missing."
  done
}

dc_plan_reset() {
  DC_PLAN_STATE="unavailable"
  DC_PLAN_TEXT="its check did not report a result"
  DC_PLAN_COMMAND=""
  DC_PLAN_BY_HAND=""
  DC_PLAN_QUESTION=""
  DC_PLAN_KEY=""
}

# Plans run with errexit on, so a failed command cannot leave a half-checked plan that
# then acts. If one stops the run, dc_on_exit names it and still prints the report.
dc_plan() { # index
  dc_plan_reset
  dc_active_title="${dc_step_titles[$1]}"
  "dc_plan_${dc_step_ids[$1]//-/_}"
  dc_active_title=""
  # L1: a question must have an identity to compare before it acts.
  if [[ "${dc_step_levels[$1]}" == ask && "$DC_PLAN_STATE" == ready && -z "$DC_PLAN_KEY" ]]; then
    DC_PLAN_STATE="unavailable"
    DC_PLAN_TEXT="its check named nothing to compare before acting"
  fi
}

dc_failed=0
dc_failed_names=""

dc_note_failure() { # title
  dc_failed=$((dc_failed + 1))
  dc_failed_names="${dc_failed_names:+$dc_failed_names, }$1"
}

dc_act() { # index
  local title="${dc_step_titles[$1]}" fn="${dc_step_ids[$1]//-/_}" status=0
  DC_ACT_TEXT=""
  DC_ACT_STATUS="cleared"
  "dc_act_$fn" || status=$?
  case "$status" in
    0)
      if [[ "$DC_ACT_STATUS" == nothing ]]; then
        printf '  %s: %s\n' "$title" "${DC_ACT_TEXT:-nothing to clear.}"
      else
        printf '  %s: cleared.%s\n' "$title" "${DC_ACT_TEXT:+ $DC_ACT_TEXT}"
      fi
      ;;
    77)
      dc_note_failure "$title"
      printf '  %s: %s\n' "$title" "$DC_ACT_TEXT"
      ;;
    124)
      dc_note_failure "$title"
      printf '  %s: stopped at its time limit; some of it may be gone. The next run tries again.\n' "$title"
      ;;
    *)
      dc_note_failure "$title"
      printf '  %s: failed (exit %s). The next run tries again.\n' "$title" "$status"
      if [[ -n "${dc_output:-}" ]]; then
        dc_indent_tail "$dc_output" 3
        dc_indent_tail "$dc_output.err" 3
      fi
      ;;
  esac
}

dc_lock_held=0

dc_lock_acquire() {
  [[ "$dc_lock_held" -eq 0 ]] || return 0
  declare -F dc_adapter_lock_acquire >/dev/null || return 0
  if dc_adapter_lock_acquire; then
    dc_lock_held=1
    return 0
  fi
  return 1
}

dc_lock_release() {
  [[ "$dc_lock_held" -eq 1 ]] || return 0
  dc_lock_held=0
  if declare -F dc_adapter_lock_release >/dev/null; then
    dc_adapter_lock_release || true
  fi
}

dc_print_would() {
  case "$DC_PLAN_COMMAND" in
    "") ;;
    *) printf '    %s: %s\n' "$1" "$DC_PLAN_COMMAND" ;;
  esac
}

# Lane-sensitive steps stop here while a test process runs.
dc_lane_blocks() { # index
  [[ "${dc_step_lanes[$1]}" == tool ]] || return 1
  [[ "$dc_mode" == act ]] && dc_refresh_lanes
  [[ "$dc_lanes_active" -eq 1 ]]
}

dc_auto_phase() {
  local i title busy
  echo
  echo "Automatic"
  for ((i = 0; i < ${#dc_step_ids[@]}; i++)); do
    [[ "${dc_step_levels[$i]}" == auto ]] || continue
    title="${dc_step_titles[$i]}"
    busy=0
    if dc_lane_blocks "$i"; then
      busy=1
      if [[ "$dc_mode" == act ]]; then
        printf '  %s: skipped because %s. The next run tries again.\n' "$title" "$dc_lane_summary"
        continue
      fi
    fi
    dc_plan "$i"
    case "$DC_PLAN_STATE" in
      ready)
        if [[ "$dc_mode" == dry-run ]]; then
          printf '  %s: %s\n' "$title" "$DC_PLAN_TEXT"
          dc_print_would "Would run"
          [[ "$busy" -eq 0 ]] || printf '    Would be skipped right now because %s.\n' "$dc_lane_summary"
        elif ! dc_lock_acquire; then
          printf '  %s: skipped because another Groundwork maintenance run holds the lock.\n' "$title"
        elif dc_lane_blocks "$i"; then
          # Planning can take a while, so a test run may have started since.
          printf '  %s: skipped because %s. The next run tries again.\n' "$title" "$dc_lane_summary"
        else
          printf '  %s: %s\n' "$title" "$DC_PLAN_TEXT"
          dc_act "$i"
        fi
        ;;
      nothing) printf '  %s: nothing to clear (%s).\n' "$title" "$DC_PLAN_TEXT" ;;
      elsewhere) printf '  %s: %s\n' "$title" "$DC_PLAN_TEXT" ;;
      *) printf '  %s: not available (%s).\n' "$title" "$DC_PLAN_TEXT" ;;
    esac
  done
  dc_lock_release
}

# 0 yes, 1 no or no answer in time, 2 input ended.
dc_ask() { # question
  local answer normalized status asked_at
  while :; do
    printf '%s [y/N] ' "$1" >&2
    status=0
    asked_at="$(date +%s)"
    IFS= read -r -t "$DC_PROMPT_DEADLINE_SECONDS" answer || status=$?
    # Bash 3.2 returns 1 for both a timeout and end of input, so the clock decides.
    if [[ "$status" -gt 128 ]] || { [[ "$status" -ne 0 ]] \
      && [[ "$(date +%s)" -ge $((asked_at + DC_PROMPT_DEADLINE_SECONDS)) ]]; }; then
      echo >&2
      echo "  No answer within ${DC_PROMPT_DEADLINE_SECONDS}s, so it stays." >&2
      return 1
    fi
    if [[ "$status" -ne 0 ]]; then
      echo >&2
      return 2
    fi
    normalized="$(printf '%s' "$answer" | tr '[:upper:]' '[:lower:]')"
    case "$normalized" in
      y | yes) return 0 ;;
      "" | n | no) return 1 ;;
      *) echo "Please answer y or n." >&2 ;;
    esac
  done
}

dc_ask_phase() {
  local i title interactive=0 answer_status question
  local -a ready_indexes confirmed_indexes ready_keys ready_questions
  ready_indexes=()
  confirmed_indexes=()
  ready_keys=()
  ready_questions=()
  [[ ! -t 0 || ! -t 2 ]] || interactive=1
  echo
  echo "Ask first"
  for ((i = 0; i < ${#dc_step_ids[@]}; i++)); do
    [[ "${dc_step_levels[$i]}" == ask ]] || continue
    title="${dc_step_titles[$i]}"
    if dc_lane_blocks "$i" && [[ "$dc_mode" == act ]]; then
      printf '  %s: not offered because %s.\n' "$title" "$dc_lane_summary"
      continue
    fi
    dc_plan "$i"
    case "$DC_PLAN_STATE" in
      ready)
        printf '  %s: %s\n' "$title" "$DC_PLAN_TEXT"
        if [[ "$dc_mode" == dry-run ]]; then
          dc_print_would "Would ask, then run"
          [[ "${dc_step_lanes[$i]}" != tool || "$dc_lanes_active" -eq 0 ]] \
            || printf '    Would not be offered right now because %s.\n' "$dc_lane_summary"
        elif [[ "$interactive" -eq 0 ]]; then
          printf '    Not asked because there is no terminal. To clear it yourself: %s\n' \
            "${DC_PLAN_BY_HAND:-$DC_PLAN_COMMAND}"
        else
          ready_indexes+=("$i")
          ready_keys+=("$DC_PLAN_KEY")
          ready_questions+=("${DC_PLAN_QUESTION:-Clear $title?}")
        fi
        ;;
      nothing) printf '  %s: nothing to clear (%s).\n' "$title" "$DC_PLAN_TEXT" ;;
      elsewhere) printf '  %s: %s\n' "$title" "$DC_PLAN_TEXT" ;;
      *) printf '  %s: not available (%s).\n' "$title" "$DC_PLAN_TEXT" ;;
    esac
  done
  [[ "${#ready_indexes[@]}" -gt 0 ]] || return 0
  echo
  echo "Answer each question; the default is no. Nothing runs until every question is answered."
  for ((i = 0; i < ${#ready_indexes[@]}; i++)); do
    question="${ready_questions[$i]}"
    answer_status=0
    dc_ask "$question" || answer_status=$?
    case "$answer_status" in
      0) confirmed_indexes+=("$i") ;;
      1) ;;
      *)
        echo "  Input ended before every question was answered, so nothing here was cleared."
        return 0
        ;;
    esac
  done
  [[ "${#confirmed_indexes[@]}" -gt 0 ]] || return 0
  echo
  for ((i = 0; i < ${#confirmed_indexes[@]}; i++)); do
    local slot="${confirmed_indexes[$i]}" index
    index="${ready_indexes[$slot]}"
    title="${dc_step_titles[$index]}"
    if ! dc_lock_acquire; then
      printf '  %s: skipped because another Groundwork maintenance run holds the lock.\n' "$title"
      continue
    fi
    if dc_lane_blocks "$index"; then
      printf '  %s: skipped because %s.\n' "$title" "$dc_lane_summary"
      continue
    fi
    dc_plan "$index"
    if [[ "$DC_PLAN_STATE" != ready || "$DC_PLAN_KEY" != "${ready_keys[$slot]}" ]]; then
      printf '  %s: skipped because it changed after the question. Run this again to see the new sizes.\n' "$title"
      continue
    fi
    # Those checks can take a while, so a test run may have started since.
    if dc_lane_blocks "$index"; then
      printf '  %s: skipped because %s.\n' "$title" "$dc_lane_summary"
      continue
    fi
    dc_act "$index"
  done
  dc_lock_release
}

# ---- Report --------------------------------------------------------------------

# Sets dc_free_* from df -Pk. Returns 1 when the output cannot be read.
dc_read_free_space() {
  local line
  dc_free_total=""
  dc_free_avail=""
  dc_query "read free space" df -Pk "$HOME" || return 1
  line="$(LC_ALL=C awk 'NR == 2 {
    for (i = 2; i + 3 <= NF; i++) {
      if ($i ~ /^[0-9]+$/ && $(i + 1) ~ /^[0-9]+$/ && $(i + 2) ~ /^[0-9]+$/ && $(i + 3) ~ /%$/) {
        print $i, $(i + 2)
        exit
      }
    }
  }' "$dc_output")"
  [[ -n "$line" ]] || return 1
  dc_free_total="${line%% *}"
  dc_free_avail="${line##* }"
  [[ "$dc_free_total" -gt 0 ]]
}

dc_report_free_space() {
  local percent
  dc_low_space=0
  if ! dc_read_free_space; then
    echo "  Free space: could not be measured, so it cannot be called healthy."
    return 0
  fi
  percent=$((dc_free_avail * 100 / dc_free_total))
  printf '  Free space: %s of %s (%s%%) on the volume holding your home folder.\n' \
    "$(dc_format_kib "$dc_free_avail")" "$(dc_format_kib "$dc_free_total")" "$percent"
  if ((dc_free_avail * 100 < DC_LOW_FREE_PERCENT * dc_free_total)); then
    dc_low_space=1
  fi
}

dc_print_top() { # heading file
  local size path
  echo "  $1"
  if [[ ! -s "$2" ]]; then
    echo "    none measured"
    return 0
  fi
  # Two steps: under pipefail, head closing early would fail the whole run.
  # Tie-break equal sizes by path so parallel worker completion order never
  # changes the report.
  LC_ALL=C sort -t "$(printf '\t')" -k1,1nr -k2,2 "$2" >"$2.sorted"
  head -n "$DC_TOP_FOLDERS" "$2.sorted" >"$2.top"
  while IFS=$'\t' read -r size path; do
    printf '    %10s  %s\n' "$(dc_format_kib "$size")" "$(dc_home_display "$path" | dc_clean_text)"
  done <"$2.top"
}

# Pick a bounded worker count: honor an explicit GROUNDWORK_DISK_SCAN_JOBS
# override verbatim (already clamped 1..16); otherwise clamp DC_SCAN_JOBS to
# the host CPU count when smaller so small VMs are not overloaded.
dc_effective_scan_jobs() {
  local jobs="$DC_SCAN_JOBS" cpus=""
  if [[ -z "${GROUNDWORK_DISK_SCAN_JOBS:-}" ]]; then
    cpus="$(sysctl -n hw.ncpu 2>/dev/null || nproc 2>/dev/null || true)"
    if [[ "$cpus" =~ ^[0-9]+$ && "$cpus" -ge 1 && "$cpus" -lt "$jobs" ]]; then
      jobs="$cpus"
    fi
  fi
  printf '%s\n' "$jobs"
}

# Runs in its own process group under one deadline. Each reported folder gets
# exactly one du -xsk invocation so hard-link deduplication and -x filesystem
# boundaries are preserved, and a stopped scan keeps every folder that finished.
dc_scan_worker() { # NUL-separated folder list [NUL-separated cache loose files] [cache loose output] [jobs]
  local status=0 jobs="${4:-$DC_SCAN_JOBS}"
  if [[ -s "$1" ]]; then
    nice -n 10 xargs -0 -n 1 -P "$jobs" du -xsk -- <"$1" || status=$?
  fi
  if [[ -n "${2:-}" && -s "$2" ]]; then
    nice -n 10 xargs -0 du -xsk -- <"$2" >"$3" || status=$?
  fi
  [[ "$status" -eq 0 ]] || return 1
}

dc_report_folders() {
  local status=0 list raw home_rows code_rows cache_rows cache_files cache_files_raw cache_total_file cache_total jobs
  local home_real="" code_root="$HOME/code" code_scan="" code_real="" cache_root="$HOME/.cache" cache_scan="" unfinished path_line list_failed=0
  dc_temp
  list="$dc_tempfile"
  : >"$list"
  dc_temp
  raw="$dc_tempfile"
  : >"$raw"
  home_rows="$raw.home"
  code_rows="$raw.code"
  cache_rows="$raw.cache"
  cache_files="$raw.cache-files"
  cache_files_raw="$raw.cache-files-raw"
  cache_total_file="$raw.cache-total"
  : >"$home_rows"
  : >"$code_rows"
  : >"$cache_rows"
  : >"$cache_files"
  : >"$cache_files_raw"
  : >"$cache_total_file"
  home_real="$(cd -P -- "$HOME" 2>/dev/null && pwd -P)" || home_real="$HOME"
  # A real ~/code or ~/.cache is measured by its direct children, so it is not
  # walked twice. Keep the logical path when it is not itself a symlink so a
  # symlinked parent of HOME does not break roll-up or display. A symlinked one
  # is not a folder under HOME, and its children are measured where they live.
  if [[ -d "$code_root" ]]; then
    if [[ ! -L "$code_root" ]]; then
      code_scan="$code_root"
    elif ! code_scan="$(cd -P -- "$code_root" 2>/dev/null && pwd -P)"; then
      code_scan=""
      list_failed=1
    fi
  fi
  if [[ -n "$code_scan" && ("$code_scan" == "$HOME" || "$code_scan" == "$home_real") ]]; then
    code_scan=""
  fi
  if [[ -n "$code_scan" ]]; then
    code_real="$(cd -P -- "$code_scan" 2>/dev/null && pwd -P)" || code_real="$code_scan"
  fi
  if [[ -d "$cache_root" ]]; then
    if [[ ! -L "$cache_root" ]]; then
      cache_scan="$cache_root"
    elif ! cache_scan="$(cd -P -- "$cache_root" 2>/dev/null && pwd -P)"; then
      cache_scan=""
      list_failed=1
    fi
  fi
  if [[ -n "$cache_scan" && ("$cache_scan" == "$HOME" || "$cache_scan" == "$home_real" || "$cache_scan" == "$code_scan" || (-n "$code_real" && "$cache_scan" == "$code_real")) ]]; then
    cache_scan=""
  fi
  status=0
  dc_query "list folders" find "$HOME" -mindepth 1 -maxdepth 1 -type d ! -path "$code_root" ! -path "$cache_root" -print0 || status=$?
  if [[ "$status" -eq 0 ]]; then cat "$dc_output" >>"$list"; else list_failed=1; fi
  if [[ -n "$code_scan" ]]; then
    status=0
    dc_query "list code folders" find "$code_scan" -mindepth 1 -maxdepth 1 -type d -print0 || status=$?
    if [[ "$status" -eq 0 ]]; then cat "$dc_output" >>"$list"; else list_failed=1; fi
  fi
  if [[ -n "$cache_scan" ]]; then
    status=0
    dc_query "list cache folders" find "$cache_scan" -mindepth 1 -maxdepth 1 -type d -print0 || status=$?
    if [[ "$status" -eq 0 ]]; then cat "$dc_output" >>"$list"; else list_failed=1; fi
    status=0
    dc_query "list cache files" find "$cache_scan" -mindepth 1 -maxdepth 1 -type f -print0 || status=$?
    if [[ "$status" -eq 0 ]]; then cat "$dc_output" >>"$cache_files"; else list_failed=1; fi
  fi
  jobs="$(dc_effective_scan_jobs)"
  status=0
  if [[ -s "$list" || -s "$cache_files" ]]; then
    dc_bounded "measure folders" "$DC_REPORT_DEADLINE_SECONDS" "$raw" dc_scan_worker "$list" "$cache_files" "$cache_files_raw" "$jobs" || status=$?
  fi
  LC_ALL=C awk \
    -v home="$HOME/" \
    -v code="$code_scan/" \
    -v cache="$cache_scan/" \
    -v home_rows="$home_rows" \
    -v code_rows="$code_rows" \
    -v cache_rows="$cache_rows" \
    -v cache_files_raw="$cache_files_raw" \
    -v cache_total_file="$cache_total_file" '
    function direct_child(path, parent, rest) {
      if (index(path, parent) != 1) return 0
      rest = substr(path, length(parent) + 1)
      return rest != "" && index(rest, "/") == 0
    }
    {
      if (index($0, "\t") == 0) next
      size = substr($0, 1, index($0, "\t") - 1)
      if (size !~ /^[0-9]+$/) next
      path = substr($0, index($0, "\t") + 1)
      if (code != "/" && direct_child(path, code)) {
        print size "\t" path > code_rows
        code_total += size
        code_seen = 1
      } else if (cache != "/" && direct_child(path, cache)) {
        print size "\t" path > cache_rows
        cache_total += size
        cache_seen = 1
      } else if (direct_child(path, home)) {
        print size "\t" path > home_rows
      }
    }
    END {
      if (cache != "/" && cache_files_raw != "") {
        while ((getline line < cache_files_raw) > 0) {
          if (index(line, "\t") == 0) continue
          size = substr(line, 1, index(line, "\t") - 1)
          if (size !~ /^[0-9]+$/) continue
          cache_total += size
          cache_seen = 1
        }
        close(cache_files_raw)
      }
      if (code_seen && code == home "code/") print code_total "\t" home "code" > home_rows
      if (cache_seen && cache == home ".cache/") print cache_total "\t" home ".cache" > home_rows
      print (cache_total + 0) > cache_total_file
    }' "$raw"
  cache_total="$(cat "$cache_total_file")"
  dc_print_top "Biggest folders under ~:" "$home_rows"
  dc_print_top "Biggest folders under ~/code:" "$code_rows"
  if [[ "$cache_total" =~ ^[0-9]+$ && "$cache_total" -ge $((DC_CACHE_BREAKDOWN_MIB * 1024)) ]]; then
    dc_print_top "Biggest folders under ~/.cache:" "$cache_rows"
  fi
  case "$status" in
    0) ;;
    124)
      unfinished="$(LC_ALL=C tr '\0' '\n' <"$list" | LC_ALL=C awk -v raw="$raw" '
        BEGIN {
          while ((getline line < raw) > 0) {
            if (index(line, "\t")) done[substr(line, index(line, "\t") + 1)] = 1
          }
          close(raw)
        }
        !($0 in done) && shown < 5 { print; shown++ }')"
      echo "  The folder scan stopped at its ${DC_REPORT_DEADLINE_SECONDS}s limit, so these lists are incomplete."
      if [[ -n "$unfinished" ]]; then
        echo "  Did not finish in time, and these are often the biggest:"
        while IFS= read -r path_line; do
          printf '    %s\n' "$(dc_home_display "$path_line" | dc_clean_text)"
        done <<<"$unfinished"
      fi
      ;;
    *) echo "  Some folders could not be read, so these sizes can be low." ;;
  esac
  if [[ "$list_failed" -eq 1 ]]; then
    echo "  A folder could not be listed, so these lists can be incomplete."
  fi
}

# Called by a steps file from dc_adapter_report_paths.
dc_report_path() { # label path note
  local status=0
  [[ -e "$2" ]] || return 0
  dc_measure_kib "$2" || status=$?
  if [[ "$status" -ne 0 ]]; then
    printf '  %s: at %s, but it could not be read. %s\n' "$1" "$(dc_home_display "$2")" "${3:-}"
    return 0
  fi
  printf '  %s: %s at %s. %s\n' "$1" "$(dc_format_kib "$dc_kib")" "$(dc_home_display "$2")" "${3:-}"
}

dc_count_stale_t3_scratch() { # scratch_dir; prints "<eligible> <kept_old>"
  local entry reason="" cutoff_mins=$((DC_T3_SCRATCH_MAX_AGE_DAYS * 1440))
  local eligible=0 kept_old=0 recent="" status=0
  while IFS= read -r -d '' entry; do
    if reason="$(dc_t3_scratch_entry_reason "$entry")"; then
      eligible=$((eligible + 1))
    else
      case "$reason" in
        recent) ;;
        symlink | unreadable)
          status=0
          recent="$(find -P "$entry" -maxdepth 0 -mmin "-$cutoff_mins" -print 2>/dev/null)" || status=$?
          if [[ "$status" -eq 0 && -z "$recent" ]]; then
            kept_old=$((kept_old + 1))
          fi
          ;;
        *)
          kept_old=$((kept_old + 1))
          ;;
      esac
    fi
  done < <(find -P "$1" -mindepth 1 -maxdepth 1 ! -name .DS_Store -print0 2>/dev/null)
  printf '%s %s\n' "$eligible" "$kept_old"
}

# Built-in footprint visibility for AI-agent workspaces and session history.
# Read-only: never modifies or deletes worktrees or conversation transcripts.
dc_report_agent_paths() {
  local path eligible_count=0 kept_old_count=0 stale_note=""
  if [[ ! -L "$HOME/.t3" ]]; then
    path="$HOME/.t3/worktrees"
    if [[ ! -L "$path" && -d "$path" ]]; then
      dc_report_path "T3 worktrees" "$path" \
        "Review and remove finished worktrees yourself; cleanup never deletes worktrees."
    fi
    path="$HOME/.t3/scratch"
    if [[ ! -L "$path" && -d "$path" ]]; then
      dc_temp
      eligible_count=0
      kept_old_count=0
      stale_note="Entries older than ${DC_T3_SCRATCH_MAX_AGE_DAYS}d with no active handles or unpushed Git work are pruned by the t3-scratch step."
      if dc_bounded "count stale T3 scratch" "$DC_OBSERVE_DEADLINE_SECONDS" "$dc_tempfile" dc_count_stale_t3_scratch "$path"; then
        IFS=' ' read -r eligible_count kept_old_count <"$dc_tempfile" || true
        if [[ "$eligible_count" =~ ^[0-9]+$ && "$kept_old_count" =~ ^[0-9]+$ ]]; then
          if [[ "$eligible_count" -gt 0 && "$kept_old_count" -eq 0 ]]; then
            stale_note="$eligible_count stale entry(s) older than ${DC_T3_SCRATCH_MAX_AGE_DAYS}d can be pruned by the t3-scratch step."
          elif [[ "$eligible_count" -eq 0 && "$kept_old_count" -gt 0 ]]; then
            stale_note="$kept_old_count entry(s) older than ${DC_T3_SCRATCH_MAX_AGE_DAYS}d kept (active, symlinked, unreadable, or dirty/unpushed Git work)."
          elif [[ "$eligible_count" -gt 0 && "$kept_old_count" -gt 0 ]]; then
            stale_note="$eligible_count stale entry(s) older than ${DC_T3_SCRATCH_MAX_AGE_DAYS}d can be pruned by the t3-scratch step; $kept_old_count kept (active, symlinked, unreadable, or dirty/unpushed Git work)."
          fi
        fi
      fi
      dc_report_path "T3 scratch" "$path" "$stale_note"
    fi
    path="$HOME/.t3/logs"
    if [[ ! -L "$path" && -d "$path" ]]; then
      dc_report_path "T3 logs" "$path" \
        "Session logs stay; review or prune old logs yourself."
    fi
  fi
  if [[ ! -L "$HOME/.claude" ]]; then
    path="$HOME/.claude/projects"
    if [[ ! -L "$path" && -d "$path" ]]; then
      dc_report_path "Claude project sessions" "$path" \
        "Conversation transcripts stay; review or prune old sessions yourself."
    fi
  fi
}

dc_single_line() {
  LC_ALL=C tr '\n\r' '  ' | dc_clean_text
}

dc_paths_overlap() { # canonical_a canonical_b
  local a="$1" b="$2" dir
  case "$a/" in
    "$b/"*) return 0 ;;
  esac
  case "$b/" in
    "$a/"*) return 0 ;;
  esac
  if [[ -e "$b" ]]; then
    dir="$a"
    while [[ -n "$dir" && "$dir" != "/" ]]; do
      if [[ -e "$dir" && "$dir" -ef "$b" ]]; then
        return 0
      fi
      dir="${dir%/*}"
    done
  fi
  if [[ -e "$a" ]]; then
    dir="$b"
    while [[ -n "$dir" && "$dir" != "/" ]]; do
      if [[ -e "$dir" && "$dir" -ef "$a" ]]; then
        return 0
      fi
      dir="${dir%/*}"
    done
  fi
  return 1
}

# Read-only hint when a legacy ~/.pnpm-store directory coexists alongside a
# different active pnpm store. Never modifies or deletes either store.
dc_report_legacy_pnpm_store() {
  local legacy="$HOME/.pnpm-store" legacy_real="" active_store="" candidate=""
  local env_store="" pnpm_home="${PNPM_HOME:-}" pnpm_home_real="" xdg_data="${XDG_DATA_HOME:-}"
  [[ ! -L "$legacy" && -d "$legacy" ]] || return 0
  dc_canonicalize "$legacy" || return 0
  legacy_real="$dc_canonical"
  if [[ "${dc_pnpm_store_loaded:-0}" -eq 0 ]]; then
    dc_load_pnpm_store
  fi
  if [[ "${dc_pnpm_store_failed:-0}" -ne 0 ]]; then
    return 0
  fi
  if [[ -n "${dc_pnpm_store:-}" ]]; then
    if dc_paths_overlap "$dc_pnpm_store" "$legacy_real"; then
      return 0
    fi
    if [[ -d "$dc_pnpm_store" ]]; then
      active_store="$dc_pnpm_store"
    fi
  elif command -v pnpm >/dev/null 2>&1; then
    return 0
  else
    for env_store in "${NPM_CONFIG_STORE_DIR:-}" "${npm_config_store_dir:-}"; do
      [[ -n "$env_store" ]] || continue
      case "$env_store" in
        *[[:cntrl:]]*) return 0 ;;
      esac
      dc_canonicalize "$env_store" || return 0
      if dc_paths_overlap "$dc_canonical" "$legacy_real"; then
        return 0
      fi
      if [[ -z "$active_store" && -d "$dc_canonical" ]]; then
        active_store="$dc_canonical"
      fi
    done
    if [[ -n "$pnpm_home" ]]; then
      case "$pnpm_home" in
        *[[:cntrl:]]*) return 0 ;;
      esac
      dc_canonicalize "$pnpm_home" || return 0
      pnpm_home_real="$dc_canonical"
      if dc_paths_overlap "$pnpm_home_real" "$legacy_real"; then
        return 0
      fi
      dc_canonicalize "${pnpm_home_real%/}/store" || return 0
      if dc_paths_overlap "$dc_canonical" "$legacy_real"; then
        return 0
      fi
      if [[ -z "$active_store" ]]; then
        if [[ -d "$dc_canonical" ]]; then
          active_store="$dc_canonical"
        elif [[ -d "$pnpm_home_real" ]]; then
          active_store="$pnpm_home_real"
        fi
      fi
    fi
    if [[ -n "$xdg_data" ]]; then
      case "$xdg_data" in
        *[[:cntrl:]]*) return 0 ;;
      esac
      dc_canonicalize "${xdg_data%/}/pnpm/store" || return 0
      if dc_paths_overlap "$dc_canonical" "$legacy_real"; then
        return 0
      fi
      if [[ -z "$active_store" && -d "$dc_canonical" ]]; then
        active_store="$dc_canonical"
      fi
    fi
    if [[ -z "$active_store" ]]; then
      for candidate in \
        "$HOME/.local/share/pnpm/store" \
        "$HOME/Library/pnpm/store"; do
        if [[ -d "$candidate" ]] && dc_canonicalize "$candidate" && ! dc_paths_overlap "$dc_canonical" "$legacy_real"; then
          active_store="$dc_canonical"
          break
        fi
      done
    fi
  fi
  [[ -n "$active_store" ]] || return 0
  dc_report_path "Legacy pnpm store" "$legacy" \
    "Active pnpm uses $(dc_home_display "$active_store" | dc_single_line); verify no older worktrees still hardlink or symlink into ~/.pnpm-store before removing it manually."
}

# Scans top-level and one-level nested directories under cache_dir for .git
# entries, pruning known package-manager and editor-plugin cache roots at depth 1.
dc_scan_cache_git_checkouts() { # cache_dir
  cd -P -- "$1" 2>/dev/null || return 1
  find -P . -maxdepth 3 \
    \( -ipath './.git' \
      -o -ipath './yay' -o -ipath './paru' -o -ipath './uv' -o -ipath './pip' \
      -o -ipath './pre-commit' -o -ipath './cargo' -o -ipath './go' \
      -o -ipath './Homebrew' -o -ipath './nvim' -o -ipath './tmux' \) -prune \
    -o -iname .git -print0 2>/dev/null
}

dc_report_cache_git_checkouts_in() { # cache_dir seen_file
  local cache_dir="$1" seen_file="$2" status=0 git_path repo_dir repo_key repos_file sorted_file count=0 shown=0 line
  dc_temp
  dc_output="$dc_tempfile"
  dc_bounded "scan cache for git checkouts" "$DC_OBSERVE_DEADLINE_SECONDS" "$dc_output" \
    dc_scan_cache_git_checkouts "$cache_dir" || status=$?
  [[ -s "$dc_output" ]] || return 0
  dc_temp
  repos_file="$dc_tempfile"
  : >"$repos_file"
  while IFS= read -r -d '' git_path; do
    git_path="${git_path#./}"
    [[ "$git_path" == */* ]] || continue
    repo_dir="${cache_dir%/}/${git_path%/*}"
    [[ -n "$repo_dir" ]] || continue
    if dc_canonicalize "$repo_dir"; then
      repo_key="$(printf '%s' "$dc_canonical" | dc_single_line)"
    else
      repo_key="$(printf '%s' "$repo_dir" | dc_single_line)"
    fi
    if [[ -s "$seen_file" ]] && grep -Fqx -- "$repo_key" "$seen_file"; then
      continue
    fi
    printf '%s\n' "$repo_key" >>"$seen_file"
    printf '%s\n' "$(dc_home_display "$repo_dir" | dc_single_line)" >>"$repos_file"
  done <"$dc_output"
  [[ -s "$repos_file" ]] || return 0
  dc_temp
  sorted_file="$dc_tempfile"
  LC_ALL=C sort -u "$repos_file" >"$sorted_file"
  count="$(awk 'END { print NR + 0 }' "$sorted_file")"
  [[ "$count" -gt 0 ]] || return 0
  printf '  Warning: stray Git checkout(s) found under %s (read-only; move or remove them yourself):\n' \
    "$(dc_home_display "$cache_dir" | dc_single_line)"
  while IFS= read -r line; do
    if [[ "$shown" -lt "$DC_TOP_FOLDERS" ]]; then
      printf '    %s\n' "$line"
      shown=$((shown + 1))
    fi
  done <"$sorted_file"
  if [[ "$count" -gt "$DC_TOP_FOLDERS" ]]; then
    printf '    ... and %s more\n' "$((count - DC_TOP_FOLDERS))"
  fi
}

# Read-only warning when top-level or one-level nested directories under ~/.cache
# or $XDG_CACHE_HOME look like stray Git checkouts rather than tool caches.
dc_report_cache_git_checkouts() {
  local default_cache xdg_cache="${XDG_CACHE_HOME:-}" scanned_default=0 seen_file
  dc_temp
  seen_file="$dc_tempfile"
  : >"$seen_file"
  dc_normalize_slashes "$HOME/.cache"
  default_cache="$dc_normalized"
  if [[ ! -L "$default_cache" && -d "$default_cache" ]]; then
    scanned_default=1
    dc_report_cache_git_checkouts_in "$default_cache" "$seen_file"
  fi
  if [[ -n "$xdg_cache" ]]; then
    case "$xdg_cache" in
      *[[:cntrl:]]*) return 0 ;;
      /*) ;;
      *) return 0 ;;
    esac
    dc_normalize_slashes "$xdg_cache"
    xdg_cache="$dc_normalized"
    if [[ ! -L "$xdg_cache" && -d "$xdg_cache" ]]; then
      if [[ "$scanned_default" -eq 0 || ! "$xdg_cache" -ef "$default_cache" ]]; then
        dc_report_cache_git_checkouts_in "$xdg_cache" "$seen_file"
      fi
    fi
  fi
}

dc_report() {
  echo
  echo "Disk report"
  dc_report_free_space
  dc_report_folders
  dc_report_agent_paths
  dc_report_legacy_pnpm_store
  dc_report_cache_git_checkouts
  if declare -F dc_adapter_report_paths >/dev/null; then
    dc_adapter_report_paths || echo "  Some extra report lines could not be produced."
  fi
  if [[ "$dc_low_space" -eq 1 ]]; then
    printf '  Warning: less than %s%% of this volume is free.%s\n' \
      "$DC_LOW_FREE_PERCENT" "${DC_LOW_SPACE_HINT:+ $DC_LOW_SPACE_HINT}"
  fi
}

# ---- Run -----------------------------------------------------------------------

# Default stores are recognized by path and shape. A store configured elsewhere needs
# pnpm's own answer.
dc_pnpm_store_loaded=0
dc_pnpm_store_failed=0
dc_load_pnpm_store() {
  local status=0 store
  dc_pnpm_store_loaded=1
  dc_pnpm_store_failed=0
  dc_pnpm_store=""
  command -v pnpm >/dev/null 2>&1 || return 0
  dc_query "pnpm store path" pnpm store path || status=$?
  store="$(head -n 1 "$dc_output" 2>/dev/null || true)"
  case "$status:$store" in
    0:/*[[:cntrl:]]*) ;;
    0:/*)
      if dc_canonicalize "$store"; then
        dc_pnpm_store="$dc_canonical"
        return 0
      fi
      ;;
  esac
  dc_pnpm_store_failed=1
  dc_pnpm_note="pnpm's store location could not be read, so only its usual locations and shape are recognized."
}

dc_work=""
dc_pnpm_note=""
dc_on_exit() {
  local status=$?
  trap - EXIT
  case "$status" in
    129 | 130 | 143)
      echo "Disk cleanup was interrupted. A step that had already started may have finished part of its work." >&2
      ;;
    125)
      echo "Disk cleanup stopped because a process could not be stopped, and it may still be running. A step that had already started may have finished part of its work." >&2
      ;;
    0) ;;
    *)
      if [[ -n "${dc_active_title:-}" && -n "$dc_work" ]]; then
        set +e
        printf '  %s: its check stopped unexpectedly (exit %s), so no later step ran.\n' "$dc_active_title" "$status"
        dc_active_title=""
        dc_lock_release
        dc_report
        echo
        printf 'Disk cleanup finished with a failed check. A steps file must guard what it runs in a plan.\n'
        status=1
      elif [[ "${dc_finished:-0}" -ne 1 && -n "$dc_work" ]]; then
        echo "Disk cleanup stopped unexpectedly (exit $status). A step that had already started may have finished part of its work." >&2
      fi
      ;;
  esac
  dc_lock_release || true
  [[ -z "$dc_work" ]] || rm -rf -- "$dc_work" || true
  exit "$status"
}

cmd_run() {
  # Root would leave root-owned files in this user's caches, and HOME could be anyone's.
  if [[ "$(id -u 2>/dev/null || echo unknown)" == 0 ]]; then
    echo "disk-cleanup: run this as your own user. Steps use sudo -n where they need it. Nothing was changed." >&2
    exit 1
  fi
  dc_load_steps
  trap dc_on_exit EXIT
  trap 'exit 129' HUP
  trap 'exit 130' INT
  trap 'exit 143' TERM
  # Cleanup never downloads a package manager or a tool, whatever a shim would do.
  export COREPACK_ENABLE_NETWORK=0 MISE_OFFLINE=1 MISE_AUTO_INSTALL=0 MISE_EXEC_AUTO_INSTALL=0 \
    MISE_NOT_FOUND_AUTO_INSTALL=0 MISE_TASK_RUN_AUTO_INSTALL=0
  if ! dc_work="$(mktemp -d "${TMPDIR:-/tmp}/groundwork-disk-cleanup.XXXXXX" 2>/dev/null)"; then
    dc_work=""
    echo "disk-cleanup: could not create a temporary folder, which often means the disk is full. Nothing was changed." >&2
    df -Pk "$HOME" >&2 || true
    exit 1
  fi
  if declare -F dc_adapter_prepare >/dev/null; then
    dc_adapter_prepare || echo "  The steps file's setup did not finish, so a tool may be found differently."
  fi
  if [[ "$dc_mode" == report-only ]]; then
    dc_report
    dc_finished=1
    return 0
  fi
  dc_load_pnpm_store
  if [[ "$dc_mode" == dry-run ]]; then
    echo "Disk cleanup (dry run: nothing is changed)"
  else
    echo "Disk cleanup"
  fi
  [[ -z "$dc_pnpm_note" ]] || printf '  %s\n' "$dc_pnpm_note"
  dc_refresh_lanes
  if [[ "$dc_lanes_active" -eq 1 ]]; then
    printf '  Docker and tool-cache steps stand down because %s.\n' "$dc_lane_summary"
  fi
  dc_auto_phase
  dc_ask_phase
  dc_report
  dc_finished=1
  if [[ "$dc_failed" -gt 0 ]]; then
    echo
    printf 'Disk cleanup finished with %s failed step(s): %s\n' "$dc_failed" "$dc_failed_names"
    return 1
  fi
}

# ---- Main ----------------------------------------------------------------------

main() {
  [[ "$#" -gt 0 ]] || {
    usage >&2
    exit 64
  }
  local subcommand="$1"
  shift
  case "$subcommand" in
    -h | --help)
      usage
      exit 0
      ;;
    run) parse_run_args "$@" ;;
    never-touch)
      [[ "$#" -eq 0 ]] || die_usage "never-touch takes no arguments."
      ;;
    check-path)
      [[ "$#" -gt 0 ]] || die_usage "check-path needs at least one path."
      ;;
    check-command | test-lanes) ;;
    *) die_usage "unknown command: $subcommand" ;;
  esac
  [[ -n "${HOME:-}" ]] || {
    echo "disk-cleanup: HOME is not set. Nothing was changed." >&2
    exit 1
  }
  case "$HOME" in
    /*) ;;
    *)
      echo "disk-cleanup: HOME must be an absolute path. Nothing was changed." >&2
      exit 1
      ;;
  esac
  case "${BASH_SOURCE[0]}" in
    */*) dc_root="${BASH_SOURCE[0]%/*}" ;;
    *) dc_root="." ;;
  esac
  dc_root="$(cd -P -- "$dc_root" && pwd -P)"
  dc_load_policy
  # shellcheck source=shared-steps.sh
  . "$dc_root/shared-steps.sh"
  case "$subcommand" in
    run | never-touch | check-path | check-command)
      if ! dc_never_touch_readable; then
        echo "disk-cleanup: the never-touch list is missing or empty: $dc_root/never-touch.tsv. Nothing was changed." >&2
        exit 1
      fi
      ;;
  esac
  case "$subcommand" in
    run | check-command) dc_declare_shared_commands ;;
  esac
  case "$subcommand" in
    run) cmd_run ;;
    never-touch) cmd_never_touch ;;
    check-path) cmd_check_path "$@" ;;
    check-command) cmd_check_command "$@" ;;
    test-lanes) cmd_test_lanes "$@" ;;
  esac
}

main "$@"
