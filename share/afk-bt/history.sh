# shellcheck shell=bash
# History of the service. It is written during the pause between checks, which is longer than its limit.

HISTORY_FILE=${AFK_ROOT:-}/var/lib/afk-bt/history
history_limit=4999999
history_pending=""
history_writer=""
history_stop=no
history_problem=no
history_gap=no
history_days_written=-1
history_next_trim=0
history_delete_pending=no

history_event() {
  # shellcheck disable=SC2154  # The service owns the settings array.
  (( settings[HISTORY_DAYS] > 0 )) || return 0
  history_pending+="$1 $2${3:+ $3}"$'\n'
}

trim_history() (
  set -o pipefail
  # A fixed name, so that the next cleaning replaces what an interrupted one left.
  local cutoff=$1 room=$2 candidate=$HISTORY_FILE.tmp incomplete
  rm -f -- "$candidate" || return 1
  # An interrupted append may leave a suffix without a newline.
  if ! incomplete=$(tail -c 1 -- "$HISTORY_FILE" | wc -l); then return 1; fi
  awk -v cutoff="$cutoff" -v room="$room" -v complete="$incomplete" '
    function keep(line,    size) {
      if (line !~ /^(0|[1-9][0-9]*) (armed|locked|returned|ended|gap|failed ([1-9]|1[0-9]|20))$/ ||
          index(line, " ") > 13 || line + 0 < cutoff) return
      size = length(line) + 1
      while (first < last && bytes + size > room) {
        bytes -= length(lines[first]) + 1
        delete lines[first++]
      }
      lines[last++] = line
      bytes += size
    }
    BEGIN { first = last = 0 }
    NR > 1 { keep(previous) }
    { previous = $0 }
    END {
      if (complete && NR) keep(previous)
      for (; first < last; first++) print lines[first]
    }
  ' "$HISTORY_FILE" > "$candidate" &&
    chmod 640 "$candidate" &&
    mv -fT -- "$candidate" "$HISTORY_FILE"
)

store_history() {
  local days=$1 now=$2 trim=$3 pending=$4 size=0
  umask 027
  if (( days == 0 )); then
    rm -f -- "$HISTORY_FILE" "$HISTORY_FILE.tmp"
    return
  fi
  [[ -d ${HISTORY_FILE%/*} && ! -L $HISTORY_FILE ]] || return 1
  if [[ -e $HISTORY_FILE ]]; then
    [[ -f $HISTORY_FILE ]] || return 1
    size=$(stat -c %s -- "$HISTORY_FILE") || return 1
    if (( trim || size + ${#pending} > history_limit )); then
      if ! trim_history "$((now - days * 86400))" "$((history_limit - ${#pending}))"; then
        rm -f -- "$HISTORY_FILE.tmp"
        return 1
      fi
    fi
  elif [[ -z $pending ]]; then
    return 3  # Nothing to do, so a previous write error is still untested.
  fi
  [[ -z $pending ]] || printf '%s' "$pending" >> "$HISTORY_FILE"
}

history_failed() {
  if [[ $history_problem == no ]]; then echo "Could not store lock history" >&2; fi
  history_problem=yes
  history_days_written=-1
  if [[ -n $history_pending ]]; then history_gap=yes; fi
  history_pending=""
}

# Call it with signals ignored, or handled by setting history_stop.
flush_history() {
  local days=${settings[HISTORY_DAYS]} trim=0 status read_status
  if (( days == 0 )); then
    history_pending="" history_gap=no
    if (( history_days_written != 0 )); then history_delete_pending=yes; fi
  fi
  if [[ $history_delete_pending == yes ]]; then days=0; fi
  # SECONDS follows the clock of the PC, which can be set back.
  if (( days != history_days_written || SECONDS >= history_next_trim ||
        history_next_trim > SECONDS + 86400 )); then trim=1; fi
  if [[ -z $history_pending && $trim == 0 && $history_gap == no ]]; then return 0; fi
  # Never start a second writer, nor wait again for one that is stuck.
  if [[ -n $history_writer ]] && kill -0 "$history_writer" 2>/dev/null; then
    history_failed
    return
  fi
  # Start on a new line, because a full disk can cut the previous one.
  if [[ $history_gap == yes && $days != 0 ]]; then
    history_pending=$'\n'"$EPOCHSECONDS gap"$'\n'$history_pending
  fi
  while true; do
    status="" read_status=0
    read -r -t 2 status < <(
      trap '' TERM HUP INT
      exec 2>/dev/null
      store_history "$days" "$EPOCHSECONDS" "$trim" "$history_pending" >/dev/null
      echo "$?"
    ) || read_status=$?
    history_writer=$!
    # Without a status, a signal ended the writer before it could ignore it.
    [[ $read_status == 1 && $history_stop == yes ]] || break
    history_stop=retried
  done
  if [[ -n $status ]]; then
    wait "$history_writer" 2>/dev/null || true
    history_writer=""
  fi
  case "$status" in
    0|3)
      if [[ $status == 0 ]]; then history_problem=no; fi
      history_days_written=$days
      if (( trim )); then history_next_trim=$((SECONDS + 86400)); fi
      # After a late deletion, new events wait for the next call.
      if (( days == 0 )); then history_delete_pending=no
      else history_pending="" history_gap=no; fi ;;
    *) history_failed ;;
  esac
}
