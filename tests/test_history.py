"""Exercise history through the service, CLI and notifier with fake commands."""

import fcntl
import json
import os
import select
import shutil
import signal
import subprocess
import sys
import time
import unittest
from contextlib import contextmanager, suppress

import test_afk_bt as scripts
from test_afk_bt import FAKES, MAC, REPO, ScriptTest

NOW = 1798265400
DAY = 86400
WAIT_UNTIL = '''
wait_until() {
  local deadline=$(("${EPOCHREALTIME%.*}" + 15))
  until "$@"; do
    (( ${EPOCHREALTIME%.*} < deadline )) || return 1
    /bin/sleep .02
  done
}
'''


class HistoryTest(ScriptTest):
    def setUp(self):
        super().setUp()
        self.history = self.root / "var/lib/afk-bt/history"
        self.marks = self.fake / "home/.local/state/afk-bt/false-locks"

    def afk(self, *args):
        return self.run_script("bin/afk", *args)

    def stats(self):
        result = self.afk("stats", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    @contextmanager
    def process(self, script, *args):
        with subprocess.Popen(
            [REPO / script, *args], env=self.env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True,
        ) as process:
            try:
                yield process
            finally:
                with suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)

    def wait_for(self, condition):
        deadline = time.monotonic() + 20
        while not condition():
            self.assertLess(time.monotonic(), deadline, "The expected condition did not occur")
            time.sleep(0.02)


class ServiceHistoryTest(HistoryTest):
    run_cycles = scripts.DaemonTest.run_cycles

    def clock(self, start=NOW, step=7, before_sleep=""):
        self.write("clock", """
if [[ $0 == */sbin/afk-bt ]]; then
  unset EPOCHSECONDS SECONDS
  trap 'read -r EPOCHSECONDS SECONDS < "$FAKE/time"' DEBUG
fi
""")
        self.env["BASH_ENV"] = str(self.fake / "clock")
        self.write("time", f"{start} 0\n")
        self.add_command(
            "sleep", before_sleep + f'''
read -r now uptime < "$FAKE/time"
printf "%s %s\n" "$((now + {step}))" "$((uptime + {step}))" > "$FAKE/time"
''' + FAKES["sleep"],
        )

    def events(self):
        return [line.split(" ", 1)[1] for line in self.history.read_text().splitlines() if line]

    def test_two_failed_checks_and_return_without_a_lock(self):
        self.clock()
        self.run_cycles(["ok", "no", "no", "ok"], conf="FAILURES=5\n")
        self.assertEqual(self.lock_count, 0)
        self.assertEqual(self.history.read_text().splitlines(), [
            f"{NOW} armed", f"{NOW + 7} failed 1", f"{NOW + 14} failed 2", f"{NOW + 21} returned",
        ])
        self.assertEqual(self.history.stat().st_mode & 0o777, 0o640)
        self.assertNotIn(MAC, self.history.read_text())

    def test_lock_precedes_its_history_and_checks_continue_until_return(self):
        self.clock()
        self.add_command("loginctl", '''
cat "$AFK_RUN_DIR/state" > "$FAKE/state-before-lock"
if grep -qE ' failed 5$| locked$' "$AFK_ROOT/var/lib/afk-bt/history" 2>/dev/null; then
  touch "$FAKE/history-before-lock"
fi
''')
        self.run_cycles(["ok", *["no"] * 8, "ok"], conf="FAILURES=5\n")
        self.assertEqual(self.read("state-before-lock"), "present 4 5\n")
        self.assertFalse((self.fake / "history-before-lock").exists())
        self.assertEqual(self.events(), [
            "armed", *(f"failed {n}" for n in range(1, 6)), "locked",
            "failed 6", "failed 7", "failed 8", "returned",
        ])
        self.assertEqual(self.read("run/lock"), f"{NOW + 35} {NOW + 63}\n")
        self.assertEqual((self.fake / "run/lock").stat().st_mode & 0o777, 0o644)
        self.write("active", "")
        data = self.stats()
        current = next(row for row in data["comparison"] if row["failures"] == data["failures"])
        self.assertEqual(current["locks"], self.lock_count)
        self.assertEqual(data["locks"][0]["returned_after_seconds"], 28)

    def test_whole_night_records_no_failures_after_twenty(self):
        self.clock(step=1800)
        self.run_cycles(["ok", *["no"] * 25, "ok"], conf="FAILURES=5\n")
        self.assertEqual(self.events(), [
            "armed", *(f"failed {n}" for n in range(1, 6)), "locked",
            *(f"failed {n}" for n in range(6, 21)), "returned",
        ])
        self.assertEqual(self.lock_count, 1)
        self.assertEqual(self.read("calls").count("bluetoothctl show"), 32)

    def test_absent_checks_match_the_baseline_commands_states_and_locks(self):
        self.add_command("bluetoothctl", 'echo "Powered: $(<"$FAKE/power")"')
        self.add_command("l2ping", FAKES["l2ping"].replace(
            "  drop-adapter)", '  power-off) echo no > "$FAKE/power" ;;\n  drop-adapter)',
        ))
        self.add_command("sleep", '''
if [[ $(<"$FAKE/cycles") == 6 ]]; then echo yes > "$FAKE/power"; fi
''' + FAKES["sleep"])
        # Each row is the Bluetooth work and state at the end of a check in version 0.2.0.
        for policy, days in (("no", 0), ("yes", 0), ("no", 7), ("yes", 7)):
            with self.subTest(policy=policy, days=days):
                self.write("power", "yes\n")
                self.write("calls", "")
                self.write("states", "")
                result = self.run_cycles(
                    ["ok", "no", "no", "power-off", "ok", "no", "no", "no", "ok", "unused"],
                    conf=f"FAILURES=2\nINTERVAL=5\nLOCK_ON_BLUETOOTH_FAILURE={policy}\nHISTORY_DAYS={days}\n",
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                commands = {"bluetoothctl": "query", "l2ping": "ping", "loginctl": "lock", "sleep": "sleep"}
                trace = [
                    commands[line.split()[0]] for line in self.read("calls").splitlines()
                    if line.split()[0] in commands
                ]
                self.assertEqual(" ".join(trace).strip().split(" sleep")[:-1], [
                    "query ping", " query ping query", " query ping query lock",
                    " query ping", " query", " query ping", " query ping query",
                    " query ping query lock", " query ping", " query ping",
                ])
                self.assertEqual(self.read("states").splitlines(), [
                    "present 0 2", "present 1 2", "absent 0 2", "absent 0 2", "paused 0 2",
                    "present 0 2", "present 1 2", "absent 0 2", "absent 0 2", "present 0 2",
                ])
                self.assertEqual(self.read("calls").count("sleep 5\n"), 10)
                self.assertEqual(self.lock_count, 2)

    def test_interrupted_absences_end_without_a_return(self):
        for name, pings, adapter in (
            ("stop", ["ok", "no", "no"], ()),
            ("off", ["ok", "no", "no", "ok", "ok"], ("yes", "yes", "yes", "yes", "yes", "no", "yes")),
            ("missing", ["ok", "no", "drop-adapter", "ok"], ()),
        ):
            with self.subTest(reason=name):
                self.history.unlink(missing_ok=True)
                self.write("states", "")
                self.clock()
                if name == "missing":
                    self.run_cycles(pings, adapter)
                    self.assertEqual(self.events(), ["armed", "failed 1", "ended"])
                else:
                    self.run_cycles(pings, adapter)
                    self.assertEqual(self.events(), ["armed", "failed 1", "failed 2", "ended"]
                                     + (["armed"] if name == "off" else []))

    def test_unavailable_checks_count_for_the_opt_in_and_interrupt_a_lock(self):
        self.clock()
        self.run_cycles(["ok"] * 5, ["yes", "unknown", "unknown", "yes", "yes"],
                        conf="FAILURES=2\nLOCK_ON_BLUETOOTH_FAILURE=yes\n")
        self.assertEqual(self.events(), ["armed", "failed 1", "failed 2", "locked", "ended", "armed"])
        self.assertEqual(self.read("run/lock"), f"{NOW + 14}\n")
        self.assertEqual(self.lock_count, 1)

    def test_unfollowed_absence_stores_nothing_until_the_phone_answers(self):
        self.clock()
        self.run_cycles(["ok", "no", "no", "ok", "unused", "unused"],
                        ["yes", "unknown", "unknown"], conf="FAILURES=2\nLOCK_ON_BLUETOOTH_FAILURE=yes\n")
        self.assertEqual(self.events(), ["armed", "failed 1", "failed 2", "locked", "ended", "armed"])
        self.assertEqual(self.lock_count, 1)

    def test_bluetooth_off_clears_the_pending_return_from_a_lock(self):
        self.clock()
        self.run_cycles(["ok", "no", "no", "ok", "ok"],
                        ["yes", "yes", "yes", "yes", "yes", "no", "yes"], conf="FAILURES=2\n")
        self.assertEqual(self.events(), ["armed", "failed 1", "failed 2", "locked", "ended", "armed"])
        self.assertEqual(self.read("run/lock"), f"{NOW + 14}\n")

    def test_return_is_published_fourteen_seconds_later_with_history_disabled(self):
        for source in ("defaults", "override"):
            with self.subTest(source=source):
                self.clock()
                self.history.write_text(f"{NOW - 100} armed\n")
                conf = "HISTORY_DAYS=0\n" if source == "defaults" else ""
                self.write_settings("HISTORY_DAYS=0\n" if source == "override" else "")
                self.run_cycles(["ok", "no", "no", "no", "ok"], conf="FAILURES=2\n" + conf)
                self.assertFalse(self.history.exists())
                self.assertEqual(self.read("run/lock"), f"{NOW + 14} {NOW + 28}\n")
                self.assertIn("HISTORY_DAYS=0\n", self.read("run/settings"))

    def test_days_change_applies_after_config_set(self):
        self.clock()
        self.history.write_text(f"{NOW} armed\n")
        # Use the actual root helper through fake pkexec.
        prefix = self.root / "usr/local"
        share = prefix / "share/afk-bt"
        share.mkdir(parents=True)
        (prefix / "bin").mkdir()
        (prefix / "bin/id").symlink_to(self.fake / "bin/id")
        for name in ("set-config", "settings.sh"):
            target = share / name
            target.write_bytes((REPO / "share/afk-bt" / name).read_bytes())
            target.chmod(0o755)
        self.assertEqual(self.afk("config", "set", "HISTORY_DAYS", "30").returncode, 0)
        self.assertEqual(self.settings.read_text(), "HISTORY_DAYS=30\n")
        self.run_cycles(["ok"])
        self.assertIn("HISTORY_DAYS=30\n", self.read("run/settings"))
        self.assertEqual(self.afk("config", "set", "HISTORY_DAYS", "0").returncode, 0)
        self.run_cycles(["ok"])
        self.assertFalse(self.history.exists())

    def test_running_service_deletes_history_on_next_check_after_disabling(self):
        self.clock(before_sleep='''
if [[ $(<"$FAKE/cycles") == 3 ]]; then
  printf "HISTORY_DAYS=0\n" > "$AFK_ROOT/etc/afk-bt/settings"
fi
''')
        self.write_settings("HISTORY_DAYS=7\n")
        self.history.write_text(f"{NOW - 100} armed\n")
        self.run_cycles(["ok", "no", "no", "ok"], conf="FAILURES=2\n")
        self.assertFalse(self.history.exists())
        self.assertEqual(self.lock_count, 1)
        self.assertIn("HISTORY_DAYS=0\n", self.read("run/settings"))

    def test_deletion_removes_abandoned_trims(self):
        self.history.write_text(f"{NOW} armed\n")
        abandoned = self.history.with_suffix(".tmp")
        abandoned.write_text(f"{NOW} armed\n")
        self.run_cycles(["ok"], conf="HISTORY_DAYS=0\n")
        self.assertFalse(self.history.exists())
        self.assertFalse(abandoned.exists())

    def test_deletion_is_remembered_after_reenabling(self):
        self.history.write_text(f"{NOW - 100} armed\n")
        self.clock(before_sleep='''
case $(<"$FAKE/cycles") in
  5) echo HISTORY_DAYS=0 > "$AFK_ROOT/etc/afk-bt/settings" ;;
  4) echo HISTORY_DAYS=7 > "$AFK_ROOT/etc/afk-bt/settings" ;;
  3) touch "$FAKE/release-stat"; /bin/sleep 1 ;;
esac
''')
        self.write_settings("HISTORY_DAYS=7\n")
        self.add_command("stat", WAIT_UNTIL + '''
wait_until test -e "$FAKE/release-stat" || exit 1
exec /usr/bin/stat "$@"
''')
        self.run_cycles(["ok", "ok", "ok", "no", "ok"])
        self.assertEqual(self.events(), ["failed 1", "returned"])

    def test_can_disable_history_again_before_the_first_new_write_finishes(self):
        self.clock(before_sleep=WAIT_UNTIL + '''
case $(<"$FAKE/cycles") in
  5)
    wait_until test -e "$FAKE/first-deletion" || kill "$PPID"
    echo HISTORY_DAYS=7 > "$AFK_ROOT/etc/afk-bt/settings" ;;
  4)
    wait_until test -e "$FAKE/append-started" || kill "$PPID"
    echo HISTORY_DAYS=0 > "$AFK_ROOT/etc/afk-bt/settings" ;;
  3) echo HISTORY_DAYS=7 > "$AFK_ROOT/etc/afk-bt/settings" ;;
  2) touch "$FAKE/release-append"; /bin/sleep 1 ;;
esac
''')
        with (self.fake / "clock").open("a") as target:
            target.write(WAIT_UNTIL + '''
if [[ $0 == */sbin/afk-bt ]]; then
  printf() {
    if [[ $1 == "%s" && ${2:-} == *" failed 1"$'\n'* ]] &&
       mkdir "$FAKE/append-started" 2>/dev/null; then
      wait_until test -e "$FAKE/release-append" || return 1
    fi
    builtin printf "$@"
  }
fi
''')
        self.add_command("rm", '''
/bin/rm "$@" || exit
if [[ $* == *"/var/lib/afk-bt/history"* ]]; then touch "$FAKE/first-deletion"; fi
''')
        self.write_settings("HISTORY_DAYS=0\n")
        self.run_cycles(["ok", "no", "no", "no", "ok"])
        self.assertNotIn(f"{NOW + 7} failed 1", self.history.read_text())

    def test_prunes_old_records_around_future_records_and_discards_a_partial_suffix(self):
        self.clock()
        self.history.write_text(
            f"{NOW + DAY} armed\n{NOW - 10 * DAY} failed 1\n{NOW - 100} ended\n"
            "Invalid data\n1798265300 failed 1"
        )
        self.run_cycles(["ok"])
        self.assertEqual(self.history.read_text(), f"{NOW + DAY} armed\n{NOW - 100} ended\n{NOW} armed\n")

    def test_prunes_daily_without_a_restart(self):
        # The first entry goes to the next check if the cleaning at the start is still running.
        self.clock(step="step", before_sleep=WAIT_UNTIL + '''
history=$AFK_ROOT/var/lib/afk-bt/history step=0
case $(<"$FAKE/cycles") in
  3) wait_until eval '! grep -q "^1797574200 " "$history"' && /bin/sleep .3 ;;
  2)
    wait_until grep -qx "1798265400 armed" "$history" || exit 1
    cp "$history" "$FAKE/first-history"
    step=86400 ;;
esac
''')
        old = f"{NOW - 7 * DAY} armed\n"
        self.history.write_text(f"{NOW - 8 * DAY} armed\n" + old)
        self.run_cycles(["ok", "ok", "ok"])
        self.assertEqual(self.read("first-history"), old + f"{NOW} armed\n")
        self.assertEqual(self.history.read_text(), f"{NOW} armed\n")

    def test_size_limit_keeps_the_newest_complete_lines(self):
        self.clock()
        oldest = f"{NOW - 400} armed\n"
        middle = f"{NOW - 300} failed 20\n"
        recent = f"{NOW - 5} ended\n"
        self.history.write_text(oldest + middle * (5_000_000 // len(middle) + 1) + recent)
        self.run_cycles(["ok"])
        data = self.history.read_text()
        self.assertLess(len(data), 5_000_000)
        self.assertGreater(len(data), 4_999_900)
        self.assertNotIn(oldest, data)
        self.assertTrue(data.startswith(middle))
        self.assertTrue(data.endswith(recent + f"{NOW} armed\n"))

    def test_missing_or_unwritable_history_is_reported_once_and_does_not_stop_locking(self):
        for broken in ("missing", "unwritable"):
            with self.subTest(reason=broken):
                self.write("calls", "")
                if broken == "missing":
                    self.history.parent.rmdir()
                else:
                    self.history.parent.mkdir()
                    self.history.mkdir()
                result = self.run_cycles(["ok", "no", "no", "no", "ok"], conf="FAILURES=2\n")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.lock_count, 1)
                self.assertEqual(self.states[-1], "present")
                self.assertEqual(result.stderr, "Could not store lock history\n")

    def test_disk_full_on_append_is_reported_once_and_lock_still_happens(self):
        self.clock()
        path = self.fake / "clock"
        with path.open("a") as target:
            target.write("""
if [[ $0 == */sbin/afk-bt ]]; then
  printf() {
    if [[ $1 == '%s' && ${2:-} == *' failed '* ]]; then
      echo 'No space left on device' >&2
      return 1
    fi
    builtin printf "$@"
  }
fi
""")
        result = self.run_cycles(["ok", "no", "no", "no"], conf="FAILURES=2\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.lock_count, 1)
        self.assertEqual(self.states[-1], "absent")
        self.assertEqual(result.stderr, "Could not store lock history\n")

    def test_stalled_history_maintenance_cannot_delay_a_lock(self):
        self.history.write_text(f"{NOW} armed\n")
        self.write("conf", f"BT_MAC={MAC}\nFAILURES=2\n")
        self.write("pings", "ok\nno\nno\n")
        self.write("cycles", "3\n")
        self.add_command("stat", '''
if mkdir "$FAKE/stat-started" 2>/dev/null; then
  read -r -t 25 release <> "$FAKE/release-stat" || exit 1
fi
exec /usr/bin/stat "$@"
''')
        self.add_command("loginctl", 'touch "$FAKE/locked"')
        gate = self.fake / "release-stat"
        os.mkfifo(gate)
        with os.fdopen(os.open(gate, os.O_RDWR | os.O_NONBLOCK), "wb", buffering=0) as release:
            with self.process("sbin/afk-bt") as daemon:
                try:
                    self.wait_for(lambda: (self.fake / "stat-started").exists())
                    self.wait_for(lambda: (self.fake / "locked").exists())
                finally:
                    release.write(b"ready\n")
                _, errors = daemon.communicate(timeout=20)
                self.assertEqual(daemon.returncode, 0, errors)

    def test_shutdown_abandons_a_stalled_writer_and_preserves_the_exit_status(self):
        for failing in (False, True):
            with self.subTest(failing=failing):
                self.history.write_text(f"{NOW} armed\n")
                self.write("conf", f"BT_MAC={MAC}\nFAILURES=2\n")
                self.write("pings", "ok\nno\nno\n")
                self.write("calls", "")
                (self.fake / "locked").unlink(missing_ok=True)
                self.add_command("stat", '''
echo "$$" >> "$FAKE/writer-children"
read -r -t 90 release <> "$FAKE/release-writer"
''')
                lock_step = 'exit 1' if failing else 'touch "$FAKE/locked"'
                self.add_command("mv", WAIT_UNTIL + f'''
if [[ ${{@: -1}} == "$AFK_RUN_DIR/state" && $(<"$AFK_RUN_DIR/state.tmp") == "absent 0 2" ]]; then
  wait_until test -s "$FAKE/writer-children" || exit 1
  {lock_step}
fi
exec /bin/mv "$@"
''')
                self.add_command("sleep", '[[ ! -e "$FAKE/locked" ]] || exec /bin/sleep 30')
                self.write("writer-children", "")
                gate = self.fake / "release-writer"
                if not gate.exists():
                    os.mkfifo(gate)
                with (os.fdopen(os.open(gate, os.O_RDWR | os.O_NONBLOCK), "wb", buffering=0) as release,
                      self.process("sbin/afk-bt") as daemon):
                    try:
                        if failing:
                            errors = iter(daemon.stderr.readline, "")
                            self.assertTrue(any("Could not publish state" in line for line in errors))
                        else:
                            self.wait_for(lambda: (self.fake / "locked").exists())
                        if not failing:
                            os.killpg(daemon.pid, signal.SIGTERM)
                        _, errors = daemon.communicate(timeout=30)  # long before the writer is released
                        self.assertEqual(daemon.returncode, int(failing), errors)
                        self.assertEqual(self.read("calls").count("loginctl lock-sessions"), 1)
                    finally:
                        release.write(b"release\n")

    def test_group_term_preserves_a_healthy_in_flight_write(self):
        self.write("conf", f"BT_MAC={MAC}\nFAILURES=2\n")
        self.write("pings", "ok\nno\nno\n")
        self.add_command("sleep", WAIT_UNTIL + '''
case $(<"$AFK_RUN_DIR/state") in
  "present 0 2")
    wait_until test -s "$AFK_ROOT/var/lib/afk-bt/history" || kill "$PPID" ;;
  "present 1 2")
    wait_until grep -q ' failed 1$' "$AFK_ROOT/var/lib/afk-bt/history" || kill "$PPID" ;;
  "absent 0 2") exec /bin/sleep 30 ;;
esac
''')
        self.add_command("stat", '''
if [[ $(<"$AFK_RUN_DIR/state") == "absent 0 2" ]] && mkdir "$FAKE/locked-write" 2>/dev/null; then
  echo "$$" > "$FAKE/locked-writer-pid"
  read -r -t 10 release <> "$FAKE/release-writer" || exit 1
  touch "$FAKE/locked-write-completed"
fi
exec /usr/bin/stat "$@"
''')
        gate = self.fake / "release-writer"
        os.mkfifo(gate)
        with (os.fdopen(os.open(gate, os.O_RDWR | os.O_NONBLOCK), "wb", buffering=0) as release,
              self.process("sbin/afk-bt") as daemon):
            try:
                self.wait_for(lambda: (self.fake / "locked-writer-pid").exists()
                              and self.read("locked-writer-pid").strip().isdigit())
                os.killpg(daemon.pid, signal.SIGTERM)
            finally:
                release.write(b"release\n")
            _, errors = daemon.communicate(timeout=4)
            self.assertEqual(daemon.returncode, 0, errors)
        self.assertTrue((self.fake / "locked-write-completed").exists())
        self.assertEqual(self.events(), ["armed", "failed 1", "failed 2", "locked", "ended"])

    def test_term_as_the_writer_starts_does_not_lose_its_batch(self):
        self.write("writer-startup", '''
if [[ $0 == */sbin/afk-bt ]]; then
  trap() {
    if [[ -z $1 && $BASHPID != "$$" && $state == absent && ! -e "$FAKE/writer-interrupted" ]]; then
      touch "$FAKE/writer-interrupted"
      kill -TERM "$$"
      kill -KILL "$BASHPID"
    fi
    builtin trap "$@"
  }
fi
''')
        self.env["BASH_ENV"] = str(self.fake / "writer-startup")
        self.run_cycles(["ok", "no", "no", "no"], conf="FAILURES=2\n")
        self.assertTrue((self.fake / "writer-interrupted").exists())
        self.assertEqual(self.events(), ["armed", "failed 1", "failed 2", "locked", "ended"])

    def test_every_signal_ends_the_service_with_a_stuck_disk(self):
        self.write("conf", f"BT_MAC={MAC}\nFAILURES=2\n")
        self.add_command("stat", "exec /bin/sleep 12")
        self.add_command("sleep", 'touch "$FAKE/sleeping"; exec /bin/sleep 30')
        for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            with self.subTest(signal=signum):
                self.history.write_text(f"{NOW} armed\n")
                self.write("pings", "ok\n")
                (self.fake / "sleeping").unlink(missing_ok=True)
                with self.process("sbin/afk-bt") as daemon:
                    self.wait_for(lambda: (self.fake / "sleeping").exists())
                    os.killpg(daemon.pid, signum)
                    self.assertEqual(daemon.wait(timeout=4), 0)

    def test_term_to_the_service_alone_interrupts_the_pause(self):
        self.write("conf", f"BT_MAC={MAC}\n")
        self.write("pings", "ok\n")
        self.add_command("sleep", 'touch "$FAKE/sleeping"; exec /bin/sleep 30')
        with self.process("sbin/afk-bt") as daemon:
            self.wait_for(lambda: (self.fake / "sleeping").exists())
            daemon.terminate()
            _, errors = daemon.communicate(timeout=5)  # Also waits for the pause to be gone.
            self.assertEqual(daemon.returncode, 0, errors)
        self.assertEqual(self.events(), ["armed"])

    def test_interrupted_pause_ends_the_service_even_if_its_signal_is_lost(self):
        self.write("conf", f"BT_MAC={MAC}\n")
        self.write("pings", "ok\n")
        self.add_command("sleep", "exit 143")
        with self.process("sbin/afk-bt") as daemon:
            self.assertEqual(daemon.wait(timeout=10), 0)

    def test_stuck_disk_delays_the_checks_only_once(self):
        self.history.write_text(f"{NOW} armed\n")
        self.add_command("stat", "exec /bin/sleep 12")
        self.write("conf", f"BT_MAC={MAC}\nFAILURES=2\n")
        self.write("pings", "ok\nno\nno\nok\nno\nno\n")
        self.write("cycles", "6\n")
        with self.process("sbin/afk-bt") as daemon:
            daemon.wait(timeout=8)
        self.assertEqual(self.read("calls").count("loginctl lock-sessions"), 2)

    def test_abandoned_copy_does_not_outlive_the_next_cleaning(self):
        self.history.write_text(f"{NOW - 10} armed\n")
        abandoned = self.history.with_suffix(".tmp")
        abandoned.write_text(f"{NOW - 8 * DAY} locked\n")
        self.clock()
        self.run_cycles(["ok"])
        self.assertFalse(abandoned.exists())
        self.assertEqual(self.events(), ["armed", "armed"])

    def test_cleaning_goes_on_after_the_clock_is_set_back(self):
        self.clock(step="step", before_sleep='''
step=0
if [[ $(<"$FAKE/cycles") == 3 ]]; then
  printf "1798265400 -500000\\n" > "$FAKE/time"
  echo "1797000000 armed" >> "$AFK_ROOT/var/lib/afk-bt/history"
fi
''')
        self.run_cycles(["ok", "ok", "ok"])
        self.assertEqual(self.history.read_text(), f"{NOW} armed\n")

    def break_storage(self, first, last):
        """Lose what is written after the checks from first to last, counted from the end."""
        self.add_command("l2ping", f'''
history=$AFK_ROOT/var/lib/afk-bt/history
case $(wc -l < "$FAKE/pings") in
  {first}) mv "$history" "$history.kept"; mkdir "$history" ;;
  {last - 1}) rmdir "$history"; mv "$history.kept" "$history" ;;
esac
''' + FAKES["l2ping"])

    def test_gap_waits_for_an_event_free_check_to_be_stored(self):
        self.clock()
        self.break_storage(3, 3)
        self.run_cycles(["ok"] + ["no"] * 20 + ["no", "ok"], conf="FAILURES=20\n")
        self.assertEqual(self.lock_count, 1)
        self.assertEqual(self.events()[-3:], ["failed 19", "gap", "returned"])
        self.assertEqual(self.stats()["comparison"][-1]["unknown"], 1)

    def test_slow_disk_does_not_change_the_schedule(self):
        self.write("conf", f"BT_MAC={MAC}\nFAILURES=2\nINTERVAL=5\n")
        self.write("pings", "ok\nno\nno\nok\n")
        self.history.write_text(f"{NOW} armed\n")
        self.add_command("stat", '/bin/sleep 1.5; exec /usr/bin/stat "$@"')
        self.add_command("sleep", 'echo "$EPOCHREALTIME" >> "$FAKE/pauses"; exec /bin/sleep "$1"')
        with self.process("sbin/afk-bt") as daemon:
            self.wait_for(lambda: (self.fake / "pauses").exists()
                          and len(self.read("pauses").splitlines()) >= 3)
            daemon.terminate()
            daemon.communicate(timeout=10)
        first, second, third = (float(line.replace(",", ".")) for line in self.read("pauses").splitlines()[:3])
        # A pause of five seconds plus a write of one and a half would take 13.
        self.assertLess(third - first, 12.5)
        self.assertGreater(third - first, 9.9)

    def test_lost_writes_leave_a_gap_instead_of_a_wrong_return(self):
        self.clock(step=35)
        self.break_storage(3, 2)  # The first return and the next failure.
        self.run_cycles(["ok", "no", "no", "ok", "no", "ok"], conf="FAILURES=2\n")
        self.assertEqual(self.events(), ["armed", "failed 1", "failed 2", "locked", "gap", "returned"])
        data = self.stats()
        self.assertEqual([lock["returned_after_seconds"] for lock in data["locks"]], [None])
        for row in data["comparison"]:
            self.assertEqual((row["locks"], row["unknown"]), (0, 1))

def absence(start, failures, *, locked=None, stop=None, returned=None):
    records = [(start, "armed")]
    for check in range(1, failures + 1):
        stamp = start + check * 15
        records.append((stamp, f"failed {check}"))
        if check == locked:
            records.append((stamp, "locked"))
    if stop is not None:
        records.append((stop, "ended"))
    if returned is not None:
        records.append((returned, "returned"))
    return "".join(f"{stamp} {event}\n" for stamp, event in records)


class HistoryCommandTest(HistoryTest):
    def setUp(self):
        super().setUp()
        self.write("conf", f"BT_MAC={MAC}\nFAILURES=5\n")
        self.env.update({"TZ": "UTC", "AFK_PYTHON": sys.executable})

    def test_gap_before_a_lock_keeps_its_return(self):
        self.history.write_text(
            f"{NOW} armed\n{NOW + 15} failed 1\n{NOW + 45} gap\n{NOW + 45} failed 3\n"
            f"{NOW + 45} locked\n{NOW + 80} returned\n"
        )
        data = self.stats()
        self.assertEqual(data["locks"][0]["returned_after_seconds"], 35)
        self.assertTrue(all(row["unknown"] == 1 for row in data["comparison"]))

    def test_comparison_distinguishes_avoided_real_and_unknown_locks(self):
        self.history.write_text(
            absence(NOW, 6, locked=5, returned=NOW + 104)
            + absence(NOW + 1000, 20, locked=5, returned=NOW + 4600)
            + absence(NOW + 5000, 6, stop=NOW + 5200)
            + absence(NOW + 6000, 2, locked=2)
            + absence(NOW + 7000, 1, returned=NOW + 7016)
        )
        data = self.stats()
        self.assertEqual(data["period"]["since"], NOW)
        self.assertEqual(data["failures"], 5)
        rows = {row["failures"]: row for row in data["comparison"]}
        self.assertEqual(list(rows), list(range(2, 21)))
        for limit, expected in ((2, (4, 0, 0)), (5, (3, 1, 1)), (6, (3, 1, 1)), (7, (1, 0, 2)), (20, (1, 0, 2))):
            with self.subTest(limit=limit):
                row = rows[limit]
                self.assertEqual((row["locks"], row["looks_false"], row["unknown"]), expected)
                self.assertEqual(row["usual_seconds"], limit * 15)
        self.assertEqual(data["locks"], [
            dict(id=NOW + 6030, time=NOW + 6030, returned_after_seconds=None, looks_false=False, marked=False),
            dict(id=NOW + 1075, time=NOW + 1075, returned_after_seconds=3525, looks_false=False, marked=False),
            dict(id=NOW + 75, time=NOW + 75, returned_after_seconds=29, looks_false=True, marked=False),
        ])

    def test_lost_observations_make_incomplete_absences_unknown_for_every_limit(self):
        for events in ("failed 1\nfailed 3\nlocked", "failed 1\nfailed 2\nlocked\nfailed 2\nlocked",
                       "locked"):
            with self.subTest(events=events):
                self.history.write_text(
                    absence(NOW, 2, locked=2, returned=NOW + 31)
                    + f"{NOW + 200} armed\n"
                    + "".join(f"{NOW + 220 + index} {event}\n"
                              for index, event in enumerate(events.splitlines()))
                    + f"{NOW + 240} returned\n"
                    + absence(NOW + 500, 1, returned=NOW + 518)
                )
                data = self.stats()
                self.assertEqual(len(data["locks"]), 1 + events.count("locked"))
                self.assertEqual([r["unknown"] for r in data["comparison"]], [1] * 19)
                self.assertEqual([r["locks"] for r in data["comparison"]], [1] + [0] * 18)
                self.assertEqual([r["looks_false"] for r in data["comparison"]], [1] + [0] * 18)

    def test_retained_suffix_does_not_count_but_the_next_absence_does(self):
        self.history.write_text(
            f"{NOW} failed 4\n{NOW + 1} returned\n"
            f"{NOW + 20} failed 1\n{NOW + 35} failed 2\n{NOW + 36} returned\n"
        )
        rows = self.stats()["comparison"]
        self.assertEqual([r["locks"] for r in rows], [1] + [0] * 18)
        self.assertEqual([r["unknown"] for r in rows], [0] * 19)

    def test_latest_lock_follows_append_order_after_clock_setback(self):
        self.history.write_text(absence(NOW + 300, 2, locked=2, returned=NOW + 450)
                                + absence(NOW, 2, locked=2, returned=NOW + 180))
        self.assertEqual([lock["id"] for lock in self.stats()["locks"]], [NOW + 30, NOW + 330])
        result = self.afk("mark-false")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.marks.read_text(), f"{NOW + 30}\n")

    def test_stats_reports_unreadable_marks_in_both_outputs(self):
        self.history.write_text(absence(NOW, 5, locked=5, returned=NOW + 180))
        self.marks.mkdir(parents=True)  # Opening a directory as marks cannot work, even as root.
        for args in ((), ("--json",)):
            with self.subTest(args=args):
                result = self.afk("stats", *args)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stderr, "Could not read false-lock marks. Marks are not included.\n")
                if args:
                    self.assertIs(json.loads(result.stdout)["marks_unreadable"], True)

    def test_ignores_invalid_truncated_and_non_text_data_without_executing_it(self):
        content = absence(NOW, 6, locked=5, returned=NOW + 105)
        path = self.fake / "ran-history"
        self.history.write_bytes(content.replace(
            "failed 4\n", f"failed 4\n$(touch {path})\n{NOW} failed 3\0\n{NOW} bad\xffevent\n"
        ).encode("latin-1") + f"{NOW + 500} locked".encode())
        self.marks.parent.mkdir(parents=True)
        self.marks.write_bytes(f"{NOW + 75}\0\n$(touch {path})\n{NOW + 75}".encode())
        data = self.stats()
        self.assertEqual(len(data["locks"]), 1)
        self.assertFalse(data["locks"][0]["marked"])
        self.assertFalse(path.exists())

    def test_nonregular_history_and_marks_do_not_block_the_cli(self):
        os.mkfifo(self.history)
        result = self.afk("stats", "--json")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(json.loads(result.stdout)["status"], "error")
        self.history.unlink()
        self.history.write_text(absence(NOW, 5, locked=5))
        self.marks.parent.mkdir(parents=True)
        os.mkfifo(self.marks)
        self.assertFalse(self.stats()["locks"][0]["marked"])
        self.assertEqual(self.afk("mark-false").returncode, 1)
        self.assertTrue(self.marks.is_fifo())

    def test_text_lists_ten_json_lists_all_and_neither_changes_configuration(self):
        self.history.write_text("".join(
            absence(NOW + index * 600, 5, locked=5, returned=NOW + index * 600 + 89)
            for index in range(12)
        ))
        self.write_settings("FAILURES=5\n")
        original = self.settings.stat()
        data = self.stats()
        result = self.afk("stats")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Now FAILURES=5.", result.stdout)
        self.assertIn("Locks: 12, 12 of them look false", result.stdout)
        self.assertIn(">  5", result.stdout)
        self.assertIn("7 to 20: the same", result.stdout)
        self.assertIn("14 s", result.stdout)
        self.assertEqual(len(data["locks"]), 12)
        displayed = [int(line.split()[0]) for line in result.stdout.splitlines()
                     if line.startswith("  ") and line.split() and len(line.split()[0]) == 10]
        self.assertEqual(displayed, [lock["id"] for lock in data["locks"][:10]])
        self.assertEqual(self.settings.stat().st_mtime_ns, original.st_mtime_ns)
        self.assertEqual(self.settings.read_text(), "FAILURES=5\n")
        self.assertNotRegex(self.read("calls"), r"pkexec|sudo|systemctl (start|stop|restart)")
        self.assertIn("stats [--json]", self.afk("--help").stdout)

    def test_disabled_empty_and_less_than_one_day_are_successful(self):
        for status, message in (
            ("empty", "History is empty."),
            ("partial", "History has less than one day of data."),
            ("off", "History is off."),
        ):
            with self.subTest(status=status):
                if status == "partial":
                    stamp = int(time.time()) - 60
                    self.history.write_text(f"{stamp} armed\n")
                if status == "off":
                    self.write_settings("HISTORY_DAYS=0\n")
                self.assertEqual(self.stats()["status"], status)
                result = self.afk("stats")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(message, result.stdout)

    def test_permission_error_explains_group_and_has_status_one(self):
        if os.geteuid() == 0:
            self.skipTest("Root can read the private history")
        self.history.write_text(f"{NOW} armed\n")
        self.history.parent.chmod(0o700)
        self.history.chmod(0)
        try:
            for args in ((), ("--json",)):
                with self.subTest(args=args):
                    result = self.afk("stats", *args)
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertIn("sudo or wheel", result.stderr)
                    if args:
                        self.assertEqual(json.loads(result.stdout)["status"], "denied")
        finally:
            self.history.chmod(0o640)

    def test_marks_last_id_undo_and_forgets_deleted_ids(self):
        self.history.write_text(absence(NOW, 7, locked=5, returned=NOW + 680))
        lock = NOW + 75
        result = self.afk("mark-false")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(time.strftime("%H:%M", time.gmtime(lock)), result.stdout)
        self.assertEqual(self.marks.read_text(), f"{lock}\n")
        self.assertEqual(self.marks.stat().st_mode & 0o777, 0o600)
        data = self.stats()
        self.assertTrue(data["locks"][0]["marked"])
        self.assertTrue(data["locks"][0]["looks_false"])
        self.assertEqual([row["looks_false"] for row in data["comparison"]], [1] * 6 + [0] * 13)
        self.assertEqual(self.afk("mark-false", str(lock), "--undo").returncode, 0)
        self.assertFalse(self.stats()["locks"][0]["looks_false"])
        self.assertEqual(self.afk("mark-false", str(lock)).returncode, 0)
        another = NOW + 1000
        self.history.write_text(absence(another, 5, locked=5, returned=another + 700))
        self.assertEqual(self.afk("mark-false", str(another + 75)).returncode, 0)
        self.assertEqual(self.marks.read_text(), f"{another + 75}\n")
        self.assertNotRegex(self.read("calls"), r"sudo|pkexec")

    def test_nothing_to_mark_changes_nothing(self):
        for args in ((), ("12",), ("12", "--undo")):
            with self.subTest(args=args):
                result = self.afk("mark-false", *args)
                self.assertEqual(result.returncode, 1)
                self.assertIn("No lock", result.stderr)
                self.assertFalse(self.marks.parent.exists())
        self.history.write_text(absence(NOW, 5, locked=5))
        self.assertEqual(self.afk("mark-false", "123").returncode, 1)
        self.assertFalse(self.marks.parent.exists())
        self.assertEqual(self.afk("mark-false", "bad").returncode, 2)
        self.assertEqual(self.afk("stats", "extra").returncode, 2)

    def test_concurrent_marks_in_xdg_state_share_the_lock(self):
        state = self.fake / "user-state"
        self.env["XDG_STATE_HOME"] = str(state)
        directory = state / "afk-bt"
        directory.mkdir(parents=True)
        self.history.write_text(absence(NOW, 5, locked=5) + absence(NOW + 200, 5, locked=5))
        self.write("mark_runner", r"""
import fcntl, os, runpy, sys

lock = fcntl.flock

def observed(*args):
    with open(os.environ["FAKE"] + "/mark-started", "w") as ready:
        ready.write("ready\n")
    return lock(*args)

fcntl.flock = observed
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
""")
        self.env["TEST_PYTHON"] = sys.executable
        self.add_command("mark-python", 'exec "$TEST_PYTHON" -I -B "$FAKE/mark_runner" "${@:3}"')
        self.env["AFK_PYTHON"] = str(self.fake / "bin/mark-python")
        started = self.fake / "mark-started"
        os.mkfifo(started)
        handle = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        with os.fdopen(os.open(started, os.O_RDWR | os.O_NONBLOCK), "rb", buffering=0) as ready:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX)
                with (self.process("bin/afk", "mark-false", str(NOW + 75)) as first,
                      self.process("bin/afk", "mark-false", str(NOW + 275)) as second):
                    for _ in range(2):
                        self.assertTrue(select.select([ready], [], [], 20)[0], "No mark reached the lock")
                        self.assertEqual(ready.readline(), b"ready\n")
                    self.assertFalse((directory / "false-locks").exists())
                    fcntl.flock(handle, fcntl.LOCK_UN)
                    for process in (first, second):
                        _, errors = process.communicate(timeout=20)
                        self.assertEqual(process.returncode, 0, errors)
            finally:
                os.close(handle)
        self.assertEqual((directory / "false-locks").read_text(), f"{NOW + 75}\n{NOW + 275}\n")
        self.assertFalse(self.marks.exists())

    def test_waiting_mark_reads_history_again_under_the_lock(self):
        self.marks.parent.mkdir(parents=True)
        self.history.write_text(absence(NOW, 5, locked=5))
        self.write("mark_runner", '''
import fcntl, os, runpy, sys
from pathlib import Path

lock = fcntl.flock

def observed(*args):
    lock(*args)
    # Model the newer mark having completed just before this lock was acquired.
    Path(os.environ["AFK_ROOT"] + "/var/lib/afk-bt/history").write_text(os.environ["UPDATED_HISTORY"])
    Path(os.environ["HOME"] + "/.local/state/afk-bt/false-locks").write_text(os.environ["NEW_MARK"])

fcntl.flock = observed
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
''')
        self.env.update(TEST_PYTHON=sys.executable, NEW_MARK=f"{NOW + 275}\n",
                        UPDATED_HISTORY=self.history.read_text() + absence(NOW + 200, 5, locked=5))
        self.add_command("mark-python", 'exec "$TEST_PYTHON" -I -B "$FAKE/mark_runner" "${@:3}"')
        self.env["AFK_PYTHON"] = str(self.fake / "bin/mark-python")
        result = self.afk("mark-false", str(NOW + 75))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.marks.read_text(), f"{NOW + 75}\n{NOW + 275}\n")

    def test_marks_lock_contention_has_a_deadline_and_a_message(self):
        self.history.write_text(absence(NOW, 5, locked=5))
        self.marks.parent.mkdir(parents=True)
        handle = os.open(self.marks.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(handle, fcntl.LOCK_EX)
            result = self.run_script("bin/afk", "mark-false", timeout=6)
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertIn("Timed out waiting for another false-lock mark change", result.stderr)
            self.assertFalse(self.marks.exists())
        finally:
            os.close(handle)


class ReturnNotificationTest(HistoryTest):
    def setUp(self):
        super().setUp()
        self.locked = NOW + 75
        self.returned = self.locked + 14
        self.write("run/state", "present 0 5\n")
        self.write("run/settings", "HISTORY_DAYS=7\n")
        self.history.write_text(absence(NOW, 5, locked=5, returned=self.returned))
        self.write("watch-clock", f'''if [[ $0 == */bin/afk && ${{1:-}} == watch ]]; then
  unset EPOCHSECONDS SECONDS
  EPOCHSECONDS={NOW}
  set -T
  trap 'read -r SECONDS < "$FAKE/watch-time"' DEBUG
fi
''')
        self.env.update(BASH_ENV=str(self.fake / "watch-clock"), AFK_PYTHON=str(self.fake / "bin/notice-python"), TZ="UTC")
        self.write("hint", "no\n")
        self.write("button", "")
        self.add_command("loginctl", '''
case "$1" in
  show-user) echo c7 ;;
  show-session) [[ $2 == c7 ]] && cat "$FAKE/hint" ;;
  *) exit 1 ;;
esac
''')
        self.fake_button('''
cat "$FAKE/hint" >> "$FAKE/hints-at-delivery"
echo "button $*" >> "$FAKE/return-notices"
touch "$FAKE/return-sent"
cat "$FAKE/button"
''')
        self.add_command("notify-send", '''
if [[ $* == *"Locked at "* ]]; then
  cat "$FAKE/hint" >> "$FAKE/hints-at-delivery"
  echo "$*" >> "$FAKE/return-notices"
  touch "$FAKE/return-sent"
elif [[ $* == *"Could not mark"* ]]; then
  touch "$FAKE/mark-error"
else
  touch "$FAKE/warning-sent"
fi
''')

    def fake_button(self, body):
        self.add_command("notice-python", f'''
if [[ ${{3:-}} != */notice.py ]]; then exec "{sys.executable}" "$@"; fi
shift 3
{body}''')

    def publish(self, returned=None):
        stamp = self.returned if returned is None else returned
        return f'echo "{self.locked} {stamp}" > "$AFK_RUN_DIR/lock"'

    def run_watch(self, *steps):
        plan = "\n".join(f"  {len(steps) - index}) {step} ;;" for index, step in enumerate(steps))
        self.add_command(
            "sleep", '''
wait_for() {
  local deadline=$((SECONDS + 20))
  until [[ -e $1 ]]; do
    (( SECONDS < deadline )) || { touch "$FAKE/watch-test-timeout"; kill "$PPID"; exit 1; }
    /bin/sleep 0.02
  done
}
case $(<"$FAKE/cycles") in
''' + plan + '''
esac
echo "$(( $(<"$FAKE/watch-time") + $1 ))" > "$FAKE/watch-time"
''' + FAKES["sleep"],
        )
        self.write("watch-time", "0\n")
        self.write("cycles", f"{len(steps)}\n")
        result = self.run_script("bin/afk", "watch", timeout=35)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.fake / "watch-test-timeout").exists(), self.read("calls"))
        return result

    def test_quick_return_waits_for_the_graphical_session_and_notifies_once(self):
        self.write("hint", "yes\n")
        self.run_watch(
            self.publish(),
            ':',
            '[[ $(grep -c "loginctl show-session" "$FAKE/calls") == 2 ]] || touch "$FAKE/missed-poll"; '
            'echo no > "$FAKE/hint"',
            'wait_for "$FAKE/return-sent"',
            'echo yes > "$FAKE/hint"',
            ':',
        )
        self.assertFalse((self.fake / "missed-poll").exists())
        self.assertEqual(self.read("hints-at-delivery"), "no\n")
        calls = self.read("calls")
        self.assertIn("loginctl show-session c7 -p LockedHint --value", calls)
        self.assertIn("sleep 5\n", calls)
        self.assertEqual(len(self.read("return-notices").splitlines()), 1)
        self.assertIn("button 600 false-lock Mark as false Bluetooth lock", self.read("return-notices"))
        hour = time.strftime("%H:%M", time.gmtime(self.locked))
        self.assertIn(f"Locked at {hour}; the phone answered 14 s later", self.read("return-notices"))

    def test_button_marks_the_id_that_the_notice_described(self):
        self.write("button", "false-lock\n")
        # Make a different lock the most recent one by the time the button is pressed.
        with self.history.open("a") as file:
            file.write(absence(NOW + 200, 5, locked=5, returned=NOW + 345))
        self.run_watch(self.publish(), 'wait_for "$HOME/.local/state/afk-bt/false-locks"')
        self.assertEqual(self.marks.read_text(), f"{self.locked}\n")

    def test_warnings_go_on_after_the_clock_is_set_back(self):
        self.run_watch('echo -3600 > "$FAKE/watch-time"; echo "present 5 5" > "$AFK_RUN_DIR/state"',
                       ':', 'wait_for "$FAKE/warning-sent"')

    def test_new_lock_after_clock_setback_is_not_hidden(self):
        previous = self.locked
        self.write("run/lock", f"{previous} {self.returned}\n")
        self.locked, self.returned = NOW - 500, NOW - 486
        self.run_watch(self.publish(), 'wait_for "$FAKE/return-sent"')
        self.assertIn("the phone answered 14 s later", self.read("return-notices"))

    def test_button_is_honored_after_turning_events_off(self):
        self.write_settings("NOTIFY_EVENTS=yes\n")
        self.fake_button(WAIT_UNTIL + '''
touch "$FAKE/return-sent"
wait_until grep -qx NOTIFY_EVENTS=no "$AFK_ROOT/etc/afk-bt/settings" 2>/dev/null || exit 1
echo false-lock
''')
        result = self.run_watch(
            self.publish(),
            'wait_for "$FAKE/return-sent"; echo NOTIFY_EVENTS=no > "$AFK_ROOT/etc/afk-bt/settings"',
            'wait_for "$HOME/.local/state/afk-bt/false-locks"',
        )
        self.assertEqual(self.marks.read_text(), f"{self.locked}\n")
        self.assertEqual(result.stdout + result.stderr, "")
        self.assertNotIn("notify-send ", self.read("calls"))

    def test_button_reports_a_mark_that_could_not_be_saved(self):
        self.marks.mkdir(parents=True)
        self.write("button", "false-lock\n")
        self.run_watch(self.publish(), 'wait_for "$FAKE/mark-error"')
        self.assertIn("Could not mark", self.read("calls"))

    def test_missing_or_unreadable_history_offers_no_mark_action(self):
        self.history.unlink()
        self.history.mkdir()  # An unusable file even when the test runs as root.
        self.run_watch(self.publish(), 'wait_for "$FAKE/return-sent"')
        self.assertNotIn("button", self.read("return-notices"))
        self.assertNotIn("mark-false", self.read("return-notices"))

    def test_long_absence_old_lock_and_malformed_records_are_ignored(self):
        for initial, step in (
            ("", self.publish(self.locked + 2400)),
            (f"{self.locked} {self.returned}\n", 'echo no > "$FAKE/hint"'),
            ("", 'printf "%s %s" ' + f'{self.locked} {self.returned} > "$AFK_RUN_DIR/lock"'),
            ("", rf'printf "%s %s\0\n" {self.locked} {self.returned} > "$AFK_RUN_DIR/lock"'),
        ):
            with self.subTest(initial=initial, step=step):
                self.write("calls", "")
                self.write("run/lock", initial)
                self.run_watch(step, 'echo yes > "$FAKE/hint"', 'echo no > "$FAKE/hint"', ':')
                self.assertNotRegex(self.read("calls"), "loginctl|notify-send")
        self.write("run/lock", "")
        self.run_watch(self.publish(), 'wait_for "$FAKE/return-sent"')
        self.assertEqual(len(self.read("return-notices").splitlines()), 1)

    def test_history_off_sends_explanation_without_a_mark_action(self):
        self.write("run/settings", "HISTORY_DAYS=0\n")
        self.run_watch(self.publish(), 'wait_for "$FAKE/return-sent"')
        self.assertIn("the phone answered 14 s later", self.read("return-notices"))
        self.assertNotIn("button", self.read("return-notices"))
        self.assertNotIn("mark-false", self.read("return-notices"))

    def test_unlocked_hint_without_desktop_action_support_sends_plain_text(self):
        self.fake_button("exit 3\n")
        self.run_watch(self.publish(), 'wait_for "$FAKE/return-sent"')
        self.assertNotIn("button", self.read("return-notices"))
        self.assertIn(f"Run 'afk mark-false {self.locked}' if it was a mistake.", self.read("return-notices"))
        self.assertNotIn("sleep 5\n", self.read("calls"))

    def test_uses_the_display_session_and_retries_failed_queries(self):
        self.env["XDG_SESSION_ID"] = "stale"
        self.write("hint", "yes\n")
        self.add_command("loginctl", '''
case "$1" in
  show-user) [[ -e "$FAKE/display-ready" ]] && echo c7 ;;
  show-session) [[ $2 == c7 && -e "$FAKE/hint-ready" ]] && cat "$FAKE/hint" ;;
esac
''')
        self.run_watch(
            self.publish(),
            'touch "$FAKE/display-ready"',
            'touch "$FAKE/hint-ready"',
            'echo no > "$FAKE/hint"',
            'wait_for "$FAKE/return-sent"',
        )
        calls = self.read("calls")
        self.assertEqual(calls.count("loginctl show-user"), 4)
        self.assertEqual(calls.count("loginctl show-session c7"), 3)
        self.assertNotIn("show-session stale", calls)
        self.assertEqual(self.read("hints-at-delivery"), "no\n")

    def test_warning_schedule_counts_time_spent_querying_the_session(self):
        self.write("hint", "yes\n")
        self.add_command("timeout", '''
if [[ $1 == -s && $2 == KILL && $4 == loginctl ]]; then
  budget=$3
  shift 3
elif [[ $1 == -k && $4 == loginctl ]]; then
  budget=$3
  shift 3
else
  exec /usr/bin/timeout "$@"
fi
now=$(<"$FAKE/watch-time")
if (( budget <= 2 )); then
  echo "$((now + budget))" > "$FAKE/watch-time"
  exit 124
fi
echo "$((now + 2))" > "$FAKE/watch-time"
exec "$@"
''')
        self.add_command("loginctl", '''
case "$1" in
  show-user) echo c7 ;;
  show-session) echo yes ;;
esac
''')
        self.add_command("notify-send", 'cat "$FAKE/watch-time" >> "$FAKE/warning-times"')
        self.run_watch(self.publish() + '\necho "present 5 5" > "$AFK_RUN_DIR/state"', *['''
now=$(<"$FAKE/watch-time")
if (( now + $1 >= 75 )); then echo "present 0 5" > "$AFK_RUN_DIR/state"
elif (( now + $1 >= 30 )); then echo "present 5 5" > "$AFK_RUN_DIR/state"; fi
'''] * 15)
        self.assertEqual(self.read("warning-times"), "60\n")

    def test_term_to_watch_pid_interrupts_its_sleep(self):
        self.write("watch-time", "0\n")
        self.add_command("sleep", 'echo "$$" > "$FAKE/sleep-pid"; exec /bin/sleep 25')
        with self.process("bin/afk", "watch") as watcher:
            self.wait_for(lambda: (self.fake / "sleep-pid").exists())
            watcher.terminate()
            _, errors = watcher.communicate(timeout=5)
            self.assertEqual(watcher.returncode, 0, errors)
            with self.assertRaises(ProcessLookupError):
                os.kill(int(self.read("sleep-pid")), 0)

    def test_events_off_sends_nothing_even_with_a_lock_failure(self):
        self.write_settings("NOTIFY_EVENTS=no\n")
        result = self.run_watch(
            self.publish() + '\necho "present 5 5" > "$AFK_RUN_DIR/state"', ':', ':', ':',
        )
        self.assertEqual(result.stdout + result.stderr, "")
        self.assertNotRegex(self.read("calls"), "notify-send|loginctl")
        self.write("run/lock", "")
        self.run_watch(self.publish(),
                       'echo NOTIFY_EVENTS=yes > "$AFK_ROOT/etc/afk-bt/settings"',
                       'wait_for "$FAKE/return-sent"')

    def test_disabling_events_silences_an_error_from_an_open_notification(self):
        self.write_settings("NOTIFY_EVENTS=yes\n")
        self.add_command("notice-python", '''
case "$3" in
  */notice.py)
    echo NOTIFY_EVENTS=no > "$AFK_ROOT/etc/afk-bt/settings"
    echo false-lock ;;
  */history.py)
    echo "$PPID" > "$FAKE/mark-attempt"
    exit 1 ;;
esac
''')
        self.run_watch(self.publish(), '''
wait_for "$FAKE/mark-attempt"
deadline=$((SECONDS + 20))
until [[ -s $FAKE/mark-attempt ]] && ! kill -0 "$(<"$FAKE/mark-attempt")" 2>/dev/null; do
  (( SECONDS < deadline )) || { touch "$FAKE/watch-test-timeout"; kill "$PPID"; exit 1; }
  /bin/sleep 0.02
done
''')
        self.assertFalse((self.fake / "mark-error").exists())

    def test_open_notification_does_not_block_warnings_and_is_stopped_with_watch(self):
        os.mkfifo(self.fake / "hold-button")
        self.fake_button('''
echo "$$" > "$FAKE/notify-pid"
touch "$FAKE/return-sent"
read -r -t 25 answer <> "$FAKE/hold-button"
''')
        self.add_command("notify-send", 'touch "$FAKE/warning-sent"')
        result = self.run_watch(
            self.publish(),
            'wait_for "$FAKE/return-sent"; echo "unavailable 0 5" > "$AFK_RUN_DIR/state"',
            ':',
            'wait_for "$FAKE/warning-sent"',
        )
        self.assertIn("Bluetooth is unavailable", result.stdout)
        with self.assertRaises(ProcessLookupError):
            os.kill(int(self.read("notify-pid")), 0)


NOTICE_SERVER = '''
import json, os, subprocess, sys
from gi.repository import Gio, GLib

helper, seconds, capabilities, script = sys.argv[1:]
NAME, PATH = "org.freedesktop.Notifications", "/org/freedesktop/Notifications"
XML = """<node><interface name="org.freedesktop.Notifications">
<method name="GetCapabilities"><arg type="as" direction="out"/></method>
<method name="CloseNotification"><arg type="u" direction="in"/></method>
<method name="Notify"><arg type="s" direction="in"/><arg type="u" direction="in"/>
<arg type="s" direction="in"/><arg type="s" direction="in"/><arg type="s" direction="in"/>
<arg type="as" direction="in"/><arg type="a{sv}" direction="in"/><arg type="i" direction="in"/>
<arg type="u" direction="out"/></method>
</interface></node>"""
seen = {"shown": [], "closed": []}
loop = GLib.MainLoop()

def handle(bus, sender, path, interface, method, parameters, call):
    if method == "GetCapabilities":
        call.return_value(GLib.Variant("(as)", (capabilities.split(","),)))
    elif method == "CloseNotification":
        seen["closed"].append(parameters.unpack()[0])
        call.return_value(None)
    else:
        seen["shown"].append(parameters.unpack())
        call.return_value(GLib.Variant("(u)", (7,)))
        for signal, notice, value in json.loads(script):
            kind = "(us)" if signal == "ActionInvoked" else "(uu)"
            # Only to the caller, as GNOME may do.
            bus.emit_signal(sender, PATH, NAME, signal, GLib.Variant(kind, (notice, value)))

bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
bus.register_object(PATH, Gio.DBusNodeInfo.new_for_xml(XML).interfaces[0], handle, None, None)

def start(*_):
    child = Gio.Subprocess.new([sys.executable, "-I", "-B", helper, seconds, "mark", "Mark", "Title", "Body"],
                               Gio.SubprocessFlags.STDOUT_PIPE)
    child.communicate_utf8_async(None, None, finish)

def finish(child, result):
    seen["output"] = child.communicate_utf8_finish(result)[1]
    seen["status"] = child.get_exit_status()
    loop.quit()

Gio.bus_own_name_on_connection(bus, NAME, Gio.BusNameOwnerFlags.NONE, start, None)
GLib.timeout_add_seconds(15, lambda: sys.exit("timed out"))
loop.run()
print(json.dumps(seen))
'''


class NoticeTest(unittest.TestCase):
    HELPER = str(REPO / "share/afk-bt/notice.py")

    @classmethod
    def setUpClass(cls):
        cls.python = "/usr/bin/python3" if os.path.exists("/usr/bin/python3") else sys.executable
        probe = subprocess.run([cls.python, "-c", "from gi.repository import Gio"], capture_output=True)
        cls.has_bus = probe.returncode == 0 and shutil.which("dbus-run-session") is not None

    def show(self, *signals, seconds=10, capabilities="body,actions"):
        if not self.has_bus:
            self.skipTest("needs python3-gi and dbus-run-session")
        result = subprocess.run(
            ["dbus-run-session", "--", self.python, "-c", NOTICE_SERVER, self.HELPER, str(seconds),
             capabilities, json.dumps(signals)],
            capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_prints_the_action_only_for_its_own_button(self):
        seen = self.show(["ActionInvoked", 6, "mark"], ["ActionInvoked", 7, "other"], ["ActionInvoked", 7, "mark"])
        self.assertEqual((seen["status"], seen["output"]), (0, "mark\n"))
        self.assertEqual(seen["shown"], [["AFK", 0, "dialog-information", "Title", "Body", ["mark", "Mark"], {}, -1]])

    def test_closing_the_notification_is_no_answer(self):
        seen = self.show(["NotificationClosed", 6, 2], ["ActionInvoked", 6, "mark"], ["NotificationClosed", 7, 2])
        self.assertEqual((seen["status"], seen["output"], seen["closed"]), (0, "", []))

    def test_closes_the_notification_when_it_stops_listening(self):
        seen = self.show(seconds=1)
        self.assertEqual((seen["status"], seen["output"], seen["closed"]), (0, "", [7]))

    def test_shows_nothing_on_a_desktop_without_buttons(self):
        seen = self.show(capabilities="body")
        self.assertEqual((seen["status"], seen["shown"]), (3, []))

    def test_reports_that_no_button_was_possible_without_a_session_bus(self):
        result = subprocess.run(
            [sys.executable, "-I", "-B", self.HELPER, "1", "mark", "Mark", "Title", "Body"],
            env={"PATH": os.environ["PATH"], "DBUS_SESSION_BUS_ADDRESS": "unix:path=/nonexistent"},
            capture_output=True, text=True, timeout=20)
        self.assertEqual((result.returncode, result.stdout), (3, ""), result.stderr)
