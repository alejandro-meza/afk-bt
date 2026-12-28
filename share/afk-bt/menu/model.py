"""State, settings, and journal decisions shared by the menu and its tests."""

import json
import re
import unicodedata
from contextlib import suppress
from datetime import datetime

from locales import display


def status_value(returncode, output):
    if returncode == 0:
        with suppress(ValueError, RecursionError):
            status = json.loads(output)
            if isinstance(status, dict):
                service = status.get("service")
                if service in ("off", "failed", "unconfigured", "unknown"):
                    return status
                if service == "on" and status.keys() >= {
                    "state", "bluetooth", "failures", "max_failures", "protected", "lock_failed",
                    "lock_on_bluetooth_failure",
                }:
                    return status
    return {"service": "unknown"}


def usual_time(settings):
    # The usual failed check includes both the echo timeout and connection time.
    values = [settings.get(name, {}).get("value") for name in ("FAILURES", "INTERVAL", "TIMEOUT")]
    if all(type(value) is int for value in values):
        failures, interval, timeout = values
        return failures * (interval + timeout + 2)
    return None


def status_text(status, settings, text):
    service = status["service"]
    if service == "failed":
        return "warning", text("state.unprotected"), text("reason.failed"), text("effect.failed")
    if service != "on":
        return "idle", text(f"state.{service}"), text(f"reason.{service}"), text(f"effect.{service}")
    state = status["state"]
    bluetooth = status["bluetooth"]
    count, limit = status["failures"], status["max_failures"]

    if state is None:
        return "warning", text("state.unprotected"), text("reason.no-state"), ""
    if status["protected"] is True:
        seconds = usual_time(settings) if settings.get("FAILURES", {}).get("value") == limit else None
        effect = (text("effect.limit.time", count=limit, seconds=seconds)
                  if seconds is not None else text("effect.limit", count=limit))
        reason = text("reason.checks", count=count, limit=limit) if count else text("reason.answers")
        return "good", text("state.protected"), reason, effect
    if bluetooth == "off":
        return "idle", text("state.paused"), text("reason.bluetooth-off"), text("effect.no-lock")

    if bluetooth in ("no-adapter", "no-service"):
        reason = text(f"reason.{bluetooth}")
        if state == "present":
            reason = text("reason.bluetooth-checks", reason=reason, count=count, limit=limit)
            if status["lock_failed"]:
                return "warning", text("state.unprotected"), reason, text("reason.lock-failed")
            policy = {True: "counts", False: "ignored", None: "unknown"}
            return "warning", text("state.unprotected"), reason, text(
                "effect.bluetooth." + policy[status["lock_on_bluetooth_failure"]]
            )
        return "warning", text("state.unprotected"), reason, text("effect.no-lock")
    if state == "paused":
        return "idle", text("state.paused"), text("reason.paused"), text("effect.no-lock")
    if status["lock_failed"]:
        reason, effect = "lock-failed", "retry"
    elif state in ("unseen", "unavailable"):
        reason, effect = state, "until-answer" if state == "unseen" else "no-lock"
    elif state == "present":
        reason, effect = "no-state", "no-lock"
    else:
        reason = "absent" if state == "absent" else "waiting"
        effect = "until-return" if state == "absent" else "until-answer"
        return "idle", text("state.waiting"), text(f"reason.{reason}"), text(f"effect.{effect}")
    return "warning", text("state.unprotected"), text(f"reason.{reason}"), text(f"effect.{effect}")


def main_actions(service):
    first = {"on": "off", "off": "on", "failed": "on", "unknown": "retry", "unconfigured": "choose"}[service]
    preferences = () if service == "unconfigured" else ("settings", "phone")
    return (first, "activity", *preferences, "language", "skill", "update", "exit")


def setting_label(name, text):
    key = f"setting.{name}"
    label = text(key)
    return display(name) if label == key else label


def setting_value(name, value, text):
    if value is None:
        return text("value.unavailable")
    if type(value) is bool:
        return text("value.yes" if value else "value.no")
    if name in ("INTERVAL", "TIMEOUT", "WARN_AFTER"):
        return text("value.seconds", seconds=value)
    if name == "HISTORY_DAYS":
        return text("value.days", days=value)
    return str(value)


def valid_number(value, setting):
    return (
        re.fullmatch(r"0|[1-9][0-9]*", value) is not None
        and len(value) <= len(str(setting["max"]))
        and setting["min"] <= int(value) <= setting["max"]
    )


STOPS = {
    "WARN_AFTER": (0, 60, 120, 180, 300, 600, 900, 1800, 3600, 7200, 14400, 28800, 86400),
    "HISTORY_DAYS": (0, 1, 3, 7, 14, 30, 60, 90, 180, 365),
}


def next_number(name, setting, current, direction):
    low, high = setting["min"], setting["max"]
    if current is None:
        return min(high, max(low, setting["default"]))
    if name in STOPS:
        within = [stop for stop in STOPS[name] if low <= stop <= high]
        if direction > 0:
            return next((stop for stop in within if stop > current), current)
        return next((stop for stop in reversed(within) if stop < current), current)
    step = 5 if name == "INTERVAL" else 1
    target = (current // step + 1) * step if direction > 0 else ((current - 1) // step) * step
    return min(high, max(low, target))


def comparison_detail(data, limit, text):
    rows = {row["failures"]: row for row in data["comparison"]}
    chosen, current = rows[limit], rows.get(data["failures"])
    unknown = chosen["unknown"]
    if limit == data["failures"]:
        return text("compare.in-use"), text("compare.unknown", count=unknown) if unknown else ""
    if current is None:
        return text("compare.no-current"), text("compare.unknown", count=unknown) if unknown else ""

    def change(kind, difference):
        direction = "more" if difference > 0 else "fewer" if difference < 0 else "same"
        return text(f"compare.{kind}.{direction}", count=abs(difference))

    unknown_count = unknown or current["unknown"]
    locks = (text("compare.unknown", count=unknown_count) if unknown_count else
             change("locks", chosen["locks"] - current["locks"]))
    before, after = current["usual_seconds"], chosen["usual_seconds"]
    duration = text("settings.time.unavailable") if None in (before, after) else change("time", after - before)
    return locks, duration


def cell_width(text):
    return sum(
        0 if unicodedata.category(char) in {"Mn", "Me", "Cf"} else
        2 if unicodedata.east_asian_width(char) in {"W", "F"} else 1
        for char in text
    )


def pad(text, width):
    return text + " " * max(0, width - cell_width(text))


BLUETOOTH_REASONS = {
    "No Bluetooth adapter": "no-adapter",
    "Bluetooth service does not answer": "no-service",
}
FAILURE = re.compile(
    r"(No answer from phone|No Bluetooth adapter|Bluetooth service does not answer)"
    r" \(([0-9]+)/([0-9]+)\) after ([0-9]+)s(?:: (.*))?"
)
LOCK_FAILED = ". Could not lock the sessions: will retry"
SYSTEMD_EVENTS = {
    "9d1aaa27d60140bd96365438aad20286": "stopped",
    "39f53479d3a045ac8e11786248231fbf": None,  # started
    "7d4958e842da4a758f6c1cdc7b36dcc5": None,  # starting
    "de5b426a63be47a7b6ac3eaac82e2f6f": None,  # stopping
    "7ad2d189f7e94e70a38c781354912448": None,  # deactivated
}


def journal_message(message):
    """Return an event key and the fields used by its translation."""
    failed = message.endswith(LOCK_FAILED)
    failure = FAILURE.fullmatch(message.removesuffix(LOCK_FAILED))
    if failure:
        reason, count, limit, seconds, detail = failure.groups()
        return ("lock-failed" if failed else "failure",
                dict(reason=BLUETOOTH_REASONS.get(reason, "no-answer"), count=count,
                     limit=limit, seconds=seconds, detail=detail))
    start = re.fullmatch(r"Start: ping every (\d+)s, lock after (\d+) failures \(timeout (\d+)s\)", message)
    if start:
        interval, count, timeout = start.groups()
        return "start", dict(interval=interval, count=count, timeout=timeout)
    unseen = re.fullmatch(r"Phone not seen for (\d+)s: not armed, will not lock", message)
    if unseen:
        return "unseen", dict(seconds=unseen[1])
    fixed = {
        "Phone present: armed": "present",
        "Sessions locked": "lock",
        "PC Bluetooth is off: paused, will not lock": "paused",
        "Settings changed": "settings",
        "Ignoring unreadable or damaged settings overrides": "overrides",
        "Could not store lock history": "history-error",
        "Could not publish the last lock": "lock-file-error",
    }
    if message in fixed:
        return fixed[message], {}
    for reason, code in BLUETOOTH_REASONS.items():
        if message == f"{reason}: unavailable, will not lock":
            return "unavailable", dict(reason=code)
    for prefix, kind in (
        ("Configuration error: ", "configuration"),
        ("Could not publish settings to ", "settings-error"),
        ("Could not publish state to ", "state-error"),
    ):
        if message.startswith(prefix):
            return kind, dict(detail=message.removeprefix(prefix))
    return "raw", dict(detail=message)


def journal_events(output):
    """Return groups newest first, with failures and the return attached to a lock."""
    groups = []
    first_failure = None
    lock = None
    previous_run = None
    previous_boot = None
    for line in output.split("\n"):
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
            stamp = int(entry["__REALTIME_TIMESTAMP"])
            hour = datetime.fromtimestamp(stamp / 1_000_000).strftime("%Y-%m-%d %H:%M:%S")
            message = entry["MESSAGE"]
            if isinstance(message, list):
                message = bytes(message).decode("utf-8", errors="replace")
            if not isinstance(message, str):
                continue
        except (KeyError, OverflowError, OSError, TypeError, ValueError):
            continue
        message_id = entry.get("MESSAGE_ID")
        if isinstance(message_id, str) and message_id in SYSTEMD_EVENTS:
            kind = SYSTEMD_EVENTS[message_id]
            if kind is not None:
                groups.append([(hour, kind, {})])
            continue
        if entry.get("_PID") == "1" or entry.get("SYSLOG_IDENTIFIER") == "systemd":
            kind, fields = "raw", {}
        else:
            kind, fields = journal_message(message)
            if kind != "raw" or entry.get("_SYSTEMD_UNIT") == "afk-bt.service":
                invocation = entry.get("_SYSTEMD_INVOCATION_ID")
                boot = entry.get("_BOOT_ID")
                run = boot, invocation
                if (kind == "start" or boot != previous_boot
                        or (invocation and previous_run is not None and run != previous_run)):
                    first_failure, lock = None, None
                previous_boot = boot
                if invocation or kind == "start":
                    previous_run = run if invocation else None
        if kind == "raw":
            fields["detail"] = " ".join(message.split("\n"))
        group_start = None
        if kind == "present":
            first_failure = None
            if lock is not None:
                locked_at, group_start = lock
                kind, fields = "return", dict(seconds=max(0, (stamp - locked_at) // 1_000_000))
                lock = None
        elif kind in ("failure", "lock-failed"):
            if first_failure is None or fields["count"] == "1":
                first_failure = len(groups)
        elif kind == "lock":
            group_start = first_failure if first_failure is not None else len(groups)
            first_failure, lock = None, (stamp, group_start)
        elif kind in ("paused", "unavailable", "unseen"):
            first_failure = None
        event = (hour, kind, fields)
        if group_start is None:
            groups.append([event])
        else:
            # Include every intervening row from the first failure or lock onward.
            rows = [item for group in groups[group_start:] for item in group]
            groups[group_start:] = [rows + [event]]
    return [list(reversed(group)) for group in reversed(groups)]


def journal_unreadable(status, diagnostic, events):
    if status:
        return True
    diagnostic = diagnostic.casefold()
    return not events and any(reason in diagnostic for reason in (
        "permission denied", "insufficient permissions", "not seeing messages from other users",
    ))
