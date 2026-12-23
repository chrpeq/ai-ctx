#!/usr/bin/env bash
# ai-ctx: keep every AI client's instruction file generated from one rules template,
# and prove it stays that way.
#
#   ai-ctx.sh [--config FILE] sync     render the template, refuse an incomplete body, write
#                                      one stamped copy per client file (and the Antigravity
#                                      guard, source and hook when configured)
#   ai-ctx.sh [--config FILE] check    verify every generated file against its stamp, the other
#                                      copies, the current template and includes, the configured
#                                      settings keys and path rules; one summary line
#   ai-ctx.sh [--config FILE] render   print the rendered body (no stamp, no writes)
#
# Exit status: 0 in sync / written, 1 drift found, 2 usage, 3 configuration or template
# error, 4 sync refused by the completeness guard, 5 a write failed or the Antigravity
# delivery was refused before anything was written. -h/--help prints usage and exits 0.
#
# Configuration is a Bash file of declarations (see examples/ai-ctx.conf). Lookup order:
# --config FILE, $AI_CTX_CONFIG, ${XDG_CONFIG_HOME:-$HOME/.config}/ai-ctx/ai-ctx.conf.
#
# AI_CTX_ROOT=<dir> prefixes every absolute path the configuration names (and the default
# configuration path) before it is read or written, so a whole home directory can be
# simulated under <dir>. Generated content never contains the prefix: a file produced under
# AI_CTX_ROOT is byte-identical to the one a real run would write.
set -u

ROOT="${AI_CTX_ROOT:-}"; ROOT="${ROOT%/}"  # a trailing slash would double up in every path
SELF="$(readlink -f "${BASH_SOURCE[0]}")"
LIB="${AI_CTX_LIB:-${SELF%/*}/lib}"
PY="${AI_CTX_PYTHON:-python3}"

E_DRIFT=1 E_USAGE=2 E_CONFIG=3 E_WRITE=5  # 4 (guard refusal) is returned by rulebook.py build

fail() { printf 'ai-ctx: %s: %s\n' "$2" "$3" >&2; exit "$1"; }
rooted() { printf '%s%s' "$ROOT" "$1"; }
need_abs() { [[ "$2" == /* ]] || fail "$E_CONFIG" CONFIG "$1 must be an absolute path: '$2'"; }

# --- configuration declarations (called while the config file is sourced) -------------
TEMPLATE="" ESTATE="" AGY_GLOBAL="" AGY_SOURCE="" AGY_HOOKS="" AGY_HOOK_CMD=""
SHIMS=() SETTINGS=() ABSENT=() PRESENT=() RENDER_ARGS=() GUARD_ARGS=() INCLUDES=()
T=$'\t'  # field separator inside SETTINGS entries; a declaration may not contain one
# check results: do_check and check_settings fill these, do_check prints them.
DRIFT=() SETTINGS_RESULT="0/0"

template()  { [ $# -eq 1 ] || fail "$E_CONFIG" CONFIG "template takes one path"; need_abs template "$1"
              [ -z "$TEMPLATE" ] || fail "$E_CONFIG" CONFIG "template declared twice"; TEMPLATE="$1"; }
shim()      { [ $# -eq 1 ] || fail "$E_CONFIG" CONFIG "shim takes one path"; need_abs shim "$1"; SHIMS+=("$1"); }
need_name() { [ $# -eq 3 ] || fail "$E_CONFIG" CONFIG "$1 takes NAME and one more argument"
              [[ "$2" =~ ^[A-Z][A-Z0-9_]*$ ]] || fail "$E_CONFIG" CONFIG "$1 name must match [A-Z][A-Z0-9_]*: '$2'"; }
value()     { need_name value "$@"; RENDER_ARGS+=(--set "$1=$2"); }
include()   { need_name include "$@"; need_abs include "$2"; INCLUDES+=("$1=$2"); }
setting()   { [ $# -eq 3 ] || fail "$E_CONFIG" CONFIG "setting takes FILE 'jq expression' 'label'"; need_abs setting "$1"
              case "$1$2$3" in *"$T"*) fail "$E_CONFIG" CONFIG "setting fields may not contain a tab: '$3'" ;; esac
              SETTINGS+=("$1$T$2$T$3"); }
absent()    { [ $# -eq 1 ] || fail "$E_CONFIG" CONFIG "absent takes one path"; need_abs absent "$1"; ABSENT+=("$1"); }
present()   { [ $# -eq 1 ] || fail "$E_CONFIG" CONFIG "present takes one path"; need_abs present "$1"; PRESENT+=("$1"); }
estate()    { [ $# -eq 1 ] || fail "$E_CONFIG" CONFIG "estate takes one manifest path"; need_abs estate "$1"; ESTATE="$1"; }
antigravity() {
  [ $# -eq 4 ] || fail "$E_CONFIG" CONFIG "antigravity takes GLOBAL_FILE SOURCE_FILE HOOKS_FILE 'HOOK COMMAND'"
  need_abs "antigravity global file" "$1"; need_abs "antigravity source file" "$2"; need_abs "antigravity hooks file" "$3"
  AGY_GLOBAL="$1" AGY_SOURCE="$2" AGY_HOOKS="$3" AGY_HOOK_CMD="$4"
}
guard() {
  case "${1:-}" in
    min-rules)  [[ "${2:-}" =~ ^[0-9]+$ ]] || fail "$E_CONFIG" CONFIG "guard min-rules takes a number"; GUARD_ARGS+=(--min-rules "$2") ;;
    principles) [ $# -eq 3 ] || fail "$E_CONFIG" CONFIG "guard principles takes PREFIX COUNT"
                [[ "$3" =~ ^[1-9][0-9]*$ ]] || fail "$E_CONFIG" CONFIG "guard principles COUNT must be a positive number"; GUARD_ARGS+=(--principle-prefix "$2" --principle-count "$3") ;;
    heading)    [ $# -eq 2 ] || fail "$E_CONFIG" CONFIG "guard heading takes one line"; GUARD_ARGS+=(--heading "$2") ;;
    *) fail "$E_CONFIG" CONFIG "guard takes min-rules, principles or heading: '${1:-}'" ;;
  esac
}

load_config() {
  local file="$1"
  [ -r "$file" ] || fail "$E_CONFIG" CONFIG "configuration unreadable: $file"
  # A misspelt declaration or any failing command must stop the run, not print
  # "command not found" and carry on with a partial configuration.
  # shellcheck disable=SC2317  # invoked by Bash, not by this script
  command_not_found_handle() { printf 'ai-ctx: CONFIG: unknown declaration %s\n' "$1" >&2; return 127; }
  trap 'fail "$E_CONFIG" CONFIG "configuration failed at $file line $LINENO"' ERR
  # shellcheck source=/dev/null
  . "$file"
  trap - ERR
  unset -f command_not_found_handle
  [ -n "$TEMPLATE" ] || fail "$E_CONFIG" CONFIG "no 'template' declared in $file"
  [ "${#SHIMS[@]}" -gt 0 ] || fail "$E_CONFIG" CONFIG "no 'shim' declared in $file"
  local i; for i in "${INCLUDES[@]}"; do RENDER_ARGS+=(--include "${i%%=*}=$(rooted "${i#*=}")"); done
  RENDER_ARGS=("$(rooted "$TEMPLATE")" "${RENDER_ARGS[@]}")
}

rb() { "$PY" "$LIB/rulebook.py" "$@"; }

gen_time() {
  if [ -n "${SOURCE_DATE_EPOCH:-}" ]; then date -u -d "@$SOURCE_DATE_EPOCH" +%Y%m%dT%H%M%SZ
  else date -u +%Y%m%dT%H%M%SZ; fi
}

agy() {  # agy_context.py ACTION [SOURCE], with the configured paths and guard; SOURCE defaults to the first client file
  "$PY" "$LIB/agy_context.py" "$1" --source "${2:-$(rooted "${SHIMS[0]}")}" \
    --global-file "$(rooted "$AGY_GLOBAL")" --source-file "$(rooted "$AGY_SOURCE")" \
    --hooks-file "$(rooted "$AGY_HOOKS")" --hook-command "$AGY_HOOK_CMD" \
    --logical-source "$AGY_SOURCE" "${GUARD_ARGS[@]}"
}
json_errors() { "$PY" -c 'import json,sys; print("; ".join(json.load(sys.stdin).get("errors", [])))'; }

do_render() { rb render "${RENDER_ARGS[@]}"; local s=$?; [ "$s" -eq 0 ] || exit "$s"; }

do_sync() {
  local content s f out ref n=0
  # The trailing x keeps the final newline through command substitution.
  content="$(rb build "${RENDER_ARGS[@]}" "${GUARD_ARGS[@]}" --gen "$(gen_time)" --label "$TEMPLATE" && printf x)"; s=$?
  [ "$s" -eq 0 ] || exit "$s"
  content="${content%x}"
  if [ -n "$AGY_GLOBAL" ]; then
    # Every Antigravity refusal (symlinked output path, competing rule file, second handler,
    # unreadable hooks file) is knowable now, so it is checked before any client file changes.
    out="$(printf '%s' "$content" | agy plan -)" || fail "$E_WRITE" WRITE "Antigravity delivery refused, nothing written: $(json_errors <<< "$out")"
  fi
  for f in "${SHIMS[@]}"; do
    out="$(rooted "$f")"
    mkdir -p "${out%/*}" || fail "$E_WRITE" WRITE "cannot create ${out%/*}"
    # Written beside the target and renamed over it, so a client never reads a partial file.
    if ! { printf '%s' "$content" > "$out.tmp.$$" && mv -f "$out.tmp.$$" "$out"; }; then
      rm -f "$out.tmp.$$"; fail "$E_WRITE" WRITE "cannot write $out"
    fi
    n=$((n+1))
  done
  ref="$(sha256sum < "$(rooted "${SHIMS[0]}")")"
  for f in "${SHIMS[@]}"; do
    [ "$(sha256sum < "$(rooted "$f")")" = "$ref" ] || fail "$E_WRITE" WRITE "read-back differs: $(rooted "$f")"
  done
  local agy_note=""
  if [ -n "$AGY_GLOBAL" ]; then
    out="$(agy sync)" || fail "$E_WRITE" WRITE "Antigravity delivery not written: $(json_errors <<< "$out")"
    agy_note=" | antigravity guard, source and hook written"
  fi
  [[ "${content%%$'\n'*}" =~ (tpl:[0-9a-f]+\ body:[0-9a-f]+\ inc:[0-9a-z]+\ gen:[0-9TZ]+) ]]
  printf 'ai-ctx SYNC: %s client files written | %s%s\n' "$n" "${BASH_REMATCH[1]}" "$agy_note"
}

check_settings() {  # appends findings to DRIFT and sets SETTINGS_RESULT to "ok/total"
  local spec file expr label json s ok=0 n=0
  for spec in "${SETTINGS[@]}"; do
    IFS="$T" read -r file expr label <<< "$spec"; n=$((n+1))
    file="$(rooted "$file")"
    if ! command -v jq >/dev/null 2>&1; then DRIFT+=("settings not verified, jq not installed: $label"); continue; fi
    if [ ! -e "$file" ]; then DRIFT+=("settings file missing: $file ($label)"); continue; fi
    if ! json="$("$PY" "$LIB/jsonc.py" "$file" 2>&1)"; then DRIFT+=("settings file unreadable: ${json#jsonc: } ($label)"); continue; fi
    jq -e "$expr" >/dev/null 2>&1 <<< "$json"; s=$?
    case "$s" in
      0) ok=$((ok+1)) ;;
      1) DRIFT+=("setting not in effect: $label ($file)") ;;
      *) DRIFT+=("setting expression failed (jq exit $s): $label") ;;
    esac
  done
  SETTINGS_RESULT="$ok/$n"
}

do_check() {
  local f path line tpl body inc gen actual ref_line="" ref_body="" cur cur_tpl cur_body cur_inc s out extra=""
  cur="$(rb hashes "${RENDER_ARGS[@]}")" || exit $?
  IFS="$T" read -r cur_tpl cur_body cur_inc <<< "$cur"
  local stamp_tpl="" stamp_inc=""
  for f in "${SHIMS[@]}"; do
    path="$(rooted "$f")"
    [ -r "$path" ] || { DRIFT+=("missing: $path"); continue; }
    if ! line="$(rb inspect "$path" 2>/dev/null)"; then DRIFT+=("no stamp: $path"); continue; fi
    IFS="$T" read -r tpl body inc gen actual <<< "$line"
    [ "$actual" = "$body" ] || DRIFT+=("body edited since sync: $path")
    if [ -z "$ref_line" ]; then ref_line="$tpl $body $inc $gen"; ref_body="$actual"; stamp_tpl="$tpl"; stamp_inc="$inc"
    else
      [ "$tpl $body $inc $gen" = "$ref_line" ] || DRIFT+=("stamp differs from the first client file: $path")
      [ "$actual" = "$ref_body" ] || DRIFT+=("body differs from the first client file: $path")
    fi
    [ "$actual" = "$cur_body" ] || DRIFT+=("body differs from the current rendering: $path")
  done
  [ -z "$stamp_tpl" ] || [ "$stamp_tpl" = "$cur_tpl" ] || DRIFT+=("template changed since sync (tpl $cur_tpl, stamp $stamp_tpl)")
  [ -z "$stamp_inc" ] || [ "$stamp_inc" = "$cur_inc" ] || DRIFT+=("included file changed since sync (inc $cur_inc, stamp $stamp_inc)")
  for f in "${ABSENT[@]}"; do [ -e "$(rooted "$f")" ] || [ -L "$(rooted "$f")" ] && DRIFT+=("must be absent: $(rooted "$f")"); done
  for f in "${PRESENT[@]}"; do [ -e "$(rooted "$f")" ] || DRIFT+=("must be present: $(rooted "$f")"); done
  check_settings
  if [ -n "$AGY_GLOBAL" ]; then
    if out="$(agy check)"; then extra+=" | antigravity ok"
    else DRIFT+=("antigravity: $(json_errors <<< "$out" 2>/dev/null || printf '%s' "$out")"); fi
  fi
  if [ -n "$ESTATE" ]; then
    out="$("$PY" "$LIB/estate_check.py" --manifest "$(rooted "$ESTATE")" --root "$ROOT" 2>&1)"; s=$?
    if [ "$s" -eq 0 ]; then extra+=" | estate ok"; else DRIFT+=("$out"); fi
  fi
  if [ "${#DRIFT[@]}" -eq 0 ]; then
    printf 'ai-ctx OK: %s client files in sync | tpl %s | inc %s | settings %s%s\n' "${#SHIMS[@]}" "$cur_tpl" "$cur_inc" "$SETTINGS_RESULT" "$extra"
    exit 0
  fi
  local joined; joined="$(printf '%s; ' "${DRIFT[@]}")"
  printf 'ai-ctx DRIFT: %s | settings %s\n' "${joined%; }" "$SETTINGS_RESULT"
  exit "$E_DRIFT"
}

usage() { printf 'usage: %s [--config FILE] sync|check|render\n' "${0##*/}" >&2; exit "$E_USAGE"; }
help()  { printf 'usage: %s [--config FILE] sync|check|render\n' "${0##*/}"; exit 0; }  # an explicit request, not an error

CONFIG=""
while [ $# -gt 0 ]; do
  case "$1" in
    --config) [ $# -ge 2 ] || usage; CONFIG="$2"; shift 2 ;;
    --config=*) CONFIG="${1#--config=}"; shift ;;
    -h|--help) help ;;
    -*) usage ;;
    *) break ;;
  esac
done
[ $# -eq 1 ] || usage
if [ -z "$CONFIG" ]; then
  CONFIG="${AI_CTX_CONFIG:-$(rooted "${XDG_CONFIG_HOME:-$HOME/.config}/ai-ctx/ai-ctx.conf")}"
fi
command -v "$PY" >/dev/null 2>&1 || fail "$E_CONFIG" CONFIG "python3 not found (set AI_CTX_PYTHON)"
load_config "$CONFIG"

case "$1" in
  sync)   do_sync ;;
  check)  do_check ;;
  render) do_render ;;
  *) usage ;;
esac
