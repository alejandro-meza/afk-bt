# Lock history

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

[Back to the README](../README.md)
