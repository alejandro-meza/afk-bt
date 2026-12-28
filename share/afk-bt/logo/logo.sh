# Generated with logolith: https://github.com/alejandro-meza/logolith
# shellcheck shell=bash
#
# Source this file and call print_logo once, at startup.
# The art is read from logo.txt, in the same directory as this file.

# Resolved while sourcing: the caller may change directory before printing.
_logolith_dir="$(CDPATH='' cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

# Print the logo, or nothing when stdout is not a terminal that accepts color.
print_logo() {
  if [ ! -t 1 ] || [ -n "${NO_COLOR:-}" ] || [ "${TERM:-dumb}" = dumb ]; then
    return 0
  fi
  [ -r "$_logolith_dir/logo.txt" ] || return 0

  # One color per line, from top to bottom.
  local line row=0 last
  local -a colors
  case "${COLORTERM:-}" in
    truecolor | 24bit)
      colors=(
        "38;2;37;99;235"
        "38;2;26;108;172"
        "38;2;15;118;110"
      )
      ;;
    *)
      colors=(
        "38;5;26"
        "38;5;25"
        "38;5;29"
      )
      ;;
  esac
  last=$((${#colors[@]} - 1))

  while IFS= read -r line || [ -n "$line" ]; do
    printf '\033[1;%sm%s\033[0m\n' "${colors[row]}" "$line"
    if [ "$row" -lt "$last" ]; then row=$((row + 1)); fi
  done <"$_logolith_dir/logo.txt"
}
