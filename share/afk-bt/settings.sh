# shellcheck shell=bash
# The ranges constrain changes, including changes made through pkexec.

SETTINGS=(FAILURES INTERVAL TIMEOUT WARN_AFTER HISTORY_DAYS LOCK_ON_BLUETOOTH_FAILURE NOTIFY_SWITCH NOTIFY_EVENTS UPDATE_CHECK)
declare -A SETTING_DEFAULT=(
  [FAILURES]=5 [INTERVAL]=10 [TIMEOUT]=3 [WARN_AFTER]=300 [HISTORY_DAYS]=7
  [LOCK_ON_BLUETOOTH_FAILURE]=no [NOTIFY_SWITCH]=yes [NOTIFY_EVENTS]=yes [UPDATE_CHECK]=no
)
declare -A SETTING_MIN=([FAILURES]=2 [INTERVAL]=5 [TIMEOUT]=1 [WARN_AFTER]=0 [HISTORY_DAYS]=0)
declare -A SETTING_MAX=([FAILURES]=20 [INTERVAL]=120 [TIMEOUT]=30 [WARN_AFTER]=86400 [HISTORY_DAYS]=365)

# Legacy configuration can use a wider range than the settings command.
service_setting_value() {
  local name=$1 value=$2
  if [[ $name == HISTORY_DAYS ]]; then
    [[ $value =~ ^(0|[1-9][0-9]{0,2})$ ]] && (( value <= 365 ))
  elif [[ -v 'SETTING_MIN[$name]' ]]; then
    [[ $value =~ ^[1-9][0-9]{0,8}$ || ( $name == WARN_AFTER && $value == 0 ) ]]
  else
    [[ $value == yes || $value == no ]]
  fi
}

setting_value_allowed() {
  local name=$1 value=$2
  service_setting_value "$name" "$value" &&
    { [[ ! -v 'SETTING_MIN[$name]' ]] || (( value >= SETTING_MIN[$name] && value <= SETTING_MAX[$name] )); }
}

validate_setting() {
  local name=$1 value=$2
  case "$name" in
    BT_MAC) echo "To change the phone, run 'afk setup --mac'." >&2; return 2 ;;
  esac
  if [[ ! $name =~ ^[A-Z_]+$ ]] || [[ ! -v 'SETTING_DEFAULT[$name]' ]]; then
    printf 'Choose a setting from: %s\n' "${SETTINGS[*]}" >&2
    return 2
  fi
  setting_value_allowed "$name" "$value" && return 0
  if [[ -v 'SETTING_MIN[$name]' ]]; then
    printf '%s must be an integer from %s to %s.\n' "$name" "${SETTING_MIN[$name]}" "${SETTING_MAX[$name]}" >&2
  else
    printf '%s must be yes or no.\n' "$name" >&2
  fi
  return 2
}

# Both the CLI and the privileged helper check the entire request.
validate_setting_pairs() {
  local command=$1
  shift
  if (( $# == 0 || $# % 2 != 0 )); then
    printf 'Usage: %s NAME VALUE [NAME VALUE ...]\n' "$command" >&2
    echo "Supply a name and value for each setting." >&2
    return 2
  fi
  local -A seen=()
  while (( $# )); do
    validate_setting "$1" "$2" || return 2
    if [[ -v 'seen[$1]' ]]; then
      printf 'Setting repeated: %s\n' "$1" >&2
      return 2
    fi
    # shellcheck disable=SC2034  # read by the -v expression
    seen[$1]=yes
    shift 2
  done
}

# Return 1 for an unreadable file, 2 for damaged lines. Keep the valid entries.
read_settings() {
  local file=$1 dir data
  local -n entries=$2
  # shellcheck disable=SC2034  # a reference to the caller's array
  entries=()
  if [[ ! -e $file && ! -L $file ]]; then
    # A failed lookup can also mean we cannot enter an ancestor directory.
    dir=$file
    [[ $dir == /* ]] || dir=./$dir
    while [[ $dir == */* ]]; do
      dir=${dir%/*}
      if [[ -e ${dir:-/} || -L ${dir:-/} ]]; then break; fi
    done
    [[ -d ${dir:-/} && -x ${dir:-/} ]] || return 1
    return 0
  fi
  [[ -f $file && -r $file ]] || return 1
  # Preserve line endings and make a NUL invalidate its line.
  data=$(set -o pipefail; { cat -- "$file" | tr '\000' '!' && printf .; } 2>/dev/null) || return 1
  parse_settings_data "$2" "${3:-}" "${data%.}"
}

parse_settings() {
  local data
  data=$(tr '\000' '!' && printf .) || return 1
  parse_settings_data "$1" "$2" "${data%.}"
}

parse_settings_data() {
  local line name value data=${3%$'\n'} status=0 consumed=0 check=setting_value_allowed
  local -n parsed=$1
  if [[ $2 == published ]]; then check=service_setting_value; fi
  [[ -n $3 ]] || return 0
  while IFS= read -r line; do
    (( consumed += ${#line} + 1 ))
    if [[ $line =~ ^([A-Z_]+)=([a-z0-9]+)$ ]]; then
      name=${BASH_REMATCH[1]} value=${BASH_REMATCH[2]}
      if [[ -v 'SETTING_DEFAULT[$name]' ]] && "$check" "$name" "$value"; then
        # shellcheck disable=SC2004,SC2034  # a reference to the caller's associative array
        parsed[$name]=$value
        continue
      fi
    fi
    status=2
  done 2>/dev/null <<< "$data" || return 1
  if (( consumed != ${#data} + 1 )); then
    # shellcheck disable=SC2034  # a reference to the caller's array
    parsed=()
    return 1
  fi
  return "$status"
}

print_legacy_settings() {
  local setting value
  for setting in "${SETTINGS[@]}"; do
    value=${legacy_settings[$setting]}
    if service_setting_value "$setting" "$value"; then printf '%s=%s\n' "$setting" "$value"; fi
  done
}

# Source at top level so declarations in the file work as in any sourced file.
if [[ ${LOAD_DEFAULTS:-no} == yes ]]; then
  LOCK_ON_BLUETOOTH_FAILURE=${SETTING_DEFAULT[LOCK_ON_BLUETOOTH_FAILURE]}
  NOTIFY_EVENTS=${SETTING_DEFAULT[NOTIFY_EVENTS]}
  # shellcheck source=/dev/null
  . "$CONF"
  defaults_status=$?
  declare -A legacy_settings=(
    [INTERVAL]=${INTERVAL:-${SETTING_DEFAULT[INTERVAL]}}
    [FAILURES]=${FAILURES:-${SETTING_DEFAULT[FAILURES]}}
    [TIMEOUT]=${TIMEOUT:-${SETTING_DEFAULT[TIMEOUT]}}
    [WARN_AFTER]=${WARN_AFTER:-${SETTING_DEFAULT[WARN_AFTER]}}
    [HISTORY_DAYS]=${HISTORY_DAYS:-${SETTING_DEFAULT[HISTORY_DAYS]}}
    [LOCK_ON_BLUETOOTH_FAILURE]=${LOCK_ON_BLUETOOTH_FAILURE-}
    [NOTIFY_SWITCH]=${SETTING_DEFAULT[NOTIFY_SWITCH]}
    [NOTIFY_EVENTS]=${SETTING_DEFAULT[NOTIFY_EVENTS]}
    [UPDATE_CHECK]=${SETTING_DEFAULT[UPDATE_CHECK]}
  )
  if [[ ${NOTIFY_EVENTS:-} == no ]]; then legacy_settings[NOTIFY_EVENTS]=no; fi
  return "$defaults_status"
fi
