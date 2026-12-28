# ASCII logo

Generated with [logolith](https://github.com/alejandro-meza/logolith). This directory contains:

- `logo.txt`: the versioned ASCII art.
- `logo.sh`: defines `print_logo`, which prints the art with the selected colors.

## Integration

Source the script from your CLI and call the function once, at startup. For a CLI
located next to the `logo/` directory:

```bash
script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$script_dir/logo/logo.sh"

print_logo
```

`logo.txt` and `logo.sh` must be installed in the same directory. The script needs
Bash 3.2 or later and has no other dependencies.

## Output

`print_logo` uses 24-bit color when `COLORTERM` is `truecolor` or `24bit`, and the
256-color palette otherwise. It prints nothing, and still succeeds, when:

- standard output is not a terminal;
- `NO_COLOR` is not empty;
- `TERM` is `dumb` or unset;
- `logo.txt` is missing.
