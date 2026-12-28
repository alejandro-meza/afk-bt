# Commands, menu and states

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

[Back to the README](../README.md)
