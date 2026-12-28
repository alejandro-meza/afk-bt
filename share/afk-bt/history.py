"""Read service history and keep the current user's false-lock marks."""

import argparse
import fcntl
import json
import os
import re
import stat
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

STAMP = rb"(?:0|[1-9][0-9]{0,11})"
EVENT = re.compile(rb"(" + STAMP + rb") (?:(armed|locked|returned|ended|gap)|failed ([1-9]|1[0-9]|20))\n")
MARK = re.compile(STAMP + rb"\n")
MAX_TIME = 253402214399  # Leave a day for local offsets within datetime's range.


def timestamp(stamp, fmt):
    return datetime.fromtimestamp(stamp).strftime(fmt)


def history_path():
    return Path(os.environ.get("AFK_ROOT", "") + "/var/lib/afk-bt/history")


def marks_path():
    state = os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state"
    return Path(state) / "afk-bt" / "false-locks"


def records(path):
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    except FileNotFoundError:
        return
    with os.fdopen(descriptor, "rb") as source:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise OSError("Expected a regular data file")
        yield from source


def read_marks(path):
    return {int(line) for line in records(path) if MARK.fullmatch(line)}


def read_history(path):
    """Return the earliest event and absences in append order."""
    first = None
    absences = []
    failures, locks = [], []
    began = False
    complete = True
    lost = False

    def close(returned=None):
        nonlocal failures, locks, complete, lost
        if failures or locks:
            # Retention may leave a prefix with locks but no observed beginning.
            absences.append((failures if complete else None, locks, None if lost else returned, began))
        failures, locks, complete, lost = [], [], True, False

    for line in records(path):
        match = EVENT.fullmatch(line)
        if match is None:
            continue
        stamp, event, count = match.groups()
        stamp = int(stamp)
        if stamp > MAX_TIME:
            continue
        first = stamp if first is None else min(first, stamp)
        if count is not None:
            count = int(count)
            if count == 1:
                close()
                began = True
            if count != len(failures) + 1:
                complete = False
            failures.append(stamp)
        elif event == b"locked":
            if locks or not failures:
                complete = False
            locks.append(stamp)
        elif event == b"gap":
            began = True
            if failures or locks:
                complete = False
                # The return of these locks can be among the lost events.
                lost = bool(locks)
        else:  # A return, arming or end establishes a boundary.
            close(stamp if event == b"returned" else None)
            began = True
    close()
    return first, absences


def elapsed(start, end):
    if start is not None and end is not None and end >= start:
        return end - start
    return None


def looks_false(seconds, marked):
    return marked or (seconds is not None and seconds <= 60)


def summarize(first, absences, marks, days, limit, cycle, now):
    comparison = [
        dict(failures=n, usual_seconds=None if cycle is None else n * cycle,
             locks=0, looks_false=0, unknown=0)
        for n in range(2, 21)
    ]
    locks = []
    for failures, actual_locks, returned, began in absences:
        marked = False
        for index, locked in enumerate(actual_locks):
            marked = locked in marks
            seconds = elapsed(locked, returned) if index == len(actual_locks) - 1 else None
            locks.append(dict(id=locked, time=locked, returned_after_seconds=seconds,
                              looks_false=looks_false(seconds, marked), marked=marked))
        if not began:
            continue
        for row in comparison:
            n = row["failures"]
            if failures is None:
                row["unknown"] += 1
            elif n <= len(failures):
                row["locks"] += 1
                seconds = elapsed(failures[n - 1], returned)
                row["looks_false"] += looks_false(seconds, marked)
            elif returned is None:
                row["unknown"] += 1
    if days == 0:
        status = "off"
    elif first is None:
        status = "empty"
    elif now - first < 86400:
        status = "partial"
    else:
        status = "ok"
    return dict(status=status, period=dict(since=first, until=now), failures=limit,
                comparison=comparison, locks=locks[::-1])


def comparison_rows(rows, limit):
    """Keep the current limit visible when collapsing an identical final run."""
    end = len(rows) - 1
    while end > 0:
        row, previous = rows[end], rows[end - 1]
        if (row["failures"] == limit or
                any(row[key] != previous[key] for key in ("locks", "looks_false", "unknown"))):
            break
        end -= 1
    if len(rows) - end > 2:
        return rows[:end + 1], (rows[end + 1]["failures"], rows[-1]["failures"])
    return rows, None


def show_stats(data):
    status = data["status"]
    if status == "off":
        print("History is off. Run 'afk config set HISTORY_DAYS 7' to turn it on.")
        return
    if status == "empty":
        print("History is empty.")
        return
    if status == "partial":
        print("History has less than one day of data.")
    start, end = data["period"]["since"], data["period"]["until"]
    days = max(1, (end - start + 86399) // 86400)
    limit = data["failures"]
    print(f"Since {timestamp(start, '%b %d, %H:%M')} ({days} {'day' if days == 1 else 'days'}). "
          f"Now FAILURES={limit if limit is not None else 'unavailable'}.")
    locks = data["locks"]
    print(f"\nLocks: {len(locks)}, {sum(lock['looks_false'] for lock in locks)} of them look false")
    if locks:
        print("  ID          When           Phone back after")
    for lock in locks[:10]:
        seconds = lock["returned_after_seconds"]
        if seconds is None:
            duration = "unknown"
        elif seconds < 60:
            duration = f"{seconds} s"
        else:
            duration = f"{seconds // 60} min"
        note = "looks false" if lock["looks_false"] else ""
        if lock["marked"]:
            note += " (marked)"
        print(f"  {lock['id']:<10}  {timestamp(lock['time'], '%b %d %H:%M')}   {duration:<9}{note}".rstrip())

    rows, same = comparison_rows(data["comparison"], limit)
    unknown = any(row["unknown"] for row in rows)
    print("\nFAILURES  Usual time  Locks  Look false" + ("  Unknown" if unknown else ""))
    for row in rows:
        marker = ">" if row["failures"] == limit else " "
        time_text = "unknown" if row["usual_seconds"] is None else f"{row['usual_seconds']} s"
        suffix = f"{row['unknown']:>9}" if unknown else ""
        print(f"{marker:>5}{row['failures']:>3}{time_text:>12}{row['locks']:>7}{row['looks_false']:>12}{suffix}")
    if same:
        print(f"{same[0]} to {same[1]}: the same")


def stats(args, days, limit, cycle):
    parser = argparse.ArgumentParser(prog="afk stats", allow_abbrev=False)
    parser.add_argument("--json", action="count", default=0)
    options = parser.parse_args(args)
    if options.json > 1:
        parser.error("Specify --json once.")
    now = int(time.time())
    try:
        first, absences = read_history(history_path()) if days != 0 else (None, [])
    except OSError as error:
        if isinstance(error, PermissionError):
            status, message = "denied", "Could not read history. You need to be in the sudo or wheel group."
        else:
            status, message = "error", "Could not read history."
        if options.json:
            print(json.dumps(dict(status=status, period=dict(since=None, until=now), failures=limit,
                                  comparison=[], locks=[])))
        print(message, file=sys.stderr)
        return 1
    marks_unreadable = False
    try:
        marks = read_marks(marks_path())
    except OSError:
        marks = set()
        marks_unreadable = True
        print("Could not read false-lock marks. Marks are not included.", file=sys.stderr)
    data = summarize(first, absences, marks, days, limit, cycle, now)
    data["marks_unreadable"] = marks_unreadable
    if options.json:
        print(json.dumps(data))
    else:
        show_stats(data)
    return 0


def choose_lock(lock_id):
    try:
        _, absences = read_history(history_path())
    except PermissionError:
        print("Could not read history. You need to be in the sudo or wheel group.", file=sys.stderr)
        return None, set()
    except OSError:
        print("Could not read history.", file=sys.stderr)
        return None, set()
    locks = [locked for _, actual_locks, _, _ in absences for locked in actual_locks]
    known = set(locks)
    chosen = lock_id if lock_id is not None else (locks[-1] if locks else None)
    if chosen not in known:
        print("No lock in the history." if lock_id is None else "No lock with that ID.", file=sys.stderr)
        return None, set()
    return chosen, known


def update_marks(path, lock_id, undo):
    if not path.parent.is_dir() and choose_lock(lock_id)[0] is None:
        return None
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Lock a stable inode across the read and atomic replacement.
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        deadline = time.monotonic() + 3
        while True:
            try:
                fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("Timed out waiting for another false-lock mark change.")
                time.sleep(0.05)
        lock_id, known = choose_lock(lock_id)
        if lock_id is None:
            return None
        marks = read_marks(path) & known
        if undo:
            marks.discard(lock_id)
        else:
            marks.add(lock_id)
        with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="ascii",
                                         delete=False) as output:
            pending = Path(output.name)
            try:
                output.writelines(f"{mark}\n" for mark in sorted(marks))
                output.close()
                pending.replace(path)
            finally:
                pending.unlink(missing_ok=True)
        return lock_id
    finally:
        os.close(directory)


def lock_identifier(value):
    if not value.isascii() or not re.fullmatch(STAMP, value.encode("ascii")):
        raise argparse.ArgumentTypeError("Use a lock ID from 'afk stats'.")
    return int(value)


def mark_false(args):
    parser = argparse.ArgumentParser(prog="afk mark-false", allow_abbrev=False)
    parser.add_argument("id", nargs="?", type=lock_identifier)
    parser.add_argument("--undo", action="count", default=0)
    options = parser.parse_args(args)
    if options.undo > 1:
        parser.error("Specify --undo once.")
    try:
        chosen = update_marks(marks_path(), options.id, options.undo)
    except TimeoutError as error:
        print(error, file=sys.stderr)
        return 1
    except OSError:
        print("Could not save false-lock marks.", file=sys.stderr)
        return 1
    if chosen is None:
        return 1
    hour = timestamp(chosen, "%H:%M")
    print(f"Removed the mark from the lock at {hour}." if options.undo
          else f"Marked the lock at {hour} as false.")
    return 0


if __name__ == "__main__":
    operation, *arguments = sys.argv[1:]
    if operation == "stats":
        settings = [int(value) if value else None for value in arguments[:3]]
        raise SystemExit(stats(arguments[3:], *settings))
    raise SystemExit(mark_false(arguments))
