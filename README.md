# afk-bt

Locks your Linux session when your phone moves out of Bluetooth range.

A small systemd service pings your chosen phone with `l2ping`. After several
consecutive failures it runs `loginctl lock-sessions`. It only locks: it never
unlocks, so a spoofed phone cannot open your session.

Developed on Ubuntu 26.04 with GNOME 50 (Wayland).

## Install

Pair the phone first and keep it nearby. Then use one of these, not both.
`afk setup` lists the paired devices, tests the one you choose, starts the service
and creates the Super+Shift+B shortcut in GNOME. Run it as your desktop user; it
calls `sudo` when needed.

### Debian package (Ubuntu, Debian)

Download the `.deb` file from the [latest release](https://github.com/alejandro-meza/afk-bt/releases/latest),
then, in the directory where it is:

```bash
sudo apt install ./afk-bt_0.4.0_all.deb
afk setup
```

### uv (other distributions)

Needs systemd, polkit with `pkexec`, BlueZ with `l2ping` and `bluetoothctl`, and `notify-send`.

```bash
uv tool install git+https://github.com/alejandro-meza/afk-bt
afk setup
```

The setup copies the service to `/usr/local`, owned by root, because a root service
must not run files that your user can modify. From a checkout, `bin/afk setup` does
the same.

### Update

```bash
afk update            # show the latest version, ask, and install it
afk update --check    # only look; add --json for programs
afk update FILE.deb   # install a package you already have, without network
```

`afk update` installs in the way you installed afk-bt. It asks for your password,
waits up to 90 seconds for the phone to answer, and says whether the PC is protected
and how to go back. It says so only after the new version is the one running. It exits
with status 3 if it installed but could not confirm that the PC is protected, and with
status 1 if the installation failed or it could not tell which version ended up installed. Without a
terminal it needs `--yes`. The two latest packages it installed stay in
`~/.cache/afk-bt/packages/`.

With `FILE.deb`, apt downloads nothing and adds no recommended packages. If a
dependency is missing, nothing is installed and `afk update` shows the `sudo apt install`
command that downloads it. An older package needs `--allow-downgrade`. Versions before
0.4.0 are refused: install them by hand with
`sudo apt install --allow-downgrades ./FILE.deb`, which may turn the lock back on.

From a checkout, update the checkout and run `bin/afk setup`. Versions before 0.4.0 do
not have `afk update`:

| Installed with | Update from 0.3.0 or older with |
|---|---|
| Debian package | `sudo apt install ./afk-bt_<version>_all.deb` |
| uv | `uv tool upgrade afk-bt`, then `afk setup` |

Set `UPDATE_CHECK` to `yes` to look once a day and get one notification for each new
version. It is off by default, and nothing installs by itself.

**What leaves the PC.** Of afk-bt, only `afk update` and the daily query use the network,
always as your user. Installing is done by `apt` or `uv`, which make their own connections
and may download dependencies. The query and the download ask GitHub for the latest release, so GitHub sees your IP address and a
program called `afk-bt`. They do not send your version, name, phone, settings or
history. If GitHub answers that the releases do not exist, as it does for a private
copy of the repository, the query goes through GitHub CLI (`gh`) with your GitHub
account, so GitHub knows who asks. afk-bt does not read or store the token.

**What is checked.** Before asking for the password, `afk update` compares the size and
SHA-256 of a downloaded package with the ones GitHub publishes, and checks its name and
version. That detects a damaged or replaced download. It does not protect you from
someone who controls the GitHub account, because the packages are not signed. For a
file you supply, it checks only the name, architecture and version. With uv, it
installs the tag of the release and relies on uv and git for the download.

These updates keep `/etc/default/afk-bt`, `/etc/afk-bt/settings` and lock history.
An update restarts a running lock service, which locks again once the phone answers
it, and starts one that had failed. If the lock is off, it stays off. `afk update`
says that the PC is protected only after the phone answers the new version. If the
installation was interrupted or the lock did not stay off, it says so and exits with
status 3. If a setup did not finish, `afk update` asks you to run `afk setup` again.
For 0.4.0, rerun setup after updating a uv or checkout installation to install the
helper that saves several settings together. The Debian package updates the helper.
Updating the Debian package enables history for existing installations. To switch from
uv to the package, install the package and run `/usr/bin/afk setup` to remove the
copy in `/usr/local`. Then run `uv tool uninstall afk-bt` so the packaged `afk`
is the command found on your PATH.

## Use

```bash
afk            # full-screen menu on a terminal
afk on|off     # start or stop the lock
afk toggle     # switch between both (same as Super+Shift+B)
afk status     # current state only
afk status --json
afk config
afk config --json
afk config set FAILURES 6 WARN_AFTER 600
afk log        # recent events; afk log -f follows them
afk stats      # lock history and comparison of failure limits
afk stats --json
afk mark-false # mark the last lock; accepts an ID and --undo
afk update     # install the latest version
afk language   # current menu language code
afk language es
```

The menu shows whether the PC is protected. Use Up and Down to move and Left and
Right to change the Activity view or a setting. Press Enter to open an option or
save a settings draft, and Esc to go back. The letters in brackets open options
directly. Activity includes recent events, saved locks and the failure-limit comparison.
Debian installations use the recommended `python3-prompt-toolkit` package.
In a pipe, in a coding agent, with `AFK_NO_MENU=1`, or
without the menu library, `afk` shows the state and help. Use `afk status` in scripts.
The menu defaults to English. `AFK_LANG=es afk` opens it in Spanish for one run.

Turning it off lasts until you turn it on again or reboot. Members of the `sudo` or
`wheel` group can switch it without a password.

If the lock service fails, status and the menu report that the PC is not
protected. The desktop notifier warns if the failure persists. Run `afk log`
to see what happened.

| State | Meaning |
|---|---|
| waiting | Shown as `WAITING`. The service will not lock until it sees the phone |
| unseen | Still waiting after `WARN_AFTER` seconds. You get a notification |
| present | Armed: repeated unanswered pings lock the sessions. With `LOCK_ON_BLUETOOTH_FAILURE=yes`, unavailable Bluetooth also counts toward the lock |
| absent | It already locked, once. It arms again when the phone returns |
| paused | The PC's Bluetooth is off. It will not lock |
| unavailable | There is no Bluetooth adapter or the Bluetooth service does not answer. The service is disarmed and you get a notification if the problem persists |

## Configuration

To change the phone, use the menu or run `afk setup --choose`. You can select a
paired device or type the address of an unpaired phone. You can also give the
address directly with `afk setup --mac AA:BB:CC:DD:EE:FF`. Run `afk config`
to see the settings, an estimate of the usual time to lock, and values the running
service still uses after a manual edit. Members of `sudo` or `wheel` can run
`afk config set NAME VALUE [NAME VALUE ...]` without a password. It saves all
the pairs together. The running service picks them up on its next check and keeps
its state.

`afk config set` saves values in `/etc/afk-bt/settings`. They take priority over
`/etc/default/afk-bt`, which holds the phone address and any hand-written service
settings. Restart the service after editing `/etc/default/afk-bt` by hand. The
notification settings and `UPDATE_CHECK` live in `/etc/afk-bt/settings` and take effect
on the next notification or query.

For `NOTIFY_EVENTS`, the notifier and `afk config --json` check the settings file,
published settings, and `/etc/default/afk-bt` in that order, then use the default.
If the configuration is needed and cannot be read or reached, the JSON value is
`null` and events are silent. If Bash cannot load a readable configuration, a
plain `NOTIFY_EVENTS=no` line with or without quotes still silences events.
Otherwise event notifications use the default.

| Setting | Default | Accepted values for `set` | Meaning |
|---|---|---|---|
| `FAILURES` | 5 | 2 to 20 | Consecutive failed pings before locking. With the defaults, the estimate is about 75 seconds |
| `INTERVAL` | 10 | 5 to 120 | Seconds between pings |
| `TIMEOUT` | 3 | 1 to 30 | Seconds `l2ping` waits for an echo reply |
| `WARN_AFTER` | 300 | 0 to 86400 | Seconds before warning that the phone was never seen. Use 0 to disable the warning |
| `HISTORY_DAYS` | 7 | 0 to 365 | Days to keep lock history. Use 0 to delete it and stop recording |
| `LOCK_ON_BLUETOOTH_FAILURE` | `no` | `yes` or `no` | Count unavailable Bluetooth toward `FAILURES` while armed. Turning Bluetooth off always pauses the service |
| `NOTIFY_SWITCH` | `yes` | `yes` or `no` | Show the result of switching from the command line or shortcut |
| `NOTIFY_EVENTS` | `yes` | `yes` or `no` | Show warnings, setting changes and explanations of locks after a quick return |
| `UPDATE_CHECK` | `no` | `yes` or `no` | Look for a new version once a day |

Use `afk status --json` for the service state, protection status, Bluetooth state,
failure counts and the Bluetooth failure policy for the next check. In `afk config --json`,
each setting has a `value`, `default` and `type` (`integer` or `boolean`).
Integers also have `min` and `max`. An unavailable value is `null`.

`TIMEOUT` does not bound the connection attempt, so a failed ping can take longer.
While the lock is armed, the journal shows the duration and reason of each failure
that counts toward a lock. Isolated failures
happen with the phone nearby: check `afk log` before lowering `FAILURES`.

## Lock history

The service keeps timestamps for arming, failed checks, locks, phone returns and
interrupted absences in `/var/lib/afk-bt/history`. It records up to 20 failed
checks per absence, including checks after the lock. The file contains no phone
name or address. Only root can write it. Root and members of the `sudo` group
can read it. The installation uses `wheel` if `sudo` is absent, or root alone
if neither group exists.

The default retention is 7 days and the file stays below 5 MB. Run
`afk config set HISTORY_DAYS 0` to turn history off and delete it on the next
service check. You can also change Days of history in the menu.

`afk stats` compares failure limits from 2 to 20 and shows the latest ten locks.
The comparison assumes every lock request succeeds immediately.
`afk stats --json` includes every stored lock. Interrupted absences can leave
some comparisons unknown. A lock looks false if the phone answered within 60
seconds or you marked it. In the menu, choose a lock to mark or unmark it. From
the CLI, use `afk mark-false` for the latest lock, or supply an ID from
`afk stats`. Add `--undo` to remove a mark. Marks belong to your user account.

If the phone answers within two minutes after a lock, a notification explains
it when you unlock your session, unless `NOTIFY_EVENTS` is `no` or Bluetooth failed in
between. With history enabled, desktops that support
notification buttons can mark the lock from the notification. The button needs
`python3-gi`; without it, the notification shows the command to use. GNOME shows
the button when you expand the notification.

## Agent skill

afk-bt ships a skill for coding agents (`SKILL.md`) that teaches how to check
whether the PC is protected, explain a lock, judge the settings from `afk stats --json`
and change settings with `afk`. It tells the agent to ask before turning the lock off,
deleting history, changing the phone, updating or changing settings it was not asked
to change, and never to edit files, run `sudo` or claim the PC is protected without
`afk status --json` saying `protected` is true.

Manage it in your home with `afk` (as your user, not root):

```bash
afk skill install [--agent NAME] [--project [DIR] [--git-exclude]]
afk skill status [--agent NAME] [--json] [--project [DIR]]
afk skill remove [--agent NAME] [--force] [--project [DIR]]
```

`NAME` is one of the names in this table, or `all`; `codex` is another name for `agents`.
The skill goes in the `afk-bt` folder inside the one shown. If the variable is set, the
user folder is `$VARIABLE/skills`.

| Name | Agent | User folder | Variable | Project folder | Also reads |
|---|---|---|---|---|---|
| `claude` | Claude Code | `~/.claude/skills` | `CLAUDE_CONFIG_DIR` | `.claude/skills` | |
| `agents` | Shared (Codex, Antigravity, Goose and Freebuff) | `~/.agents/skills` | | `.agents/skills` | |
| `kimi` | Kimi Code | `~/.kimi-code/skills` | `KIMI_CODE_HOME` | `.kimi-code/skills` | `agents` |
| `opencode` | OpenCode | `~/.config/opencode/skills` | | `.opencode/skills` | `claude`, `agents` |
| `cline` | Cline | `~/.cline/skills` | `CLINE_DIR` | `.cline/skills` | `agents` |
| `kilo` | Kilo | `~/.kilo/skills` | | `.kilo/skills` | `claude`, `agents` |
| `lumo` | Lumo | `~/.lumo/skills` | `LUMO_HOME` | `.lumo/skills` | in a project: `claude`, `agents` |
| `pi` | Pi | `~/.pi/agent/skills` | `PI_CODING_AGENT_DIR` | `.pi/skills` | `agents` |
| `qwen` | Qwen Code | `~/.qwen/skills` | `QWEN_HOME` | `.qwen/skills` | `agents` |
| `grok` | Grok | `~/.grok/skills` | `GROK_HOME` | `.grok/skills` | `claude`; for the user, also `agents` |
| `kiro` | Kiro | `~/.kiro/skills` | `KIRO_HOME` | `.kiro/skills` | |

This list was read from the documentation of each agent on 2026-12-27; it was not tried
with each one. Codex, Antigravity, Goose and Freebuff share `.agents`, which most of the
others read too, so one copy there is often enough.

Without `--agent`, `install` covers the agents that you have, except those that already
read the copy of another one that it covers; it says which ones it skips. You have an agent
if the folder that contains its `skills` exists (`~/.pi` for Pi; `~/.agents`, `~/.codex`,
`$CODEX_HOME` or `~/.gemini` for the shared one). `status` and `remove` cover the whole
table. `--agent NAME` and `--agent all` skip nothing.

With `--project`, the three commands use the skills of one project instead of your
user's. Which agents load that copy depends on each agent's own rules; most read it only
when started in that project. `DIR` is the project folder;
without it, the current folder. There, `install` without `--agent` covers the agents whose
folder (`.claude`, `.agents` and so on) the project already has, with the same exception.
If the project is a git repository
that does not ignore the skill folder, `install` says so, because the skill would be
committed with it. Add `--git-exclude` to exclude only that folder in the repository's
local exclude file (`.git/info/exclude`), which is not committed; all the worktrees of the
repository share it. `.gitignore` is never changed. Excluding has no effect on files that
git already tracks. `remove --project` also removes the lines that `--git-exclude` added.

In the menu, Agent skill is a grid with a row for each agent and a column for your user
and another for the folder where you opened the menu. Move with the arrows, mark changes
with Space and apply them with Enter; Esc asks before discarding them. The marks are `◉`
installed, `◯` not installed, `↻` update available, `!` edited, `?` not an afk-bt skill,
`·` not available, `+` to install, update or replace and `-` to remove. If you open the
menu in your home, only the user column is available. After an install that git would
commit, the menu asks whether to exclude it as `--git-exclude` does. An agent without a
copy that already reads another one says which.

`afk skill status` reports `absent`, `current`, `outdated` (an earlier unedited version)
or `modified` for each agent. An unedited `outdated` copy is replaced by `afk skill install`
without `--force`. Anything added to the folder counts as a change. A `modified` copy is left unchanged by install and remove unless you
pass `--force`. A symlink, a plain file, a folder without afk-bt's seal
(`.afk-bt-skill.json`) or a folder whose seal lacks a valid hash and version is never replaced or deleted,
even with `--force`; symlinks in parent directories (such as `skills` itself) are followed.
If the file system cannot replace a folder in one step, `install` leaves an existing copy
as it is and shows how to remove it and install it again.
Removal never deletes the agent's `skills` directory or anything outside the skill folder.

`afk skill status --json` prints one object keyed by the names in the table
(only the chosen one with `--agent NAME`). Each value has `state` (`absent`, `current`,
`outdated` or `modified`), `path` (the skill folder), `version` (version in the seal,
or `null`), `present` (whether the agent's configuration directory, or its folder in the project, exists),
`foreign` (true for a link, file or unrecognized folder), `tracked` (with `--project`,
true if there is something in the skill folder's place and git does not ignore it),
`committed` (with `--project`, true if the git index already has files in that place) and
`covered_by` (the names whose installed copy this agent already reads there, or an empty
list). A copy moved with `CLAUDE_CONFIG_DIR` does not count for the other agents.

Updating afk-bt does not rewrite installed copies of the skill: run `afk skill status`
and then `afk skill install` to bring `outdated` copies up to date (with `--agent NAME` for
an agent that it skips). On uv or checkout
installations, rerun `afk setup` after upgrading so the updated `skill.py` and `skill/`
files are in `/usr/local/share/afk-bt`; the Debian package installs them directly.

## Menu languages

Put a UTF-8 JSON file named for its language code in `~/.config/afk-bt/locales/`
or `$XDG_CONFIG_HOME/afk-bt/locales/`. For example, save this as `en.json` to
change one English label.

```json
{"texts": {"menu.off": "Stop the lock"}}
```

For a new code, add a `language` field with the language's name. Use the text keys
and brace placeholders from `share/afk-bt/locales/en.json` in the source.
Missing keys fall back to the installed language and then to English. Select a
language in the menu or run `afk language CODE`. Run `afk language` to see any
file problems on standard error. Package upgrades, removal and purges keep these
user files. See [CONTRIBUTING.md](CONTRIBUTING.md) to add an installed language.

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

If a copy in `/usr/local` still owns the service, package removal leaves it running
or off as it was. Package purge also keeps its configuration, overrides and history.

Removing afk-bt never touches the skill copies in your home, and `afk setup --remove`
reminds you of this. Before uninstalling `afk`, run `afk skill remove` to remove them.
If you already removed `afk`, delete the `afk-bt` folders listed under Skill folder above.

## License

[MIT](LICENSE), © 2026 Alejandro Meza.

The logo was generated with [logolith](https://github.com/alejandro-meza/logolith).
