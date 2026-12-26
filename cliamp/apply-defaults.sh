#!/usr/bin/env bash
# bash 3.2+. Merge missing keys from a simple defaults TOML file into a cliamp
# config. No Python, no network, and no default path: the caller passes both
# files. macOS stock bash 3.2 is the minimum (no associative arrays).
#
# Exit codes:
#   0   created, updated, already complete, or cliamp is not on PATH
#   64  invalid arguments
#   78  config left byte for byte unchanged; the shape is not safe to merge
#   1   another error (bad defaults file, or the write failed)
#
# A symbolic link config is a 78, not a write-through. Renaming a temp file
# onto the link would replace the link with a regular file. Following the
# link would write whatever path it points at.
#
# A new file is mode 0600. A directory this command creates is mode 0700.
# An existing file keeps its mode. The same config file is where cliamp
# stores tokens, so a new file is not world-readable.

set -eu
set -o pipefail
LC_ALL=C
export LC_ALL

prog=${0##*/}
config_path=
defaults_path=
tmp=

cleanup() {
  if [ -n "${tmp}" ]; then
    rm -f -- "$tmp"
    tmp=
  fi
}
trap cleanup EXIT
trap 'cleanup; exit 130' INT
trap 'cleanup; exit 143' TERM

usage() {
  printf '%s: usage: %s --config <path> --defaults <path>\n' "$prog" "$prog" >&2
  exit 64
}

die() {
  printf '%s: %s\n' "$prog" "$2" >&2
  exit "$1"
}

fail78() {
  printf '%s: left %s unchanged. %s Run again after you fix that, with: %s --config %s --defaults %s\n' \
    "$prog" "$config_path" "$1" "$prog" "$config_path" "$defaults_path" >&2
  exit 78
}

show_help() {
  cat <<EOF
Usage: ${prog} --config <path> --defaults <path>

Add keys that are missing from a cliamp config file. The defaults file is a
simple TOML file of tables and keys. This command installs nothing and does
not choose a config path. Pass both paths yourself.

Exit status:
  0   the config was created or updated, it already had every key, or cliamp is not on PATH
  64  the arguments are invalid
  78  the config was left unchanged because merging it would not be safe
  1   another error, such as a missing defaults file or a write failure

When cliamp is not on PATH, the config is not created or changed.
A status of 78 means the file is byte for byte the same. Fix the shape named
in the message, then run the same command again. A setup script can warn on
78 and continue. Status 64 and 1 mean the arguments or the filesystem are
wrong.

A new config file is mode 0600. Directories this command creates are mode
0700. An existing file keeps its mode. A symbolic link is left unchanged.
EOF
}

trim() {
  local s="$1"
  s="${s#"${s%%[![:space:]]*}"}"
  s="${s%"${s##*[![:space:]]}"}"
  printf '%s' "$s"
}

is_blank_text() {
  local t
  t=$(trim "$1")
  [ -z "$t" ]
}

# Walk one line. Text inside quotes is left out of scan_code, so a "#" or a
# bracket in a string is not structure. An unclosed quote, or """ / ''',
# makes every later line unsafe for a line reader.
scan_line() {
  local line="$1"
  local i=0 len=${#line} c rest
  local in_d=0 in_s=0
  local code=""
  scan_status=ok
  scan_code=""
  while [ "$i" -lt "$len" ]; do
    c=${line:$i:1}
    if [ "$in_d" -eq 1 ]; then
      if [ "$c" = "\\" ]; then
        i=$((i + 2))
        continue
      fi
      if [ "$c" = '"' ]; then
        code="${code}\"\""
        in_d=0
      fi
      i=$((i + 1))
      continue
    fi
    if [ "$in_s" -eq 1 ]; then
      if [ "$c" = "'" ]; then
        code="${code}''"
        in_s=0
      fi
      i=$((i + 1))
      continue
    fi
    if [ "$c" = "#" ]; then
      break
    fi
    if [ "$c" = '"' ]; then
      rest=${line:$i:3}
      if [ "$rest" = '"""' ]; then
        scan_status=multiline
        return 0
      fi
      in_d=1
      i=$((i + 1))
      continue
    fi
    if [ "$c" = "'" ]; then
      rest=${line:$i:3}
      if [ "$rest" = "'''" ]; then
        scan_status=multiline
        return 0
      fi
      in_s=1
      i=$((i + 1))
      continue
    fi
    code="${code}${c}"
    i=$((i + 1))
  done
  if [ "$in_d" -eq 1 ] || [ "$in_s" -eq 1 ]; then
    scan_status=unclosed
    return 0
  fi
  scan_code=$code
}

brackets_balanced() {
  local s="$1"
  local i=0 len=${#s} c
  local open_curly=0 open_square=0
  while [ "$i" -lt "$len" ]; do
    c=${s:$i:1}
    case "$c" in
      "{") open_curly=$((open_curly + 1)) ;;
      "}") open_curly=$((open_curly - 1)) ;;
      "[") open_square=$((open_square + 1)) ;;
      "]") open_square=$((open_square - 1)) ;;
    esac
    if [ "$open_curly" -lt 0 ] || [ "$open_square" -lt 0 ]; then
      return 1
    fi
    i=$((i + 1))
  done
  [ "$open_curly" -eq 0 ] && [ "$open_square" -eq 0 ]
}

section_index() {
  local name="$1" i=0
  while [ "$i" -lt "$sec_count" ]; do
    if [ "${sec_name[$i]}" = "$name" ]; then
      printf '%s' "$i"
      return 0
    fi
    i=$((i + 1))
  done
  printf '%s' "-1"
}

require_value() {
  [ "$#" -ge 1 ] || usage
  case "$1" in
    ""|-*) usage ;;
  esac
}

parse_args() {
  local arg
  # Help wins even when other arguments are present, and it reads no files.
  for arg in "$@"; do
    case "$arg" in
      --help|-h)
        show_help
        exit 0
        ;;
    esac
  done
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --config)
        shift
        require_value ${1+"$1"}
        [ -n "$config_path" ] && usage
        config_path=$1
        ;;
      --config=*)
        require_value "${1#--config=}"
        [ -n "$config_path" ] && usage
        config_path=${1#--config=}
        ;;
      --defaults)
        shift
        require_value ${1+"$1"}
        [ -n "$defaults_path" ] && usage
        defaults_path=$1
        ;;
      --defaults=*)
        require_value "${1#--defaults=}"
        [ -n "$defaults_path" ] && usage
        defaults_path=${1#--defaults=}
        ;;
      --)
        usage
        ;;
      -*)
        usage
        ;;
      *)
        usage
        ;;
    esac
    shift
  done
  [ -n "$config_path" ] && [ -n "$defaults_path" ] || usage
  if [ "$config_path" = "$defaults_path" ]; then
    die 1 "config and defaults are the same path"
  fi
}

# Comments, blank lines, [name], and key = value only. A bad defaults file
# is exit 1 and does not touch the config.
parse_defaults() {
  local line trimmed lineno=0 pending="" in_section=-1
  local name lhs keyn value k start
  local header_re='^\[[A-Za-z0-9_-]+\]$'
  local key_re='^[A-Za-z0-9_-]+[[:space:]]*=[[:space:]]*.+$'
  sec_count=0
  key_count=0
  if [ ! -f "$defaults_path" ] || [ ! -r "$defaults_path" ]; then
    die 1 "cannot read defaults file ${defaults_path}"
  fi
  while IFS= read -r line || [ -n "$line" ]; do
    lineno=$((lineno + 1))
    case "$line" in
      *$'\r'*) die 1 "defaults file ${defaults_path} must use LF newlines (line ${lineno})" ;;
    esac
    case "$line" in
      *'"""'*|*"'''"*) die 1 "defaults file ${defaults_path} is not a simple table file (line ${lineno})" ;;
    esac
    trimmed=$(trim "$line")
    if [ -z "$trimmed" ]; then
      pending=""
      continue
    fi
    case "$trimmed" in
      \#*)
        if [ -n "$pending" ]; then
          pending="${pending}"$'\n'"${trimmed}"
        else
          pending=$trimmed
        fi
        continue
        ;;
    esac
    if [[ "$trimmed" =~ $header_re ]]; then
      name=${trimmed#[}
      name=${name%]}
      if [ "$(section_index "$name")" != "-1" ]; then
        die 1 "defaults file ${defaults_path} repeats [${name}] (line ${lineno})"
      fi
      sec_name[sec_count]=$name
      sec_comment[sec_count]=$pending
      sec_key_start[sec_count]=$key_count
      sec_key_count[sec_count]=0
      has_header[sec_count]=0
      header_line_of[sec_count]=0
      dotted_root[sec_count]=0
      sub_introduced[sec_count]=0
      in_section=$sec_count
      sec_count=$((sec_count + 1))
      pending=""
      continue
    fi
    if [[ "$trimmed" =~ $key_re ]]; then
      if [ "$in_section" -lt 0 ]; then
        die 1 "defaults file ${defaults_path} has a key before a table (line ${lineno})"
      fi
      lhs=$(trim "${trimmed%%=*}")
      value=$(trim "${trimmed#*=}")
      case "$lhs" in
        *.*) die 1 "defaults file ${defaults_path} is not a simple table file (line ${lineno})" ;;
      esac
      case "$value" in
        *"{"*|*"["*|*'"""'*|*"'''"*)
          die 1 "defaults file ${defaults_path} is not a simple table file (line ${lineno})"
          ;;
      esac
      keyn=$lhs
      start=${sec_key_start[$in_section]}
      k=0
      while [ "$k" -lt "${sec_key_count[$in_section]}" ]; do
        if [ "${key_name[$((start + k))]}" = "$keyn" ]; then
          die 1 "defaults file ${defaults_path} repeats ${keyn} (line ${lineno})"
        fi
        k=$((k + 1))
      done
      key_name[key_count]=$keyn
      key_line[key_count]=$(trim "$line")
      key_present[key_count]=0
      key_count=$((key_count + 1))
      sec_key_count[in_section]=$((sec_key_count[in_section] + 1))
      pending=""
      continue
    fi
    die 1 "defaults file ${defaults_path} is not a simple table file (line ${lineno})"
  done < "$defaults_path"
  if [ "$key_count" -eq 0 ]; then
    die 1 "defaults file ${defaults_path} has no keys"
  fi
  local s=0
  while [ "$s" -lt "$sec_count" ]; do
    if [ "${sec_key_count[$s]}" -eq 0 ]; then
      die 1 "defaults file ${defaults_path} has an empty [${sec_name[$s]}] table"
    fi
    s=$((s + 1))
  done
}

file_mode() {
  local path="$1" mode
  # macOS stat -f succeeds. GNU stat treats -f as --file-system and rejects
  # this format, so the second command reads the permission bits.
  mode=$(stat -f '%OLp' "$path" 2>/dev/null) || mode=$(stat -c '%a' "$path") || return 1
  printf '%s' "$mode"
}

ensure_parent() {
  local dir next i
  dir=$(dirname -- "$1")
  if [ -d "$dir" ]; then
    return 0
  fi
  parent_missing=()
  while [ ! -d "$dir" ]; do
    if [ -e "$dir" ]; then
      die 1 "a parent of ${1} exists and is not a directory"
    fi
    parent_missing[${#parent_missing[@]}]="$dir"
    next=$(dirname -- "$dir")
    if [ "$next" = "$dir" ]; then
      die 1 "cannot create a parent of ${1}"
    fi
    dir=$next
  done
  i=${#parent_missing[@]}
  while [ "$i" -gt 0 ]; do
    i=$((i - 1))
    mkdir -m 700 -- "${parent_missing[$i]}"
  done
}

# BSD grep treats a NUL pattern as empty and matches every file. Compare byte
# counts before and after stripping NUL bytes without writing to disk.
file_has_nul() {
  local raw stripped
  raw=$(wc -c < "$1") || die 1 "cannot read ${1}"
  stripped=$(tr -d '\000' < "$1" | wc -c) || die 1 "cannot read ${1}"
  [ "$((raw))" -ne "$((stripped))" ]
}

mark_key_present() {
  local sec="$1" name="$2" k=0 start
  start=${sec_key_start[$sec]}
  while [ "$k" -lt "${sec_key_count[$sec]}" ]; do
    if [ "${key_name[$((start + k))]}" = "$name" ]; then
      key_present[start + k]=1
    fi
    k=$((k + 1))
  done
}

remember_header() {
  local name="$1" lineno="$2"
  if [ "$first_header_line" -eq 0 ]; then
    first_header_line=$lineno
  fi
  header_at[${#header_at[@]}]=$lineno
  header_name[${#header_name[@]}]=$name
  header_count=$((header_count + 1))
}

# Read the user's config. On an unsafe shape, exit 78 before any temp file.
scan_config() {
  local line trimmed lineno=0 lhs first rest idx name parent current_name
  local key_re='^[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)*[[:space:]]*='
  local table_re='^[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)*$'
  local seen_header=0 last_byte
  config_lines=()
  header_at=()
  header_name=()
  header_count=0
  first_header_line=0
  ends_nl=1
  config_count=0
  if [ -s "$config_path" ]; then
    last_byte=$(tail -c 1 "$config_path" || printf 'x')
    if [ -n "$last_byte" ]; then
      ends_nl=0
    fi
  fi
  if file_has_nul "$config_path"; then
    fail78 "It contains a NUL byte."
  fi
  while IFS= read -r line || [ -n "$line" ]; do
    lineno=$((lineno + 1))
    if [ "$lineno" -eq 1 ]; then
      case "$line" in
        $'\xef\xbb\xbf'*) fail78 "It starts with a UTF-8 BOM." ;;
      esac
    fi
    case "$line" in
      *$'\r'*) fail78 "It uses CR or CRLF line endings." ;;
    esac
    config_lines[${#config_lines[@]}]="$line"
    scan_line "$line"
    case "$scan_status" in
      multiline) fail78 "Line ${lineno} starts or contains a multi-line string (\"\"\" or ''')." ;;
      unclosed) fail78 "Line ${lineno} has an unclosed quote, so later lines are not safe to read." ;;
    esac
    trimmed=$(trim "$scan_code")
    if [ -z "$trimmed" ]; then
      continue
    fi
    if [[ "$trimmed" =~ ^\[\[[^]]*\]\]$ ]]; then
      name=${trimmed#[[}
      name=${name%]]}
      name=$(trim "$name")
      case "$name" in
        *\"*|*"'"*) fail78 "Line ${lineno} has a quoted table header." ;;
      esac
      if ! [[ "$name" =~ $table_re ]]; then
        fail78 "Line ${lineno} has a table header this helper cannot read."
      fi
      parent=${name%%.*}
      idx=$(section_index "$parent")
      if [ "$idx" != "-1" ]; then
        fail78 "Line ${lineno} has an array table for [${parent}]."
      fi
      seen_header=1
      remember_header "$name" "$lineno"
      continue
    fi
    if [[ "$trimmed" =~ ^\[[^]]*\]$ ]]; then
      name=${trimmed#[}
      name=${name%]}
      name=$(trim "$name")
      case "$name" in
        *\"*|*"'"*) fail78 "Line ${lineno} has a quoted table header." ;;
      esac
      if ! [[ "$name" =~ $table_re ]]; then
        fail78 "Line ${lineno} has a table header this helper cannot read."
      fi
      seen_header=1
      remember_header "$name" "$lineno"
      parent=${name%%.*}
      idx=$(section_index "$parent")
      if [ "$idx" != "-1" ]; then
        if [ "$name" = "$parent" ]; then
          if [ "${dotted_root[$idx]}" -eq 1 ]; then
            fail78 "It defines [${name}] and also uses dotted keys for that table."
          fi
          if [ "${has_header[$idx]}" -eq 1 ]; then
            fail78 "It defines [${name}] more than once."
          fi
          has_header[idx]=1
          header_line_of[idx]=$lineno
        else
          sub_introduced[idx]=1
        fi
      fi
      continue
    fi
    case "$trimmed" in
      \"*|\'*) fail78 "Line ${lineno} has a quoted key." ;;
    esac
    if ! [[ "$trimmed" =~ $key_re ]]; then
      fail78 "Line ${lineno} is not a simple key, comment, or table header."
    fi
    if ! brackets_balanced "$trimmed"; then
      fail78 "Line ${lineno} has an unclosed '{' or '[' so later lines are not safe to read."
    fi
    lhs=$(trim "${trimmed%%=*}")
    case "$lhs" in
      *.*)
        first=${lhs%%.*}
        rest=${lhs#*.}
        idx=$(section_index "$first")
        if [ "$idx" != "-1" ] && [ "$seen_header" -eq 1 ]; then
          current_name=${header_name[$((header_count - 1))]}
          if [ "$current_name" = "$first" ]; then
            fail78 "Line ${lineno} uses a dotted key inside [${first}]."
          fi
        fi
        if [ "$idx" != "-1" ] && [ "$seen_header" -eq 0 ]; then
          dotted_root[idx]=1
          case "$rest" in
            *.*) ;;
            *) mark_key_present "$idx" "$rest" ;;
          esac
        fi
        ;;
      *)
        idx=$(section_index "$lhs")
        if [ "$idx" != "-1" ] && [ "$seen_header" -eq 0 ]; then
          fail78 "It assigns ${lhs} with an inline table or a direct value."
        fi
        if [ "$seen_header" -eq 1 ]; then
          current_name=${header_name[$((header_count - 1))]}
          idx=$(section_index "$current_name")
          if [ "$idx" != "-1" ] && [ "$current_name" = "${sec_name[$idx]}" ]; then
            mark_key_present "$idx" "$lhs"
          fi
        fi
        ;;
    esac
  done < "$config_path"
  config_count=${#config_lines[@]}
}

section_missing_keys() {
  local sec="$1" k=0 start
  start=${sec_key_start[$sec]}
  while [ "$k" -lt "${sec_key_count[$sec]}" ]; do
    if [ "${key_present[$((start + k))]}" -eq 0 ]; then
      return 0
    fi
    k=$((k + 1))
  done
  return 1
}

last_nonblank_between() {
  local from="$1" to="$2" i pos=0
  i=$from
  while [ "$i" -le "$to" ]; do
    if ! is_blank_text "${config_lines[$((i - 1))]}"; then
      pos=$i
    fi
    i=$((i + 1))
  done
  if [ "$pos" -eq 0 ]; then
    pos=$from
  fi
  printf '%s' "$pos"
}

append_mid() {
  local at="$1" text="$2"
  if [ "$at" -le 0 ]; then
    prefix_insert="${prefix_insert}${text}"
  else
    mid_insert[at]="${mid_insert[at]:-}${text}"
  fi
}

plan_merge() {
  local sec=0 k start pos h end_line limit i block
  local dotted_line first_append=1
  needs_write=0
  prefix_insert=""
  end_insert=""
  mid_insert=()
  while [ "$sec" -lt "$sec_count" ]; do
    if ! section_missing_keys "$sec"; then
      sec=$((sec + 1))
      continue
    fi
    needs_write=1
    if [ "${has_header[$sec]}" -eq 1 ]; then
      h=${header_line_of[$sec]}
      end_line=$config_count
      i=0
      while [ "$i" -lt "$header_count" ]; do
        if [ "${header_at[$i]}" -gt "$h" ]; then
          end_line=$((header_at[i] - 1))
          break
        fi
        i=$((i + 1))
      done
      pos=$(last_nonblank_between "$h" "$end_line")
      start=${sec_key_start[$sec]}
      k=0
      while [ "$k" -lt "${sec_key_count[$sec]}" ]; do
        if [ "${key_present[$((start + k))]}" -eq 0 ]; then
          append_mid "$pos" "${key_line[$((start + k))]}"$'\n'
        fi
        k=$((k + 1))
      done
    elif [ "${dotted_root[$sec]}" -eq 1 ] || [ "${sub_introduced[$sec]}" -eq 1 ]; then
      limit=$config_count
      if [ "$first_header_line" -gt 0 ]; then
        limit=$((first_header_line - 1))
      fi
      if [ "$limit" -lt 1 ]; then
        pos=0
      else
        pos=$(last_nonblank_between 1 "$limit")
        if is_blank_text "${config_lines[$((pos - 1))]}"; then
          pos=0
        fi
      fi
      start=${sec_key_start[$sec]}
      k=0
      while [ "$k" -lt "${sec_key_count[$sec]}" ]; do
        if [ "${key_present[$((start + k))]}" -eq 0 ]; then
          dotted_line="${sec_name[$sec]}.${key_line[$((start + k))]}"
          append_mid "$pos" "${dotted_line}"$'\n'
        fi
        k=$((k + 1))
      done
    else
      block=""
      if [ -n "${sec_comment[$sec]}" ]; then
        block="${sec_comment[$sec]}"$'\n'
      fi
      block="${block}[${sec_name[$sec]}]"$'\n'
      start=${sec_key_start[$sec]}
      k=0
      while [ "$k" -lt "${sec_key_count[$sec]}" ]; do
        block="${block}${key_line[$((start + k))]}"$'\n'
        k=$((k + 1))
      done
      if [ "$first_append" -eq 0 ]; then
        end_insert="${end_insert}"$'\n'
      fi
      first_append=0
      end_insert="${end_insert}${block}"
    fi
    sec=$((sec + 1))
  done
}

build_output() {
  local i=1 line out=""
  if [ -n "$prefix_insert" ]; then
    out=$prefix_insert
  fi
  while [ "$i" -le "$config_count" ]; do
    line=${config_lines[$((i - 1))]}
    out="${out}${line}"
    if [ "$i" -lt "$config_count" ] || [ "$ends_nl" -eq 1 ]; then
      out="${out}"$'\n'
    elif [ -n "${mid_insert[$i]:-}" ] || [ -n "$end_insert" ]; then
      out="${out}"$'\n'
    fi
    if [ -n "${mid_insert[$i]:-}" ]; then
      out="${out}${mid_insert[$i]}"
    fi
    i=$((i + 1))
  done
  if [ -n "$end_insert" ]; then
    # One blank line before an appended section, unless the file already ends
    # on a blank line. A file whose only content is one newline already does.
    if [ "$config_count" -gt 0 ]; then
      case "$out" in
        *$'\n\n'|$'\n') ;;
        *) out="${out}"$'\n' ;;
      esac
    fi
    out="${out}${end_insert}"
  fi
  printf '%s' "$out"
}

create_new() {
  ensure_parent "$config_path"
  local dir
  dir=$(dirname -- "$config_path")
  tmp=$(mktemp "${dir}/.cliamp-apply-defaults.XXXXXX") || die 1 "cannot create a temporary file in ${dir}"
  cat -- "$defaults_path" > "$tmp"
  chmod 600 "$tmp" || die 1 "cannot set the mode on the temporary file"
  mv -f "$tmp" "$config_path" || die 1 "cannot replace ${config_path}"
  tmp=
  printf '%s: created %s\n' "$prog" "$config_path" >&2
}

merge_existing() {
  local mode dir
  if [ -L "$config_path" ]; then
    fail78 "It is a symbolic link. Pass the real file as --config. Replacing the link would turn it into a regular file."
  fi
  if [ -d "$config_path" ]; then
    die 1 "${config_path} is a directory"
  fi
  if [ ! -f "$config_path" ]; then
    die 1 "${config_path} is not a regular file"
  fi
  if [ ! -r "$config_path" ]; then
    die 1 "cannot read ${config_path}"
  fi
  scan_config
  plan_merge
  if [ "$needs_write" -eq 0 ]; then
    printf '%s: nothing changed in %s\n' "$prog" "$config_path" >&2
    return 0
  fi
  mode=$(file_mode "$config_path") || die 1 "cannot read the mode of ${config_path}"
  dir=$(dirname -- "$config_path")
  tmp=$(mktemp "${dir}/.cliamp-apply-defaults.XXXXXX") || die 1 "cannot create a temporary file in ${dir}"
  build_output > "$tmp"
  if cmp -s "$tmp" "$config_path"; then
    rm -f -- "$tmp"
    tmp=
    printf '%s: nothing changed in %s\n' "$prog" "$config_path" >&2
    return 0
  fi
  chmod "$mode" "$tmp" || die 1 "cannot set the mode on the temporary file"
  mv -f "$tmp" "$config_path" || die 1 "cannot replace ${config_path}"
  tmp=
  printf '%s: updated %s\n' "$prog" "$config_path" >&2
}

main() {
  parse_args "$@"
  parse_defaults
  if ! command -v cliamp >/dev/null 2>&1; then
    printf '%s: cliamp is not on PATH. Left the config unchanged.\n' "$prog" >&2
    exit 0
  fi
  if [ -e "$config_path" ] || [ -L "$config_path" ]; then
    merge_existing
  else
    create_new
  fi
}

main "$@"
