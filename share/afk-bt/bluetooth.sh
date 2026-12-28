# shellcheck shell=bash
# This file is sourced by the service, CLI and setup scripts.

bluetooth_state() {
  local adapter output
  for adapter in "${AFK_SYS_DIR:-/sys/class/bluetooth}"/hci[0-9]*; do
    [[ ${adapter##*/} =~ ^hci[0-9]+$ ]] || continue
    if ! output=$(timeout "$@" -k 1 5 bluetoothctl show 2>/dev/null); then
      echo no-service
    elif grep -Eq '^[[:blank:]]*Powered: yes[[:blank:]]*$' <<< "$output"; then
      echo on
    elif grep -Eq '^[[:blank:]]*Powered: no[[:blank:]]*$' <<< "$output"; then
      echo off
    else
      echo no-service
    fi
    return
  done
  echo no-adapter
}

ping_phone() {
  local output status=0
  output=$(timeout -k 1 45 l2ping "$@" 2>&1) || status=$?
  case "$status" in
    124|137) echo "Ping timed out"; return 1 ;;
  esac
  printf '%s\n' "$output"
  if [ "$status" -eq 0 ]; then
    [[ $output == *" bytes from "* ]]
  else
    case "$output" in
      *"Network is down"*|*"Can't create socket:"*|*"Can't bind socket:"*) return 2 ;;
    esac
    return 1
  fi
}
