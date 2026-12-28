---
name: afk-bt
description: Explain and adjust afk-bt's Bluetooth proximity lock. Use when the user asks why did my session lock, about false locks, the lock is too sensitive, my phone, Bluetooth, whether the PC is protected, whether the settings are right, or asks to change the lock.
---

# afk-bt lock assistant

afk-bt locks every session on this Linux PC when the user's phone stops answering Bluetooth pings.
It only locks: it never unlocks a session, so the phone coming back never opens the PC.
It protects the session only while it is armed: the service works and has seen the phone.

## Rules that always apply

- Locking comes first. Never prevent, delay or repeat a lock. Never say the PC is protected unless `protected` is true in `afk status --json`; when unsure, say protection is not confirmed.
- Answer in the user's language. The names and values in `afk` JSON are never translated.
- Use only `afk` commands. Do not edit files under /etc, /var/lib/afk-bt or the marks directory. Do not run sudo or pkexec yourself, and do not read the journal with journalctl or other tools: only `afk log`.
- Ask the user before turning the lock off, deleting or turning off history (`HISTORY_DAYS` set to `0`), changing the phone, updating afk-bt with `afk update`, marking a lock the user did not call false, or changing a setting the user did not ask to change.
- When proposing a change, state the old value, the new value and what that change means for locking. Change nothing until the user agrees. If the user already asked for an exact change, do only that one and say old and new values.
- The history shows when the user was away. It must not be copied, uploaded or sent elsewhere; read it only to answer the user here and never include the phone's address.
- `afk config set` and `afk setup` handle permissions themselves and may ask for authorization. Never run `afk` as root. If permission is refused, tell the user (for example that changing settings or reading history needs membership in the sudo or wheel group) instead of working around it.
- Prefer `--json`. Check the exit status of every `afk` command. Never run commands that wait indefinitely; never pass `-f` to `afk log`. Do not run interactive `afk setup` prompts where the user cannot answer them.

## 1. Is it protected?

Run `afk status --json`. Its fields are `service`, `state`, `protected`, `bluetooth`, `failures`, `max_failures`, `lock_failed` and `lock_on_bluetooth_failure`.

What the answer means for the user:
- `protected` true: the lock is armed. The service is `on`, Bluetooth is `on`, `state` is `present` and the last lock did not fail. It locks after `max_failures` consecutive failed checks.
- `failures`: how many of the last checks in a row had no answer. `0` with `protected` true: the phone answered the last check. More than `0`: still armed, but the phone did not answer the last checks, so it may lock soon. Say so, even if the user is at the PC.
- `service`:
  - `on`: service running; decide from `protected` and the other fields.
  - `off`: the user turned the lock off. Not protected. `afk on` turns it on.
  - `unconfigured`: no phone configured yet. The user runs `afk setup` to choose one.
  - `failed`: the lock service failed. Not protected; look at `afk log` and tell the user.
  - `unknown`: systemd could not be asked about the service. Not confirmed protected.
- `state` (null if nothing was published):
  - `present`: armed after seeing the phone, which may have stopped answering since: read `failures`. Locks when they reach `max_failures`.
  - `absent`: already locked once; will not lock again until the phone answers. Not protected now.
  - `waiting`: has not seen the phone since starting; will not lock until the phone answers.
  - `unseen`: still waiting after `WARN_AFTER` seconds; will not lock.
  - `paused`: the PC's Bluetooth is off (`bluetooth` is `off`); will not lock.
  - `unavailable`: Bluetooth is unavailable or has just come back; not protected until it arms again.
- `bluetooth`: `on`, `off` (Bluetooth turned off), `no-adapter` (PC has no Bluetooth adapter) or `no-service` (Bluetooth service does not answer).
- `lock_failed` true: it tried to lock and failed, and is retrying. Say plainly that the sessions could not be locked. `lock_on_bluetooth_failure` (`true`, `false` or null) says whether unavailable Bluetooth counts toward a lock.
- Text `afk status` prints labels such as ACTIVE, WAITING, NOT PROTECTED, PAUSED, OFF or UNKNOWN. Trust `protected` in the JSON, never assume from a label alone.

## 2. Why did it lock?

Read `afk stats --json` and `afk log` (it accepts journalctl options such as `-n 100`, never `-f`). Do not derive current state from log lines; current state comes only from `afk status --json`.

In `afk stats --json`:
- `status`: `ok`, `partial` (less than one day of data), `empty` (no entries), `off` (history turned off), or `denied`/`error` on failure (exit status 1 and a reason on stderr, for example no permission to read history).
- `period` holds `since` and `until` (Unix timestamps in seconds). Days of data are `(until - since) / 86400`. `failures` is the current `FAILURES` limit. If `marks_unreadable` is true or stderr says marks are not included, tell the user that their false-lock marks are not included.
- `locks` lists locks newest first. Each has `id` (its identifier for `mark-false`), `time` (Unix time of the lock), `returned_after_seconds` (seconds until the phone answered again, or null if unknown), `looks_false` and `marked`.

A lock looks false when the phone answered within 60 seconds after it (`returned_after_seconds` 60 or less) or the user marked it (`marked` true), which is what `looks_false` summarizes. Use `afk log` to see the failed pings and their reasons leading up to the lock, whether Bluetooth turned off or became unavailable, and when the phone returned. Then explain in plain words: when the session locked, the settings then in effect (`FAILURES` failed checks, about how many seconds per the estimate), and how soon the phone answered. Say why it looks false or why it looks like a real absence, and say what is unknown (for example `returned_after_seconds` null means nobody recorded the return).

## 3. Are the settings right?

Read `afk config --json` and `afk stats --json`. In `afk config --json`, every setting has `value` (value in effect, or null when it cannot be established), `default`, `type` (`integer` or `boolean`) and, for integers, `min` and `max`. The settings are `FAILURES`, `INTERVAL`, `TIMEOUT`, `WARN_AFTER`, `HISTORY_DAYS`, `LOCK_ON_BLUETOOTH_FAILURE`, `NOTIFY_SWITCH`, `NOTIFY_EVENTS` and `UPDATE_CHECK`. Text `afk config` also shows values pending a restart and an estimated usual time to lock.

- `FAILURES`: consecutive failed checks before locking (range `min` to `max` from the JSON).
- `INTERVAL`: seconds between pings. `TIMEOUT`: seconds a ping waits for an echo; connecting can take longer, so a failed check takes roughly `INTERVAL` plus `TIMEOUT` plus connection time.
- `WARN_AFTER`: seconds without seeing the phone before warning (`0` disables the warning). It does not control locking.
- `HISTORY_DAYS`: days of history kept (`0` turns history off and deletes it).
- `LOCK_ON_BLUETOOTH_FAILURE`: `yes` or `no`; whether unavailable PC Bluetooth counts as failed pings while armed. Turning PC Bluetooth off always pauses instead.
- `NOTIFY_SWITCH`: `yes` or `no`; whether to notify the result of turning the lock on or off from the command line or the shortcut.
- `NOTIFY_EVENTS`: `yes` or `no`; whether to notify everything else: warnings, setting changes, locks after a quick return and new versions. The two are independent: silencing all notifications needs both set to `no`.
- `UPDATE_CHECK`: `yes` or `no`; whether to look for a new version once a day. It uses the network and never installs anything.

How to read `comparison` in `afk stats --json`: one row for each candidate limit in `failures` from 2 to 20, with `usual_seconds` (estimated usual seconds to lock with that limit, or null if unavailable), `locks` (locks there would have been), `looks_false` (how many of those look false) and `unknown` (absences where this limit cannot be judged because observation stopped early, Bluetooth failed or entries were lost or cut by retention). Never treat `unknown` absences as avoided locks, and never recommend a limit with `unknown` absences as if they were certain. `usual_seconds` is an estimate that assumes the lock itself succeeds immediately.

When a suggestion is reasonable:
- Suggest changing `FAILURES` only with at least 7 days of data (from `period`) and at least 10 locks. Otherwise say clearly that there is not enough data yet, and propose no change of limit. If history is `off` or `empty`, say so and how to enable it only if the user asks.
- A few locks that look false are not enough reason by themselves: a higher `FAILURES` also leaves the PC unlocked longer after the user really leaves. How much longer is the difference between the two rows' `usual_seconds`.
- In every suggestion give both numbers: current `FAILURES` and its `usual_seconds`, and proposed `FAILURES` and its `usual_seconds` (say how many seconds or minutes longer it takes to lock), plus `locks`, `looks_false` and `unknown` for each. Mention `INTERVAL` and `TIMEOUT` if the user prefers a shorter usual time without a higher limit.

## 4. Change something

Ask first unless the user already asked for this exact change; say old and new values and what it means, then check `afk status --json` afterwards and report whether the PC is really protected.

- Change settings: `afk config set NAME VALUE` or `afk config set FAILURES 6 WARN_AFTER 600` for several settings saved together (all or none). Only use names and ranges from `afk config --json` (`yes`/`no` for boolean settings). The running service applies values on its next check without disarming. Repeat what the command reports (new value, or already set). With `NOTIFY_EVENTS` set to `no`, the user gets no warning that the PC is not protected: say it before changing it.
- Switch the lock: `afk on` starts it, `afk off` stops it until started again or reboot. Never switch it with `afk toggle` on a guess, and never turn it off without asking.
- Mark a false lock: `afk mark-false ID` for a lock's `id`, or `afk mark-false` for the most recent one; add `--undo` (`afk mark-false ID --undo`) to remove a mark. Only mark when the user says that lock was a mistake or agrees. Never edit the marks or history files.
- Change the phone: only if the user asks. `afk setup --choose` offers paired phones (and typing another address), tests that the phone answers and asks for the administrator password. Have the user run it in their terminal, or run it only where the user can answer its prompts.
- Update afk-bt: `afk update` installs a new version. It uses the network and the user's authorization and asks for confirmation itself. Run it only after the user agrees to update, and afterwards check `afk status --json` and tell the user whether the PC is protected.

## What not to do

- Never edit settings, configuration, history or mark files directly, run system commands with sudo or pkexec, or query the journal behind `afk log`.
- Never try to unlock a session, disable locking to stop false locks, or turn off notifications to hide a lock problem. Suggest setting changes with evidence and let the user decide.
- Never expose the history or treat this machine's data as something to share with external services.
