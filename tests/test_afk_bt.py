"""Run the scripts against fake system commands; no Bluetooth, sudo or GNOME needed."""

import fcntl
import json
import os
import pty
import re
import select
import shutil
import signal
import subprocess
import tempfile
import time
import unittest
from contextlib import ExitStack, suppress
from email.utils import parsedate_to_datetime
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
MAC = "02:00:00:00:00:01"
SHORTCUT = "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/afk-bt/"
BLUETOOTH_QUERY = (
    "bash", "-euc", '. "$1"; bluetooth_state', "bluetooth-query",
    str(REPO / "share/afk-bt/bluetooth.sh"),
)
SETTINGS_HELPER = "share/afk-bt/settings.sh"
SET_CONFIG = "share/afk-bt/set-config"
NUMERIC_SETTINGS = {
    "FAILURES": (5, 2, 20),
    "INTERVAL": (10, 5, 120),
    "TIMEOUT": (3, 1, 30),
    "WARN_AFTER": (300, 0, 86400),
    "HISTORY_DAYS": (7, 0, 365),
}
BOOLEAN_SETTINGS = {
    "LOCK_ON_BLUETOOTH_FAILURE": False,
    "NOTIFY_SWITCH": True,
    "NOTIFY_EVENTS": True,
    "UPDATE_CHECK": False,
}

LOCAL_FILES = {
    "etc/polkit-1/rules.d/50-afk-bt.rules",
    "usr/local/bin/afk",
    "usr/local/lib/systemd/system/afk-bt.service",
    "usr/local/lib/systemd/user/afk-bt-notify.service",
    "usr/local/lib/systemd/user/afk-bt-update.service",
    "usr/local/lib/systemd/user/afk-bt-update.timer",
    "usr/local/sbin/afk-bt",
    "usr/local/share/afk-bt/afk-bt.conf.example",
    "usr/local/share/afk-bt/bluetooth.sh",
    "usr/local/share/afk-bt/history.py",
    "usr/local/share/afk-bt/notice.py",
    "usr/local/share/afk-bt/history.sh",
    "usr/local/share/afk-bt/logo/README.md",
    "usr/local/share/afk-bt/logo/logo.sh",
    "usr/local/share/afk-bt/logo/logo.txt",
    "usr/local/share/afk-bt/menu/__main__.py",
    "usr/local/share/afk-bt/menu/locales.py",
    "usr/local/share/afk-bt/menu/model.py",
    "usr/local/share/afk-bt/menu/screen.py",
    "usr/local/share/afk-bt/menu/state.py",
    "usr/local/share/afk-bt/menu/view.py",
    "usr/local/share/afk-bt/set-config",
    "usr/local/share/afk-bt/settings.sh",
    "usr/local/share/afk-bt/setup",
    "usr/local/share/afk-bt/update.py",
    "usr/local/share/afk-bt/skill.py",
    "usr/local/share/afk-bt/skill/afk-bt/SKILL.md",
    "usr/local/share/afk-bt/version",
    "usr/local/share/applications/afk-bt.desktop",
} | {
    str(Path("usr/local") / path.relative_to(REPO))
    for path in (REPO / "share/afk-bt/locales").glob("*.json")
}

# Each fake logs its arguments. Scripted fakes consume one line per call.
LOG = '#!/bin/bash\necho "${0##*/} $*" >> "$FAKE/calls"\n'
NEXT = 'line=$(head -n1 "$FAKE/{0}"); sed -i 1d "$FAKE/{0}"\n'
FAKES = {
    "bluetoothctl": 'case "$*" in\n'
    "  show) " + NEXT.format("adapter") + 'echo "Powered: ${line:-yes}" ;;\n'
    '  "devices Paired") cat "$FAKE/paired" ;;\nesac',
    "l2ping": NEXT.format("pings") + r'''
case "$line" in
  ok|no-echo)
    echo "Ping: ${*: -1} from 02:00:00:00:00:02 (data size 44) ..."
    if [ "$line" = ok ]; then
      echo "44 bytes from ${*: -1} id 0 time 5.81ms"
      echo "1 sent, 1 received, 0% loss"
    else
      echo "1 sent, 0 received, 100% loss"
    fi
    exit 0 ;;
  drop-adapter) rmdir "$AFK_SYS_DIR/hci0" ;;
  hang) echo "$$" > "$FAKE/ping_pid"; read -r ;;
esac
echo "Can't connect: Host is down" >&2
exit 1''',
    "loginctl": NEXT.format("locks") + '[ "$line" != fail ]',
    # Records the published state, then ends the endless loop after the last cycle.
    "sleep": 'cat "$AFK_RUN_DIR/state" >> "$FAKE/states" 2>/dev/null\n'
    'if [[ -n ${FAKE_WATCH_CLOCK:-} ]]; then echo "$(( $(<"$FAKE_WATCH_CLOCK") + $1 ))" > "$FAKE_WATCH_CLOCK"; fi\n'
    'n=$(<"$FAKE/cycles"); echo $((n - 1)) > "$FAKE/cycles"\n[ "$n" -gt 1 ] || { kill "$PPID"; exit 143; }  # systemd signals the pause too',
    "systemctl": 'case "$*" in\n'
    '  "show -p ActiveState,SubState "*)\n'
    '    if [[ -f $FAKE/service-properties ]]; then cat "$FAKE/service-properties"\n'
    '    elif [[ -e $FAKE/active ]]; then printf "ActiveState=active\\nSubState=running\\n"\n'
    '    else printf "ActiveState=inactive\\nSubState=dead\\n"; fi ;;\n'
    '  "show -p NeedDaemonReload --value "*) echo no ;;\n'
    '  *is-active*) [ -e "$FAKE/active" ] || exit 3 ;;\n'
    '  *is-failed*) [ -e "$FAKE/service-failed" ] ;;\n'
    '  *) [ ! -e "$FAKE/denied" ] ;;\nesac',
    "notify-send": "",
    "gsettings": '[ "$1" != get ] || cat "$FAKE/keybindings"',
    # Root only inside the fake sudo.
    "sudo": 'export FAKE_UID=0\nexec "$@"',
    "pkexec": '[[ $1 != --disable-internal-agent ]] || shift\nexport FAKE_UID=0\nexec "$@"',
    "id": 'echo "$FAKE_UID"',
    "getent": '[[ $1 == group && $2 == "${FAKE_ADMIN_GROUP:-sudo}" ]]',
    "install": '''if [[ $1 == -d && ${2:-} == -o && ${3:-} == root && ${4:-} == -g ]]; then
  target=$8
  if [[ $target == /var/lib/afk-bt ]]; then target=$AFK_ROOT$target; fi
  exec /usr/bin/install -d -m "$7" "$target"
fi
exec /usr/bin/install "$@"''',
}


class ScriptTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.fake = Path(tmp.name)
        self.root = self.fake / "root"
        self.settings = self.root / "etc/afk-bt/settings"
        for name in ("bin", "run", "home", "root/var/lib/afk-bt", "bluetooth/hci0"):
            (self.fake / name).mkdir(parents=True)
        for name, body in FAKES.items():
            self.add_command(name, body)
        for name in ("calls", "states", "adapter", "paired", "pings", "locks"):
            self.write(name, "")
        self.write("cycles", "1\n")
        self.write("keybindings", "@as []\n")
        self.write("conf", f"BT_MAC={MAC}\nFAILURES=3\n")
        self.env = {
            "PATH": f"{self.fake}/bin:/usr/local/bin:/usr/bin:/bin",
            "HOME": str(self.fake / "home"),
            "FAKE": str(self.fake),
            "AFK_CONF": str(self.fake / "conf"),
            "AFK_ROOT": str(self.root),
            "AFK_RUN_DIR": str(self.fake / "run"),
            "AFK_SYS_DIR": str(self.fake / "bluetooth"),
            "FAKE_UID": "1000",
        }

    def add_command(self, name, body):
        path = self.fake / "bin" / name
        path.write_text(LOG + body + "\n")
        path.chmod(0o755)

    def write(self, name, text):
        (self.fake / name).write_text(text)

    def write_settings(self, text):
        self.settings.parent.mkdir(parents=True, exist_ok=True)
        self.settings.write_text(text)

    def read(self, name):
        return (self.fake / name).read_text()

    def remove_adapter(self):
        (self.fake / "bluetooth/hci0").rmdir()

    def shorten_timeout(self, seconds, command):
        # Exercise the real timeout after matching the production limit.
        self.add_command(
            "timeout",
            f'if [[ $1 = -k && $2 = 1 && $3 = {seconds} && $4 = {command} ]]; then\n'
            '  shift 3; command -p timeout -k 1 1 "$@"\n'
            'else\n  command -p timeout "$@"\nfi',
        )

    def run_script(self, script, *args, stdin=subprocess.DEVNULL, timeout=20):
        return subprocess.run(
            [str(REPO / script), *args],
            env=self.env, stdin=stdin, capture_output=True, text=True, timeout=timeout,
        )


class BluetoothQueryTest(ScriptTest):
    def query(self):
        result = subprocess.run(
            BLUETOOTH_QUERY, env=self.env, capture_output=True, text=True, timeout=10, check=True
        )
        return result.stdout.strip()

    def test_reports_power_and_unexpected_output(self):
        for power, state in (("yes", "on"), ("no", "off"), ("unknown", "no-service")):
            with self.subTest(power=power):
                self.write("adapter", f"{power}\n")
                self.assertEqual(self.query(), state)

    def test_no_adapter_skips_bluetoothctl(self):
        self.remove_adapter()
        (self.fake / "bluetooth/hci0-extra").mkdir()
        self.assertEqual(self.query(), "no-adapter")
        self.assertEqual(self.read("calls"), "")

    def test_hung_query_is_bounded_for_helper_service_and_status(self):
        self.write("active", "")
        self.write("cycles", "2\n")
        self.add_command(
            "bluetoothctl", 'echo "Powered: yes"\n'
            'if [[ ${DAEMON_QUERY:-} != yes || ! -s "$FAKE/states" ]]; then\n'
            '  echo "$$" >> "$FAKE/bluetooth_pids"; read -r\n'
            'fi',
        )
        commands = {
            "helper": (BLUETOOTH_QUERY, self.env),
            "service": ((REPO / "sbin/afk-bt",), self.env | {"DAEMON_QUERY": "yes"}),
            "status": ((REPO / "bin/afk", "status"), self.env | {"AFK_RUN_DIR": str(self.fake / "stale")}),
        }
        (self.fake / "stale").mkdir()
        self.write("stale/state", "present 0 3\n")
        # Run the real timeouts together. Closing the pipe releases the fake on failure.
        read_fd, write_fd = os.pipe()
        with os.fdopen(read_fd, "rb") as stdin, ExitStack() as stack, os.fdopen(write_fd, "wb"):
            started = time.monotonic()
            processes = {
                name: stack.enter_context(subprocess.Popen(
                    args, env=env, stdin=stdin, stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE, text=True,
                ))
                for name, (args, env) in commands.items()
            }
            results = {
                name: process.communicate(timeout=max(0, started + 10 - time.monotonic()))
                for name, process in processes.items()
            }
            self.assertLess(time.monotonic() - started, 10)
        self.assertEqual(processes["helper"].returncode, 0, results["helper"][1])
        self.assertEqual(results["helper"][0], "no-service\n")
        self.assertIn("Bluetooth service does not answer: unavailable", results["service"][0])
        self.assertEqual(self.read("states").splitlines(), ["unavailable 0 3", "waiting 0 3"])
        self.assertEqual(processes["status"].returncode, 0, results["status"][1])
        self.assertEqual(
            results["status"][0],
            "NOT PROTECTED: Bluetooth service does not answer (0/3 failed checks); "
            "could not read the service's Bluetooth failure setting\n",
        )
        for pid in self.read("bluetooth_pids").splitlines():
            with self.assertRaises(ProcessLookupError):
                os.kill(int(pid), 0)


class DaemonTest(ScriptTest):
    def run_cycles(self, pings, adapter=(), conf="", **kwargs):
        self.write("pings", "".join(f"{p}\n" for p in pings))
        self.write("adapter", "".join(f"{a}\n" for a in adapter))
        self.write("conf", f"BT_MAC={MAC}\nFAILURES=3\n{conf}")
        self.write("cycles", f"{len(pings)}\n")
        result = self.run_script("sbin/afk-bt", **kwargs)
        self.states = [line.split()[0] for line in self.read("states").splitlines()]
        self.lock_count = self.read("calls").count("loginctl lock-sessions")
        return result

    def advance_clock_at_each_cycle(self, before_sleep=""):
        self.write("seconds", "0\n")
        self.write(
            "clock",
            'if [[ $0 == */sbin/afk-bt ]]; then\n'
            '  unset EPOCHSECONDS\n'
            '  trap \'read -r EPOCHSECONDS < "$FAKE/seconds"\' DEBUG\n'
            'fi\n',
        )
        self.env["BASH_ENV"] = str(self.fake / "clock")
        self.add_command(
            "sleep", before_sleep + 'n=$(<"$FAKE/seconds"); echo $((n + 1)) > "$FAKE/seconds"\n'
            + FAKES["sleep"],
        )

    def test_locks_once_after_consecutive_failures(self):
        self.run_cycles(["ok", "no", "no", "no", "no", "no"])
        self.assertEqual(self.lock_count, 1)
        self.assertEqual(self.states, ["present"] * 3 + ["absent"] * 3)

    def test_locks_after_five_failures_by_default(self):
        self.assertIn("\nFAILURES=5\n", (REPO / "share/afk-bt/afk-bt.conf.example").read_text())
        self.run_cycles(["ok"] + ["no"] * 5, conf="FAILURES=\n")
        self.assertEqual(self.lock_count, 1)
        self.assertEqual(self.states, ["present"] * 5 + ["absent"])

    def test_an_answer_resets_the_failure_count(self):
        self.run_cycles(["ok", "no", "no", "ok", "no", "no"])
        self.assertEqual(self.lock_count, 0)

    def test_rearms_when_the_phone_returns(self):
        self.run_cycles(["ok", "no", "no", "no", "ok", "no", "no", "no"])
        self.assertEqual(self.lock_count, 2)

    def test_never_locks_before_seeing_the_phone(self):
        self.run_cycles(["no"] * 6)
        self.assertEqual(self.lock_count, 0)
        self.assertEqual(self.states[-1], "waiting")

    def test_connection_without_echo_does_not_arm(self):
        self.run_cycles(["no-echo"])
        self.assertEqual(self.read("states"), "waiting 0 3\n")
        self.assertEqual(self.lock_count, 0)

    def test_hung_ping_counts_as_a_failure(self):
        self.shorten_timeout(45, "l2ping")
        self.add_command("l2ping", "command -p sleep 0.2\n" + FAKES["l2ping"])
        read_fd, write_fd = os.pipe()
        with os.fdopen(read_fd, "rb") as stdin, os.fdopen(write_fd, "wb"):
            result = self.run_cycles(["ok", "hang"], stdin=stdin, timeout=6)
        self.assertEqual(self.read("states"), "present 0 3\npresent 1 3\n")
        self.assertIn("Ping timed out", result.stdout)
        with self.assertRaises(ProcessLookupError):
            os.kill(int(self.read("ping_pid")), 0)

    def test_adapter_off_pauses_and_disarms(self):
        # The first ping slot is consumed only when the adapter is on.
        self.run_cycles(["ok", "no", "no", "no", "no"], adapter=["yes", "no", "yes", "yes", "yes"])
        self.assertEqual(self.lock_count, 0)
        self.assertEqual(self.states, ["present", "paused"] + ["waiting"] * 3)

    def test_no_adapter_at_start_disarms_and_logs_once(self):
        self.remove_adapter()
        result = self.run_cycles(["ok"] * 3)
        self.assertEqual(self.read("states").splitlines(), ["unavailable 0 3"] * 3)
        self.assertEqual(result.stdout.count("No Bluetooth adapter"), 1)
        self.assertNotIn("bluetoothctl", self.read("calls"))
        self.assertNotIn("l2ping", self.read("calls"))
        self.assertNotIn("loginctl", self.read("calls"))

    def test_bluetooth_failure_while_armed_clears_failures_without_locking(self):
        self.env["LOCK_ON_BLUETOOTH_FAILURE"] = "yes"
        for setting in ("", "LOCK_ON_BLUETOOTH_FAILURE=no\n"):
            with self.subTest(setting=setting):
                self.write("states", "")
                self.write("calls", "")
                result = self.run_cycles(
                    ["ok", "no", "no", "no", "no"],
                    adapter=["yes", "yes", "yes", "unknown", "unknown", "unknown"],
                    conf="FAILURES=2\n" + setting,
                )
                self.assertEqual(
                    self.read("states").splitlines(),
                    ["present 0 2", "present 1 2"] + ["unavailable 0 2"] * 3,
                )
                self.assertEqual(result.stdout.count("Bluetooth service does not answer"), 1)
                self.assertEqual(self.read("calls").count("l2ping"), 2)
                self.assertNotIn("loginctl", self.read("calls"))

    def test_lasting_bluetooth_failure_locks_once_when_enabled(self):
        result = self.run_cycles(
            ["ok"] * 6, adapter=["yes"] + ["unknown"] * 5,
            conf="LOCK_ON_BLUETOOTH_FAILURE=yes\n",
        )
        self.assertEqual(self.read("states").splitlines(), [
            "present 0 3", "present 1 3", "present 2 3", "absent 0 3",
            "unavailable 0 3", "unavailable 0 3",
        ])
        self.assertEqual(self.lock_count, 1)
        self.assertEqual(self.read("calls").count("l2ping"), 1)
        lines = [line for line in result.stdout.splitlines() if "Bluetooth service does not answer" in line]
        self.assertEqual(len(lines), 4)
        for number, line in enumerate(lines[:3], start=1):
            self.assertRegex(line, rf"^Bluetooth service does not answer \({number}/3\) after \d+s$")
        self.assertEqual(lines[-1], "Bluetooth service does not answer: unavailable, will not lock")
        self.assertNotIn("No answer from phone", result.stdout)
        self.assertEqual(result.stdout.splitlines().count("Sessions locked"), 1)

    def test_answer_resets_a_counted_bluetooth_failure(self):
        self.run_cycles(
            ["ok"] * 5, adapter=["yes", "unknown", "yes", "unknown", "yes"],
            conf="LOCK_ON_BLUETOOTH_FAILURE=yes\nFAILURES=2\n",
        )
        self.assertEqual(self.read("states").splitlines(), [
            "present 0 2", "present 1 2", "present 0 2", "present 1 2", "present 0 2",
        ])
        self.assertEqual(self.lock_count, 0)

    def test_bluetooth_failure_during_ping_counts_once_and_retries_lock(self):
        self.write("locks", "fail\n")
        result = self.run_cycles(
            ["ok", "no", "drop-adapter", "no", "no"],
            conf="LOCK_ON_BLUETOOTH_FAILURE=yes\nFAILURES=2\n",
        )
        self.assertEqual(self.read("states").splitlines(), [
            "present 0 2", "present 1 2", "present 2 2", "absent 0 2", "unavailable 0 2",
        ])
        self.assertEqual(self.lock_count, 2)
        self.assertEqual(result.stdout.count("No answer from phone"), 1)
        self.assertEqual(result.stderr.count("\n"), 1)
        self.assertRegex(
            result.stderr,
            r"^No Bluetooth adapter \(2/2\) after \d+s\. Could not lock the sessions: will retry\n$",
        )
        self.assertRegex(result.stdout, r"No Bluetooth adapter \(3/2\) after \d+s")
        self.assertNotIn(MAC, result.stdout + result.stderr)

    def test_bluetooth_failure_only_counts_while_armed_and_powered_off_pauses(self):
        self.run_cycles(
            ["ok", "no", "no", "no", "no"],
            adapter=["unknown", "yes", "unknown", "yes", "no", "unknown"],
            conf="LOCK_ON_BLUETOOTH_FAILURE=yes\nFAILURES=2\n",
        )
        self.assertEqual(self.read("states").splitlines(), [
            "unavailable 0 2", "present 0 2", "present 1 2", "paused 0 2", "unavailable 0 2",
        ])
        self.assertEqual(self.lock_count, 0)
        self.assertEqual(self.read("calls").count("l2ping"), 2)

    def test_rejects_invalid_bluetooth_failure_setting(self):
        for value in ("", "maybe"):
            with self.subTest(value=value):
                result = self.run_cycles(["ok"], conf=f"LOCK_ON_BLUETOOTH_FAILURE={value}\n")
                self.assertEqual(result.returncode, 78)
                self.assertIn("LOCK_ON_BLUETOOTH_FAILURE must be yes or no", result.stderr)
        self.assertEqual(self.read("calls"), "")

    def test_adapter_removed_during_last_ping_does_not_lock(self):
        self.run_cycles(["ok", "no", "drop-adapter"], conf="FAILURES=2\n")
        self.assertEqual(
            self.read("states").splitlines(), ["present 0 2", "present 1 2", "unavailable 0 2"]
        )
        self.assertEqual(self.lock_count, 0)

    def test_local_bluetooth_ping_errors_do_not_lock(self):
        self.add_command(
            "l2ping", FAKES["l2ping"].replace(
                "  drop-adapter)", '  local-error) echo "$PING_ERROR" >&2; exit 1 ;;\n  drop-adapter)'
            ),
        )
        for error in ("Can't connect: Network is down", "Can't create socket: Protocol not supported"):
            with self.subTest(error=error):
                self.write("calls", "")
                self.write("states", "")
                self.env["PING_ERROR"] = error
                result = self.run_cycles(["ok", "no", "local-error"], conf="FAILURES=2\n")
                self.assertEqual(self.read("states"), "present 0 2\npresent 1 2\nunavailable 0 2\n")
                self.assertEqual(self.lock_count, 0)
                self.assertEqual(result.stdout.count("No answer from phone"), 1)
                self.assertIn("Bluetooth service does not answer", result.stdout)

    def test_state_publish_failure_exits(self):
        self.add_command(
            "mv", '[[ $(<"$AFK_RUN_DIR/state.tmp") != "present 1 3" ]] || exit 1\n'
            'exec /bin/mv "$@"',
        )
        result = self.run_cycles(["ok", "no", "ok"])
        self.assertEqual(result.returncode, 1)
        self.assertIn("Could not publish state", result.stderr)
        self.assertEqual(self.read("run/state"), "present 0 3\n")
        self.assertEqual(self.read("states"), "present 0 3\n")

    def test_due_lock_is_attempted_before_a_publish_failure(self):
        self.add_command(
            "mv", 'case $(<"$AFK_RUN_DIR/state.tmp") in\n'
            '  "present 2 2"|"absent 0 2") exit 1 ;;\nesac\nexec /bin/mv "$@"',
        )
        result = self.run_cycles(["ok", "no", "no"], conf="FAILURES=2\n")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.lock_count, 1)
        self.assertIn("Sessions locked", result.stdout)
        self.assertIn("Could not publish state", result.stderr)
        self.assertEqual(self.read("run/state"), "present 1 2\n")

    def test_lock_timeout_is_reported_and_retried(self):
        self.add_command(
            "timeout", 'if [[ $* = "-k 1 9 loginctl lock-sessions" && ! -e "$FAKE/lock_timed_out" ]]; then\n'
            '  touch "$FAKE/lock_timed_out"; exit 124\nfi\nexec /usr/bin/timeout "$@"',
        )
        result = self.run_cycles(["ok", "no", "no"], conf="FAILURES=1\n")
        self.assertEqual(self.read("states"), "present 0 1\npresent 1 1\nabsent 0 1\n")
        self.assertIn("Could not lock the sessions: will retry", result.stderr)
        self.assertEqual(result.stdout.count("Sessions locked"), 1)

    def test_plugging_in_adapter_waits_for_phone_and_rearms(self):
        self.remove_adapter()
        self.add_command("sleep", 'mkdir -p "$AFK_SYS_DIR/hci0"\n' + FAKES["sleep"])
        self.run_cycles(["no", "ok", "no", "no", "no", "ok"])
        self.assertEqual(
            self.states, ["unavailable", "waiting", "present", "present", "present", "absent"]
        )
        locks = [call for call in self.read("calls").splitlines() if call.startswith("loginctl")]
        self.assertEqual(locks, ["loginctl lock-sessions"])

    def test_service_loads_the_helper_from_its_real_path(self):
        link = self.fake / "afk-bt"
        link.symlink_to(REPO / "sbin/afk-bt")
        self.write("bluetooth/bluetooth.sh", "exit 99\n")
        self.write("pings", "ok\n")
        self.run_script(link)
        self.assertEqual(self.read("states"), "present 0 3\n")

    def test_retries_when_locking_fails(self):
        self.write("locks", "fail\n")
        self.run_cycles(["ok", "no", "no", "no", "no"])
        self.assertEqual(self.lock_count, 2)
        self.assertEqual(self.states[-1], "absent")

    def test_reports_a_phone_that_is_never_seen(self):
        self.advance_clock_at_each_cycle()
        result = self.run_cycles(["no", "no", "ok"], conf="WARN_AFTER=1\n")
        self.assertEqual(self.states, ["waiting", "unseen", "present"])
        self.assertIn("not armed", result.stdout)

    def test_bluetooth_recoveries_do_not_reset_warning_timer(self):
        self.advance_clock_at_each_cycle()
        self.run_cycles(
            ["ok", "no", "no", "no", "no"],
            adapter=["yes", "unknown", "yes", "unknown", "yes"],
            conf="WARN_AFTER=3\n",
        )
        self.assertEqual(self.states, ["present", "unavailable", "waiting", "unavailable", "unseen"])
        self.assertEqual(self.lock_count, 0)

    def test_logs_the_reason_but_not_the_address(self):
        self.add_command(
            "l2ping", FAKES["l2ping"].replace("Host is down", "Host is down (${*: -1})")
        )
        result = self.run_cycles(["ok", "no"])
        self.assertRegex(result.stdout, r"\(1/3\) after \d+s: Can't connect: Host is down")
        self.assertNotIn(MAC, result.stdout)

    def test_rejects_invalid_configuration(self):
        for conf in ("BT_MAC=nope", "INTERVAL=0", "FAILURES=many", "WARN_AFTER=-1"):
            with self.subTest(conf):
                self.assertEqual(self.run_cycles(["ok"], conf=conf + "\n").returncode, 78)


    def test_publishes_loaded_settings_before_the_first_check_and_keeps_them(self):
        self.add_command(
            "bluetoothctl",
            'if [ ! -e "$FAKE/checked-settings" ]; then\n'
            '  touch "$FAKE/checked-settings"\n'
            '  cp "$AFK_RUN_DIR/settings" "$FAKE/settings-at-first-check" || exit 1\n'
            '  printf "FAILURES=8\\n" >> "$AFK_CONF"\nfi\necho "Powered: yes"',
        )
        self.env.update(NOTIFY_EVENTS="no")
        self.run_cycles(["ok", "ok"], conf="FAILURES=1\nLOCK_ON_BLUETOOTH_FAILURE=yes\n")
        expected = (
            "FAILURES=1\nINTERVAL=10\nTIMEOUT=3\nWARN_AFTER=300\nHISTORY_DAYS=7\n"
            "LOCK_ON_BLUETOOTH_FAILURE=yes\nNOTIFY_SWITCH=yes\nNOTIFY_EVENTS=yes\nUPDATE_CHECK=no\n"
        )
        self.assertEqual(self.read("settings-at-first-check"), expected)
        self.assertEqual(self.read("run/settings"), expected)
        self.assertIn("FAILURES=8", self.read("conf"))
        self.assertEqual(self.read("run/state"), "present 0 1\n")
        self.assertNotIn(MAC, self.read("run/settings"))

    def change_settings_after_cycle(self, cycle, settings):
        self.write("next-settings", settings)
        self.settings.parent.mkdir(parents=True, exist_ok=True)
        self.add_command(
            "sleep", f'if [ "$(<"$FAKE/cycles")" = {cycle} ]; then\n'
            '  cp "$FAKE/next-settings" "$AFK_ROOT/etc/afk-bt/settings"\nfi\n'
            + FAKES["sleep"],
        )

    def test_changed_interval_preserves_pending_lock(self):
        self.change_settings_after_cycle(3, "INTERVAL=7\n")
        result = self.run_cycles(["ok", "no", "no", "no", "no"])
        self.assertEqual(self.read("states").splitlines(), [
            "present 0 3", "present 1 3", "present 2 3", "absent 0 3", "absent 0 3",
        ])
        self.assertEqual(self.lock_count, 1)
        self.assertIn("INTERVAL=7\n", self.read("run/settings"))
        self.assertEqual(result.stdout.count("Settings changed"), 1)
        self.assertEqual(self.read("calls").splitlines().count("sleep 7"), 2)

    def test_lowered_limit_waits_for_the_next_failed_ping(self):
        self.change_settings_after_cycle(3, "FAILURES=3\n")
        result = self.run_cycles(["ok", "no", "no", "no", "no", "no", "no"], conf="FAILURES=10\n")
        self.assertEqual(self.read("states").splitlines(), [
            "present 0 10", "present 1 10", "present 2 10", "present 3 10",
            "present 4 10", "absent 0 3", "absent 0 3",
        ])
        self.assertEqual(self.lock_count, 1)
        calls = self.read("calls").splitlines()
        lock = calls.index("loginctl lock-sessions")
        self.assertIn("No answer from phone (3/3)", result.stdout)
        self.assertEqual(sum(line.startswith("l2ping ") for line in calls[:lock]), 6)

    def test_phone_stays_present_after_settings_change(self):
        self.change_settings_after_cycle(2, "TIMEOUT=6\n")
        result = self.run_cycles(["ok", "ok", "ok"])
        self.assertEqual(self.states, ["present"] * 3)
        self.assertIn(f"l2ping -c 1 -t 6 {MAC}", self.read("calls"))
        self.assertIn("TIMEOUT=6\n", self.read("run/settings"))
        self.assertEqual(result.stdout.count("Phone present: armed"), 1)

    def test_raised_limit_preserves_and_retries_a_failed_lock(self):
        self.write("locks", "fail\nfail\n")
        self.change_settings_after_cycle(3, "FAILURES=10\n")
        self.run_cycles(["ok", "no", "no", "no", "no", "no"])
        self.assertEqual(self.read("states").splitlines()[:4], [
            "present 0 3", "present 1 3", "present 2 3", "present 3 3",
        ])
        failed = self.read("states").splitlines()[4].split()
        self.assertEqual((failed[0], failed[2]), ("present", "10"))
        self.assertGreaterEqual(int(failed[1]), 10)
        self.assertEqual(self.read("run/state"), "absent 0 10\n")
        self.assertEqual(self.lock_count, 3)

    def test_retries_a_failed_lock_at_the_largest_representable_count(self):
        self.write_settings("FAILURES=2\n")
        self.change_settings_after_cycle(3, "")
        self.write("locks", "fail\nfail\n")
        self.run_cycles(["ok", "no", "no", "no", "no"], conf="FAILURES=999999999\n")
        self.assertEqual(self.read("states").splitlines()[-3:], [
            "present 2 2", "present 999999999 999999999", "absent 0 999999999",
        ])
        self.assertEqual(self.lock_count, 3)

    def test_settings_publish_failure_does_not_prevent_a_due_lock_and_is_retried(self):
        self.write_settings("")
        self.add_command(
            "sleep", 'case $(<"$FAKE/cycles") in\n'
            '  3) echo INTERVAL=7 > "$AFK_ROOT/etc/afk-bt/settings"; mkdir "$AFK_RUN_DIR/settings.tmp" ;;\n'
            '  2) cp "$AFK_RUN_DIR/settings" "$FAKE/stale-settings"; rmdir "$AFK_RUN_DIR/settings.tmp" ;;\n'
            'esac\n' + FAKES["sleep"],
        )
        result = self.run_cycles(["ok", "no", "no", "no", "no"])
        self.assertIn("Could not publish settings", result.stderr)
        self.assertEqual(self.lock_count, 1)
        self.assertIn("INTERVAL=10\n", self.read("stale-settings"))
        self.assertIn("INTERVAL=7\n", self.read("run/settings"))
        self.assertEqual(self.states, ["present", "present", "present", "absent", "absent"])
        self.assertEqual(self.read("calls").splitlines().count("sleep 7"), 2)

    def test_valid_override_takes_precedence_over_an_invalid_legacy_value(self):
        self.write_settings("FAILURES=5\n")
        self.change_settings_after_cycle(2, "")
        self.run_cycles(["ok", "no"], conf="FAILURES=0\n")
        self.assertEqual(self.read("states"), "present 0 5\npresent 1 5\n")
        self.assertIn("FAILURES=5\n", self.read("run/settings"))

    def test_turning_off_warning_clears_unseen_and_keeps_elapsed_time(self):
        self.write_settings("WARN_AFTER=1\n")
        self.advance_clock_at_each_cycle(
            'case $(<"$FAKE/cycles") in\n'
            '  4) echo WARN_AFTER=0 > "$AFK_ROOT/etc/afk-bt/settings" ;;\n'
            '  2) echo WARN_AFTER=3 > "$AFK_ROOT/etc/afk-bt/settings" ;;\n'
            'esac\n',
        )
        self.run_cycles(["no"] * 5)
        self.assertEqual(self.states, ["waiting", "unseen", "waiting", "waiting", "unseen"])

    def test_raising_warning_threshold_clears_unseen_and_keeps_elapsed_time(self):
        self.write_settings("WARN_AFTER=1\n")
        self.advance_clock_at_each_cycle(
            'if [ "$(<"$FAKE/cycles")" = 4 ]; then\n'
            '  echo WARN_AFTER=4 > "$AFK_ROOT/etc/afk-bt/settings"\n'
            'fi\n',
        )
        self.run_cycles(["no"] * 5)
        self.assertEqual(self.states, ["waiting", "unseen", "waiting", "waiting", "unseen"])

    def test_lowering_warning_threshold_applies_on_the_next_check(self):
        self.advance_clock_at_each_cycle(
            'if [ "$(<"$FAKE/cycles")" = 2 ]; then\n'
            '  echo WARN_AFTER=1 > "$AFK_ROOT/etc/afk-bt/settings"\n'
            'fi\n',
        )
        self.write_settings("WARN_AFTER=0\n")
        self.run_cycles(["no"] * 3)
        self.assertEqual(self.states, ["waiting", "waiting", "unseen"])

    def test_bluetooth_failure_policy_changes_on_the_next_check(self):
        for value, expected, locks in (
            ("yes", "absent 0 2", 1), ("no", "unavailable 0 2", 0),
        ):
            with self.subTest(value=value):
                self.write("states", "")
                self.write("calls", "")
                self.write_settings(f"LOCK_ON_BLUETOOTH_FAILURE={'no' if value == 'yes' else 'yes'}\n")
                self.change_settings_after_cycle(2, f"LOCK_ON_BLUETOOTH_FAILURE={value}\n")
                self.run_cycles(
                    ["ok", "no", "no"], adapter=["yes", "yes", "yes", "unknown"], conf="FAILURES=2\n",
                )
                self.assertEqual(self.read("states").splitlines(), ["present 0 2", "present 1 2", expected])
                self.assertEqual(self.lock_count, locks)

    def test_damaged_override_is_ignored_and_only_reported_once(self):
        self.write_settings(f"INTERVAL=7\nFAILURES=0\nTIMEOUT=$(touch {self.fake}/ran-value)\n")
        result = self.run_cycles(["ok", "no", "ok"])
        self.assertEqual(self.read("states").splitlines(), ["present 0 3", "present 1 3", "present 0 3"])
        self.assertIn("INTERVAL=7\nTIMEOUT=3\n", self.read("run/settings"))
        self.assertEqual(result.stderr.count("Ignoring unreadable or damaged settings overrides"), 1)
        self.assertFalse((self.fake / "ran-value").exists())

    def test_unreadable_settings_at_startup_do_not_stop_the_service(self):
        (self.root / "etc/afk-bt/settings").mkdir(parents=True)
        result = self.run_cycles(["ok", "no", "no"], conf="FAILURES=2\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.states, ["present", "present", "absent"])
        self.assertEqual(self.lock_count, 1)

    def test_failed_settings_read_preserves_the_active_lock_limit(self):
        self.write_settings("FAILURES=2\nINTERVAL=7\n")
        self.add_command(
            "sleep", 'if [[ $(<"$FAKE/cycles") == 3 ]]; then\n'
            '  rm "$AFK_ROOT/etc/afk-bt/settings"\n'
            '  ln -s /proc/self/mem "$AFK_ROOT/etc/afk-bt/settings"\n'
            'fi\n' + FAKES["sleep"],
        )
        result = self.run_cycles(["ok", "no", "no", "no"], conf="FAILURES=9\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.states, ["present", "present", "absent", "absent"])
        self.assertEqual(self.lock_count, 1)
        self.assertIn("FAILURES=2\nINTERVAL=7\n", self.read("run/settings"))
        self.assertEqual(self.read("calls").splitlines().count("sleep 7"), 4)
        self.assertEqual(result.stderr.count("Ignoring unreadable or damaged settings overrides"), 1)

    def test_rejects_numeric_overflow_before_pinging(self):
        for setting in NUMERIC_SETTINGS:
            with self.subTest(setting=setting):
                result = self.run_cycles(["ok"], conf=f"{setting}=9223372036854775808\n")
                self.assertEqual(result.returncode, 78, result.stderr)
                self.assertIn(setting, result.stderr)
                self.assertNotIn("l2ping", self.read("calls"))


class ToggleTest(ScriptTest):
    def setUp(self):
        super().setUp()
        self.write("cycles", "9\n")
        self.write("watch-time", "0\n")
        self.write("watch-clock", '''
if [[ $0 == */bin/afk && ${1:-} == watch ]]; then
  export FAKE_WATCH_CLOCK="$FAKE/watch-time"
  unset SECONDS
  set -T
  trap 'read -r SECONDS < "$FAKE_WATCH_CLOCK"' DEBUG
fi
''')
        self.env["BASH_ENV"] = str(self.fake / "watch-clock")

    def test_unknown_commands_do_not_touch_the_service(self):
        for args in (["unknown"], ["--status"], ["on", "off"], ["", "on"]):
            with self.subTest(args):
                self.assertEqual(self.run_script("bin/afk", *args).returncode, 2)
        self.assertEqual(self.run_script("bin/afk", "--help").returncode, 0)
        self.assertEqual(self.read("calls"), "")

    def test_version_has_the_usual_spellings(self):
        expected = (REPO / "share/afk-bt/version").read_text()
        for name in ("version", "--version", "-V"):
            with self.subTest(name):
                result = self.run_script("bin/afk", name)
                self.assertEqual((result.returncode, result.stdout), (0, expected))
                self.assertEqual(self.run_script("bin/afk", name, "extra").returncode, 2)
        self.assertEqual(self.read("calls"), "")

    def test_toggles_from_the_current_state(self):
        self.run_script("bin/afk", "toggle")
        self.assertIn("systemctl start afk-bt.service", self.read("calls"))
        self.write("active", "")
        self.run_script("bin/afk", "toggle")
        self.assertIn("systemctl stop afk-bt.service", self.read("calls"))

    def test_toggle_does_not_switch_when_systemd_query_fails(self):
        self.add_command("systemctl", '[[ $1 != is-active ]] || exit 1')
        result = self.run_script("bin/afk", "toggle")
        self.assertEqual(result.returncode, 1)
        self.assertIn("could not query the service", result.stderr)
        self.assertNotRegex(self.read("calls"), "systemctl (start|stop)")
        self.assertIn("notify-send", self.read("calls"))  # the shortcut has no terminal

    def test_without_a_command_only_reports_with_piped_output(self):
        result = self.run_script("bin/afk")
        self.assertEqual(result.returncode, 0)
        self.assertRegex(result.stdout, r"\AOFF\n\nUsage: afk")
        self.assertNotRegex(self.read("calls"), "systemctl (start|stop)")

    def run_in_terminal(self, *args, **env):
        self.env.pop("NO_COLOR", None)
        self.env.pop("COLORTERM", None)
        master, slave = pty.openpty()
        with os.fdopen(master, "rb", buffering=0) as terminal:
            subprocess.run(
                [str(REPO / "bin/afk"), *args],
                env=self.env | {"TERM": "xterm-256color"} | env,
                stdin=subprocess.DEVNULL, stdout=slave, stderr=slave, timeout=20,
            )
            os.close(slave)
            output = b""
            try:
                while chunk := terminal.read(4096):
                    output += chunk
            except OSError:  # Linux reports the closed terminal as EIO
                pass
        return output.decode()

    def test_logo_is_shown_only_to_people(self):
        logo = (REPO / "share/afk-bt/logo/logo.txt").read_text().splitlines()
        for args in ([], ["setup"]):
            with self.subTest(args):
                output = self.run_in_terminal(*args)
                for line in logo:
                    self.assertIn(line, output)
        self.assertIn("38;2;37;99;235", self.run_in_terminal(COLORTERM="truecolor"))
        for args, env in (
            (["status"], {}),
            (["setup", "--help"], {}),
            ([], {"NO_COLOR": "1"}),
            ([], {"TERM": "dumb"}),
        ):
            with self.subTest(args=args, env=env):
                output = self.run_in_terminal(*args, **env)
                self.assertTrue(output)
                self.assertNotIn(logo[0], output)

    def test_log_passes_options_to_journalctl(self):
        self.add_command("journalctl", "")
        self.run_script("bin/afk", "log", "-f")
        self.assertIn("journalctl -u afk-bt.service -n 50 -f\n", self.read("calls"))

    def test_status_describes_each_state(self):
        self.assertEqual(self.run_script("bin/afk", "status").stdout, "OFF\n")
        self.env["AFK_CONF"] = str(self.fake / "missing")
        self.assertIn("afk setup", self.run_script("bin/afk", "status").stdout)
        self.env["AFK_CONF"] = str(self.fake / "conf")
        self.write("active", "")
        self.assertIn("WAITING", self.run_script("bin/afk", "status").stdout)
        for state, text in {
            "present 0 3": "phone present",
            "present 2 3": "(2/3)",
            "absent 0 3": "WAITING: already locked",
            "unseen 0 3": "NOT PROTECTED",
            "waiting 0 3": "WAITING",
        }.items():
            with self.subTest(state):
                self.write("run/state", state + "\n")
                self.assertIn(text, self.run_script("bin/afk", "status").stdout)
        self.write("adapter", "no\n")
        self.assertIn("PAUSED", self.run_script("bin/afk", "status").stdout)

    def test_reports_a_denied_change(self):
        self.write("denied", "")
        result = self.run_script("bin/afk", "on")
        self.assertEqual(result.returncode, 1)
        self.assertIn("polkit", result.stdout)

    def test_status_reports_missing_adapter_even_if_state_is_present(self):
        self.write("active", "")
        self.write("run/state", "present 0 3\n")
        self.remove_adapter()
        result = self.run_script("bin/afk", "status")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            result.stdout,
            "NOT PROTECTED: no Bluetooth adapter (0/3 failed checks); "
            "could not read the service's Bluetooth failure setting\n",
        )
        self.assertNotIn("bluetoothctl", self.read("calls"))

    def test_status_reports_failed_checks_and_the_running_bluetooth_failure_setting(self):
        self.write("active", "")
        for reason in ("Bluetooth service does not answer", "no Bluetooth adapter"):
            if reason == "no Bluetooth adapter":
                self.remove_adapter()
            for state, value, message in (
                ("present 1 3", "yes", f"{reason} (1/3 failed checks); these failures count toward a lock"),
                ("present 1 3", "no", f"{reason} (1/3 failed checks); Bluetooth failures do not count toward a lock"),
                ("unavailable 0 3", "yes", f"{reason}, will not lock"),
            ):
                with self.subTest(reason=reason, state=state, value=value):
                    self.write("adapter", "unknown\n")
                    self.write("run/state", f"{state}\n")
                    self.write("run/settings", f"LOCK_ON_BLUETOOTH_FAILURE={value}\n")
                    edited = "no" if value == "yes" else "yes"
                    self.write(
                        "conf", f"BT_MAC={MAC}\nLOCK_ON_BLUETOOTH_FAILURE=yes\n"
                        f"LOCK_ON_BLUETOOTH_FAILURE={edited} # edited on disk\n"
                        'touch "$FAKE/sourced-config"\n',
                    )
                    result = self.run_script("bin/afk", "status")
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stdout, f"NOT PROTECTED: {message}\n")
        self.assertFalse((self.fake / "sourced-config").exists())

    def test_status_reads_state_after_the_bluetooth_query(self):
        self.write("active", "")
        self.write("run/state", "present 0 3\n")
        self.add_command("bluetoothctl", 'echo "waiting 0 3" > "$AFK_RUN_DIR/state"\necho "Powered: yes"')
        result = self.run_script("bin/afk", "status")
        self.assertEqual(result.stdout, "WAITING: phone not seen yet, will not lock until it answers\n")

    def test_status_reports_a_lock_that_failed(self):
        self.write("active", "")
        for fails, power in ((3, "yes"), (4, "yes"), (4, "unknown")):
            with self.subTest(fails=fails, power=power):
                self.write("run/state", f"present {fails} 3\n")
                self.write("adapter", f"{power}\n")
                result = self.run_script("bin/afk", "status")
                self.assertTrue(result.stdout.startswith("NOT PROTECTED:"), result.stdout)
                self.assertIn("could not lock the sessions, will retry", result.stdout)
                if power == "unknown":
                    self.assertIn("Bluetooth service does not answer", result.stdout)
                    self.assertIn("4/3", result.stdout)

    def test_status_keeps_published_pause_or_unavailability_during_recovery(self):
        self.write("active", "")
        for state, prefix in (("paused", "PAUSED:"), ("unavailable", "NOT PROTECTED:")):
            with self.subTest(state=state):
                self.write("run/state", f"{state} 0 3\n")
                result = self.run_script("bin/afk", "status")
                self.assertTrue(result.stdout.startswith(prefix), result.stdout)

    def test_status_is_unknown_when_systemd_query_fails(self):
        self.add_command("systemctl", 'echo "Failed to connect to bus" >&2\nexit 1')
        result = self.run_script("bin/afk", "status")
        self.assertEqual(result.stdout, "UNKNOWN: could not query the service\n")
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stderr, "")
        self.assertNotIn("bluetoothctl", self.read("calls"))

    def test_status_and_toggle_report_a_hung_systemd_query(self):
        self.shorten_timeout(3, "systemctl")
        self.write("active", "")
        self.add_command("systemctl", 'if [[ $1 = is-active || $1 = show ]]; then\n'
                         '  echo "$$" > "$FAKE/systemctl_pid"; read -r\nfi')
        for command, status in (("status", 0), ("toggle", 1)):
            with self.subTest(command=command):
                read_fd, write_fd = os.pipe()
                with os.fdopen(read_fd, "rb") as stdin, os.fdopen(write_fd, "wb"):
                    result = self.run_script("bin/afk", command, stdin=stdin, timeout=5)
                self.assertEqual(result.returncode, status)
                self.assertEqual(result.stdout if status == 0 else result.stderr,
                                 "UNKNOWN: could not query the service\n")
                self.assertNotRegex(self.read("calls"), "systemctl (start|stop)")
                with self.assertRaises(ProcessLookupError):
                    os.kill(int(self.read("systemctl_pid")), 0)

    def test_status_classifies_systemd_states_with_one_query(self):
        self.write("run/state", "present 0 5\n")
        states = (
            ("active", "running", "on"), ("inactive", "dead", "off"),
            ("failed", "failed", "failed"), ("activating", "auto-restart", "failed"),
            ("activating", "start", "unknown"), ("deactivating", "stop", "unknown"),
            ("reloading", "reload", "unknown"), ("maintenance", "maintenance", "unknown"),
            ("", "", "unknown"),
        )
        for active, sub, service in states:
            with self.subTest(active=active, sub=sub):
                self.write("service-properties", f"SubState={sub}\nActiveState={active}\n")
                for args in ((), ("--json",)):
                    self.write("calls", "")
                    result = self.run_script("bin/afk", "status", *args)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    queries = [line for line in self.read("calls").splitlines()
                               if line.startswith("systemctl ")]
                    self.assertEqual(queries, ["systemctl show -p ActiveState,SubState afk-bt.service"])
                    if args:
                        payload = json.loads(result.stdout)
                        self.assertEqual(payload["service"], service)
                        self.assertIs(payload["protected"], service == "on")
                    else:
                        self.assertEqual(result.stdout.split(":", 1)[0].strip(), {
                            "on": "ACTIVE", "off": "OFF", "unknown": "UNKNOWN", "failed": "NOT PROTECTED",
                        }[service])
                        if service == "failed":
                            self.assertIn("the lock service failed", result.stdout)
                            self.assertIn("afk log", result.stdout)

    def watch_service_states(self, *states):
        self.write("cycles", f"{len(states)}\n")
        self.write("watch-service", states[0] + "\n")
        self.write("watch-services", "\n".join(states[1:]) + "\n")
        self.add_command("systemctl", '''
case $(<"$FAKE/watch-service") in
  failed) printf 'ActiveState=failed\nSubState=failed\n' ;;
  retry) printf 'ActiveState=activating\nSubState=auto-restart\n' ;;
  off) printf 'ActiveState=inactive\nSubState=dead\n' ;;
  *) exit 1 ;;
esac''')
        self.add_command(
            "sleep", NEXT.format("watch-services") + '''
printf '%s\n' "$line" > "$FAKE/watch-service"
if [[ $line == running ]]; then echo "present 0 5" > "$AFK_RUN_DIR/state"
else rm -f "$AFK_RUN_DIR/state"; fi
''' + FAKES["sleep"],
        )
        return self.run_script("bin/afk", "watch")

    def test_watch_warns_once_per_persistent_service_failure_and_recovers(self):
        self.watch_service_states("failed", "retry", "running", "retry", "failed", "failed")
        self.assertEqual([line.split()[0] for line in self.read("calls").splitlines()], [
            "systemctl", "sleep", "systemctl", "notify-send", "sleep", "sleep",
            "systemctl", "sleep", "systemctl", "notify-send", "sleep", "systemctl", "sleep",
        ])
        self.assertEqual(self.read("calls").count("NOT PROTECTED: the lock service failed"), 2)

    def test_watch_does_not_warn_for_a_brief_restart_off_or_unconfigured(self):
        self.watch_service_states("failed", "running", "off", "failed", "off")
        calls = self.read("calls")
        self.assertEqual(calls.count("systemctl show"), 4)
        self.assertNotIn("notify-send", calls)
        (self.fake / "conf").unlink()
        self.write("calls", "")
        self.watch_service_states("failed", "failed")
        self.assertNotRegex(self.read("calls"), "systemctl|notify-send")

    def test_watch_silences_service_failures_using_each_settings_source(self):
        for source in ("overrides", "published", "configuration", "unreadable"):
            with self.subTest(source=source):
                self.write("calls", "")
                self.write_settings("NOTIFY_EVENTS=no\n" if source == "overrides" else "")
                self.write("run/settings", "NOTIFY_EVENTS=no\n" if source == "published" else "")
                if source == "unreadable":
                    (self.fake / "conf").unlink()
                    if os.geteuid() == 0:
                        (self.fake / "conf").mkdir()
                    else:
                        self.write("conf", "NOTIFY_EVENTS=no\n")
                        (self.fake / "conf").chmod(0)
                else:
                    self.write("conf", "export NOTIFY_EVENTS=no\n" if source == "configuration" else "")
                self.watch_service_states("failed", "failed", "failed")
                calls = self.read("calls")
                self.assertEqual(calls.count("systemctl show"), 3)
                self.assertNotIn("notify-send", calls)

    def test_event_preference_agrees_for_failed_service_warnings_and_config_json(self):
        for configuration, published, override, preference in (
            ("if then\n", "", "", True),
            ("if then\nNOTIFY_EVENTS=no\n", "", "", False),
            ("NOTIFY_EVENTS='no'\nif then\n", "", "", False),
            ('if then\n  NOTIFY_EVENTS="no"  # Silence warnings\n', "", "", False),
            ("NOTIFY_EVENTS=no\n", "NOTIFY_EVENTS=yes\n", "", True),
            ("NOTIFY_EVENTS=yes\n", "NOTIFY_EVENTS=no\n", "NOTIFY_EVENTS=yes\n", True),
        ):
            with self.subTest(configuration=configuration, published=published, override=override):
                self.write("conf", configuration)
                self.write("run/settings", published)
                self.write_settings(override)
                self.write("calls", "")
                result = self.watch_service_states("failed", "failed", "failed")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.read("calls").count("notify-send"), int(preference))
                self.add_command("systemctl", "exit 3")
                config = self.run_script("bin/afk", "config", "--json")
                self.assertEqual(config.returncode, 0, config.stderr)
                self.assertIs(json.loads(config.stdout)["NOTIFY_EVENTS"]["value"], preference)

    def test_watch_warns_once(self):
        self.write("run/state", "unseen 0 3\n")
        self.write("cycles", "3\n")
        self.run_script("bin/afk", "watch")
        self.assertEqual(self.read("calls").count("notify-send"), 1)

    def watch_states(self, *states):
        states = [state if " " in state else f"{state} 0 3" for state in states]
        self.write("run/state", f"{states[0]}\n")
        self.write("watch_states", "".join(f"{state}\n" for state in states[1:]))
        self.write("cycles", f"{len(states)}\n")
        self.add_command(
            "sleep", NEXT.format("watch_states")
            + '[ -z "$line" ] || printf "%s\\n" "$line" > "$AFK_RUN_DIR/state"\n'
            + FAKES["sleep"],
        )
        return self.run_script("bin/afk", "watch")

    def test_watch_warns_once_after_two_unavailable_checks(self):
        result = self.watch_states("unavailable", "unavailable", "unavailable")
        self.assertIn("NOT PROTECTED: PC Bluetooth is unavailable", result.stdout)
        calls = [line.split()[0] for line in self.read("calls").splitlines()]
        self.assertEqual(calls, ["sleep", "notify-send", "sleep", "sleep"])

    def test_watch_ignores_one_unavailable_check(self):
        self.watch_states("present", "unavailable", "waiting", "present")
        self.assertNotIn("notify-send", self.read("calls"))

    def test_watch_warns_again_after_bluetooth_recovers(self):
        self.watch_states("unavailable", "unavailable", "present", "unavailable", "unavailable")
        self.assertEqual(self.read("calls").count("notify-send"), 2)

    def test_watch_warns_once_per_persistent_lock_failure(self):
        result = self.watch_states(
            "present 3 3", "present 2 3", "present 3 3", "present 4 3",
            "present 5 3", "present", "present 3 3", "present 4 3",
        )
        self.assertEqual(result.stdout.count("NOT PROTECTED: could not lock the sessions, will retry"), 2)
        calls = [line.split()[0] for line in self.read("calls").splitlines()]
        self.assertEqual(calls, ["sleep"] * 3 + ["notify-send"] + ["sleep"] * 4 + ["notify-send", "sleep"])

    def test_watch_retries_undelivered_warnings(self):
        self.add_command(
            "notify-send", 'if [ ! -e "$FAKE/desktop_ready" ]; then\n'
            '  touch "$FAKE/desktop_ready"; exit 1\n'
            'fi\necho "$*" >> "$FAKE/delivered"',
        )
        for state in ("unavailable", "unseen", "present 3 3"):
            with self.subTest(state=state):
                (self.fake / "desktop_ready").unlink(missing_ok=True)
                self.write("calls", "")
                self.write("delivered", "")
                self.watch_states(state, state, state, state)
                self.assertEqual(self.read("calls").count("notify-send"), 2)
                self.assertEqual(len(self.read("delivered").splitlines()), 1)


    def test_switch_on_keeps_the_active_icon_while_waiting(self):
        self.write("active", "")
        self.write("run/state", "waiting 0 3\n")
        self.add_command("sleep", "")
        result = self.run_script("bin/afk", "on")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "WAITING: phone not seen yet, will not lock until it answers\n")
        self.assertIn("notify-send -a AFK -i bluetooth-active", self.read("calls"))

    def test_successful_on_only_follows_the_switch_notification_setting(self):
        self.write("active", "")
        self.write("run/state", "present 0 3\n")
        self.add_command("sleep", "")
        for switch in ("yes", "no"):
            for events in ("yes", "no"):
                with self.subTest(switch=switch, events=events):
                    self.write_settings(f"NOTIFY_SWITCH={switch}\nNOTIFY_EVENTS={events}\n")
                    self.write("calls", "")
                    result = self.run_script("bin/afk", "on")
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stdout, "ACTIVE: phone present, locks if it moves away\n")
                    self.assertIn("systemctl start afk-bt.service", self.read("calls"))
                    self.assertEqual(self.read("calls").count("notify-send"), int(switch == "yes"))

    def test_status_uses_the_bluetooth_failure_override_on_the_next_check(self):
        self.write("active", "")
        self.write("run/state", "present 1 3\n")
        self.remove_adapter()
        for value, published, message in (
            ("yes", "no", "these failures count toward a lock"),
            ("no", "yes", "Bluetooth failures do not count toward a lock"),
        ):
            with self.subTest(value=value):
                self.write("run/settings", f"LOCK_ON_BLUETOOTH_FAILURE={published}\n")
                self.write_settings(f"LOCK_ON_BLUETOOTH_FAILURE={value}\n")
                result = self.run_script("bin/afk", "status")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(message, result.stdout)
                result = self.run_script("bin/afk", "status", "--json")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIs(json.loads(result.stdout)["lock_on_bluetooth_failure"], value == "yes")

    def test_status_json_rejects_counters_above_999999999(self):
        self.write("active", "")
        for record in ("present 1000000000 3", "present 0 1000000000", "present 9223372036854775808 3"):
            with self.subTest(record=record):
                self.write("run/state", record + "\n")
                result = self.run_script("bin/afk", "status", "--json")
                self.assertEqual(result.returncode, 0, result.stderr)
                payload = json.loads(result.stdout)
                self.assertIs(payload["protected"], False)
                self.assertIs(payload["lock_failed"], False)
                for key in ("state", "failures", "max_failures"):
                    self.assertIsNone(payload[key])
        self.write("run/state", "present 999999999 999999999\n")
        payload = json.loads(self.run_script("bin/afk", "status", "--json").stdout)
        self.assertEqual((payload["failures"], payload["max_failures"]), (999999999, 999999999))
        self.assertIs(payload["lock_failed"], True)

    def test_status_json_covers_service_states_bluetooth_and_failed_locks(self):
        self.write("active", "")
        for bluetooth, adapter in (("on", "yes"), ("off", "no"), ("no-service", "unknown"), ("no-adapter", None)):
            if adapter is None:
                self.remove_adapter()
            for state, fails, lock_failed in (
                ("waiting", 0, False), ("unseen", 0, False), ("paused", 0, False),
                ("unavailable", 0, False), ("present", 0, False), ("present", 2, False),
                ("present", 3, True), ("present", 4, True), ("absent", 0, False),
            ):
                for lock_on_failure in (False, True):
                    with self.subTest(bluetooth=bluetooth, state=state, fails=fails, policy=lock_on_failure):
                        self.write("adapter", f"{adapter}\n")
                        self.write("run/state", f"{state} {fails} 3\n")
                        self.write("run/settings", f"LOCK_ON_BLUETOOTH_FAILURE={'yes' if lock_on_failure else 'no'}\n")
                        result = self.run_script("bin/afk", "status", "--json")
                        self.assertEqual(result.returncode, 0, result.stderr)
                        self.assertNotIn(MAC, result.stdout)
                        payload = json.loads(result.stdout)
                        self.assertEqual(payload, {
                            "service": "on",
                            "state": state,
                            "protected": bluetooth == "on" and state == "present" and not lock_failed,
                            "bluetooth": bluetooth,
                            "failures": fails,
                            "max_failures": 3,
                            "lock_failed": lock_failed,
                            "lock_on_bluetooth_failure": lock_on_failure,
                        })
                        for name in ("protected", "lock_failed", "lock_on_bluetooth_failure"):
                            self.assertIs(type(payload[name]), bool)
                        for name in ("failures", "max_failures"):
                            self.assertIs(type(payload[name]), int)

    def test_status_json_keeps_missing_or_untrusted_state_out_of_the_report(self):
        self.write("run/settings", f"LOCK_ON_BLUETOOTH_FAILURE={MAC}\n")
        for service in ("off", "failed", "unknown", "unconfigured", "on"):
            with self.subTest(service=service):
                self.write("run/state", f"{MAC} bad 3\n" if service == "on" else "present 0 3\n")
                self.env["AFK_CONF"] = str(self.fake / ("missing" if service == "unconfigured" else "conf"))
                active = {"off": "inactive", "failed": "failed", "on": "active"}.get(service)
                self.add_command("systemctl", f"printf 'ActiveState={active}\\nSubState=dead\\n'" if active else "exit 1")
                result = self.run_script("bin/afk", "status", "--json")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stderr, "")
                self.assertNotIn(MAC, result.stdout)
                payload = json.loads(result.stdout)
                self.assertEqual(payload, {
                    "service": service, "state": None, "protected": False,
                    "bluetooth": "on" if service == "on" else None, "failures": None,
                    "max_failures": None, "lock_failed": False, "lock_on_bluetooth_failure": None,
                })
                self.assertIs(payload["protected"], False)
                self.assertIs(payload["lock_failed"], False)

    def test_status_json_rejects_incomplete_or_damaged_records(self):
        self.write("active", "")
        for record in (
            "present\n", "present 0\n", "present bad 3\n", "present -1 3\n",
            "present 00 3\n", "present 0 zero\n", "present 0 0\n",
            "present 0 3 extra\n", "present 0 3\nabsent 0 3\n", "pre\0sent 0 3\n",
        ):
            with self.subTest(record=record):
                self.write("run/state", record)
                result = self.run_script("bin/afk", "status", "--json")
                self.assertEqual(result.returncode, 0, result.stderr)
                payload = json.loads(result.stdout)
                self.assertIs(payload["protected"], False)
                self.assertIs(payload["lock_failed"], False)
                for field in ("state", "failures", "max_failures"):
                    self.assertIsNone(payload[field])
                self.assertNotIn("ACTIVE:", self.run_script("bin/afk", "status").stdout)

    def test_unreadable_settings_silence_switches_and_warnings(self):
        self.write_settings("NOTIFY_SWITCH=no\nNOTIFY_EVENTS=no\n")
        if os.geteuid() == 0:
            self.settings.unlink()
            self.settings.mkdir()
        else:
            self.settings.chmod(0)
        result = self.run_script("bin/afk", "off")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("OFF until", result.stdout)
        self.watch_states("unseen", "unseen")
        self.assertNotIn("notify-send", self.read("calls"))

    @unittest.skipIf(os.geteuid() == 0, "Root can enter a directory with mode 000")
    def test_inaccessible_settings_directory_silences_notifications(self):
        self.write_settings("NOTIFY_SWITCH=no\nNOTIFY_EVENTS=no\n")
        directory = self.settings.parent
        for blocked in (directory, directory.parent):
            with self.subTest(blocked=blocked):
                self.write("calls", "")
                blocked.chmod(0)
                try:
                    result = self.run_script("bin/afk", "off")
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn("OFF until", result.stdout)
                    self.watch_states("unseen", "unseen")
                finally:
                    blocked.chmod(0o755)
                self.assertNotIn("notify-send", self.read("calls"))

    @unittest.skipIf(os.geteuid() == 0, "Root can enter a directory with mode 000")
    def test_inaccessible_configuration_is_unknown_and_silences_event_notifications(self):
        directory = self.fake / "defaults"
        directory.mkdir()
        config = directory / "nested" / "afk-bt"
        config.parent.mkdir()
        config.write_text(f"BT_MAC={MAC}\nNOTIFY_EVENTS=no\n")
        self.env["AFK_CONF"] = str(config)
        self.write_settings("UPDATE_CHECK=yes\n")
        directory.chmod(0)
        try:
            with self.subTest(command="config --json"):
                result = self.run_script("bin/afk", "config", "--json")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIsNone(json.loads(result.stdout)["NOTIFY_EVENTS"]["value"])
            with self.subTest(command="watch"):
                result = self.watch_states("unseen", "unseen")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertNotIn("notify-send", self.read("calls"))
        finally:
            directory.chmod(0o755)

        result = self.run_script("bin/afk", "config", "--json")
        self.assertIs(json.loads(result.stdout)["NOTIFY_EVENTS"]["value"], False)
        config.unlink()
        result = self.run_script("bin/afk", "config", "--json")
        self.assertIs(json.loads(result.stdout)["NOTIFY_EVENTS"]["value"], True)

    def test_switch_and_event_notifications_are_independent(self):
        self.write("active", "")
        for switch in ("yes", "no"):
            for events in ("yes", "no"):
                with self.subTest(switch=switch, events=events):
                    self.write_settings(f"NOTIFY_SWITCH={switch}\nNOTIFY_EVENTS={events}\n")
                    self.write("calls", "")
                    # Toggle is the command used by the shortcut.
                    result = self.run_script("bin/afk", "toggle")
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn("OFF until", result.stdout)
                    self.assertIn("systemctl stop afk-bt.service", self.read("calls"))
                    self.assertEqual("notify-send" in self.read("calls"), switch == "yes")
                    self.write("calls", "")
                    self.run_script("bin/afk", "off")
                    self.assertEqual("notify-send" in self.read("calls"), switch == "yes")
                    for state in ("unseen", "unavailable", "present 3 3"):
                        self.write("calls", "")
                        self.watch_states(state, state, state)
                        self.assertEqual(self.read("calls").count("notify-send"), int(events == "yes"))

    def test_switch_errors_keep_their_output_and_status_in_silence(self):
        self.write_settings("NOTIFY_SWITCH=no\n")
        self.write("denied", "")
        result = self.run_script("bin/afk", "on")
        self.assertEqual(result.returncode, 1)
        self.assertIn("polkit", result.stdout)
        self.add_command("systemctl", "exit 1")
        result = self.run_script("bin/afk", "toggle")
        self.assertEqual(result.returncode, 1)
        self.assertIn("could not query the service", result.stderr)
        self.assertNotIn("notify-send", self.read("calls"))

    def test_silenced_warning_is_delivered_on_the_next_check_after_enabling_events(self):
        self.write_settings("NOTIFY_EVENTS=no\n")
        self.write("run/state", "unseen 0 3\n")
        self.write("cycles", "5\n")
        self.add_command(
            "sleep", 'if [ "$(<"$FAKE/cycles")" = 3 ]; then echo NOTIFY_EVENTS=yes >> "$AFK_ROOT/etc/afk-bt/settings"; fi\n'
            + FAKES["sleep"],
        )
        self.run_script("bin/afk", "watch")
        self.assertEqual(
            [line.split()[0] for line in self.read("calls").splitlines()],
            ["sleep", "sleep", "sleep", "notify-send", "sleep", "sleep"],
        )


class SettingsTableTest(ScriptTest):
    def table(self, script, *args):
        return subprocess.run(
            ["bash", "-euc", '. "$1"; shift; ' + script, "settings", REPO / SETTINGS_HELPER, *args],
            env=self.env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20,
        )

    def test_reads_only_valid_settings_as_data(self):
        self.write_settings(
            "FAILURES=3\nFAILURES=9999\nFAILURES=8\n  FAILURES=9\n"
            "export INTERVAL=7\nINTERVAL=07\nINTERVAL=9 # comment\n"
            'TIMEOUT=$(touch "$FAKE/ran-config")\nBT_MAC=private\n'
            "LOCK_ON_BLUETOOTH_FAILURE=maybe\nNOTIFY_SWITCH='no'\nINTERVAL=7\0\nNOTIFY_EVENTS=no"
        )
        result = self.table(
            'declare -A parsed; status=0; read_settings "$1" parsed || status=$?; '
            'printf "%s\n" "$status" "${#parsed[@]}" "${parsed[FAILURES]-}" "${parsed[NOTIFY_EVENTS]-}"',
            self.settings,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ["2", "2", "8", "no"])
        self.assertFalse((self.fake / "ran-config").exists())

    def test_reader_distinguishes_missing_and_unreadable_settings(self):
        script = 'declare -A parsed=([STALE]=yes); read_settings "$1" parsed; test "${#parsed[@]}" -eq 0'
        missing = self.table(script, self.settings)
        self.assertEqual(missing.returncode, 0, missing.stderr)
        self.settings.mkdir(parents=True)
        unreadable = self.table(script, self.settings)
        self.assertEqual(unreadable.returncode, 1, unreadable.stderr)

    def test_read_error_returns_unreadable_without_ending_the_shell(self):
        # Linux reports an I/O error when reading the shell's memory at offset zero.
        self.settings.parent.mkdir(parents=True)
        self.settings.symlink_to("/proc/self/mem")
        result = self.table(
            'declare -A values=([STALE]=yes); status=0; read_settings "$1" values || status=$?; '
            'printf "%s %s\n" "$status" "${#values[@]}"',
            self.settings,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "1 0\n")

    def test_validates_each_setting_at_and_outside_its_limits(self):
        for name, (_, minimum, maximum) in NUMERIC_SETTINGS.items():
            for value, status in ((minimum, 0), (maximum, 0), (minimum - 1, 2), (maximum + 1, 2)):
                with self.subTest(setting=name, value=value):
                    result = self.table('validate_setting "$@"', name, str(value))
                    self.assertEqual(result.returncode, status, result.stderr)
                    if status:
                        self.assertIn(f"{minimum} to {maximum}", result.stderr)
        for name in BOOLEAN_SETTINGS:
            for value, status in (("yes", 0), ("no", 0), ("true", 2)):
                with self.subTest(setting=name, value=value):
                    result = self.table('validate_setting "$@"', name, value)
                    self.assertEqual(result.returncode, status, result.stderr)
                    if status:
                        self.assertIn("yes or no", result.stderr)

    def test_example_and_readme_match_the_table(self):
        result = self.table(
            '''for name in "${SETTINGS[@]}"; do
                 printf '%s %s %s %s\\n' "$name" "${SETTING_DEFAULT[$name]}" \
                   "${SETTING_MIN[$name]:-}" "${SETTING_MAX[$name]:-}"
               done''',
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        table = {name: values for name, *values in map(str.split, result.stdout.splitlines())}
        example = dict(re.findall(r"^([A-Z_]+)=(.+)$", (REPO / "share/afk-bt/afk-bt.conf.example").read_text(), re.M))
        self.assertEqual(example.pop("BT_MAC"), "00:00:00:00:00:00")
        self.assertEqual(example, {
            name: values[0] for name, values in table.items()
            if not name.startswith("NOTIFY_") and name != "UPDATE_CHECK"
        })
        self.assertIn("take priority", (REPO / "share/afk-bt/afk-bt.conf.example").read_text())
        readme = (REPO / "docs/configuration.md").read_text()
        documented = {
            name: (default.strip("\x60"), accepted)
            for name, default, accepted in re.findall(r"^\| \x60([A-Z_]+)\x60 \| (.+?) \| (.+?) \|", readme, re.M)
        }
        self.assertEqual(documented, {
            name: (default, f"{limits[0]} to {limits[1]}" if limits else "\x60yes\x60 or \x60no\x60")
            for name, (default, *limits) in table.items()
        })


class ConfigTest(ScriptTest):
    def setUp(self):
        super().setUp()
        self.config = self.root / "etc/default/afk-bt"
        self.config.parent.mkdir(parents=True)
        self.original = f"# Keep this comment\nBT_MAC={MAC}\nFAILURES=3\nINTERVAL=10\n"
        self.config.write_text(self.original)
        self.env["AFK_CONF"] = str(self.config)
        root_bin = self.root / "usr/local/bin"
        root_bin.mkdir(parents=True)
        for command in ("id", "systemctl", "sudo", "pkexec"):
            (root_bin / command).symlink_to(self.fake / "bin" / command)
        for path in (SET_CONFIG, SETTINGS_HELPER):
            target = self.root / "usr/local" / path
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(REPO / path, target)

    def config_command(self, *args):
        return self.run_script("bin/afk", "config", *args)

    def helper_command(self, *args):
        self.env["FAKE_UID"] = "0"
        return self.run_script(SET_CONFIG, *args)

    def test_parser_redirection_failure_preserves_overrides_and_reports_unavailable(self):
        original = "INTERVAL=7\n" * 10000 + "NOTIFY_SWITCH=no\n"
        self.write_settings(original)
        self.write("limit-file-size", "trap '' XFSZ\nulimit -f 1\n")
        self.env.update(BASH_ENV=str(self.fake / "limit-file-size"), FAKE_UID="0")
        result = self.run_script(SET_CONFIG, "FAILURES", "6", "WARN_AFTER", "600")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("Could not read the settings file.", result.stderr)
        self.assertEqual(self.settings.read_text(), original)
        data = json.loads(self.config_command("--json").stdout)
        self.assertIsNone(data["INTERVAL"]["value"])
        self.assertIsNone(data["NOTIFY_SWITCH"]["value"])

    def test_settings_io_failure_is_unavailable_and_prevents_saving(self):
        original = "INTERVAL=7\nNOTIFY_SWITCH=no\n"
        self.write_settings(original)
        self.add_command("tr", "head -n 1; exit 1")
        (self.root / "usr/local/bin/tr").symlink_to(self.fake / "bin/tr")
        data = json.loads(self.config_command("--json").stdout)
        self.assertIsNone(data["INTERVAL"]["value"])
        self.assertIsNone(data["NOTIFY_SWITCH"]["value"])
        self.assertEqual(self.helper_command("FAILURES", "6").returncode, 1)
        self.assertEqual(self.settings.read_text(), original)

    def test_config_shows_defaults_estimate_and_pending_restart(self):
        self.config.write_text(f"BT_MAC={MAC}\nFAILURES=5\nINTERVAL=10\n")
        result = self.config_command()
        self.assertEqual(result.returncode, 0, result.stderr)
        for name, (default, _, _) in NUMERIC_SETTINGS.items():
            self.assertIn(f"{name}={default}\n", result.stdout)
        for name, default in BOOLEAN_SETTINGS.items():
            self.assertIn(f"{name}={'yes' if default else 'no'}\n", result.stdout)
        self.assertIn("Estimated usual time to lock: about 75 seconds\n", result.stdout)
        self.assertNotIn(MAC, result.stdout)
        self.assertNotIn("BT_MAC", result.stdout)
        self.write("active", "")
        self.write("run/settings", "FAILURES=5\nNOTIFY_EVENTS=no\n")
        self.config.write_text(f"BT_MAC={MAC}\nFAILURES=8\n")
        result = self.config_command()
        self.assertIn("FAILURES=5 (8 pending a restart)", result.stdout)
        self.assertIn("NOTIFY_EVENTS=no\n", result.stdout)
        (self.fake / "active").unlink()
        self.assertIn("FAILURES=8\n", self.config_command().stdout)

    def test_unknown_service_uses_published_values_instead_of_pending_manual_edits(self):
        self.config.write_text(f"BT_MAC={MAC}\nFAILURES=8\nINTERVAL=11\n")
        self.write("run/settings", "FAILURES=5\nINTERVAL=10\nWARN_AFTER=60\n")
        self.write_settings("INTERVAL=7\n")
        self.add_command("systemctl", "exit 1")
        result = self.config_command()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("FAILURES=5\n", result.stdout)
        self.assertIn("INTERVAL=7\n", result.stdout)
        self.assertNotIn("pending a restart", result.stdout)
        data = json.loads(self.config_command("--json").stdout)
        self.assertEqual(data["FAILURES"]["value"], 5)
        self.assertEqual(data["INTERVAL"]["value"], 7)
        self.assertEqual(data["WARN_AFTER"]["value"], 60)
        self.add_command("systemctl", "exit 3")
        self.assertIn("FAILURES=8\n", self.config_command().stdout)
        self.assertEqual(json.loads(self.config_command("--json").stdout)["WARN_AFTER"]["value"], 300)
        self.add_command("systemctl", "exit 1")
        (self.fake / "run/settings").unlink()
        self.assertIn("FAILURES=8\n", self.config_command().stdout)

    def test_config_json_has_typed_settings_defaults_ranges_and_null_values(self):
        self.config.write_text(
            f"BT_MAC={MAC}\nFAILURES=5\nINTERVAL=7\nTIMEOUT={MAC}\n"
            "WARN_AFTER=0\nLOCK_ON_BLUETOOTH_FAILURE=yes\nNOTIFY_SWITCH=no\n"
        )
        self.write_settings("NOTIFY_SWITCH=no\n")
        expected = {
            name: dict(value=value, default=default, type="integer", min=minimum, max=maximum)
            for (name, (default, minimum, maximum)), value in zip(NUMERIC_SETTINGS.items(), (5, 7, None, 0, 7))
        }
        expected.update({
            name: dict(value=value, default=default, type="boolean")
            for (name, default), value in zip(BOOLEAN_SETTINGS.items(), (True, False, True, False))
        })
        result = self.config_command("--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn(MAC, result.stdout)
        data = json.loads(result.stdout)
        self.assertEqual(data, expected)
        for name, record in data.items():
            for key in record:
                self.assertIs(type(record[key]), type(expected[name][key]))
        text = self.config_command().stdout
        self.assertIn("TIMEOUT=unavailable", text)
        self.assertNotIn(MAC, text)

    def test_config_and_service_agree_on_handwritten_bash(self):
        self.config.write_text(
            f'BT_MAC={MAC}\nprintf "%s\n" "$BT_MAC"\n'
            'FAILURES=${FAILURES:-3} INTERVAL=$((FAILURES + 4))\n'
            'shopt -s extglob\ncase phone in @(phone|tablet)) declare TIMEOUT=$((INTERVAL + 24));; esac\n'
            'export WARN_AFTER= LOCK_ON_BLUETOOTH_FAILURE=${LOCK_ON_BLUETOOTH_FAILURE:-yes}\n'
            'NOTIFY_SWITCH=no NOTIFY_EVENTS=no\n'
            'false\n'
        )
        self.write("pings", "ok\n")
        service = self.run_script("sbin/afk-bt")
        self.assertIn("Start: ping every 7s, lock after 3 failures (timeout 31s)", service.stdout)
        expected = {
            "FAILURES": 3, "INTERVAL": 7, "TIMEOUT": 31, "WARN_AFTER": 300, "HISTORY_DAYS": 7,
            "LOCK_ON_BLUETOOTH_FAILURE": False, "NOTIFY_SWITCH": True, "NOTIFY_EVENTS": False,
            "UPDATE_CHECK": False,
        }
        self.write("startup", 'if [[ $0 == afk ]]; then exit 99; fi\n')
        self.env.update(FAILURES="4", INTERVAL="11", NOTIFY_EVENTS="no",
                        BASH_ENV=str(self.fake / "startup"))
        for active in (False, True):
            if active:
                self.write("active", "")
            with self.subTest(active=active):
                result = self.config_command("--json")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual({name: entry["value"] for name, entry in json.loads(result.stdout).items()},
                                 expected)
                text = self.config_command().stdout
                self.assertIn("FAILURES=3\n", text)
                self.assertNotIn("pending a restart", text)
                self.assertNotIn(MAC, result.stdout + result.stderr + text)

    def test_config_reports_unavailable_values_when_bash_cannot_be_loaded(self):
        for content in (None, "if then\n", "exit 0\n"):
            with self.subTest(content=content):
                if content is None:
                    self.config.chmod(0)
                    if os.geteuid() == 0:
                        self.config.unlink()
                        self.config.mkdir()
                else:
                    if self.config.is_dir():
                        self.config.rmdir()
                    elif self.config.exists():
                        self.config.chmod(0o644)
                    self.config.write_text(content)
                result = self.config_command()
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("FAILURES=unavailable\n", result.stdout)
                self.assertIn("Estimated usual time to lock: unavailable\n", result.stdout)
                data = json.loads(self.config_command("--json").stdout)
                for setting in (*NUMERIC_SETTINGS, "LOCK_ON_BLUETOOTH_FAILURE"):
                    self.assertIsNone(data[setting]["value"])
                self.assertIs(data["NOTIFY_EVENTS"]["value"], None if content is None else True)

    def test_config_limits_the_time_spent_loading_bash(self):
        self.config.write_text(self.original + 'exec sleep 11\n')
        started = time.monotonic()
        result = self.config_command("--json")
        self.assertLess(time.monotonic() - started, 10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIsNone(json.loads(result.stdout)["FAILURES"]["value"])

    def test_config_set_uses_pkexec_and_announces_the_change(self):
        result = self.config_command("set", "FAILURES", "5")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [
            "FAILURES: 3 → 5", "The service applies the change on its next check.",
        ])
        calls = self.read("calls")
        self.assertIn(f"pkexec --disable-internal-agent {self.root}/usr/local/{SET_CONFIG} FAILURES 5", calls)
        self.assertIn("notify-send -a AFK -i dialog-information Bluetooth lock FAILURES: 3 → 5", calls)
        self.assertNotIn(MAC, result.stdout + result.stderr + calls)
        self.assertEqual(self.config.read_text(), self.original)
        self.assertEqual(self.settings.read_text(), "FAILURES=5\n")
        result = self.config_command("set", "NOTIFY_EVENTS", "no")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "NOTIFY_EVENTS: yes → no\n")
        self.assertEqual(self.read("calls").count("notify-send"), 1)
        self.assertEqual(self.config_command("set", "NOTIFY_EVENTS", "yes").returncode, 0)
        self.assertEqual(self.read("calls").count("notify-send"), 2)

    def test_config_set_rejects_invalid_arguments_before_pkexec(self):
        for args, guidance in (
            (("FAILURES", "9999"), "2 to 20"), (("BT_MAC", MAC), "afk setup --mac"),
            (("FAILURES", "05"), "2 to 20"), (("FAILURES", "$((1+4))"), "2 to 20"),
            (("FAILURES", "5\nINTERVAL=20"), "2 to 20"), (("UNRECOGNIZED", "5"), "Choose a setting"),
        ):
            with self.subTest(args=args):
                result = self.config_command("set", *args)
                self.assertEqual(result.returncode, 2)
                self.assertIn(guidance, result.stderr)
                self.assertNotIn(MAC, result.stdout + result.stderr)
        self.assertEqual(self.config.read_text(), self.original)
        self.assertEqual(self.read("calls"), "")

    def test_two_settings_are_reported_together_and_used_on_the_same_check(self):
        self.write("active", "")
        self.config.write_text(f"BT_MAC={MAC}\nFAILURES=5\nWARN_AFTER=300\n")
        self.env["TEST_AFK"] = str(REPO / "bin/afk")
        self.write("pings", "ok\nok\n")
        self.write("cycles", "2\n")
        self.add_command("sleep", '''
if [[ $(<"$FAKE/cycles") == 2 ]]; then
  "$TEST_AFK" config set FAILURES 6 WARN_AFTER 600 > "$FAKE/report" 2> "$FAKE/errors"
  echo "$?" > "$FAKE/result"
fi
''' + FAKES["sleep"])
        self.add_command("l2ping", 'cat "$AFK_RUN_DIR/settings" >> "$FAKE/checked-settings"\n' + FAKES["l2ping"])
        result = self.run_script("sbin/afk-bt")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.read("result"), "0\n", self.read("errors"))
        self.assertEqual(self.read("report").splitlines(), [
            "FAILURES: 5 → 6", "WARN_AFTER: 300 → 600", "The service applies the change on its next check.",
        ])
        self.assertEqual(self.settings.read_text(), "FAILURES=6\nWARN_AFTER=600\n")
        self.assertEqual(self.read("calls").count("notify-send "), 1)
        self.assertIn("Bluetooth lock FAILURES: 5 → 6\nWARN_AFTER: 300 → 600", self.read("calls"))
        self.assertEqual(self.read("states").splitlines(), ["present 0 5", "present 0 6"])
        self.assertEqual(re.findall(r"^(?:FAILURES|WARN_AFTER)=\d+$", self.read("checked-settings"), re.M),
                         ["FAILURES=5", "WARN_AFTER=300", "FAILURES=6", "WARN_AFTER=600"])

    def test_both_entry_points_reject_invalid_repeated_and_incomplete_pairs_as_a_unit(self):
        self.write_settings("FAILURES=5\n")
        for pairs, message in (
            (("FAILURES", "6", "INTERVAL", "9999"), "INTERVAL must be an integer from 5 to 120"),
            (("FAILURES", "6", "FAILURES", "7"), "Setting repeated: FAILURES"),
            (("FAILURES", "6", "INTERVAL"), "name and value for each setting"),
        ):
            with self.subTest(pairs=pairs):
                cli = self.config_command("set", *pairs)
                helper = self.helper_command(*pairs)
                for result in (cli, helper):
                    self.assertEqual(result.returncode, 2)
                    self.assertIn(message, result.stderr)
                    self.assertEqual(result.stdout, "")
                self.assertEqual(self.settings.read_text(), "FAILURES=5\n")
                self.assertEqual(self.read("calls"), "")

    def test_same_pair_is_reported_and_notifications_follow_the_new_value(self):
        self.write_settings("FAILURES=6\n")
        result = self.config_command("set", "FAILURES", "6", "INTERVAL", "15")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [
            "FAILURES is already 6", "INTERVAL: 10 → 15", "The service applies the change on its next check.",
        ])
        self.write("calls", "")
        result = self.config_command("set", "FAILURES", "7", "NOTIFY_EVENTS", "no")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.settings.read_text(), "FAILURES=7\nINTERVAL=15\nNOTIFY_EVENTS=no\n")
        self.assertNotIn("notify-send ", self.read("calls"))

    def test_old_helper_refuses_a_batch_and_the_cli_explains_the_update(self):
        helper = self.root / "usr/local" / SET_CONFIG
        helper.write_text('#!/bin/bash\n[[ $# == 2 ]] || { echo "Usage: set-config NAME VALUE" >&2; exit 2; }\n')
        result = self.config_command("set", "FAILURES", "6", "WARN_AFTER", "600")
        self.assertEqual(result.returncode, 1)
        self.assertIn("Run 'afk setup'", result.stderr)
        self.assertFalse(self.settings.exists())
        self.assertNotIn("notify-send ", self.read("calls"))

    def test_helper_reports_each_pair_in_argument_order_and_replaces_once(self):
        self.write_settings("FAILURES=5\nWARN_AFTER=300\n")
        self.add_command("mv", 'exec /usr/bin/mv "$@"')
        (self.root / "usr/local/bin/mv").symlink_to(self.fake / "bin/mv")
        with self.settings.open() as before:
            result = self.helper_command("WARN_AFTER", "600", "FAILURES", "5", "INTERVAL", "15")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.splitlines(), ["changed 300", "same", "changed"])
            self.assertEqual(before.read(), "FAILURES=5\nWARN_AFTER=300\n")
        self.assertEqual(self.settings.read_text(), "FAILURES=5\nINTERVAL=15\nWARN_AFTER=600\n")
        self.assertEqual(self.read("calls").count("mv "), 1)

    def test_config_set_bounds_a_notification_that_does_not_return(self):
        self.add_command("notify-send", 'exec /bin/sleep 11')
        self.add_command(
            "timeout", 'if [[ $4 == notify-send ]]; then\n'
            '  [[ $3 -le 9 && $3 -gt 0 ]] || exit 1\n'
            '  shift 3; exec /usr/bin/timeout -s KILL 1 "$@"\n'
            'fi\nexec /usr/bin/timeout "$@"',
        )
        started = time.monotonic()
        result = self.config_command("set", "FAILURES", "5")
        self.assertLess(time.monotonic() - started, 10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("notify-send", self.read("calls"))
        self.assertEqual(self.settings.read_text(), "FAILURES=5\n")

    def test_config_set_reports_missing_pkexec_and_permission_failure(self):
        self.add_command("pkexec", "exit 127")
        result = self.config_command("set", "FAILURES", "5")
        self.assertEqual(result.returncode, 127)
        self.assertEqual(result.stdout, "")
        (self.fake / "bin/pkexec").unlink()
        (self.fake / "bin/readlink").symlink_to("/usr/bin/readlink")
        self.env["PATH"] = str(self.fake / "bin")
        result = self.config_command("set", "FAILURES", "5")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("pkexec is required", result.stderr)
        self.assertIn("edit /etc/afk-bt/settings as root", result.stderr)
        self.assertEqual(self.config.read_text(), self.original)
        self.assertNotIn("notify-send", self.read("calls"))

    def test_running_change_overlays_the_snapshot_immediately_and_after_restart(self):
        self.write("active", "")
        self.write("run/settings", "FAILURES=3\nINTERVAL=10\n")
        self.write("run/state", "present 2 3\n")
        self.write_settings("INTERVAL=7\n")
        result = self.config_command("set", "FAILURES", "5")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("FAILURES: 3 → 5", result.stdout)
        self.assertEqual(self.config.read_text(), self.original)
        self.assertEqual(self.settings.read_text(), "FAILURES=5\nINTERVAL=7\n")
        self.assertEqual(self.settings.stat().st_mode & 0o777, 0o644)
        self.assertEqual(self.settings.with_name("settings.lock").stat().st_mode & 0o777, 0o600)
        self.assertNotRegex(self.read("calls"), r"systemctl (start|stop|restart)")
        self.assertEqual(self.read("run/state"), "present 2 3\n")
        self.assertEqual(self.read("run/settings"), "FAILURES=3\nINTERVAL=10\n")
        self.assertIn("FAILURES=5\n", self.config_command().stdout)
        self.assertEqual(json.loads(self.config_command("--json").stdout)["INTERVAL"]["value"], 7)
        self.write("pings", "ok\n")
        self.run_script("sbin/afk-bt")
        self.assertEqual(self.read("run/state"), "present 0 5\n")

    def test_helper_leaves_an_equal_value_and_a_stopped_service_alone(self):
        result = self.config_command("set", "FAILURES", "3")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.settings.read_text(), "FAILURES=3\n")
        self.assertEqual(self.config.read_text(), self.original)
        before = self.settings.stat()
        self.write("calls", "")
        result = self.config_command("set", "FAILURES", "3")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "FAILURES is already 3\n")
        after = self.settings.stat()
        self.assertEqual((after.st_ino, after.st_mtime_ns), (before.st_ino, before.st_mtime_ns))
        self.assertNotRegex(self.read("calls"), r"systemctl (start|stop|restart)")
        self.assertNotIn("notify-send", self.read("calls"))
        result = self.config_command("set", "TIMEOUT", "4")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.settings.read_text(), "FAILURES=3\nTIMEOUT=4\n")
        self.assertNotRegex(self.read("calls"), r"systemctl (start|stop|restart)")
        self.write("pings", "ok\n")
        self.run_script("sbin/afk-bt")
        self.assertIn(f"l2ping -c 1 -t 4 {MAC}", self.read("calls"))

    def test_helper_leaves_armed_service_alone_for_both_notification_settings(self):
        self.write("active", "")
        self.write("run/state", "present 0 3\n")
        for name in ("NOTIFY_SWITCH", "NOTIFY_EVENTS"):
            with self.subTest(setting=name):
                result = self.helper_command(name, "no")
                self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.settings.read_text(), "NOTIFY_SWITCH=no\nNOTIFY_EVENTS=no\n")
        self.assertEqual(self.config.read_text(), self.original)
        self.assertNotIn("systemctl", self.read("calls"))
        self.assertEqual(self.read("run/state"), "present 0 3\n")

    def test_helper_validates_hostile_arguments_on_direct_invocation(self):
        for args, guidance in (
            ((), "Usage:"), (("FAILURES",), "Usage:"), (("FAILURES", "5", "extra"), "Usage:"),
            (("BT_MAC", MAC), "afk setup --mac"), (("UNKNOWN", "5"), "Choose a setting"),
            ((f"FAILURES[$(touch {self.fake}/ran-value)]", "5"), "Choose a setting"),
            (("FAILURES", "9999"), "2 to 20"), (("FAILURES", "05"), "2 to 20"),
            (("FAILURES", f"$(touch {self.fake}/ran-value)"), "2 to 20"),
            (("FAILURES", "5\nINTERVAL=10"), "2 to 20"), (("NOTIFY_EVENTS", "1"), "yes or no"),
        ):
            with self.subTest(args=args):
                result = self.helper_command(*args)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn(guidance, result.stderr)
                self.assertNotIn(MAC, result.stdout + result.stderr)
        self.assertEqual(self.config.read_text(), self.original)
        self.assertFalse(self.settings.exists())
        self.assertFalse((self.fake / "ran-value").exists())
        self.assertEqual(self.read("calls"), "")

    def test_helper_resolves_its_own_shared_files_and_ignores_the_bash_configuration(self):
        link = self.fake / "settings-link"
        link.symlink_to(REPO / SET_CONFIG)
        self.write("settings.sh", "exit 99\n")
        self.write("decoy", "FAILURES=19\n")
        self.config.write_text('exit 99\n')
        self.env.update(AFK_CONF=str(self.fake / "decoy"), FAKE_UID="0")
        result = self.run_script(link, "FAILURES", "5")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.read("decoy"), "FAILURES=19\n")
        self.assertEqual(self.config.read_text(), "exit 99\n")
        self.assertEqual(self.settings.read_text(), "FAILURES=5\n")

    def test_interrupted_or_failed_write_preserves_the_previous_file(self):
        self.write_settings("FAILURES=3\nINTERVAL=7\n")
        for body in ('kill -TERM "$PPID"; exit 1', 'echo "No space left" >&2; exit 1'):
            with self.subTest(body=body):
                self.add_command("mv", body)
                link = self.root / "usr/local/bin/mv"
                if not link.exists():
                    link.symlink_to(self.fake / "bin/mv")
                result = self.helper_command("FAILURES", "5", "WARN_AFTER", "600")
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.settings.read_text(), "FAILURES=3\nINTERVAL=7\n")
                self.assertEqual({p.name for p in self.settings.parent.iterdir()},
                                 {"settings", "settings.lock"})

    def test_temporary_settings_write_failure_preserves_the_previous_file(self):
        self.write_settings("FAILURES=3\nINTERVAL=7\n")
        self.write(
            "limit-write",
            'if [[ $0 == */set-config ]]; then\n'
            '  printf() {\n'
            '    if [[ $1 == "%s=%s\\n" ]]; then\n'
            "      ( trap '' XFSZ; ulimit -f 0; builtin printf \"$@\" )\n"
            '    else builtin printf "$@"; fi\n'
            '  }\n'
            'fi\n',
        )
        self.env["BASH_ENV"] = str(self.fake / "limit-write")
        result = self.helper_command("FAILURES", "5")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("File too large", result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertEqual(self.settings.read_text(), "FAILURES=3\nINTERVAL=7\n")
        self.assertEqual({p.name for p in self.settings.parent.iterdir()}, {"settings", "settings.lock"})

    def test_a_stuck_change_has_a_bounded_lock_wait(self):
        self.write_settings("FAILURES=3\n")
        lock = self.settings.with_name("settings.lock")
        with open(lock, "w", opener=lambda path, flags: os.open(path, flags, 0o600)) as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            result = self.config_command("set", "FAILURES", "5")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("Timed out waiting for another settings change", result.stderr)
        self.assertEqual(self.settings.read_text(), "FAILURES=3\n")

    def test_concurrent_changes_share_a_lock_and_both_survive(self):
        fifo = self.fake / "second-writer"
        os.mkfifo(fifo)
        self.add_command(
            "mv", 'if mkdir "$FAKE/first-write" 2>/dev/null; then\n'
            '  read -r -t 10 ready <> "$FAKE/second-writer" || exit 1\n'
            'fi\nexec /usr/bin/mv "$@"',
        )
        self.add_command(
            "flock",
            'if /usr/bin/flock -xn 9; then exit 0; fi\n'
            'echo waiting >> "$FAKE/lock-contention"\n'
            'echo ready > "$FAKE/second-writer"\nexec /usr/bin/flock "$@"',
        )
        for command in ("flock", "mv"):
            (self.root / "usr/local/bin" / command).symlink_to(self.fake / "bin" / command)
        self.env["FAKE_UID"] = "0"
        with ExitStack() as stack:
            def start_writer(*pairs):
                return stack.enter_context(subprocess.Popen(
                    [REPO / SET_CONFIG, *pairs], env=self.env, stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True,
                ))

            first = start_writer("FAILURES", "5", "WARN_AFTER", "600")
            writers = [first]
            try:
                deadline = time.monotonic() + 10
                while not (self.fake / "first-write").is_dir():
                    self.assertIsNone(first.poll(), "The first writer exited before taking the lock")
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(0.01)
                writers.append(start_writer("INTERVAL", "7", "HISTORY_DAYS", "30"))
                for writer in writers:
                    _, errors = writer.communicate(timeout=20)
                    self.assertEqual(writer.returncode, 0, errors)
            except BaseException:
                for writer in writers:
                    with suppress(ProcessLookupError):
                        os.killpg(writer.pid, signal.SIGKILL)
                raise
        self.assertEqual(self.read("lock-contention"), "waiting\n")
        self.assertEqual(self.settings.read_text(), "FAILURES=5\nINTERVAL=7\nWARN_AFTER=600\nHISTORY_DAYS=30\n")
        self.assertEqual(self.config.read_text(), self.original)


class SetupTest(ScriptTest):
    """Run "afk setup" with ROOT pointing at a temporary tree."""

    def setUp(self):
        super().setUp()
        self.write("pings", "ok\n")

    def setup_command(self, *args):
        return self.run_script("bin/afk", "setup", *args)

    def put(self, name, text=""):
        path = self.fake / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def files(self, name="root"):
        base = self.fake / name
        return {str(p.relative_to(base)) for p in base.rglob("*") if p.is_file()}

    def install_package(self):
        """Lay out what matters of the Debian package and return its afk command."""
        for source in (
            "bin/afk", "share/afk-bt/setup", "share/afk-bt/afk-bt.conf.example",
            "share/afk-bt/bluetooth.sh", "share/afk-bt/history.py", "share/afk-bt/history.sh", "share/afk-bt/notice.py", "share/afk-bt/version",
            SETTINGS_HELPER, SET_CONFIG,
        ):
            target = self.root / "usr" / source
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(REPO / source, target)
        for directory in ("menu", "locales", "logo"):
            relative = Path("share/afk-bt") / directory
            shutil.copytree(REPO / relative, self.root / "usr" / relative)
        self.put("root/usr/lib/systemd/system/afk-bt.service")
        rule = (REPO / "polkit/50-afk-bt.rules.in").read_text()
        self.put("root/usr/share/polkit-1/rules.d/50-afk-bt.rules", rule.replace("@PREFIX@", "/usr"))
        return self.root / "usr/bin/afk"

    def test_first_local_install(self):
        result = self.setup_command("--mac", MAC)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.files(), LOCAL_FILES | {"etc/default/afk-bt"})
        settings = self.read("root/etc/default/afk-bt")
        self.assertIn(f"\nBT_MAC={MAC}\n", settings)
        self.assertIn("\nLOCK_ON_BLUETOOTH_FAILURE=no\n", settings)
        unit = self.read("root/usr/local/lib/systemd/system/afk-bt.service")
        self.assertIn("ExecStart=/usr/local/sbin/afk-bt\n", unit)
        for name in self.files() - {"usr/local/share/afk-bt/setup"}:
            self.assertNotIn("@PREFIX@", self.read(f"root/{name}"))
        calls = self.read("calls")
        self.assertIn(f"custom-keybindings ['{SHORTCUT}']", calls)
        self.assertIn("command /usr/local/bin/afk toggle", calls)

    def test_local_install_creates_private_history_and_remove_keeps_it_until_purge(self):
        directory = self.root / "var/lib/afk-bt"
        directory.rmdir()
        self.env["FAKE_ADMIN_GROUP"] = "wheel"
        result = self.setup_command("--mac", MAC, "--no-shortcut")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"install -d -o root -g wheel -m 2750 {directory}", self.read("calls"))
        self.assertEqual(directory.stat().st_mode & 0o7777, 0o2750)
        history = directory / "history"
        original = "1798265400 armed\n1798265600 failed 1\n"
        history.write_text(original)
        result = self.setup_command("--no-shortcut")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(history.read_text(), original)
        result = self.setup_command("--remove")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(history.read_text(), original)
        result = self.setup_command("--remove", "--purge")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(directory.exists())

    def test_setup_installs_only_the_local_permission_then_migrates_to_the_packaged_one(self):
        result = self.setup_command("--mac", MAC, "--no-shortcut")
        self.assertEqual(result.returncode, 0, result.stderr)
        local_rule = self.root / "etc/polkit-1/rules.d/50-afk-bt.rules"
        program = 'action.lookup("program") == '
        self.assertEqual(re.findall(rf'{re.escape(program)}"([^"]+)"', local_rule.read_text()), [
            "/usr/local/share/afk-bt/set-config",
        ])
        self.assertEqual((self.root / "usr/local" / SET_CONFIG).stat().st_mode & 0o777, 0o755)
        self.assertEqual((self.root / "usr/local" / SETTINGS_HELPER).stat().st_mode & 0o777, 0o644)
        afk = self.install_package()
        result = self.run_script(afk, "setup", "--no-shortcut")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(local_rule.exists())
        self.assertFalse((self.root / "usr/local" / SET_CONFIG).exists())
        self.assertFalse((self.root / "usr/local" / SETTINGS_HELPER).exists())
        rule = self.read("root/usr/share/polkit-1/rules.d/50-afk-bt.rules")
        self.assertEqual(re.findall(rf'{re.escape(program)}"([^"]+)"', rule), ["/usr/share/afk-bt/set-config"])
        self.assertIn('action.id == "org.freedesktop.policykit.exec"', rule)
        for group in ("sudo", "wheel"):
            self.assertIn(f'subject.isInGroup("{group}")', rule)

    def test_setup_makes_existing_history_root_only_without_admin_groups(self):
        directory = self.root / "var/lib/afk-bt"
        directory.chmod(0o2750)
        history = directory / "history"
        history.write_text("1798265400 armed\n")
        self.env["FAKE_ADMIN_GROUP"] = "none"
        result = self.setup_command("--mac", MAC, "--no-shortcut")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"install -d -o root -g root -m 00700 {directory}", self.read("calls"))
        self.assertEqual(directory.stat().st_mode & 0o7777, 0o700)
        self.assertEqual(history.read_text(), "1798265400 armed\n")

    def test_setup_installs_the_settings_table_before_its_users(self):
        self.add_command(
            "install", '[[ "$*" != *"/share/afk-bt/settings.sh"* ]] || exit 1\n'
            'exec /usr/bin/install "$@"',
        )
        result = self.setup_command("--mac", MAC, "--no-shortcut")
        self.assertNotEqual(result.returncode, 0)
        for name in ("sbin/afk-bt", "bin/afk", SET_CONFIG):
            self.assertFalse((self.root / "usr/local" / name).exists())

    def test_first_install_needs_a_reachable_phone(self):
        self.assertNotEqual(self.setup_command().returncode, 0)
        self.write("pings", "no\n")
        self.assertNotEqual(self.setup_command("--mac", MAC).returncode, 0)
        self.assertEqual(self.files(), set())

    def test_setup_rejects_a_connection_without_echo(self):
        self.write("pings", "no-echo\n")
        result = self.setup_command("--mac", MAC)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("1 sent, 0 received, 100% loss", result.stdout)
        self.assertIn("The phone does not answer", result.stderr)
        self.assertEqual(self.files(), set())

    def test_setup_without_adapter_fails_before_sudo(self):
        self.remove_adapter()
        for args in ((), ("--mac", MAC)):
            with self.subTest(args=args):
                result = self.setup_command(*args)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("No Bluetooth adapter", result.stderr)
        self.assertEqual(self.files(), set())
        settings = f"BT_MAC={MAC}\nFAILURES=4\n"
        self.put("root/etc/default/afk-bt", settings)
        result = self.setup_command("--mac", "02:00:00:00:00:02")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("No Bluetooth adapter", result.stderr)
        self.assertEqual(self.read("root/etc/default/afk-bt"), settings)
        self.assertEqual(self.files(), {"etc/default/afk-bt"})
        self.assertNotRegex(self.read("calls"), "bluetoothctl|sudo|l2ping|systemctl")

    def test_setup_with_bluetooth_off_fails_before_sudo(self):
        self.write("adapter", "no\n")
        result = self.setup_command("--mac", MAC)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Turn Bluetooth on", result.stderr)
        self.assertEqual(self.files(), set())
        self.assertNotRegex(self.read("calls"), "sudo|l2ping|systemctl")

    def test_setup_reports_an_unresponsive_bluetooth_service_before_sudo(self):
        self.add_command("bluetoothctl", "exit 1")
        result = self.setup_command("--mac", MAC)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Bluetooth service does not answer", result.stderr)
        self.assertEqual(self.files(), set())
        self.assertNotRegex(self.read("calls"), "sudo|l2ping|systemctl")

    def test_setup_bounds_the_paired_device_query(self):
        self.add_command(
            "timeout", 'case "$*" in\n'
            '  "-k 1 5 bluetoothctl devices Paired") exit 124 ;;\n'
            '  *) command -p timeout "$@" ;;\nesac',
        )
        result = self.setup_command()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Could not list paired devices", result.stderr)
        self.assertIn("timeout -k 1 5 bluetoothctl devices Paired", self.read("calls"))
        self.assertNotRegex(self.read("calls"), "sudo|l2ping|systemctl")
        self.assertEqual(self.files(), set())

    def test_configured_update_succeeds_without_an_adapter(self):
        self.remove_adapter()
        settings = f"BT_MAC={MAC}\nFAILURES=4\n"
        self.put("root/etc/default/afk-bt", settings)
        self.put("root/usr/local/lib/systemd/system/afk-bt.service", "")
        result = self.setup_command()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.read("root/etc/default/afk-bt"), settings)
        self.assertNotRegex(self.read("calls"), r"systemctl (start|restart|try-restart) afk-bt.service")
        self.assertNotRegex(self.read("calls"), "bluetoothctl|l2ping")

    def test_invalid_configured_address_requires_a_phone(self):
        for value in ("", "invalid"):
            with self.subTest(value=value):
                settings = f"BT_MAC={value}\nFAILURES=4\n"
                self.put("root/etc/default/afk-bt", settings)
                result = self.setup_command()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("No paired devices", result.stderr)
                self.assertEqual(self.read("root/etc/default/afk-bt"), settings)
                self.assertEqual(self.files(), {"etc/default/afk-bt"})
        self.assertNotIn("sudo", self.read("calls"))

    def test_plain_setup_rejects_a_second_assignment_on_the_same_line(self):
        self.remove_adapter()
        config = f"BT_MAC={MAC}; BT_MAC=invalid\n"
        self.put("root/etc/default/afk-bt", config)
        result = self.setup_command()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("No Bluetooth adapter", result.stderr)
        self.assertNotIn("sudo", self.read("calls"))
        self.assertEqual(self.read("root/etc/default/afk-bt"), config)

    def test_adapter_lost_after_listing_phones_fails_before_sudo(self):
        self.write("paired", f"Device {MAC} Test phone\n")
        master, slave = pty.openpty()
        with os.fdopen(master, "wb", buffering=0) as terminal, os.fdopen(slave, "rb") as stdin:
            with subprocess.Popen(
                [REPO / "bin/afk", "setup"], env=self.env, stdin=stdin,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            ) as process:
                try:
                    ready, _, _ = select.select([process.stdout], [], [], 3)
                    self.assertTrue(ready, "Setup did not list the paired devices")
                    self.assertEqual(process.stdout.readline(), b"Paired devices:\n")
                    self.remove_adapter()
                    terminal.write(b"1\n")
                    output, _ = process.communicate(timeout=3)
                finally:
                    if process.poll() is None:
                        process.kill()
        self.assertNotEqual(process.returncode, 0)
        self.assertIn(b"No Bluetooth adapter", output)
        self.assertNotRegex(self.read("calls"), "sudo|l2ping|systemctl")
        self.assertEqual(self.files(), set())

    def test_update_keeps_the_configuration_and_the_key_combination(self):
        settings = f"BT_MAC='{MAC}'\n"
        self.put("root/etc/default/afk-bt", settings)
        self.write("keybindings", f"['/other/', '{SHORTCUT}']\n")
        self.put("root/usr/local/lib/systemd/system/afk-bt.service", "")
        result = self.setup_command()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.read("root/etc/default/afk-bt"), settings)
        calls = self.read("calls")
        self.assertNotRegex(calls, r"systemctl (start|restart|try-restart) afk-bt.service")
        self.assertNotIn("l2ping", calls)
        self.assertNotIn(" binding ", calls)

    def test_setup_try_restarts_a_running_service_after_copying_the_files(self):
        self.assertEqual(self.setup_command("--mac", MAC).returncode, 0)
        self.write("active", "")
        installed = self.root / "usr/local/sbin/afk-bt"
        installed.write_text("#!/bin/bash\nexit 0\n")
        expected = (REPO / "sbin/afk-bt").read_text()
        self.write("expected-service", expected)
        self.add_command("systemctl", '''
if [[ $* == "try-restart afk-bt.service" ]]; then
  cmp -s "$FAKE/expected-service" "$AFK_ROOT/usr/local/sbin/afk-bt" || exit 1
fi
''' + FAKES["systemctl"])
        unit = self.root / "usr/local/lib/systemd/system/afk-bt.service"
        unit_stat = unit.stat()
        self.write("calls", "")
        result = self.setup_command("--no-shortcut")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(installed.read_text(), expected)
        self.assertEqual(unit.stat().st_mtime_ns, unit_stat.st_mtime_ns)
        calls = self.read("calls")
        self.assertNotRegex(calls, r"systemctl (start|restart) afk-bt.service")
        self.assertEqual(calls.count("systemctl try-restart afk-bt.service\n"), 1)
        self.assertLess(calls.index("systemctl daemon-reload\n"), calls.index("systemctl try-restart"))
        self.assertNotIn("l2ping", calls)

    def test_setup_keeps_the_installed_version_until_the_files_are_complete(self):
        self.assertEqual(self.setup_command("--mac", MAC).returncode, 0)
        self.write("active", "")
        version = self.root / "usr/local/share/afk-bt/version"
        version.write_text("0.3.0\n")
        self.add_command("install", '''
if [[ ${*: -1} == "$AFK_ROOT/usr/local/sbin/afk-bt" ]]; then
  [[ -f $AFK_ROOT/usr/local/share/afk-bt/.setup-in-progress ]] || exit 43
  exit 42
fi
''' + FAKES["install"])
        result = self.setup_command("--no-shortcut")
        self.assertEqual(result.returncode, 42, result.stderr)
        self.assertEqual(version.read_text(), "0.3.0\n")

    def test_setup_retries_the_restart_after_installing_all_files(self):
        self.assertEqual(self.setup_command("--mac", MAC).returncode, 0)
        self.write("active", "")
        version = self.root / "usr/local/share/afk-bt/version"
        version.write_text("0.3.0\n")
        incomplete = version.with_name(".setup-in-progress")
        self.add_command("systemctl", '''
[[ $* != "try-restart afk-bt.service" ]] || exit 42
''' + FAKES["systemctl"])
        result = self.setup_command("--no-shortcut")
        self.assertEqual(result.returncode, 42, result.stderr)
        self.assertEqual(version.read_text(), (REPO / "share/afk-bt/version").read_text())
        self.assertTrue(incomplete.is_file())
        self.add_command("systemctl", FAKES["systemctl"])
        self.write("calls", "")
        result = self.setup_command("--no-shortcut")
        self.assertEqual(result.returncode, 0, result.stderr)
        # It owed an update, not a start: the service is still running, so it is restarted.
        self.assertIn("systemctl try-restart afk-bt.service\n", self.read("calls"))
        self.assertFalse(incomplete.exists())
        self.assertEqual(self.files(), LOCAL_FILES | {"etc/default/afk-bt"})

    def test_setup_interrupted_during_an_update_keeps_a_lock_that_was_turned_off(self):
        self.assertEqual(self.setup_command("--mac", MAC).returncode, 0)
        self.write("active", "")
        incomplete = self.root / "usr/local/share/afk-bt/.setup-in-progress"
        self.add_command("systemctl", '[[ $* != "daemon-reload" ]] || exit 42\n' + FAKES["systemctl"])
        self.assertEqual(self.setup_command("--no-shortcut").returncode, 42)
        self.assertEqual(incomplete.read_text(), "update\n")
        (self.fake / "active").unlink()  # afk off
        self.add_command("systemctl", FAKES["systemctl"])
        self.write("calls", "")
        result = self.setup_command("--no-shortcut")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotRegex(self.read("calls"), r"systemctl (start|restart|try-restart) afk-bt.service")
        self.assertFalse(incomplete.exists())

    def test_setup_restarts_a_service_that_systemd_is_about_to_start_again(self):
        self.assertEqual(self.setup_command("--mac", MAC).returncode, 0)
        self.write("service-properties", "ActiveState=activating\nSubState=auto-restart\n")
        self.write("calls", "")
        result = self.setup_command("--no-shortcut")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("systemctl restart afk-bt.service\n", self.read("calls"))

    def test_setup_retries_an_interrupted_first_install_without_a_phone(self):
        self.add_command("systemctl", '''
[[ $* != "daemon-reload" ]] || exit 42
''' + FAKES["systemctl"])
        first_attempt = self.setup_command("--mac", MAC, "--no-shortcut")
        self.assertEqual(first_attempt.returncode, 42, first_attempt.stderr)
        incomplete = self.root / "usr/local/share/afk-bt/.setup-in-progress"
        self.assertTrue(incomplete.is_file())
        self.assertFalse((self.fake / "active").exists())
        self.add_command("systemctl", '''
if [[ $* == "restart afk-bt.service" ]]; then
  [[ -f $AFK_ROOT/usr/local/share/afk-bt/.setup-in-progress ]] || exit 43
  touch "$FAKE/active"
fi
''' + FAKES["systemctl"])
        self.write("calls", "")
        self.remove_adapter()
        retry = self.setup_command("--no-shortcut")
        self.assertEqual(retry.returncode, 0, retry.stderr)
        self.assertIn("systemctl restart afk-bt.service\n", self.read("calls"))
        self.assertTrue((self.fake / "active").exists())
        self.assertFalse(incomplete.exists())
        self.assertNotRegex(self.read("calls"), "bluetoothctl|l2ping")

    def test_setup_starts_a_failed_service_and_a_new_installation(self):
        self.put("root/etc/default/afk-bt", f"BT_MAC={MAC}\n")
        for case in ("new", "failed", "off"):
            with self.subTest(case):
                self.write("calls", "")
                (self.fake / "service-failed").unlink(missing_ok=True)
                if case == "failed":
                    self.write("service-failed", "")
                result = self.setup_command("--no-shortcut")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual("systemctl restart afk-bt.service\n" in self.read("calls"), case != "off")

    def test_setup_restarts_for_a_changed_unit_an_old_version_or_another_phone(self):
        self.assertEqual(self.setup_command("--mac", MAC).returncode, 0)
        self.write("active", "")
        for change in ("unit", "version", "phone"):
            with self.subTest(change=change):
                self.write("calls", "")
                if change == "unit":
                    unit = self.root / "usr/local/lib/systemd/system/afk-bt.service"
                    unit.write_text(unit.read_text() + "# Previous unit\n")
                if change == "version":
                    (self.root / "usr/local/share/afk-bt/version").write_text("0.3.0\n")
                if change == "phone":
                    self.write("pings", "ok\n")
                    args = ("--mac", "02:00:00:00:00:02")
                    expected = "restart"
                else:
                    args = ()
                    expected = "try-restart"
                result = self.setup_command("--no-shortcut", *args)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(f"systemctl {expected} afk-bt.service\n", self.read("calls"))
        self.assertIn("BT_MAC=02:00:00:00:00:02\n", self.read("root/etc/default/afk-bt"))

    def test_changing_the_phone_keeps_the_other_settings(self):
        self.put("root/etc/default/afk-bt", "# note\nBT_MAC=old\nFAILURES=5\n")
        self.assertEqual(self.setup_command("--mac", MAC).returncode, 0)
        self.assertEqual(
            self.read("root/etc/default/afk-bt"), f"# note\nBT_MAC={MAC}\nFAILURES=5\n"
        )

    def test_changing_the_phone_replaces_both_plain_and_exported_assignments(self):
        self.put(
            "root/etc/default/afk-bt",
            'BT_MAC=02:00:00:00:00:02\nFAILURES=5\n  export BT_MAC="02:00:00:00:00:03"\n',
        )
        result = self.setup_command("--mac", MAC)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            self.read("root/etc/default/afk-bt"), f"BT_MAC={MAC}\nFAILURES=5\n  export BT_MAC={MAC}\n"
        )

    def test_changing_the_phone_keeps_the_rest_of_the_line(self):
        for before, after in {
            "export BT_MAC=old LOCK_ON_BLUETOOTH_FAILURE=yes": f"export BT_MAC={MAC} LOCK_ON_BLUETOOTH_FAILURE=yes",
            'BT_MAC="old"; FAILURES=5': f"BT_MAC={MAC}; FAILURES=5",
            "BT_MAC=old  # my phone": f"BT_MAC={MAC}  # my phone",
            "BT_MAC=": f"BT_MAC={MAC}",
        }.items():
            with self.subTest(before):
                self.write("pings", "ok\n")
                self.put("root/etc/default/afk-bt", before + "\n")
                result = self.setup_command("--mac", MAC)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.read("root/etc/default/afk-bt"), after + "\n")

    def test_changing_the_phone_after_a_file_without_a_newline(self):
        self.put("root/etc/default/afk-bt", "FAILURES=4")
        result = self.setup_command("--mac", MAC)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.read("root/etc/default/afk-bt"), f"FAILURES=4\nBT_MAC={MAC}\n")
        self.assertIn("systemctl restart afk-bt.service", self.read("calls"))

    def test_phone_change_rejects_candidates_that_do_not_set_the_chosen_address(self):
        config = "root/etc/default/afk-bt"
        other = "02:00:00:00:00:02"
        for original in (
            f"BT_MAC={other}\nFAILURES=4 BT_MAC={other}\n",
            f"BT_MAC=$(printf '%s' {other})\n",
            f"BT_MAC={other}\nexit 0\n",
            f"BT_MAC={other}\nprintf -v BT_MAC '%s\\n' \"$BT_MAC\"\n",
        ):
            with self.subTest(original=original):
                self.write("pings", "ok\n")
                self.put(config, original)
                result = self.setup_command("--mac", MAC)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("Edit /etc/default/afk-bt by hand.", result.stderr)
                self.assertEqual(self.read(config), original)
                self.assertEqual({path.name for path in (self.fake / config).parent.iterdir()}, {"afk-bt"})
                self.assertNotIn("systemctl", self.read("calls"))

    def test_phone_change_compares_the_address_without_case(self):
        config = "root/etc/default/afk-bt"
        self.put(config, "declare -u BT_MAC\nBT_MAC=02:00:00:00:00:02\n")
        result = self.setup_command("--mac", "aa:bb:cc:dd:ee:ff")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("BT_MAC=aa:bb:cc:dd:ee:ff", self.read(config))

    def test_phone_change_validates_with_clean_bash_and_replaces_the_file_atomically(self):
        config = "root/etc/default/afk-bt"
        content = '[[ ! -v INHERITED_TEST_VALUE ]] || return 0\ndeclare FAILURES=${FAILURES:-4}\n'
        self.put(config, content)
        path = self.fake / config
        path.chmod(0o640)
        self.env["INHERITED_TEST_VALUE"] = "yes"
        with path.open() as original:
            before = os.fstat(original.fileno())
            result = self.setup_command("--mac", MAC)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(original.read(), content)
        after = path.stat()
        self.assertNotEqual(before.st_ino, after.st_ino)
        self.assertEqual((after.st_mode, after.st_uid, after.st_gid),
                         (before.st_mode, before.st_uid, before.st_gid))
        self.assertEqual(path.read_text(), content + f"BT_MAC={MAC}\n")

    def test_shortcut_is_added_to_the_existing_ones(self):
        self.write("keybindings", "['/other/']\n")
        self.setup_command("--mac", MAC)
        self.assertIn(f"custom-keybindings ['/other/', '{SHORTCUT}']", self.read("calls"))

    def test_package_replaces_a_local_install(self):
        afk = self.install_package()
        packaged = self.files()
        self.write_settings("INTERVAL=7\n")
        self.put("root/etc/default/afk-bt", f"BT_MAC={MAC}\nFAILURES=4\n")
        for name in LOCAL_FILES:
            self.put(f"root/{name}")
        result = self.run_script(afk, "setup")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.files(), packaged | {"etc/default/afk-bt", "etc/afk-bt/settings"})
        self.assertEqual(self.settings.read_text(), "INTERVAL=7\n")
        self.assertIn("FAILURES=4", self.read("root/etc/default/afk-bt"))
        calls = self.read("calls")
        self.assertLess(
            calls.index("systemctl disable afk-bt"), calls.index("systemctl enable afk-bt")
        )
        self.assertIn("command /usr/bin/afk toggle", calls)

    def test_the_local_copy_can_change_the_phone_and_remove_itself(self):
        self.write("pings", "ok\nok\n")
        self.setup_command("--mac", "02:00:00:00:00:02")
        afk = self.root / "usr/local/bin/afk"
        result = self.run_script(afk, "setup", "--mac", MAC)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"\nBT_MAC={MAC}\n", self.read("root/etc/default/afk-bt"))
        self.assertEqual(self.files(), LOCAL_FILES | {"etc/default/afk-bt"})
        self.assertEqual(self.run_script(afk, "setup", "--remove", "--purge").returncode, 0)
        self.assertEqual(self.files(), set())

    def test_local_install_refuses_to_shadow_the_package(self):
        self.install_package()
        before = self.files()
        result = self.setup_command("--mac", MAC)
        self.assertIn("Debian package is installed", result.stderr)
        self.assertEqual(self.files(), before)

    def test_remove_keeps_the_configuration_unless_purged(self):
        self.setup_command("--mac", MAC)
        self.write_settings("FAILURES=5\n")
        for before, after in {
            f"['{SHORTCUT}']": "[]",
            f"['/other/', '{SHORTCUT}']": "['/other/']",
            f"['{SHORTCUT}', '/other/']": "['/other/']",
        }.items():
            with self.subTest(before):
                self.write("calls", "")
                self.write("keybindings", before + "\n")
                result = self.setup_command("--remove")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(f"custom-keybindings {after}\n", self.read("calls"))
                self.assertEqual(self.files(), {"etc/default/afk-bt", "etc/afk-bt/settings"})
        self.setup_command("--remove", "--purge")
        self.assertEqual(self.files(), set())
        self.assertFalse(self.settings.parent.exists())

    def test_refused_removal_keeps_notifier_and_shortcut(self):
        self.assertEqual(self.setup_command("--mac", MAC).returncode, 0)
        before = self.files()
        self.write("keybindings", f"['{SHORTCUT}']\n")
        self.write("calls", "")
        self.add_command("sudo", 'echo "Permission refused" >&2\nexit 1')
        result = self.setup_command("--remove")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Permission refused", result.stderr)
        self.assertEqual(self.files(), before)
        self.assertNotRegex(self.read("calls"), "systemctl|gsettings")

    def test_removal_stops_the_notifier_after_deleting_its_unit_file(self):
        self.assertEqual(self.setup_command("--mac", MAC).returncode, 0)
        self.write("notifier_running", "")
        self.add_command(
            "systemctl", 'unit=$AFK_ROOT/usr/local/lib/systemd/user/afk-bt-notify.service\n'
            'case "$*" in\n'
            '  "--user disable --now afk-bt-notify.service") [[ -e $unit ]] || exit 1 ;;&\n'
            '  "--user stop afk-bt-notify.service"|"--user disable --now afk-bt-notify.service")\n'
            '    rm "$FAKE/notifier_running" ;;\nesac',
        )
        result = self.setup_command("--remove")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.fake / "notifier_running").exists())
        self.assertEqual(self.files(), {"etc/default/afk-bt"})

    def test_checkout_cannot_remove_or_purge_the_package(self):
        self.install_package()
        settings = f"BT_MAC={MAC}\n"
        self.put("root/etc/default/afk-bt", settings)
        for local_copy in (False, True):
            if local_copy:
                self.put("root/usr/local/lib/systemd/system/afk-bt.service")
            before = self.files()
            for args in (("--remove",), ("--remove", "--purge")):
                with self.subTest(args=args, local_copy=local_copy):
                    result = self.setup_command(*args)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("Debian package is installed", result.stderr)
                    self.assertEqual(self.files(), before)
                    self.assertEqual(self.read("root/etc/default/afk-bt"), settings)
        self.assertNotRegex(self.read("calls"), "systemctl|gsettings")

    def test_interrupted_update_installs_helper_before_dependent_scripts(self):
        self.put("root/etc/default/afk-bt", f"BT_MAC={MAC}\n")
        scripts = ["usr/local/sbin/afk-bt", "usr/local/bin/afk", "usr/local/share/afk-bt/setup"]
        previous = "#!/bin/bash\nexit 0\n"
        for name in scripts:
            self.put(f"root/{name}", previous)
        self.add_command(
            "install", '[[ "$*" != *"/share/afk-bt/bluetooth.sh"* ]] || exit 1\n'
            'exec /usr/bin/install "$@"',
        )
        result = self.setup_command()
        self.assertNotEqual(result.returncode, 0)
        for name in scripts:
            self.assertEqual(self.read(f"root/{name}"), previous)
        self.assertNotIn("systemctl", self.read("calls"))

    def test_interrupted_menu_install_leaves_the_previous_entry_point_usable(self):
        self.put("root/etc/default/afk-bt", f"BT_MAC={MAC}\n")
        prefix = self.root / "usr/local"
        previous = 'import sys\nfrom pathlib import Path\nsys.path.insert(0, str(Path(__file__).parent))\n' \
                   'from model import language\nprint(language)\n'
        self.put("root/usr/local/share/afk-bt/menu/__main__.py", previous)
        self.put("root/usr/local/share/afk-bt/menu/model.py", 'language = "Previous menu"\n')
        shutil.copytree(REPO / "bin", prefix / "bin")
        shutil.copy(REPO / "share/afk-bt/bluetooth.sh", prefix / "share/afk-bt")
        shutil.copy(REPO / SETTINGS_HELPER, prefix / "share/afk-bt")
        self.add_command("install", '[[ "$*" != *"/menu/screen.py"* ]] || kill -TERM "$PPID"\n'
                         '[[ "$*" != *"/menu/screen.py"* ]] || exit 1\nexec /usr/bin/install "$@"')
        afk = prefix / "bin/afk"
        self.assertEqual(self.run_script(afk, "language").stdout, "Previous menu\n")
        self.assertNotEqual(self.setup_command("--no-shortcut").returncode, 0)
        result = self.run_script(afk, "language")
        self.assertEqual((result.returncode, result.stdout), (0, "Previous menu\n"), result.stderr)
        result = self.run_script(afk, "config", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["INTERVAL"]["value"], 10)
        self.add_command("install", FAKES["install"])
        result = self.setup_command("--no-shortcut")
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.run_script(afk, "language")
        self.assertEqual((result.returncode, result.stdout), (0, "en\n"), result.stderr)
        self.assertFalse((prefix / "share/afk-bt/menu.new").exists())

    def test_invalid_options_change_nothing(self):
        for args in (["--mac", "nope"], ["--mac"], ["--purge"], ["--other"], ["--system-install", ""]):
            with self.subTest(args):
                self.assertNotEqual(self.setup_command(*args).returncode, 0)
        self.assertNotIn("sudo", self.read("calls"))


class MetadataTest(unittest.TestCase):
    def test_history_directory_is_optional_and_needs_no_capabilities(self):
        unit = (REPO / "systemd/afk-bt.service.in").read_text()
        self.assertIn("\nProtectSystem=strict\nReadWritePaths=-/var/lib/afk-bt\n", unit)
        self.assertEqual(re.findall(r"^CapabilityBoundingSet=(.*)$", unit, re.M), ["CAP_NET_RAW"])

    def test_unit_has_no_start_limit(self):
        unit = (REPO / "systemd/afk-bt.service.in").read_text()
        self.assertIn("\nStartLimitIntervalSec=0\n", unit.split("[Service]")[0])

    def test_versions_match(self):
        project = re.search(r'^version = "(.+)"', (REPO / "pyproject.toml").read_text(), re.M)
        debian = re.match(r"afk-bt \((.+)\)", (REPO / "debian/changelog").read_text())
        self.assertEqual(project[1], debian[1])
        self.assertEqual((REPO / "share/afk-bt/version").read_text(), project[1] + "\n")
        for readme in ("README.md", "README_es.md", "README_pt-BR.md", "README_de.md", "README_fr.md"):
            self.assertIn(f"afk-bt_{project[1]}_all.deb", (REPO / readme).read_text())

    def test_each_changelog_entry_is_dated_after_the_previous_one(self):
        changelog = (REPO / "debian/changelog").read_text()
        dates = [parsedate_to_datetime(date) for date in re.findall(r"^ -- .+?>  (.+)$", changelog, re.M)]
        self.assertTrue(dates)
        self.assertEqual(dates, sorted(set(dates), reverse=True))

    def test_readme_covers_removing_the_uv_tool_when_moving_to_the_package(self):
        update = (REPO / "docs/updating.md").read_text()
        self.assertIn("`uv tool uninstall afk-bt`", update)
        self.assertIn("`/usr/bin/afk setup`", update)

    def test_bluetooth_helper_is_sourced_and_has_no_shebang(self):
        helper = REPO / "share/afk-bt/bluetooth.sh"
        self.assertFalse(os.access(helper, os.X_OK))
        self.assertFalse(helper.read_text().startswith("#!"))
        self.assertEqual(helper.read_text().splitlines()[0], "# shellcheck shell=bash")


class PackageTest(ScriptTest):
    def setUp(self):
        super().setUp()
        self.env["DPKG_ROOT"] = str(self.root)
        (self.root / "run/systemd/system").mkdir(parents=True)
        self.install_mark = self.root / "run/afk-bt-installed"
        self.local_unit = self.root / "usr/local/lib/systemd/system/afk-bt.service"
        self.config = self.root / "etc/default/afk-bt"
        self.active = self.fake / "active"
        self.add_command("deb-systemd-invoke", '''
case "$*" in
  "stop afk-bt.service")
    rm -f "$FAKE/active" "$AFK_RUN_DIR/state" "$AFK_RUN_DIR/version" ;;
  "try-restart afk-bt.service")
    [[ ! -e $FAKE/active ]] || rm -f "$AFK_RUN_DIR/state" "$AFK_RUN_DIR/version" ;;
  "start afk-bt.service"|"restart afk-bt.service")
    touch "$FAKE/active"
    rm -f "$FAKE/service-failed" ;;
esac
''')

    def test_postinst_uses_wheel_or_root_when_sudo_is_missing(self):
        for configured, expected, mode in (("wheel", "wheel", "2750"), ("none", "root", "00700")):
            with self.subTest(group=configured):
                directory = self.root / "var/lib/afk-bt"
                directory.rmdir()
                self.env["FAKE_ADMIN_GROUP"] = configured
                self.write("calls", "")
                result = self.run_script("/bin/sh", REPO / "debian/postinst", "configure")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(f"install -d -o root -g {expected} -m {mode} /var/lib/afk-bt", self.read("calls"))
                self.assertEqual(directory.stat().st_mode & 0o7777, int(mode, 8))

    def test_postrm_purges_configuration_and_history_only_on_purge(self):
        self.config.parent.mkdir(parents=True)
        self.config.write_text(f"BT_MAC={MAC}\n")
        self.write_settings("FAILURES=5\n")
        history = self.root / "var/lib/afk-bt/history"
        history.write_text("0 armed\n")
        for action in ("remove", "purge"):
            with self.subTest(action=action):
                result = self.run_host_maintainer_script("postrm", action)
                self.assertEqual(result.returncode, 0, result.stderr)
                for path in (self.config, self.settings.parent, history.parent):
                    self.assertEqual(path.exists(), action == "remove", path)

    def test_postinst_restarts_notifier_only_on_upgrade_and_tolerates_failure(self):
        self.add_command("deb-systemd-invoke", "exit 1")
        postinst = REPO / "debian/postinst"
        install = self.run_script("/bin/sh", postinst, "configure")
        self.assertEqual(install.returncode, 0, install.stderr)
        install_calls = ["getent group sudo", "install -d -o root -g sudo -m 2750 /var/lib/afk-bt"]
        self.assertEqual(self.read("calls").splitlines(), install_calls)
        self.write("calls", "")
        upgrade = self.run_script("/bin/sh", postinst, "configure", "0.1.0")
        self.assertEqual(upgrade.returncode, 0, upgrade.stderr)
        self.assertEqual(self.read("calls").splitlines(), install_calls + [
            "deb-systemd-invoke --user daemon-reload",
            "deb-systemd-invoke --user restart afk-bt-notify.service",
            "deb-systemd-invoke --user restart afk-bt-update.timer",
        ])
        self.assertIn("could not restart afk-bt-notify.service", upgrade.stderr)
        self.assertIn("could not restart afk-bt-update.timer", upgrade.stderr)

    def run_host_maintainer_script(self, name, *args):
        # Run host-only branches with their fixed paths redirected into the fixture.
        script = (REPO / "debian" / name).read_text()
        if name == "prerm":
            # The generated removal stop from dh_installsystemd.
            script = script.replace("#DEBHELPER#", """
if [ -z "${DPKG_ROOT:-}" ] && [ "$1" = remove ] && [ -d /run/systemd/system ]; then
    deb-systemd-invoke stop afk-bt.service >/dev/null || true
fi
""")
        if name == "postrm":
            script = script.replace("#DEBHELPER#", """
if [ "$1" = purge ]; then
    deb-systemd-helper purge afk-bt.service >/dev/null || true
fi
""")
            self.add_command("deb-systemd-helper", 'rm -f "$AFK_ROOT/etc/systemd/system/multi-user.target.wants/afk-bt.service"')
        script = re.sub(r"/(?:run/|etc/|usr/(?:local/)?lib/|var/lib/)", lambda m: str(self.root) + m[0], script)
        self.write(name, script)
        self.env["DPKG_ROOT"] = ""
        return self.run_script("/bin/sh", self.fake / name, *args)

    def test_package_upgrade_clears_a_stale_install_mark_and_keeps_the_service_off(self):
        self.config.parent.mkdir(parents=True)
        self.config.write_text(f"BT_MAC={MAC}\n")
        self.install_mark.touch()
        result = self.run_host_maintainer_script("preinst", "upgrade", "0.4.0")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.install_mark.exists())
        result = self.run_host_maintainer_script("postinst", "configure", "0.4.0")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.active.exists())
        self.assertNotRegex(self.read("calls"), r"deb-systemd-invoke (start|restart|try-restart) afk-bt.service")

    def test_aborting_package_installation_clears_the_install_mark(self):
        result = self.run_host_maintainer_script("preinst", "install")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.install_mark.is_file())
        result = self.run_host_maintainer_script("postrm", "abort-install")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.install_mark.exists())

    def test_new_package_starts_only_with_a_saved_configuration(self):
        self.config.parent.mkdir(parents=True)
        for saved in (False, True):
            with self.subTest(saved=saved):
                self.active.unlink(missing_ok=True)
                if saved:
                    self.config.write_text(f"BT_MAC={MAC}\n")
                result = self.run_host_maintainer_script("preinst", "install")
                self.assertEqual(result.returncode, 0, result.stderr)
                result = self.run_host_maintainer_script("postinst", "configure")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.active.exists(), saved)
                self.assertFalse(self.install_mark.exists())

    def test_postinst_reports_failed_restarts_on_stderr(self):
        self.add_command("deb-systemd-invoke", "exit 1")
        self.add_command("dpkg", "exit 0")
        for state, action in (("active", "try-restart"), ("service-failed", "restart")):
            with self.subTest(action=action):
                self.write(state, "")
                self.write("calls", "")
                result = self.run_host_maintainer_script("postinst", "configure", "0.2.0")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(f"deb-systemd-invoke {action} afk-bt.service\n", self.read("calls"))
                self.assertIn("could not restart afk-bt.service", result.stderr)
                (self.fake / state).unlink()

    def test_package_upgrade_restarts_a_running_service_even_with_the_same_unit(self):
        unit = self.root / "usr/lib/systemd/system/afk-bt.service"
        unit.parent.mkdir(parents=True)
        unit.write_text("[Service]\nExecStart=/usr/sbin/afk-bt\n")
        self.add_command("dpkg", '[[ $3 != lt ]]')
        (self.root / "run/afk-bt").mkdir()
        self.active.touch()
        self.write("run/state", "present 4 5\n")
        self.write("run/version", "0.4.0\n")
        result = self.run_host_maintainer_script("preinst", "upgrade", "0.4.0")
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.run_host_maintainer_script("postinst", "configure", "0.4.0")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("deb-systemd-invoke try-restart afk-bt.service\n", self.read("calls"))
        self.assertTrue(self.active.is_file())
        self.assertFalse((self.fake / "run/version").exists())
        self.assertFalse((self.fake / "run/state").exists())

    def test_failed_package_upgrade_restart_is_retried_on_reinstall(self):
        self.active.touch()
        self.add_command("dpkg", '[[ $3 != lt ]]')
        self.add_command("deb-systemd-invoke", '[[ $* != "try-restart afk-bt.service" ]]')
        unit = self.root / "usr/lib/systemd/system/afk-bt.service"
        unit.parent.mkdir(parents=True)
        unit.write_text("[Service]\nExecStart=/usr/sbin/afk-bt\n")
        (self.root / "run/afk-bt").mkdir()
        for attempt in ("changed unit", "reinstall"):
            with self.subTest(attempt=attempt):
                self.write("calls", "")
                result = self.run_host_maintainer_script("preinst", "upgrade", "0.4.0")
                self.assertEqual(result.returncode, 0, result.stderr)
                if attempt == "changed unit":
                    unit.write_text(unit.read_text() + "Restart=always\n")
                result = self.run_host_maintainer_script("postinst", "configure", "0.4.0")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.read("calls").count("deb-systemd-invoke try-restart afk-bt.service\n"), 1)
                self.assertIn("could not restart afk-bt.service", result.stderr)

    def test_package_removal_stops_only_the_packaged_service(self):
        for local, running in ((False, True), (True, True), (True, False)):
            with self.subTest(local=local, running=running):
                self.write("calls", "")
                if local:
                    self.local_unit.parent.mkdir(parents=True, exist_ok=True)
                    self.local_unit.touch()
                if running:
                    self.active.touch()
                    self.write("run/state", "present 4 5\n")
                else:
                    self.active.unlink(missing_ok=True)
                    (self.fake / "run/state").unlink(missing_ok=True)
                    (self.root / "run/afk-bt-local").touch()
                for script in ("prerm", "postrm"):
                    result = self.run_host_maintainer_script(script, "remove")
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(self.active.exists(), local and running)
                    self.assertEqual((self.fake / "run/state").exists(), local and running)
                calls = self.read("calls")
                if local:
                    self.assertEqual(calls, "")
                else:
                    self.assertEqual(calls, "deb-systemd-invoke stop afk-bt.service\n")
        self.assertTrue(self.local_unit.is_file())

    def test_package_purge_keeps_the_local_unit_enabled_and_shared_data(self):
        self.local_unit.parent.mkdir(parents=True)
        self.local_unit.touch()
        link = self.root / "etc/systemd/system/multi-user.target.wants/afk-bt.service"
        link.parent.mkdir(parents=True)
        link.symlink_to(self.local_unit)
        self.config.parent.mkdir(parents=True)
        self.config.write_text(f"BT_MAC={MAC}\n")
        self.write_settings("FAILURES=5\n")
        history = self.root / "var/lib/afk-bt/history"
        history.write_text("0 armed\n")
        self.active.touch()
        result = self.run_host_maintainer_script("postrm", "purge")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Keeping", result.stdout)
        self.assertTrue(self.active.is_file())
        self.assertEqual(link.readlink(), self.local_unit)
        self.assertEqual(self.config.read_text(), f"BT_MAC={MAC}\n")
        self.assertEqual(self.settings.read_text(), "FAILURES=5\n")
        self.assertEqual(history.read_text(), "0 armed\n")


if __name__ == "__main__":
    unittest.main()
