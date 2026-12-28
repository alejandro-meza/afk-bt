<div align="center">

<h1><img src="docs/images/logo.svg" width="360" alt="afk-bt"></h1>

**Locks your Linux session when your phone moves out of Bluetooth range.**

[![CI](https://github.com/alejandro-meza/afk-bt/actions/workflows/test.yml/badge.svg)](https://github.com/alejandro-meza/afk-bt/actions/workflows/test.yml)
[![Release](https://img.shields.io/github/v/release/alejandro-meza/afk-bt)](https://github.com/alejandro-meza/afk-bt/releases/latest)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)](https://www.python.org/)
[![Platform: Linux](https://img.shields.io/badge/platform-Linux-lightgrey)](#install)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

**English** · [Español](README_es.md) · [Português (Brasil)](README_pt-BR.md) · [Deutsch](README_de.md) · [Français](README_fr.md)

</div>

A small systemd service pings your phone over Bluetooth. After several unanswered
pings in a row it locks every session on the PC. It only locks: it never unlocks, so
a spoofed phone cannot open your session.

![The afk-bt menu: the PC is protected, the phone answers](docs/images/menu-en.png)

Developed on Ubuntu 26.04 with GNOME 50 (Wayland).

## Install

Pair the phone with the PC first and keep it nearby. Then use one of these, not both.

**Debian package (Ubuntu, Debian).** Download the `.deb` file from the
[latest release](https://github.com/alejandro-meza/afk-bt/releases/latest) and, in the
directory where it is:

```bash
sudo apt install ./afk-bt_0.4.1_all.deb
afk setup
```

**uv (other distributions).** Needs systemd, polkit with `pkexec`, BlueZ with `l2ping`
and `bluetoothctl`, and `notify-send`.

```bash
uv tool install git+https://github.com/alejandro-meza/afk-bt
afk setup
```

`afk setup` lists the paired devices, tests the one you choose, starts the service and
creates the Super+Shift+B shortcut in GNOME. Run it as your desktop user; it calls
`sudo` when needed.

## Use

```bash
afk            # open the menu
afk status     # say whether the PC is protected
afk off        # stop locking until you turn it on again or reboot
afk on         # start locking again
afk log        # recent events
afk update     # install the latest version
```

In the menu, move with the arrows, open with Enter and go back with Esc. The letters in
brackets open an option directly. From there you can turn the lock on or off, see the
recent locks, change the settings and the phone, and pick the language (English or
Spanish).

The lock arms itself when the phone answers. While it has not seen the phone, `afk status`
says `WAITING` and nothing locks. If the PC's Bluetooth is off, the lock is paused.

## Settings

Change them in the menu, or with `afk config set NAME VALUE`. The ones you are most
likely to touch:

| Setting | Default | Meaning |
|---|---|---|
| `FAILURES` | 5 | Unanswered pings in a row before locking |
| `INTERVAL` | 10 | Seconds between pings |
| `HISTORY_DAYS` | 7 | Days of lock history to keep; 0 keeps none |

With the defaults it locks about 75 seconds after the phone leaves. A phone that is
nearby misses a ping now and then: if it locks when it should not, look at
`afk stats` before changing `FAILURES`.

## Limits

- This is a convenience, not a security boundary. Keep locking by hand when it matters.
- Bluetooth range is imprecise: the phone may still answer from the next room.
- It locks every session on the machine, not only yours.
- Any program that runs as a member of the `sudo` or `wheel` group can turn the lock
  off or change its settings without a password, also over SSH. This lets the shortcut,
  the menu and `afk` work without asking. It cannot change the phone, install anything
  or do anything else as root.

## Uninstall

```bash
# Debian package
afk setup --remove            # removes the shortcut
sudo apt remove afk-bt        # or purge, to delete the configuration and history

# uv: in this order, or the service stays installed
afk setup --remove            # add --purge to delete the configuration and history
uv tool uninstall afk-bt
```

If you installed the [agent skill](docs/agent-skill.md), run `afk skill remove` first:
uninstalling afk-bt leaves those copies where they are.

## More

- [Commands, menu and states](docs/usage.md)
- [Configuration](docs/configuration.md): every setting, the files and the JSON output
- [Updating](docs/updating.md): what `afk update` checks and what leaves the PC
- [Lock history](docs/history.md): what is saved, statistics and false locks
- [Agent skill](docs/agent-skill.md): let a coding agent explain a lock and adjust the settings
- [Menu languages](docs/languages.md): add or change a translation
- [Contributing](CONTRIBUTING.md)

## License

[MIT](LICENSE), © 2026 Alejandro Meza.

The logo was generated with [logolith](https://github.com/alejandro-meza/logolith).
