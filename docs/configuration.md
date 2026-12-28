# Configuration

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

[Back to the README](../README.md)
