"""Exercise service startup and version publication in installed Bash processes."""

import os
import shutil
from contextlib import contextmanager

from test_afk_bt import MAC, REPO
from test_history import HistoryTest


class ServiceUpdateTest(HistoryTest):
    def setUp(self):
        super().setUp()
        prefix = self.fake / "installed"
        self.service = prefix / "sbin/afk-bt"
        self.installed_version = prefix / "share/afk-bt/version"
        self.service.parent.mkdir(parents=True)
        shutil.copy(REPO / "sbin/afk-bt", self.service)
        shutil.copytree(REPO / "share", prefix / "share")
        self.write("pauses", "")
        self.write("conf", f"BT_MAC={MAC}\nFAILURES=5\n")
        self.add_command("sleep", '''
cat "$AFK_RUN_DIR/state" >> "$FAKE/pauses"
read -r -t 45 release <> "$FAKE/next-ping"
''')

    @contextmanager
    def service_process(self):
        gate = self.fake / "next-ping"
        os.mkfifo(gate)
        try:
            with os.fdopen(os.open(gate, os.O_RDWR | os.O_NONBLOCK), "wb", buffering=0) as gate_file:
                with self.process(self.service) as service:
                    yield service, lambda: gate_file.write(b"next\n")
        finally:
            gate.unlink()

    def pause(self, cycle, expected):
        self.wait_for(lambda: self.read("pauses").count("\n") >= cycle)
        self.assertEqual(self.read("pauses").splitlines()[cycle - 1], expected)

    def test_running_version_is_published_atomically_after_waiting(self):
        self.installed_version.write_text("0.4.0\n")
        self.write("pings", "ok\nok\nno\nok\n")
        self.add_command("mv", '''
if [[ ${*: -1} == "$AFK_RUN_DIR/version" ]]; then
  printf '%s -> %s\n' "$(<"$AFK_RUN_DIR/state")" "$(<"${@: -2:1}")" >> "$FAKE/version-before-rename"
fi
exec /usr/bin/mv "$@"
''')
        with self.service_process() as (service, advance):
            self.pause(1, "present 0 5")
            self.assertEqual(self.read("run/version"), "0.4.0\n")
            self.installed_version.write_text("0.5.0\n")
            # An obsolete request left by a previous installer has no effect.
            self.write("run/update", "")
            advance()
            self.pause(2, "present 0 5")
            self.assertEqual(self.read("run/version"), "0.4.0\n")
            service.terminate()
            self.assertEqual(service.wait(timeout=20), 0)

        # systemd removes the runtime directory when the old process stops.
        shutil.rmtree(self.fake / "run")
        (self.fake / "run").mkdir()
        with self.service_process() as (service, advance):
            self.pause(3, "waiting 0 5")
            self.assertEqual(self.read("run/version"), "0.5.0\n")
            advance()
            self.pause(4, "present 0 5")
            self.assertEqual(self.read("run/version"), "0.5.0\n")
            service.terminate()
            self.assertEqual(service.wait(timeout=20), 0)

        self.assertEqual(self.read("version-before-rename").splitlines(), [
            "waiting 0 5 -> 0.4.0", "waiting 0 5 -> 0.5.0",
        ])

    def test_first_ping_precedes_history_maintenance_on_both_starts(self):
        self.history.write_text("0 armed\n")
        self.write("pings", "ok\nok\n")
        self.write("history-stat-states", "")
        self.add_command("stat", '''
if [[ ${*: -1} == "$AFK_ROOT/var/lib/afk-bt/history" ]]; then
  printf '%s\n' "$(<"$AFK_RUN_DIR/state")" >> "$FAKE/history-stat-states"
fi
exec /usr/bin/stat "$@"
''')
        for cycle in (1, 2):
            with self.service_process() as (service, _):
                self.pause(cycle, "present 0 5")
                self.wait_for(lambda: self.read("history-stat-states").count("\n") >= cycle)
                self.wait_for(lambda: self.history.read_text().count(" armed\n") >= cycle
                              and "0 armed" not in self.history.read_text().splitlines())
                service.terminate()
                self.assertEqual(service.wait(timeout=20), 0)
            shutil.rmtree(self.fake / "run")
            (self.fake / "run").mkdir()

        self.assertEqual(self.read("history-stat-states").splitlines(), ["present 0 5", "present 0 5"])
        self.assertEqual([line.split(" ", 1)[1] for line in self.history.read_text().splitlines()],
                         ["armed", "armed"])
