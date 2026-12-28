"""Test menu decisions and run its actual entry point on a pseudo-terminal."""

import errno
import fcntl
import importlib.util
import json
import os
import pty
import re
import select
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import termios
import time
import unittest
import unicodedata
from contextlib import contextmanager, suppress
from functools import partial
from itertools import product
from pathlib import Path
from unittest import mock

import test_afk_bt as scripts
from test_history import NOW, absence

REPO = scripts.REPO
SHARE = REPO / "share/afk-bt"
MAC = scripts.MAC
OTHER_PHONE = "02:00:00:00:00:02"
sys.path[:0] = [str(SHARE / "menu"), str(SHARE)]
try:
    import locales
    import model
    import state
    import view
finally:
    del sys.path[:2]

LANGUAGES = locales.load_languages()
ENGLISH = partial(locales.translate, LANGUAGES, "en")
ESC = b"\x1b"
DOWN = ESC + b"[B"
UP = ESC + b"[A"
ENTER = b"\r"
CTRL_C = b"\x03"
ALT_IN = ESC + b"[?1049h"
ALT_OUT = ESC + b"[?1049l"
ANSI = re.compile(rb"\x1b\[[0-?]*[ -/]*[@-~]")
HAS_PROMPT_TOOLKIT = importlib.util.find_spec("prompt_toolkit") is not None


def take_terminal():
    fcntl.ioctl(0, termios.TIOCSCTTY, 0)


def tty_text(data):
    return ANSI.sub(b"", data).decode("utf-8", errors="replace")


class Terminal:
    def __init__(self, command, env, columns=80):
        self.master, self.slave = pty.openpty()
        self.process = None
        try:
            fcntl.ioctl(self.slave, termios.TIOCSWINSZ, struct.pack("HHHH", 24, columns, 0, 0))
            self.mode = termios.tcgetattr(self.slave)
            self.process = subprocess.Popen(
                command, stdin=self.slave, stdout=self.slave, stderr=self.slave,
                env=env, start_new_session=True, preexec_fn=take_terminal,
            )
        except BaseException:
            self.close()
            raise
        self.data = b""
        self.position = 0

    def close(self):
        if self.process is not None:
            with suppress(ProcessLookupError):
                os.killpg(self.process.pid, signal.SIGKILL)
            self.process.wait(timeout=20)
        if self.master is not None:
            os.close(self.master)
        os.close(self.slave)

    def settle(self):
        """Wait until the menu has nothing left to do: it discards the keys typed before a new question was drawn."""
        deadline = time.monotonic() + 5
        idle = 0
        while idle < 5 and time.monotonic() < deadline:
            try:
                state = Path(f"/proc/{self.process.pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
            except (OSError, IndexError):
                return
            idle = idle + 1 if state == "S" else 0
            time.sleep(0.01)

    def send(self, keys):
        self.settle()
        self.position = len(self.data)
        os.write(self.master, keys)

    def read(self, wait):
        if select.select([self.master], [], [], wait)[0]:
            try:
                self.data += os.read(self.master, 65536)
            except OSError as error:
                if error.errno != errno.EIO:
                    raise

    def expect(self, visible, *, raw=False):
        target = visible if raw else visible.encode("utf-8")
        deadline = time.monotonic() + 25
        while True:
            pending = self.data[self.position:]
            if target in (pending if raw else ANSI.sub(b"", pending)):
                return pending
            if self.process.poll() is not None:
                self.read(0)
                pending = self.data[self.position:]
                if target in (pending if raw else ANSI.sub(b"", pending)):
                    return pending
                raise AssertionError(f"Expected {visible!r}, got {tty_text(self.data)!r}")
            if time.monotonic() >= deadline:
                raise AssertionError(f"Expected {visible!r}, got {tty_text(self.data)!r}")
            self.read(min(0.2, deadline - time.monotonic()))

    def finish(self):
        deadline = time.monotonic() + 25
        while self.process.poll() is None:
            if time.monotonic() >= deadline:
                raise AssertionError(f"Terminal command did not exit: {tty_text(self.data)!r}")
            self.read(0.1)
        while select.select([self.master], [], [], 0)[0]:
            self.read(0)
        return self.process.returncode


@contextmanager
def fifo(path):
    os.mkfifo(path)
    with os.fdopen(os.open(path, os.O_RDWR | os.O_NONBLOCK), "r+b", buffering=0) as connection:
        yield connection


def tty_env(env):
    return env | {"LC_ALL": "C.UTF-8", "TERM": "xterm-256color", "COLORTERM": "truecolor",
                  "AFK_PYTHON": sys.executable}


@contextmanager
def terminal(command, env, columns=80):
    session = Terminal(command, tty_env(env) | env, columns)
    try:
        yield session
    finally:
        session.close()


class LocaleTest(unittest.TestCase):
    def test_finds_new_language_and_falls_back_for_missing_texts(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            shutil.copy(SHARE / "locales/en.json", path)
            (path / "pt.json").write_text('{"language":"Test language","texts":{"menu.exit":"Leave"}}')
            languages = locales.load_languages(path)
            self.assertEqual(languages["pt"]["language"], "Test language")
            self.assertEqual(locales.translate(languages, "pt", "menu.exit"), "Leave")
            self.assertEqual(locales.translate(languages, "pt", "menu.settings"), "Settings")

    def test_skips_damaged_locale_files(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            shutil.copy(SHARE / "locales/en.json", path)
            for code, content in {
                "pt": "[", "de": "null", "it": '{"language":"Test","texts":{"menu.exit":3}}',
                "fr": '{"language":"Test","texts":[]}', "fi": '{"texts":{}}',
                "nl": '{"language":"\u0000","texts":{}}',
            }.items():
                (path / f"{code}.json").write_text(content)
            self.assertEqual(set(locales.load_languages(path)), {"en"})

    def test_placeholder_substitution_cannot_expand_attributes_or_interpret_controls(self):
        languages = LANGUAGES | {"xx": {"language": "Test", "texts": {
            "effect.limit": "Failures: {count} {count.__class__} {secret}\x1b[31m\x07",
        }}}
        result = locales.translate(languages, "xx", "effect.limit", count=5, secret="Hidden")
        self.assertIn("5 {count.__class__} {secret}", result)
        self.assertNotIn("Hidden", result)
        self.assertNotRegex(result, r"[\x00-\x1f]")
        self.assertEqual(locales.translate(languages, "xx", "effect.limit", count="{secret}"),
                         "Failures: {secret} {count.__class__} {secret}[31m")

    def test_english_must_have_every_text(self):
        with tempfile.TemporaryDirectory() as directory:
            english = json.loads((SHARE / "locales/en.json").read_text())
            english["texts"]["menu.off"] = ""
            (Path(directory) / "en.json").write_text(json.dumps(english))
            with self.assertRaises(ValueError):
                locales.load_languages(Path(directory))

    def test_invisible_texts_fall_back_and_invisible_names_are_omitted(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            shutil.copy(SHARE / "locales/en.json", path)
            (path / "pt.json").write_text(json.dumps({
                "language": "Test language", "texts": {
                    "menu.off": "\u200b", "menu.on": "\u0301", "menu.exit": " \t",
                    "menu.activity": "History", "menu.settings": "\u2800",
                },
            }))
            (path / "xx.json").write_text(json.dumps({"language": "\u0301", "texts": {}}))
            languages = locales.load_languages(path)
            self.assertEqual(set(languages), {"en", "pt"})
            self.assertEqual(locales.translate(languages, "pt", "menu.activity"), "History")
            for key in ("menu.off", "menu.on", "menu.exit", "menu.settings"):
                self.assertEqual(locales.translate(languages, "pt", key), ENGLISH(key))

    def test_user_texts_override_installed_texts_and_fall_back_per_key(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            (path / "pt.json").write_text('{"language":"New language","texts":{"menu.exit":"Leave"}}')
            (path / "es.json").write_text('{"texts":{"menu.off":"Stop the lock","menu.on":" "}}')
            (path / "en.json").write_text('{"texts":{"menu.phone":"Select a phone"}}')
            languages = locales.load_languages(user_directory=path)
            self.assertEqual(languages["pt"]["language"], "New language")
            self.assertEqual(locales.translate(languages, "pt", "menu.exit"), "Leave")
            self.assertEqual(locales.translate(languages, "pt", "menu.phone"), "Select a phone")
            self.assertEqual(locales.translate(languages, "es", "menu.off"), "Stop the lock")
            self.assertEqual(locales.translate(languages, "es", "menu.on"),
                             locales.translate(LANGUAGES, "es", "menu.on"))

    def test_too_long_user_text_falls_back_and_is_reported(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "es.json"
            for size, shown in ((500, "x" * 500), (501, LANGUAGES["es"]["texts"]["menu.exit"])):
                path.write_text(json.dumps({"texts": {"menu.exit": "x" * size}}))
                problems = []
                languages = locales.load_languages(SHARE / "locales", Path(directory), problems)
                self.assertEqual(locales.translate(languages, "es", "menu.exit"), shown)
                self.assertEqual(problems, [] if size == 500 else [
                    f"{path}: 'menu.exit' has more than 500 characters"])

    def test_user_english_cannot_create_a_replacement_field(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            (path / "en.json").write_text(json.dumps({"texts": {
                "effect.limit": "Lock after {count} {secret} {count.__class__}\x1b[31m\u2028",
            }}))
            problems = []
            languages = locales.load_languages(user_directory=path, problems=problems)
            self.assertEqual(locales.translate(languages, "en", "effect.limit", count=5, secret="Hidden"),
                             "Lock after 5 {secret} {count.__class__}[31m")
            self.assertIn("placeholders differ for 'effect.limit'", problems[0])

    def test_large_and_special_locale_files_are_reported_without_reading_them(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "afk-bt/locales"
            path.mkdir(parents=True)
            os.mkfifo(path / "fifo.json")
            (path / "dir.json").mkdir()
            (path / "link.json").symlink_to(path / "fifo.json")
            with (path / "big.json").open("wb") as large:
                large.truncate(1024 * 1024)
            result = subprocess.run(
                [sys.executable, "-I", "-B", SHARE / "menu", "language"],
                env={"XDG_CONFIG_HOME": directory, "HOME": directory},
                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20,
            )
            self.assertEqual((result.returncode, result.stdout), (0, "en\n"))
            problems = result.stderr.splitlines()
            self.assertEqual(len(problems), 4)
            for name in ("fifo", "dir", "link"):
                self.assertIn(f"{path / (name + '.json')}: Expected a regular file", problems)
            self.assertRegex(" ".join(problems), r"big\.json: File exceeds [0-9]+ bytes")


# Representative values at the limits of the settings, and sample activity data.
WIDTH_FIELDS = {
    "count": "20", "limit": "20", "seconds": "86400", "interval": "120", "timeout": "30", "status": "255",
    "min": "0", "max": "86400 s", "reason": "No Bluetooth adapter.", "detail": "",
    "command": "afk log --no-pager -o json -n 200", "days": "365", "minutes": "59", "hours": "24",
    "at": "2026-12-26 06:10", "false": "999999", "index": "99", "time": "24 h 59 min", "value": "86400 s",
    "default": "300 s", "language": "Test language",
    "names": "INTERVAL, WARN_AFTER", "agent": "Claude Code", "agents": "Claude Code, Shared (.agents)", "path": "~/project", "added": "10", "removed": "10", "before": "0.4.0", "after": "0.5.0",
}
SETTINGS = {name: dict(value=default, default=default, type="integer", min=low, max=high)
            for name, (default, low, high) in scripts.NUMERIC_SETTINGS.items()}
SETTINGS.update({name: dict(value=value, default=value, type="boolean")
                 for name, value in scripts.BOOLEAN_SETTINGS.items()})
STATUS = dict(service="on", state="present", bluetooth="on", protected=True, failures=0,
              max_failures=5, lock_failed=False, lock_on_bluetooth_failure=None)


def skill_entry(status, *, present=True, foreign=False, tracked=False, committed=False, covered_by=()):
    return dict(state=status, present=present, foreign=foreign, tracked=tracked, committed=committed,
                covered_by=list(covered_by))


def example_menu(languages=LANGUAGES, code="en"):
    menu = state.Menu(languages, code, folder="/home/user/project", home="/home/user")
    menu.set_settings(SETTINGS)
    menu.set_status(STATUS, initial=True)
    menu.skills = {scope: {agent: skill_entry("absent", present=False) for agent in state.AGENTS}
                   for scope in state.SCOPES}
    menu.skills["user"] |= {"claude": skill_entry("current"), "agents": skill_entry("outdated")}
    menu.skills["folder"] |= {"agents": skill_entry("modified"), "kimi": skill_entry("modified", foreign=True),
                              "opencode": skill_entry("absent", present=False, covered_by=["claude", "agents"])}
    menu.update = dict(installed="0.4.0", latest="0.5.0", available=True)
    menu.events = [("2026-12-27 06:10:00", "failure",
                    dict(reason="no-answer", count="2", limit="5", seconds="5", detail="Host is down"))]
    menu.history = dict(status="ok", period=dict(since=NOW), failures=5, marks_unreadable=True,
                        locks=[dict(id=NOW, time=NOW, returned_after_seconds=14, marked=False, looks_false=True)],
                        comparison=[dict(failures=5, usual_seconds=75, locks=9, looks_false=5, unknown=0)])
    return menu


def check_contribution(code, locale):
    ref = LANGUAGES["en"]["texts"]
    texts = locale["texts"]

    def width(key, line, prefix=0):
        cells = model.cell_width(line) + prefix
        if cells > 80:
            raise ValueError(f"{code} {key}: width {cells} exceeds 80 columns")

    def rendered(key):
        value = texts.get(key, "")
        return locales.PLACEHOLDER.sub(lambda m: WIDTH_FIELDS[m[1]], value if locales.visible(value) else ref[key])

    for key, value in {"language": locale["language"], **texts}.items():
        if locales.clean(value) != value:
            raise ValueError(f"{code} {key}: control character")
        if key == "language":
            width(key, value, 5)
            continue
        if key not in ref:
            raise ValueError(f"{code} {key}: unknown text")
        if not locales.visible(value):
            continue
        if sorted(locales.PLACEHOLDER.findall(value)) != sorted(locales.PLACEHOLDER.findall(ref[key])):
            raise ValueError(f"{code} {key}: placeholders differ from English")
        width(key, rendered(key), 1)

    for _, names in state.SETTING_GROUPS:
        for name in names:
            key = "setting." + name
            column = max(33, model.cell_width(rendered(key)) + 2)
            width(key, model.pad(rendered(key), column) + "  86400 s     * " + rendered("settings.before"), 3)
    for key in ("settings.detection", "settings.notifications", "settings.history"):
        width(key, f" ── {rendered(key)} ")

    menu = example_menu(LANGUAGES | {code: locale}, code)
    draft = {name: item["max"] if item["type"] == "integer" else not item["value"]
             for name, item in menu.settings.items()}
    # Inspect the rows before wrapping to catch a contribution that changes the layout.
    for values in ({}, draft):
        menu.draft = values
        menu.marks = {("claude", "user"): "current", ("claude", "folder"): "absent"} if values else {}
        for page, tab, question in (
            ("main", "events", None), ("settings", "events", None), ("language", "events", None),
            ("skill", "events", None), ("skill", "events", "skill"), ("skill", "events", "unapplied"),
            ("skill", "events", "exclude"), ("main", "events", "update"),
            ("activity", "events", None), ("activity", "locks", None), ("activity", "compare", None),
            *(("settings", "events", name) for name in ("phone", "history", "discard", "typing")),
        ):
            menu.page, menu.tab, menu.question = page, tab, question
            menu.typing = None
            if question == "typing":
                menu.question = question = None
                menu.typing = "20"
            screen = view.View(menu, 80)
            draw = screen.question if question else partial(screen.main, 24) if page == "main" else getattr(screen, page)
            head, body, focus, info, keys = draw()
            if isinstance(body, range):
                body = [screen.lock_row(menu.items()[i], i == focus) if tab == "locks" else screen.list_row(i)
                        for i in body]
            for row in head + body:
                width(f"{page} row", "".join(part for _, part in row).rstrip())
            for line in info:
                width(f"{page} detail", line, 1)
            keys_row = screen.keys(keys)
            labels = {(key, label) for (style, key), (_, label) in zip(keys_row, keys_row[1:]) if style == "strong"}
            for key, verb, _, fields in keys:
                if (key, " " + screen.text("key." + verb, **fields)) not in labels:
                    raise ValueError(f"{code} key.{verb}: keys do not fit")
            rows, *_ = screen.layout(24)
            if len(rows) != 24:
                raise ValueError(f"{code} {page}: expected 24 rows, got {len(rows)}")


class TranslationContributionTest(unittest.TestCase):
    def test_all_contributed_files_are_valid_and_fit_eighty_columns(self):
        for path in sorted((SHARE / "locales").glob("*.json")):
            with self.subTest(language=path.stem):
                self.assertIsNotNone(locales.CODE.fullmatch(path.stem))
                try:
                    check_contribution(path.stem, locales.read_language(path))
                except (ValueError, OSError) as error:
                    self.fail(f"{path.name}: {error}")

    def test_bad_contributions_name_the_language_key_and_problem(self):
        for key, value, problem in (
            ("menu.typo", "Exit", "unknown text"),
            ("effect.limit", "Locks after failures.", "placeholders differ"),
            ("setting.FAILURES", "F" * 70, "width [0-9]+ exceeds 80"),
            ("menu.exit", "Exit\x1b", "control character"),
        ):
            with self.subTest(key=key):
                with self.assertRaisesRegex(ValueError, rf"pt {re.escape(key)}: {problem}"):
                    check_contribution("pt", {"language": "Test", "texts": {key: value}})

    def test_width_includes_the_drawn_settings_separator(self):
        with self.assertRaisesRegex(ValueError, r"pt settings.detection: width 81 exceeds 80"):
            check_contribution("pt", {"language": "Test", "texts": {"settings.detection": "D" * 76}})

    def test_draft_save_hint_cannot_push_other_keys_off_the_screen(self):
        with self.assertRaisesRegex(ValueError, r"pt key\..+: keys do not fit"):
            check_contribution("pt", {"language": "Test", "texts": {"key.save-count": "Save {count}" + " letters" * 6}})


class DecisionsTest(unittest.TestCase):
    def test_failed_service_has_a_warning_and_an_on_action_in_both_languages(self):
        data = model.status_value(0, '{"service":"failed","protected":false}')
        self.assertEqual(data["service"], "failed")
        for code in ("en", "es"):
            with self.subTest(code=code):
                text = partial(locales.translate, LANGUAGES, code)
                kind, title, reason, effect = model.status_text(data, {}, text)
                self.assertEqual(kind, "warning")
                self.assertEqual(title, text("state.unprotected"))
                self.assertEqual(reason, LANGUAGES[code]["texts"]["reason.failed"])
                self.assertIn("afk log", effect)
                self.assertEqual(model.main_actions("failed")[0], "on")

    def test_state_and_power_actions_for_every_service_state_and_bluetooth_combination(self):
        for service, state, bluetooth, locked in product(
            ("on", "off", "unknown", "unconfigured"),
            (None, "present", "waiting", "absent", "paused", "unseen", "unavailable"),
            (None, "on", "off", "no-adapter", "no-service"),
            (True, False),
        ):
            protected = service == "on" and state == "present" and bluetooth == "on" and not locked
            data = dict(service=service, state=state, bluetooth=bluetooth, protected=protected,
                        failures=2, max_failures=5, lock_failed=locked,
                        lock_on_bluetooth_failure=None)
            with self.subTest(service=service, state=state, bluetooth=bluetooth, locked=locked):
                _, title, reason, effect = model.status_text(data, {}, ENGLISH)
                if service != "on":
                    expected = ENGLISH(f"state.{service}")
                elif state is None:
                    expected = "NOT PROTECTED"
                elif protected:
                    expected = "PROTECTED"
                elif bluetooth == "off":
                    expected = "PAUSED"
                elif bluetooth in ("no-adapter", "no-service"):
                    expected = "NOT PROTECTED"
                elif state == "paused":
                    expected = "PAUSED"
                elif locked or state in ("present", "unseen", "unavailable"):
                    expected = "NOT PROTECTED"
                else:
                    expected = "WAITING"
                self.assertEqual(title, expected)
                self.assertTrue(reason)
                if service == "on" and state is None:
                    self.assertEqual(reason, ENGLISH("reason.no-state"))
                    self.assertEqual(effect, "")
                else:
                    self.assertTrue(effect)
                actions = model.main_actions(service)
                self.assertEqual(actions[0], {"on": "off", "off": "on", "unknown": "retry",
                                              "unconfigured": "choose"}[service])
                self.assertEqual(actions[-4:], ("language", "skill", "update", "exit"))
                self.assertEqual("settings" in actions, service != "unconfigured")
                self.assertEqual(actions[1], "activity")

    def test_status_explains_failures_policy_and_waiting(self):
        data = dict(service="on", state="present", bluetooth="on", protected=True,
                    failures=0, max_failures=5, lock_failed=False,
                    lock_on_bluetooth_failure=False)
        settings = {name: {"value": value} for name, value in
                    {"FAILURES": 5, "INTERVAL": 10, "TIMEOUT": 3}.items()}
        self.assertEqual(model.status_text(data, settings, ENGLISH)[2:],
                         ("The phone answers.", "Locks after 5 failures, in about 75 s."))
        data["failures"] = 2
        self.assertIn("2/5", model.status_text(data, settings, ENGLISH)[2])
        data.update(protected=False, bluetooth="no-adapter")
        for policy, consequence in (
            (False, "Bluetooth failures do not count toward a lock."),
            (True, "These failures count toward a lock."),
            (None, "Could not read what happens after a Bluetooth failure."),
        ):
            data["lock_on_bluetooth_failure"] = policy
            _, _, reason, effect = model.status_text(data, settings, ENGLISH)
            self.assertEqual(reason, "No Bluetooth adapter. Failed checks: 2/5.")
            self.assertEqual(effect, consequence)
        data.update(bluetooth="on", state="absent")
        self.assertEqual(model.status_text(data, settings, ENGLISH)[2:],
                         ("The sessions already locked.", "It will lock again only after the phone returns."))
        data.update(state="unseen")
        self.assertIn("never answered", model.status_text(data, settings, ENGLISH)[2])
        data.update(state="present", lock_failed=True)
        self.assertIn("Could not lock", model.status_text(data, settings, ENGLISH)[2])

    def test_settings_rows_use_types_nulls_and_unknown_names(self):
        data = {
            "FAILURES": {"value": 5}, "INTERVAL": {"value": 10}, "TIMEOUT": {"value": 3},
            "WARN_AFTER": {"value": None}, "NOTIFY_SWITCH": {"value": False},
            "NEW_SETTING": {"value": 7},
        }
        self.assertEqual(model.usual_time(data), 75)
        self.assertEqual([(name, model.setting_label(name, ENGLISH), model.setting_value(name, item["value"], ENGLISH))
                          for name, item in data.items()], [
            ("FAILURES", "Failures before locking", "5"), ("INTERVAL", "Seconds between pings", "10 s"),
            ("TIMEOUT", "Wait for each answer", "3 s"),
            ("WARN_AFTER", "Warn if the phone is not seen", "Unavailable"),
            ("NOTIFY_SWITCH", "When turning on or off", "No"), ("NEW_SETTING", "NEW_SETTING", "7"),
        ])
        data["TIMEOUT"]["value"] = None
        self.assertIsNone(model.usual_time(data))

    def test_numbers_obey_the_range_and_decimal_syntax_in_the_contract(self):
        setting = {"min": 2, "max": 20}
        for value in ("2", "20", "7"):
            self.assertTrue(model.valid_number(value, setting))
        for value in ("", "1", "21", "02", "+2", " 2", "2\n", chr(0xFF12), "9" * 5000):
            self.assertFalse(model.valid_number(value, setting))
        self.assertTrue(model.valid_number("0", {"min": 0, "max": 86400}))

    def test_cell_width_wraps_wide_cells_and_long_words(self):
        wide = chr(0x754C)
        self.assertEqual(model.cell_width(wide * 3 + "a"), 7)
        self.assertEqual(view.wrap_row([("muted", wide * 3 + "a")], 4, model.cell_width),
                         [[("muted", wide * 2)], [("muted", wide + "a")]])
        aligned = [("muted", "  5   75 s")]
        self.assertEqual(view.wrap_row(aligned, 10, model.cell_width), [aligned])


class FullScreenDecisionsTest(unittest.TestCase):
    def test_main_letters_open_the_same_options_in_both_cases_and_ignore_absent_actions(self):
        for case, service in product((str.lower, str.upper), ("on", "off", "unknown", "unconfigured")):
            with self.subTest(case=case, service=service):
                menu = example_menu()
                menu.set_status({"service": service}, initial=True)
                if service in ("on", "off"):
                    self.assertEqual(menu.press(case("B")), ("off" if service == "on" else "on",))
                else:
                    self.assertIsNone(menu.press("b"))
                    self.assertEqual(menu.selected(), "retry" if service == "unknown" else "choose")
                self.assertEqual(menu.press(case("E")), state.EVENTS)
                self.assertEqual(menu.press(case("H")), state.STATS)
                self.assertEqual(menu.press(case("C")), state.STATS)
                self.assertEqual(menu.tab, "compare")
                for key in "balsuq":
                    self.assertIsNone(menu.press(case(key)))
                    self.assertEqual(menu.page, "activity")
                menu.press("escape")
                self.assertEqual(menu.selected(), "activity")
                self.assertEqual(menu.press(case("A")), None if service == "unconfigured" else state.CONFIG)
                if service != "unconfigured":
                    menu.press("escape")
                    self.assertEqual(menu.selected(), "settings")
                self.assertIsNone(menu.press(case("L")))
                self.assertEqual(menu.page, "language")
                menu.press("escape")
                self.assertEqual(menu.selected(), "language")
                self.assertEqual(menu.press(case("S")), state.SKILL_STATUS)
                self.assertEqual(menu.page, "skill")
                menu.press("escape")
                self.assertEqual(menu.selected(), "skill")
                self.assertIsNone(menu.press(case("U")))
                self.assertEqual(menu.question, "update")
                menu.press("escape")
                menu.press(case("Q"))
                self.assertTrue(menu.done)

    def test_lists_wrap_on_arrows_and_stop_on_home_end_and_page_keys(self):
        for page, tab in (("main", "events"), ("settings", "events"), ("language", "events"),
                          ("activity", "events"), ("activity", "locks"), ("activity", "compare")):
            with self.subTest(page=page, tab=tab):
                menu = example_menu()
                stamp, kind, fields = menu.events[0]
                menu.events = [(stamp, kind, fields | {"detail": f"Event {index}"}) for index in range(3)]
                menu.history["locks"] = [menu.history["locks"][0] | {"id": NOW + index} for index in range(3)]
                menu.history["comparison"] = [menu.history["comparison"][0] | {"failures": index}
                                              for index in range(3)]
                menu.page, menu.tab = page, tab
                items = menu.items()
                menu.press("home")
                self.assertEqual(menu.selected(), items[0])
                menu.press("pageup", 1)
                self.assertEqual(menu.selected(), items[0])
                menu.press("up")
                self.assertEqual(menu.selected(), items[-1])
                menu.press("pagedown", 1)
                self.assertEqual(menu.selected(), items[-1])
                menu.press("down")
                self.assertEqual(menu.selected(), items[0])
                menu.press("pagedown", 1)
                self.assertEqual(menu.selected(), items[1])
                menu.press("end")
                self.assertEqual(menu.selected(), items[-1])
                if page == "activity":
                    self.assertEqual(menu.indices[tab], len(items) - 1)
                    menu.press("pageup", 1)
                    self.assertEqual(menu.indices[tab], len(items) - 2)

    def test_view_keys_stop_at_both_ends_and_do_not_change_unrelated_rows(self):
        menu = example_menu()
        menu.press("left")
        self.assertEqual(menu.tab, "events")
        menu.press("right")
        self.assertEqual(menu.press("enter"), state.STATS)
        self.assertEqual(menu.tab, "locks")
        menu.press("right")
        menu.press("right")
        self.assertEqual(menu.tab, "compare")
        menu.press("escape")
        menu.press("down")
        menu.press("left")
        self.assertEqual(menu.tab, "compare")
        menu.set_status({"service": "unconfigured"})
        self.assertEqual(menu.selected(), "activity")
        menu.press("home")
        self.assertIsNone(menu.press("enter"))
        self.assertEqual(menu.question, "phone")
        self.assertEqual(menu.answer, 0)
        menu.press("right")
        menu.press("right")
        self.assertEqual(menu.answer, 1)
        self.assertIsNone(menu.press("escape"))
        self.assertIsNone(menu.question)

    def test_number_entry_preserves_the_draft_and_boolean_selection_stops(self):
        menu = example_menu()
        menu.press("a")
        self.assertEqual(menu.press("enter"), None)
        self.assertEqual(menu.notice[1], "action.settings.unchanged")
        menu.press("right")
        self.assertEqual(menu.draft, {"FAILURES": 6})
        menu.press("left")
        self.assertEqual(menu.draft, {})
        for digit in "999":
            menu.press(digit)
        self.assertIsNone(menu.press("enter"))
        self.assertEqual(menu.typing, "999")
        self.assertEqual(menu.notice[1], "edit.invalid")
        self.assertEqual(menu.draft, {})
        menu.press("backspace")
        self.assertEqual(menu.typing, "99")
        menu.press("c-z")
        self.assertIsNone(menu.typing)
        self.assertEqual(menu.selected(), "FAILURES")
        menu.press("2")
        menu.press("0")
        self.assertIsNone(menu.press("enter"))
        menu.press("right")
        self.assertEqual(menu.draft, {"FAILURES": 20})
        for _ in range(3):
            menu.press("down")
        self.assertEqual(menu.selected(), "LOCK_ON_BLUETOOTH_FAILURE")
        for key in ("right", "right", "left", "left", "space", "space"):
            menu.press(key)
        self.assertEqual(menu.draft, {"FAILURES": 20, "LOCK_ON_BLUETOOTH_FAILURE": True})
        self.assertEqual(menu.press("enter"), state.SAVE)
        self.assertEqual(menu.save(), ("config", "set", "FAILURES", "20", "LOCK_ON_BLUETOOTH_FAILURE", "yes"))
        self.assertEqual(menu.draft["FAILURES"], 20)

    def test_draft_forgets_a_value_that_was_saved_somewhere_else(self):
        menu = example_menu()
        menu.draft = {"FAILURES": 6, "INTERVAL": 15}
        menu.set_settings(SETTINGS | {"FAILURES": SETTINGS["FAILURES"] | {"value": 6}})
        self.assertEqual(menu.draft, {"INTERVAL": 15})

    def test_numeric_stops_follow_the_configured_bounds_and_direction(self):
        for name, value, previous, following in (
            ("FAILURES", 5, 4, 6), ("INTERVAL", 12, 10, 15), ("TIMEOUT", 3, 2, 4),
            ("WARN_AFTER", 310, 300, 600), ("HISTORY_DAYS", 29, 14, 30),
            ("FUTURE_SETTING", 5, 4, 6),
        ):
            with self.subTest(name=name):
                item = SETTINGS.get(name, SETTINGS["FAILURES"])
                self.assertEqual(model.next_number(name, item, value, -1), previous)
                self.assertEqual(model.next_number(name, item, value, 1), following)
                self.assertEqual(model.next_number(name, item, item["min"], -1), item["min"])
                self.assertEqual(model.next_number(name, item, item["max"], 1), item["max"])
        item = {"min": 61, "max": 299, "default": 120}
        self.assertEqual(model.next_number("WARN_AFTER", item, 65, -1), 65)
        self.assertEqual(model.next_number("WARN_AFTER", item, 65, 1), 120)
        self.assertEqual(model.next_number("WARN_AFTER", item, 180, 1), 180)

    def test_questions_default_to_the_answer_that_keeps_the_draft(self):
        menu = example_menu()
        menu.press("a")
        menu.press("right")
        menu.press("end")
        menu.press("0")
        menu.press("enter")
        self.assertEqual(menu.press("enter"), state.SAVE)
        menu.ask("history")
        self.assertIsNone(menu.press("enter"))
        menu.press("escape")
        self.assertEqual(menu.question, "discard")
        self.assertFalse(menu.answer)
        menu.press("right")
        menu.press("escape")
        self.assertEqual(menu.draft, {"FAILURES": 6, "HISTORY_DAYS": 0})
        self.assertEqual(menu.press("enter"), state.SAVE)
        menu.ask("history")
        menu.press("right")
        self.assertEqual(menu.press("enter"), state.SAVE)
        self.assertEqual(menu.save(), ("config", "set", "FAILURES", "6", "HISTORY_DAYS", "0"))
        menu.press("escape")
        menu.press("right")
        menu.press("enter")
        self.assertEqual(menu.page, "main")
        self.assertEqual(menu.selected(), "settings")
        self.assertEqual(menu.draft, {})

    def test_comparison_shows_lock_and_time_differences_only_if_counts_are_known(self):
        data = dict(failures=5, comparison=[
            dict(failures=5, locks=9, unknown=0, usual_seconds=75),
            dict(failures=6, locks=7, unknown=0, usual_seconds=90),
            dict(failures=4, locks=12, unknown=0, usual_seconds=60),
        ])
        self.assertEqual(model.comparison_detail(data, 6, ENGLISH), ("Locks: 2 fewer.", "Takes 15 s longer to lock."))
        self.assertEqual(model.comparison_detail(data, 4, ENGLISH), ("Locks: 3 more.", "Locks 15 s sooner."))
        self.assertEqual(model.comparison_detail(data, 5, ENGLISH), ("This is the limit in use.", ""))
        data["comparison"][1]["unknown"] = 3
        self.assertEqual(model.comparison_detail(data, 6, ENGLISH),
                         ("Unknown for 3 absences.", "Takes 15 s longer to lock."))
        data["comparison"][1]["unknown"] = 0
        data["comparison"][0]["unknown"] = 2
        self.assertEqual(model.comparison_detail(data, 6, ENGLISH)[0], "Unknown for 2 absences.")

    def test_rule_width_follows_the_saved_protection_phrase_on_every_screen(self):
        for code in LANGUAGES:
            with self.subTest(language=code):
                menu = example_menu(code=code)
                screen = view.View(menu, 80)
                main, *_ = screen.layout(24)
                length = view.row_width(main[3])
                self.assertEqual(length, view.row_width(screen.rule()))
                menu.set_status({"service": "off"})
                for page in ("main", "settings", "language", "activity", "skill"):
                    menu.page = page
                    screen = view.View(menu, 80)
                    self.assertEqual(view.row_width(screen.rule()), length)
                    self.assertEqual(view.row_width(screen.layout(24)[0][-4]), length)
                menu.set_settings(SETTINGS | {"INTERVAL": SETTINGS["INTERVAL"] | {"value": 15}})
                self.assertGreater(view.row_width(view.View(menu, 80).rule()), length)
                menu.set_settings(SETTINGS | {"TIMEOUT": SETTINGS["TIMEOUT"] | {"value": None}})
                self.assertLess(view.row_width(view.View(menu, 80).rule()), length)

    def test_skill_marks_differ_without_color_in_every_terminal(self):
        menu = example_menu()
        cells = {state_name: skill_entry(state_name) for state_name in state.SKILL_ACTIONS}
        cells |= {"foreign": skill_entry("modified", foreign=True), "missing": skill_entry("absent", present=False)}
        for plain in (False, True):
            marks = []
            for entry in cells.values():
                menu.skills["user"]["claude"] = entry
                menu.marks = {}
                marks.append(view.View(menu, 80, plain=plain).skill_mark(("claude", "user"))[1])
            for status in ("absent", "current"):
                menu.marks = {("claude", "user"): status}
                marks.append(view.View(menu, 80, plain=plain).skill_mark(("claude", "user"))[1])
            self.assertEqual(len(set(marks)), len(marks), marks)
            self.assertEqual({model.cell_width(mark) for mark in marks}, {1})

    def test_skill_grid_shows_state_and_focus_with_color_and_uses_brackets_without_it(self):
        menu = example_menu()
        menu.page = "skill"
        cell = "claude", "user"
        cases = (("current", None, "good", "◉"), ("absent", None, "muted", "◯"),
                 ("outdated", None, "warning", "↻"), ("modified", None, "warning", "!"),
                 ("absent", "absent", "pending", "+"), ("outdated", "outdated", "pending", "+"),
                 ("modified", "modified", "pending", "+"), ("current", "current", "error", "-"))
        for status, marked, style, mark in cases:
            menu.skills["user"]["claude"] = skill_entry(status)
            menu.marks = {cell: marked} if marked else {}
            with self.subTest(status=status, marked=marked):
                widths = set()
                for scope in state.SCOPES:
                    menu.scope = scope
                    row = view.View(menu, 80).skill()[1][0]
                    self.assertIn((style + " cursor" if scope == "user" else style, f" {mark} "), row)
                    self.assertEqual(sum(name.endswith(" cursor") for name, _ in row), 1)
                    text = "".join(part for _, part in row)
                    self.assertNotRegex(text, r"[\[\]]")
                    widths.add((text.index(mark), len(text)))
                    for options in ({"no_color": True}, {"plain": True}, {"plain": True, "ascii_only": True}):
                        row = view.View(menu, 80, **options).skill()[1][0]
                        text = "".join(part for _, part in row)
                        self.assertEqual(len(re.findall(r"\[.\]", text)), 1)
                        self.assertFalse(any(name.endswith(" cursor") for name, _ in row))
                        symbol = view.View(menu, 80, **options).skill_mark(cell)[1]
                        widths.add((text.index(symbol, 14), len(text)))
                self.assertEqual(len(widths), 1, widths)
        for style, color in (("pending", "#ca8a04"), ("error", "#e5484d"), ("good", "#0d9488"), ("muted", "#7a828e")):
            self.assertIn("fg:" + color, view.STYLE[style].split())
            self.assertEqual(view.STYLE[style + " cursor"], view.STYLE[style] + " reverse")

    def test_eleven_agents_fit_a_standard_terminal_and_scroll_in_a_smaller_one(self):
        self.assertEqual(len(state.AGENTS), 11)
        for code, columns in product(LANGUAGES, (67, 80)):
            menu = example_menu(code=code)
            menu.page = "skill"
            menu.skills["folder"]["agents"] = skill_entry("current", tracked=True)
            menu.marks = {("kiro", "folder"): "absent"}
            for agent, scope in product(state.AGENTS, state.SCOPES):
                menu.focus_cell((agent, scope))
                screen = view.View(menu, columns)
                labels = [screen.agent_label(name) for name in state.AGENTS]
                for height in (24, 18, 12):
                    with self.subTest(code=code, columns=columns, cell=(agent, scope), height=height):
                        rows, page, top, _ = screen.layout(height)
                        menu.scroll[page] = top
                        lines = ["".join(text for _, text in row) for row in rows]
                        shown = "\n".join(lines)
                        self.assertEqual(len(lines), height)
                        self.assertLess(max(map(model.cell_width, lines)), columns)
                        self.assertIn("❯ " + screen.agent_label(agent), shown)
                        self.assertRegex(shown, screen.text("skill.scope.user") + " +" + screen.text("skill.scope.folder"))
                        self.assertIn("Esc " + screen.text("key.back"), shown)
                        if height == 24:
                            for label in labels:
                                self.assertRegex(shown, "(?m)^ [ ❯] " + re.escape(label) + "  ")
                            self.assertIn(screen.text("skill.pending", count=1, added=1, removed=0), shown)

    def test_covered_cell_says_which_copy_it_reads_and_can_still_be_marked(self):
        for code in LANGUAGES:
            menu = example_menu(code=code)
            menu.page = "skill"
            screen = view.View(menu, 80)
            shared = screen.text("skill.shared")
            menu.focus_cell(("opencode", "folder"))
            info, keys = screen.skill()[-2:]
            self.assertEqual(info[0], screen.text("help.skill.covered", agents="Claude Code, " + shared))
            self.assertIn("install", [verb for _, verb, *_ in keys])
            menu.press("space")
            self.assertEqual(menu.marks, {("opencode", "folder"): "absent"})
            self.assertEqual(screen.skill()[-2][0], screen.text("help.skill.pending.install"))
            menu.marks = {}
            menu.skills["folder"]["opencode"] = skill_entry("current", covered_by=["agents"])
            self.assertEqual(screen.skill()[-2][0], screen.text("help.skill.current"))
            menu.focus_cell(("claude", "folder"))
            self.assertEqual(screen.skill()[-2][0], screen.text("help.skill.absent"))

    def test_skill_grid_scrolls_with_more_agents_and_keeps_its_headings(self):
        extra = {f"agent{number}": f"Agent {number}" for number in range(30)}
        with mock.patch.dict(state.AGENTS, extra):
            for code in LANGUAGES:
                menu = example_menu(code=code)
                menu.page = "skill"
                for scope in state.SCOPES:
                    menu.skills[scope] |= {agent: skill_entry("absent") for agent in extra}
                for key, name in (("end", "Agent 29"), ("down", "Claude Code"), ("up", "Agent 29"), ("pageup", None)):
                    menu.press(key)
                    screen = view.View(menu, 80)
                    rows, page, top, _ = screen.layout(24)
                    menu.scroll[page] = top
                    lines = ["".join(text for _, text in row) for row in rows]
                    self.assertEqual(len(lines), 24)
                    self.assertTrue(any("❯ " + (name or state.AGENTS[menu.selected()]) in line for line in lines), lines)
                    self.assertTrue(any(screen.text("skill.scope.user") in line
                                        and screen.text("skill.scope.folder") in line for line in lines), lines)
                menu.press("space")
                self.assertEqual(list(menu.marks), [(menu.selected(), "user")])

    def test_skill_grid_columns_and_long_folder_fit_narrow_terminals(self):
        for code in LANGUAGES:
            menu = example_menu(code=code)
            menu.page = "skill"
            menu.folder = "/home/user/" + "long name/" * 12 + "last"
            for columns in range(32, 81):
                screen = view.View(menu, columns, no_color=True)
                head, body, *_ = screen.skill()
                for row in [*head[-3:], *body]:
                    self.assertLessEqual(view.row_width(row), columns - 1, (code, columns, row))
                self.assertRegex(head[-3][0][1], r"…[ a-z/]*/last$")
                focus = next(row for row in body if "❯" in row[0][1])
                self.assertIn("[◉]", "".join(text for _, text in focus))

    def test_long_event_keeps_one_row_and_is_whole_below_the_list(self):
        menu = example_menu()
        words = " ".join(f"word{number}" for number in range(24))
        menu.page, menu.tab = "activity", "events"
        menu.events = [("2026-12-27 01:14:29", "present", {}), ("2026-12-27 01:14:23", "raw", {"detail": words})]
        for focus in (0, 1):
            menu.indices["events"] = focus
            lines = ["".join(text for _, text in row) for row in view.View(menu, 80).layout(24)[0]]
            self.assertEqual(sum("01:14:2" in line for line in lines[3:6]), 2)
            self.assertTrue(any(line.endswith("…") for line in lines[3:6]))
            self.assertLessEqual(max(map(len, lines)), 79)
        self.assertIn(words, " ".join(" ".join(lines[-7:]).split()))

    def test_focused_event_is_truncated_at_half_the_screen(self):
        menu = example_menu()
        menu.page = "activity"
        menu.events = [("2026-12-27 01:14:23", "raw", {"detail": "word " * 400 + "finish"})] * 200
        for height in (12, 24, 50):
            with self.subTest(height=height):
                rows, _, _, room = view.View(menu, 80).layout(height)
                lines = ["".join(text for _, text in row) for row in rows]
                date = next(index for index, line in enumerate(lines) if "2026-12-27" in line)
                self.assertEqual(len(lines[date + 1:-1]), height // 2)
                self.assertTrue(lines[-2].endswith("…"))
                self.assertNotIn("finish", "\n".join(lines))
                self.assertGreater(room, 0)

    def test_large_activity_lists_draw_only_visible_rows_within_the_cpu_budget(self):
        menu = example_menu()
        menu.page = "activity"
        menu.events = [("2026-12-27 06:10:00", "raw", {"detail": "x" * 1000})] * 200
        menu.history["locks"] *= 1000
        for tab in ("events", "locks"):
            with self.subTest(tab=tab):
                menu.tab = tab
                drawn = []

                class CountRows(view.View):
                    def list_row(self, position):
                        drawn.append(position)
                        return super().list_row(position)

                start = time.process_time()
                menu.press("down")
                _, _, top, room = CountRows(menu, 80).layout(24)
                self.assertLess(time.process_time() - start, 0.1)
                self.assertEqual(drawn, list(range(top, top + room)))

    def test_every_question_fits_or_asks_for_a_larger_terminal(self):
        for code in LANGUAGES:
            menu = example_menu(code=code)
            for question in ("phone", "history", "discard", "skill", "unapplied", "exclude", "update"):
                menu.page = "skill" if question in ("skill", "unapplied", "exclude") else "main"
                menu.ask(question)
                menu.answer = 1
                for columns, height in product(range(10, 81), range(4, 25)):
                    screen = view.View(menu, columns)
                    rows, *_ = screen.layout(height)
                    self.assertEqual(len(rows), height, (code, question, columns, height))
                    text = " ".join(" ".join("".join(part for _, part in row) for row in rows).split())
                    self.assertIn("Esc", text, (code, question, columns, height))
                    if screen.question_fits(height):
                        self.assertIn("❯", text)
                        self.assertIn("Enter", text)
                        compact = "".join(text.split())
                        parts = ("title", "help", "accept") if question in ("discard", "unapplied") else ("title", "help", "detail", "accept")
                        for part in parts:
                            expected = screen.text(f"question.{question}.{part}", count=0, agent="Claude Code")
                            self.assertIn("".join(expected.split()), compact, (code, question, columns, height))
                    else:
                        self.assertNotIn("Enter", text)
                        self.assertIn(screen.text("question.resize"), text)

    def test_comparison_headings_are_right_above_the_numbers(self):
        menu = example_menu()
        menu.page, menu.tab, menu.history["status"] = "activity", "compare", "partial"
        lines = ["".join(text for _, text in row) for row in view.View(menu, 80).layout(24)[0]]
        heading = next(index for index, line in enumerate(lines) if ENGLISH("history.column.false") in line)
        self.assertIn(ENGLISH("history.partial"), "\n".join(lines[:heading]))
        self.assertIn(str(menu.history["comparison"][0]["usual_seconds"]), lines[heading + 1])

    def test_large_and_unavailable_comparison_values_keep_separate_columns(self):
        menu = example_menu()
        menu.page, menu.tab = "activity", "compare"
        for interval, shown in ((10_000_000, "50000025 s"), (None, "Unavailable")):
            menu.set_settings(SETTINGS | {"INTERVAL": SETTINGS["INTERVAL"] | {"value": interval}})
            lines = ["".join(text for _, text in row) for row in view.View(menu, 80).layout(24)[0]]
            self.assertRegex("\n".join(lines), rf"❯ +5 {{2,}}{shown} {{2,}}9 {{2,}}5 {{2,}}0")

    def test_low_terminal_keeps_status_focus_and_required_keys_and_tall_activity_uses_its_height(self):
        for code in LANGUAGES:
            with self.subTest(language=code):
                menu = example_menu(code=code)
                screen = view.View(menu, 40, no_color=True)
                for _ in menu.items():
                    rows, *_ = screen.layout(12)
                    self.assertEqual(len(rows), 12)
                    shown = "\n".join("".join(words for _, words in row) for row in rows)
                    self.assertIn(screen.text("state.protected"), shown)
                    self.assertIn(screen.text("menu." + menu.selected()), shown)
                    self.assertIn("❯", shown)
                    self.assertIn("↑↓", shown)
                    self.assertIn("Enter", shown)
                    self.assertIn("Esc", shown)
                    self.assertTrue(all(view.row_width(row) <= 40 for row in rows))
                    menu.press("down")
                skills = menu.skills
                self.assertEqual(menu.press("s"), state.SKILL_STATUS)
                menu.skills = skills
                for agent, verb in (("claude", "remove"), ("agents", "update"), ("kimi", None)):
                    rows, *_ = view.View(menu, 32, no_color=True).layout(8)
                    self.assertEqual(len(rows), 8)
                    shown = "\n".join("".join(words for _, words in row) for row in rows)
                    self.assertIn(screen.text("state.protected"), shown)
                    self.assertIn("❯ " + screen.agent_label(agent)[:12].rstrip(), shown)
                    self.assertIn("Esc " + screen.text("key.back"), shown)
                    self.assertIn(screen.text("skill.scope.user")[:4], shown)
                    self.assertIn("Enter " + screen.text("key.apply"), shown)
                    if verb:
                        self.assertIn(screen.text("key.name.space") + " " + screen.text("key." + verb), shown)
                    menu.press("down")
                menu.press("escape")
                self.assertEqual(len(view.View(menu, 80).layout(50)[0]), 24)
                menu.press("e")
                menu.events = [("2026-12-27 06:10:00", "raw", {"detail": f"Event {i}"}) for i in range(50)]
                rows, _, _, room = view.View(menu, 80).layout(50)
                self.assertEqual(len(rows), 50)
                self.assertGreater(room, 40)


def journal(*records):
    return "\n".join(json.dumps({
        "__REALTIME_TIMESTAMP": str(stamp * 1000000), "MESSAGE": message,
        "_SYSTEMD_INVOCATION_ID": run,
    }) for stamp, message, run in records)


class JournalTest(unittest.TestCase):
    def test_systemd_message_ids_keep_only_the_stop_and_unfamiliar_events(self):
        entries = [
            ("7d4958e842da4a758f6c1cdc7b36dcc5", "Hidden starting message"),
            ("39f53479d3a045ac8e11786248231fbf", "Hidden started message"),
            ("de5b426a63be47a7b6ac3eaac82e2f6f", "Hidden stopping message"),
            ("7ad2d189f7e94e70a38c781354912448", "Hidden deactivated message"),
            ("9d1aaa27d60140bd96365438aad20286", "Stop message in another language"),
            ("unfamiliar", "The service failed."),
        ]
        output = "\n".join(json.dumps({
            "__REALTIME_TIMESTAMP": str(stamp * 1000000), "MESSAGE_ID": message_id,
            "MESSAGE": message, "_PID": "1",
        }) for stamp, (message_id, message) in enumerate(entries))
        events = model.journal_events(output)
        self.assertEqual(len(events), 2)
        failure, stopped = events
        self.assertEqual(failure[0][1:], ("raw", {"detail": "The service failed."}))
        self.assertEqual(stopped[0][1:], ("stopped", {}))
        self.assertEqual(ENGLISH("event.stopped"), "The lock was turned off.")

    def test_only_service_records_split_runs_and_intervening_events_stay_in_order(self):
        output = journal(
            (1, "No answer from phone (1/2) after 1s", "service"),
            (2, "Earlier unfamiliar event", None),
            (3, "No answer from phone (2/2) after 1s", "service"),
            (4, "Sessions locked", "service"),
            (5, "Settings changed", "service"),
            (6, "An event from another program", "different"),
            (18, "Phone present: armed", "service"),
        )
        events = model.journal_events(output)
        self.assertEqual(len(events), 1)
        group, = events
        self.assertEqual([kind for _, kind, _ in group],
                         ["return", "raw", "settings", "lock", "failure", "raw", "failure"])
        self.assertEqual(group[0][2], {"seconds": 14})
        self.assertEqual(group[1][2], {"detail": "An event from another program"})
        self.assertEqual(group[-2][2], {"detail": "Earlier unfamiliar event"})

    def test_another_boot_is_another_run_even_without_an_invocation(self):
        records = [json.loads(line) for line in journal(
            (1, "Sessions locked", None), (81, "Phone present: armed", None)).splitlines()]
        for boot, expected in (("first", "return"), ("second", "present")):
            records[0]["_BOOT_ID"], records[1]["_BOOT_ID"] = "first", boot
            output = "\n".join(map(json.dumps, records))
            self.assertEqual(model.journal_events(output)[0][0][1], expected)

    def test_line_separators_inside_json_are_not_record_delimiters(self):
        message = "A journal message\u2028with more text"
        output = journal((1, message, "first")).replace(r"\u2028", "\u2028")
        events = model.journal_events(output + "\n")
        self.assertEqual(len(events), 1)
        group, = events
        self.assertEqual(group[0][1:], ("raw", {"detail": message}))

    def test_groups_failures_lock_and_return_and_keeps_unknown_messages(self):
        output = journal(
            (1, "Start: ping every 10s, lock after 5 failures (timeout 3s)", "first"),
            (4, "Phone present: armed", "first"),
            *((10 + n, f"No answer from phone ({n}/5) after 5s: Host is down", "first")
              for n in range(1, 6)),
            (15, "Sessions locked", "first"),
            (29, "Phone present: armed", "first"),
            (30, "An unfamiliar event.", "first"),
        )
        newest, lock, present, start = model.journal_events(output)
        self.assertEqual(newest[0][1:], ("raw", {"detail": "An unfamiliar event."}))
        self.assertEqual([kind for _, kind, _ in lock], ["return", "lock"] + ["failure"] * 5)
        self.assertEqual(lock[0][2], {"seconds": 14})
        self.assertEqual([fields["count"] for _, _, fields in lock[2:]], list("54321"))
        self.assertEqual((present[0][1], start[0][1]), ("present", "start"))

    def test_first_detection_and_a_new_run_are_never_a_return(self):
        for restarted in (False, True):
            records = [(1, "Sessions locked", "first"),
                       (15, "Phone present: armed", "second" if restarted else "first")]
            if not restarted:
                records.insert(1, (3, "Start: ping every 10s, lock after 5 failures (timeout 3s)", "first"))
            self.assertEqual(model.journal_events(journal(*records))[0][0][1], "present")
        self.assertEqual(model.journal_events(journal((1, "Phone present: armed", "first")))[0][0][1],
                         "present")

    def test_empty_or_unusable_records_leave_no_events(self):
        for contents in ("", "\n", '{"MESSAGE":"missing time"}', "null\nnot JSON"):
            self.assertEqual(model.journal_events(contents), [])
        self.assertFalse(model.journal_unreadable(0, "No journal files were found.", []))
        self.assertTrue(model.journal_unreadable(0, "You are currently not seeing messages from other users", []))
        self.assertTrue(model.journal_unreadable(1, "Permission denied", []))


class DaemonJournalTest(scripts.ScriptTest):
    run_cycles = scripts.DaemonTest.run_cycles
    advance_clock_at_each_cycle = scripts.DaemonTest.advance_clock_at_each_cycle

    def test_real_transcript_groups_a_settings_change_between_lock_and_return(self):
        self.settings.parent.mkdir(parents=True)
        self.advance_clock_at_each_cycle(
            'if [ "$(<"$FAKE/cycles")" = 2 ]; then\n'
            '  echo INTERVAL=7 > "$AFK_ROOT/etc/afk-bt/settings"\nfi\n',
        )
        result = self.run_cycles(["ok", "no", "no", "ok"], conf="FAILURES=2\n")
        messages = result.stdout.splitlines()
        events = model.journal_events(journal(*[(stamp, message, "run")
                                               for stamp, message in enumerate(messages)]))
        self.assertEqual([kind for _, kind, _ in events[0]],
                         ["return", "settings", "lock", "failure", "failure"])

    def test_every_service_message_in_real_runs_is_recognized(self):
        transcripts = []

        def run(pings, **kwargs):
            result = self.run_cycles(pings, **kwargs)
            transcripts.extend((result.stdout + result.stderr).splitlines())

        self.advance_clock_at_each_cycle(
            'if [ "$(<"$FAKE/cycles")" = 5 ]; then\n'
            '  echo INTERVAL=7 > "$AFK_ROOT/etc/afk-bt/settings"\nfi\n',
        )
        self.write_settings("damaged setting\n")
        self.write("locks", "fail\n")
        run(["no", "no", "ok", "no", "no", "no", "ok"], conf="WARN_AFTER=1\nFAILURES=2\n")
        run(["ok"] * 5, adapter=["yes", "unknown", "unknown", "no", "unknown"],
            conf="FAILURES=2\nLOCK_ON_BLUETOOTH_FAILURE=yes\n")
        self.add_command("l2ping", 'rmdir "$AFK_SYS_DIR/hci0"; exit 1')
        run(["ok"] * 3)
        self.add_command("mv", 'exit 1')
        run(["ok"])
        run(["ok"], conf="BT_MAC=invalid\n")

        kinds = set()
        for message in transcripts:
            with self.subTest(message=message):
                kind, _ = model.journal_message(message)
                self.assertNotEqual(kind, "raw")
                kinds.add(kind)
        self.assertEqual(kinds, {
            "start", "overrides", "unseen", "present", "failure", "lock-failed", "lock",
            "settings", "paused", "unavailable", "settings-error", "state-error", "configuration",
            "history-error",
        })


class LanguageCommandTest(scripts.ScriptTest):
    def language(self, *args):
        return self.run_script("bin/afk", "language", *args)

    def test_default_override_and_saved_language_use_a_temporary_home(self):
        self.env.update(LANG="es_AR.UTF-8", AFK_PYTHON=sys.executable)
        self.assertEqual(self.language().stdout, "en\n")
        self.assertEqual(self.language("es").returncode, 0)
        preference = self.fake / "home/.config/afk-bt/language"
        self.assertEqual(preference.read_text(), "es\n")
        self.assertEqual(self.language().stdout, "es\n")
        self.env["AFK_LANG"] = "en"
        self.assertEqual(self.language().stdout, "en\n")
        self.env["AFK_LANG"] = "invalid"
        self.assertEqual(self.language().stdout, "es\n")
        self.assertEqual(preference.read_text(), "es\n")
        self.assertEqual(self.read("calls"), "")

    def test_unknown_code_lists_available_languages_without_changing_xdg_choice(self):
        self.env.update(XDG_CONFIG_HOME=str(self.fake / "preferences"), AFK_PYTHON=sys.executable)
        self.assertEqual(self.language("es").returncode, 0)
        for args in (("xx",), ("../en",), ("en", "es")):
            with self.subTest(args=args):
                result = self.language(*args)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stderr, "Choose a language from: " + " ".join(LANGUAGES) + "\n")
        self.assertEqual(self.read("preferences/afk-bt/language"), "es\n")
        self.assertFalse((self.fake / "home/.config").exists())

    def test_diagnostics_leave_cli_output_and_status_unchanged(self):
        xdg = self.fake / "preferences"
        self.env.update(XDG_CONFIG_HOME=str(xdg), AFK_PYTHON=sys.executable)
        folder = xdg / "afk-bt/locales"
        folder.mkdir(parents=True)
        (folder / "pt.json").write_text('{"language":"Test language",\n"texts":{\n"menu.exit":"Leave"\n"menu.off":"Stop"}}')
        (folder / "fr.json").write_text('{"language":"Another language","theme":{}}')
        (folder / "de.json").write_text('{"texts":{}}')
        (folder / "xx.json").write_text('{"language":"New language","texts":{"menu.of":"Stop","menu.exit":"Leave"}}')
        result = self.language()
        self.assertEqual((result.returncode, result.stdout), (0, "en\n"))
        self.assertIn(f"{folder / 'pt.json'}: Invalid JSON at line 4", result.stderr)
        self.assertIn(f"{folder / 'fr.json'}: Expected a 'texts' object", result.stderr)
        self.assertIn(f"{folder / 'de.json'}: Expected a visible 'language' name", result.stderr)
        self.assertIn(f"{folder / 'xx.json'}: unknown text 'menu.of'", result.stderr)
        result = self.language("xx")
        self.assertEqual((result.returncode, result.stdout), (0, ""))
        self.assertEqual(self.language().stdout, "xx\n")
        self.assertFalse((self.fake / "home/.config").exists())


class CachedUpdateCommandTest(scripts.ScriptTest):
    def test_cached_update_reads_xdg_without_network_and_ignores_damaged_results(self):
        self.add_command("offline-python", f'''shift 2
exec "{sys.executable}" -I -B -c '
import runpy, sys
def offline(event, args):
    if event.startswith("socket."):
        raise AssertionError("The cached update tried to use the network")
sys.addaudithook(offline)
path = sys.argv.pop(1)
runpy.run_path(path, run_name="__main__")' "$@"''')
        self.env.update(AFK_PYTHON=str(self.fake / "bin/offline-python"),
                        XDG_CACHE_HOME=str(self.fake / "cache"), XDG_CONFIG_HOME=str(self.fake / "config"))
        cache = self.fake / "cache/afk-bt/update.json"
        cache.parent.mkdir(parents=True)
        home_cache = self.fake / "home/.cache/afk-bt/update.json"
        home_cache.parent.mkdir(parents=True)
        home_cache.write_text('{"latest":"9.9.9","checked_at":1,"announced":null}')
        for data, latest, available in (
            (None, None, False), ("{", None, False), ("[]", None, False),
            ('{"latest":"v0.5.0"}', None, False),
            ('{"latest":"0.5.0","checked_at":false}', None, False),
            ('{"latest":"0.5.0","checked_at":123,"announced":null}', "0.5.0", True),
            ('{"latest":"0.4.0"}', "0.4.0", False), ('{"latest":"0.3.9"}', "0.3.9", False),
        ):
            with self.subTest(data=data):
                if data is not None:
                    cache.write_text(data)
                result = self.run_script("bin/afk", "update", "--cached")
                self.assertEqual((result.returncode, result.stderr), (0, ""))
                found = json.loads(result.stdout)
                self.assertEqual(found["installed"], (SHARE / "version").read_text().strip())
                self.assertEqual(found["latest"], latest)
                self.assertIs(found["available"], available)
                if data is not None:
                    self.assertEqual(cache.read_text(), data)
                if available:
                    self.assertEqual(found["checked_at"], 123)
        cache.unlink()
        os.mkfifo(cache)
        result = self.run_script("bin/afk", "update", "--cached")
        self.assertEqual((result.returncode, json.loads(result.stdout)["latest"]), (0, None))
        self.assertEqual(self.run_script("bin/afk", "update", "--cached", "--check").returncode, 2)
        self.assertNotIn("--cached", self.run_script("bin/afk", "update", "--help").stdout)
        self.assertNotRegex(self.read("calls"), r"(?m)^(gh|sudo|apt-get|dpkg-query|systemctl|uv) ")


class LaunchTest(scripts.ScriptTest):
    def test_pipe_and_each_disabled_terminal_report_without_launching_python(self):
        self.add_command("python3", "exit 99")
        result = self.run_script("bin/afk")
        self.assertEqual(result.returncode, 0)
        self.assertTrue(result.stdout.startswith("OFF\n\nUsage: afk"))
        for env in (
            {"CLAUDECODE": ""}, {"CLAUDE_CODE_CHILD_SESSION": ""}, {"CODEX_TOOL_CALL_ID": ""},
            {"KILO_PID": ""}, {"AFK_NO_MENU": "1"}, {"TERM": "dumb"},
        ):
            with self.subTest(env=env):
                launch = self.env | {"AFK_PYTHON": str(self.fake / "bin/python3")} | env
                with terminal([REPO / "bin/afk"], launch) as tty:
                    self.assertEqual(tty.finish(), 0)
                    self.assertIn("OFF\r\n", tty_text(tty.data))
                    self.assertIn("Usage: afk", tty_text(tty.data))
                    self.assertNotIn(ALT_IN, tty.data)
        with terminal([REPO / "bin/afk", ""], self.env) as tty:
            self.assertEqual(tty.finish(), 2)
            self.assertIn("Usage: afk", tty_text(tty.data))
            self.assertNotIn(ALT_IN, tty.data)
        self.assertNotRegex(self.read("calls"), r"python3|systemctl (start|stop)")

    def test_added_agent_flags_and_closed_stdin_fall_back_quietly(self):
        self.add_command("python3", "exit 99")
        env = self.env | {"AFK_PYTHON": str(self.fake / "bin/python3")}
        for flag in ("CODEX_THREAD_ID", "AI_AGENT", None):
            with self.subTest(flag=flag):
                command = [REPO / "bin/afk"]
                launch = env
                if flag is None:
                    command = ["bash", "-c", 'exec "$1" <&-', "closed-stdin", *command]
                else:
                    launch = env | {flag: ""}
                with terminal(command, launch) as tty:
                    self.assertEqual(tty.finish(), 0, tty_text(tty.data))
                    shown = tty_text(tty.data)
                    self.assertIn("OFF\r\n\r\nUsage: afk", shown)
                    self.assertNotIn("Bad file descriptor", shown)
                    self.assertNotIn(ALT_IN, tty.data)
        self.assertNotIn("python3", self.read("calls"))

    def test_background_menu_returns_75_and_afk_reports_without_a_library_hint(self):
        self.add_command("python3", f'"{sys.executable}" "$@"\n'
                         'status=$?; echo "$status" > "$FAKE/menu-status"; exit "$status"')
        command = ["bash", "--noprofile", "--norc", "-mc", '''
            "$1" & job=$!
            wait "$job"
            status=$?
            if [ "$status" -ne 0 ]; then
              kill -KILL -- "-$job" 2>/dev/null || true
              wait "$job" 2>/dev/null || true
            fi
            exit "$status"
        ''', "background", REPO / "bin/afk"]
        with terminal(command, self.env | {"AFK_PYTHON": str(self.fake / "bin/python3")}) as tty:
            self.assertEqual(tty.finish(), 0, tty_text(tty.data))
            shown = tty_text(tty.data)
            self.assertIn("OFF\r\n\r\nUsage: afk", shown)
            self.assertNotIn("install python3-prompt-toolkit", shown)
            self.assertNotIn(ALT_IN, tty.data)
        self.assertEqual(self.read("menu-status"), "75\n")

    @unittest.skipUnless(os.access("/usr/bin/python3", os.X_OK), "There is no system Python")
    def test_the_system_python_is_used_before_the_one_on_path(self):
        self.add_command("python3", "exit 99")
        for python in (None, ""):
            env = {name: value for name, value in self.env.items() if name != "AFK_PYTHON"}
            if python is not None:
                env["AFK_PYTHON"] = python
            result = subprocess.run([REPO / "bin/afk", "language"], env=env, stdin=subprocess.DEVNULL,
                                    capture_output=True, text=True)
            self.assertEqual((result.returncode, result.stdout), (0, "en\n"), result.stderr)
        self.assertNotIn("python3", self.read("calls"))

    def test_missing_library_prints_one_hint_then_state_and_help(self):
        self.add_command("python3", f'exec "{sys.executable}" -S "$@"')
        self.env["AFK_PYTHON"] = str(self.fake / "bin/python3")
        with terminal([REPO / "bin/afk"], self.env) as tty:
            self.assertEqual(tty.finish(), 0, tty_text(tty.data))
            shown = tty_text(tty.data)
            self.assertEqual(shown.count("install python3-prompt-toolkit"), 1)
            self.assertIn("OFF\r\n\r\nUsage: afk", shown)
            self.assertNotIn(ALT_IN, tty.data)
        self.assertNotRegex(self.read("calls"), r"systemctl (start|stop)")


class ChoosePhoneTest(scripts.ScriptTest):
    def setUp(self):
        super().setUp()
        self.config = "root/etc/default/afk-bt"
        (self.fake / self.config).parent.mkdir(parents=True)
        self.original = f"export BT_MAC='{MAC}'; FAILURES=4\n"
        self.write(self.config, self.original)
        self.write("paired", f"Device {MAC} Old phone\nDevice {OTHER_PHONE} New phone\n")
        self.write("pings", "ok\n")

    def choosing(self):
        return terminal([REPO / "bin/afk", "setup", "--choose", "--no-shortcut"], self.env)

    def test_can_choose_a_paired_phone_and_marks_the_current_one(self):
        with self.choosing() as tty:
            tty.expect("Old phone (current)")
            tty.expect("Which one is your phone?")
            tty.send(b"2\n")
            self.assertEqual(tty.finish(), 0, tty_text(tty.data))
            self.assertNotIn(OTHER_PHONE, tty_text(tty.data))
        self.assertEqual(self.read(self.config), f"export BT_MAC={OTHER_PHONE}; FAILURES=4\n")
        self.assertIn(f"l2ping -c 3 -t 3 {OTHER_PHONE}", self.read("calls"))

    def test_accepts_an_unpaired_phone_even_with_an_empty_device_list(self):
        self.write("paired", "")
        with self.choosing() as tty:
            tty.expect("Type an address")
            tty.expect("Which one is your phone?")
            tty.send(b"a\n")
            tty.expect("Bluetooth address:")
            tty.send(OTHER_PHONE.encode() + b"\n")
            self.assertEqual(tty.finish(), 0, tty_text(tty.data))
            self.assertNotIn(OTHER_PHONE, tty_text(tty.data))
        self.assertEqual(self.read(self.config), f"export BT_MAC={OTHER_PHONE}; FAILURES=4\n")
        self.assertIn(f"l2ping -c 3 -t 3 {OTHER_PHONE}", self.read("calls"))

    def test_cancelled_and_invalid_choices_keep_the_phone_and_never_call_sudo(self):
        for keys in (b"\x04", b"9\n", b"a\n"):
            with self.subTest(keys=keys):
                with self.choosing() as tty:
                    tty.expect("Which one is your phone?")
                    tty.send(keys)
                    if keys == b"a\n":
                        tty.expect("Bluetooth address:")
                        tty.send(b"invalid\n")
                    self.assertNotEqual(tty.finish(), 0)
                self.assertEqual(self.read(self.config), self.original)
        self.assertNotRegex(self.read("calls"), r"sudo|l2ping|systemctl")

    def test_only_choose_uses_exit_status_125_for_eof_or_refused_permissions(self):
        (self.fake / self.config).unlink()
        for args, cancelled, refused in (((), 1, 1), (("--choose",), 125, 125)):
            with self.subTest(args=args):
                self.add_command("sudo", 'echo "Permission refused"; exit 1')
                command = [REPO / "bin/afk", "setup", *args]
                for keys, status in ((b"\x04", cancelled), (b"1\n", refused)):
                    with terminal(command, self.env) as tty:
                        tty.expect("Which one is your phone?")
                        tty.send(keys)
                        self.assertEqual(tty.finish(), status, tty_text(tty.data))
        self.assertFalse((self.fake / self.config).exists())


def frame_text(data, columns, rows):
    """Read the cells drawn by the full-screen application."""
    visible = data.rsplit(ALT_IN, 1)[-1].split(ALT_OUT, 1)[0].decode("utf-8", "replace")
    screen = [[" "] * columns for _ in range(rows)]
    x = y = 0
    for token in re.findall(r"\x1b\[[0-?]*[ -/]*[@-~]|.", visible, flags=re.DOTALL):
        if token.startswith("\x1b["):
            params, code = token[2:-1], token[-1]
            if params.startswith("?"):
                continue
            first, _, second = params.partition(";")
            value = int(first) if first.isdecimal() else 0
            step = value or 1
            if code in "Hf":
                y, x = step - 1, (int(second) if second else 1) - 1
            elif code == "A":
                y = max(0, y - step)
            elif code == "B":
                y += step
            elif code == "C":
                x += step
            elif code == "D":
                x = max(0, x - step)
            elif code == "G":
                x = step - 1
            elif code == "J":
                if value == 2:
                    screen = [[" "] * columns for _ in range(rows)]
                elif value == 0 and y < rows:
                    screen[y][x:] = [" "] * max(0, columns - x)
                    for row in screen[y + 1:]:
                        row[:] = [" "] * columns
            elif code == "K" and y < rows:
                if value == 0:
                    screen[y][x:] = [" "] * max(0, columns - x)
                elif value == 2:
                    screen[y][:] = [" "] * columns
        elif token == "\r":
            x = 0
        elif token == "\n":
            y += 1
        elif token == "\b":
            x = max(0, x - 1)
        elif token.isprintable() and x < columns and y < rows:
            screen[y][x] = token
            x += model.cell_width(token)
    return "\n".join("".join(row).rstrip() for row in screen)


def wait_for_frame(tty, condition, columns=80, rows=24, timeout=25):
    deadline = time.monotonic() + timeout
    while True:
        frame = frame_text(tty.data, columns, rows)
        if condition(frame):
            return frame
        if tty.process.poll() is not None or time.monotonic() >= deadline:
            raise AssertionError(f"Condition not met on the screen:\n{frame}\nOutput:\n{tty_text(tty.data)!r}")
        tty.read(0.1)


def visible(tty, *parts, columns=80, rows=24):
    return wait_for_frame(tty, lambda frame: all(part in frame for part in parts), columns, rows)


LEFT = ESC + b"[D"
RIGHT = ESC + b"[C"
HOME = ESC + b"[H"
END = ESC + b"[F"


@unittest.skipUnless(HAS_PROMPT_TOOLKIT, "prompt_toolkit is not installed")
class MenuTerminalTest(scripts.ScriptTest):
    def setUp(self):
        super().setUp()
        self.write("active", "")
        self.write("run/state", "present 0 5\n")
        self.write("run/settings", "FAILURES=5\nINTERVAL=10\nTIMEOUT=3\nWARN_AFTER=300\n"
                                   "LOCK_ON_BLUETOOTH_FAILURE=no\nHISTORY_DAYS=7\n")
        self.history = self.root / "var/lib/afk-bt/history"
        self.add_command("journalctl", 'cat "$FAKE/journal"')
        self.write("journal", "")
        self.override_helper = self.root / "usr/local/share/afk-bt/set-config"
        self.override_helper.parent.mkdir(parents=True)
        for filename in ("set-config", "settings.sh"):
            shutil.copy(SHARE / filename, self.override_helper.parent)
        root_bin = self.root / "usr/local/bin"
        root_bin.mkdir(parents=True)
        (root_bin / "id").symlink_to(self.fake / "bin/id")

    def wait_for_refresh(self, tty):
        # The second reading starts only after the first one was applied.
        self.write("calls", "")
        deadline = time.monotonic() + 25
        while self.read("calls").count("systemctl show -p ActiveState,SubState") < 2:
            self.assertLess(time.monotonic(), deadline, "The menu did not refresh the state")
            tty.read(0.1)

    def panel(self, *, columns=80, commands=None, **env):
        return terminal(commands or [REPO / "bin/afk"], self.env | env, columns)

    def copy_command(self):
        copy = self.fake / "checkout with spaces"
        shutil.copytree(REPO / "bin", copy / "bin")
        shutil.copytree(SHARE, copy / "share/afk-bt")
        return copy / "bin/afk"

    def expect_main(self, tty, text=ENGLISH):
        frame = visible(tty, "[Q] " + text("menu.exit"), "Esc " + text("key.exit"))
        # The menu drops what was typed until just after its first frame.
        time.sleep(0.1)
        return frame

    def enter_settings(self, tty):
        tty.send(b"a")
        return visible(tty, "Failures before locking", "Enter save", "From 2 to 20.")

    def assert_restored(self, tty, status=0):
        self.assertEqual(tty.finish(), status, tty_text(tty.data))
        self.assertIn(ALT_IN, tty.data)
        self.assertIn(ALT_OUT, tty.data)
        self.assertEqual(tty.data.count(ALT_IN), tty.data.count(ALT_OUT))
        self.assertEqual(termios.tcgetattr(tty.slave), tty.mode)
        self.assertNotIn("Traceback", tty_text(tty.data))

    def preference_fixture(self):
        afk = self.copy_command()
        afk.write_text(afk.read_text().replace(
            'case "$command" in\n  setup)',
            '''if [[ $command == update || $command == skill ]]; then
  printf '%s' "$command" >> "$FAKE/calls"
  printf ' %s' "$@" >> "$FAKE/calls"
  printf '\\n' >> "$FAKE/calls"
fi
case "$command" in
  setup)''',
            1,
        ))
        share = afk.parent.parent / "share/afk-bt"
        screen = share / "menu/screen.py"
        screen.write_text(screen.read_text().replace(
            "            self.menu.busy = False\n",
            '''            self.menu.busy = False
            with open(os.path.join(os.environ["FAKE"], "ready-frames"), "a") as ready:
                print(self.menu.page, file=ready)
''',
        ))
        self.write("ready-frames", "")
        self.env.update(XDG_CONFIG_HOME=str(self.fake / "config"), XDG_CACHE_HOME=str(self.fake / "cache"),
                        XDG_DATA_HOME=str(self.fake / "data"), XDG_STATE_HOME=str(self.fake / "state"))
        cache = self.fake / "cache/afk-bt/update.json"
        cache.parent.mkdir(parents=True)
        cache.write_text('{"latest":"0.5.0","checked_at":123,"announced":null}')
        (share / "version").write_text("0.4.0\n")
        updater = share / "update.py"
        updater.write_text(updater.read_text().replace(
            '    raise SystemExit(main(*sys.argv[1:]))',
            '''    def offline(event, args):
        if event.startswith("socket."):
            raise AssertionError("Unexpected network access in the menu")
    sys.addaudithook(offline)
    if len(sys.argv) == 2:
        raise SystemExit(run_attached(sys.executable, "-B", Path(os.environ["FAKE"]) / "installer.py",
                                      Path(__file__).with_name("version")))
    raise SystemExit(main(*sys.argv[1:]))''',
        ))
        return afk, share

    def ready_frame(self, tty, page, *parts):
        frame = visible(tty, *parts)
        # The first frame can reach the PTY reader before the menu has flushed typeahead.
        deadline = time.monotonic() + 25
        while page not in self.read("ready-frames").splitlines():
            self.assertLess(time.monotonic(), deadline, f"The {page} screen did not resume input")
            tty.read(0.05)
        self.write("ready-frames", "")
        return frame

    def test_update_row_and_question_in_both_languages(self):
        afk, _ = self.preference_fixture()
        for code, shortcut in (("en", b"U"), ("es", UP * 3 + ENTER)):
            with self.subTest(language=code), self.panel(commands=[afk], AFK_LANG=code) as tty:
                lang = partial(locales.translate, LANGUAGES, code)
                shown = self.ready_frame(tty, "main", "[Q] " + lang("menu.exit"), "Esc " + lang("key.exit"))
                expected = ["[A] " + lang("menu.settings"), lang("menu.phone"), "[L] " + lang("menu.language"),
                            "[S] " + lang("menu.skill"), "[U] " + lang("menu.update"), "[Q] " + lang("menu.exit")]
                positions = [shown.index(label) for label in expected]
                self.assertEqual(positions, sorted(positions))
                self.assertRegex(shown, rf"{re.escape(expected[4])} +0\.4\.0 → 0\.5\.0")
                tty.send(shortcut)
                visible(tty, "❯ " + lang("question.cancel"), lang("question.update.help"))
                tty.send(ENTER)
                visible(tty, "❯ " + expected[4], lang("help.menu.update"))
                self.assertNotIn("update \n", self.read("calls"))
                self.assertIn("update --cached\n", self.read("calls"))
                tty.send(b"q")
                self.assert_restored(tty)

    def test_update_leaving_a_draft_and_reading_the_result_before_returning(self):
        afk, _ = self.preference_fixture()
        self.write("cache/afk-bt/update.json", "{")
        self.write("installer.py", '''import os, sys
assert all(os.isatty(fd) for fd in (0, 1, 2))
assert os.tcgetpgrp(0) == os.getpgrp()
print("Installer diagnostic", flush=True)
sys.exit(1)
''')
        with self.panel(commands=[afk]) as tty:
            shown = self.ready_frame(tty, "main", "[Q] Exit", "Esc exit")
            self.assertRegex(shown, r"\[U\] Update +0\.4\.0\n")
            tty.send(b"a")
            self.ready_frame(tty, "settings", "From 2 to 20.", "Enter save")
            tty.send(RIGHT + b"u" + ESC)
            visible(tty, "Unsaved changes: 1.", "❯ Keep editing")
            self.assertNotIn("update \n", self.read("calls"))
            tty.send(RIGHT + ENTER)
            self.expect_main(tty)
            tty.send(b"u")
            visible(tty, "❯ Cancel", "The menu hands over the terminal")
            tty.send(RIGHT + ENTER)
            tty.expect("Installer diagnostic")
            tty.expect("Press Enter to return to the menu.")
            self.assertGreater(tty.data.rfind(ALT_OUT), tty.data.rfind(ALT_IN))
            tty.send(ENTER)
            self.ready_frame(tty, "main", "Could not complete afk update", "❯ [U] Update", "● PROTECTED", "Esc exit")
            tty.send(ESC)
            self.assert_restored(tty)
        self.assertEqual(self.read("calls").splitlines().count("update "), 1)

    def test_update_survives_ctrl_c_and_closes_after_an_installed_version_change(self):
        afk, share = self.preference_fixture()
        self.write("installer.py", '''import os, signal, sys
from pathlib import Path
signal.signal(signal.SIGINT, signal.SIG_IGN)
root = Path(os.environ["FAKE"])
print(f"Installer running {os.getpid()}", flush=True)
with (root / "update-release").open() as release:
    release.readline()
Path(sys.argv[1]).write_text("0.5.0\\n")
print("Installed, but the phone did not answer.", flush=True)
sys.exit(3)
''')
        with fifo(self.fake / "update-release") as release, self.panel(commands=[afk]) as tty:
            try:
                self.ready_frame(tty, "main", "[Q] Exit", "Esc exit")
                tty.send(b"u")
                visible(tty, "❯ Cancel")
                tty.send(RIGHT + ENTER)
                tty.expect("Installer running ")
                tty.send(CTRL_C)
                # The terminal discards pending output when it handles Ctrl+C.
                tty.expect("^C")
            finally:
                release.write(b"ready\n")
            tty.expect("Installed, but the phone did not answer.")
            tty.expect("Press Enter to return to the menu.")
            tty.send(ENTER)
            self.assert_restored(tty)
            self.assertEqual(tty_text(tty.data.rsplit(ALT_OUT, 1)[-1]).strip(),
                             "Version changed from 0.4.0 to 0.5.0. Open afk again.")
            pid = int(re.search(r"Installer running (\d+)", tty_text(tty.data))[1])
            self.assert_stopped(pid)
        self.assertEqual((share / "version").read_text(), "0.5.0\n")

    def real_updater(self):
        """Lay out the package with its real updater, and a release that needs no network."""
        for directory in ("bin", "share/afk-bt"):
            shutil.copytree(REPO / directory, self.root / "usr" / directory)
        share = self.root / "usr/share/afk-bt"
        (share / "version").write_text("0.4.0\n")
        unit = self.root / "usr/lib/systemd/system/afk-bt.service"
        unit.parent.mkdir(parents=True)
        unit.touch()
        updater = share / "update.py"
        updater.write_text(updater.read_text().replace(
            'if __name__ == "__main__":\n',
            '''def latest_release():
    return {"version": "0.5.0", "private": False, "assets": None}


def download_package(_release):
    return b"Package: afk-bt\\nVersion: 0.5.0\\nArchitecture: all\\n"


if __name__ == "__main__":
'''))
        self.add_command("dpkg-query", 'echo "afk-bt: $2"')
        self.add_command("dpkg-deb", 'cat -- "$2"')
        self.add_command("apt-get", 'echo 0.5.0 > "$AFK_ROOT/usr/share/afk-bt/version"')
        return self.root / "usr/bin/afk", share

    def open_updater(self, tty):
        self.expect_main(tty)
        tty.send(b"u")
        visible(tty, "❯ Cancel", "The menu hands over the terminal")
        tty.send(RIGHT + ENTER)
        tty.expect("Install it? [y/N]")

    def test_ctrl_c_cancels_the_question_of_the_updater(self):
        afk, share = self.real_updater()
        with self.panel(commands=[afk]) as tty:
            self.open_updater(tty)
            tty.send(CTRL_C)
            tty.expect("Nothing changed.")
            tty.expect("Press Enter to return to the menu.")
            tty.send(ENTER)
            visible(tty, "Could not complete afk update", "Esc exit")
            tty.send(ESC)
            self.assert_restored(tty)
        self.assertEqual((share / "version").read_text(), "0.4.0\n")
        self.assertNotIn("apt-get", self.read("calls"))

    def test_ctrl_c_cancels_the_wait_of_the_updater(self):
        afk, _ = self.real_updater()
        with self.panel(commands=[afk]) as tty:
            self.open_updater(tty)
            tty.send(b"y\n")
            tty.expect("Waiting for the phone to answer")
            tty.send(CTRL_C)
            tty.expect("Cancelled.")
            tty.expect("The installed version is 0.5.0, and it was not confirmed")
            tty.expect("Press Enter to return to the menu.")
            tty.send(ENTER)
            self.assert_restored(tty)
            self.assertIn("Version changed from 0.4.0 to 0.5.0. Open afk again.", tty_text(tty.data))

    def test_keys_typed_before_a_question_is_drawn_do_not_answer_it(self):
        afk, _ = self.preference_fixture()
        (self.fake / "home/.claude").mkdir()
        self.assertEqual(self.run_script(afk, "skill", "install", "--agent", "claude").returncode, 0)
        installed = self.fake / "home/.claude/skills/afk-bt/SKILL.md"
        installed.write_text("User edit\n")
        with self.panel(commands=[afk], NO_COLOR="1") as tty:
            self.ready_frame(tty, "main", "[Q] Exit", "Esc exit")
            tty.send(b"u" + RIGHT + ENTER)
            for question in ("The menu hands over the terminal", "Replace skill for Claude Code?"):
                visible(tty, question, "❯ Cancel", "Esc cancel")
                self.wait_for_refresh(tty)
                shown = visible(tty, question, "Esc cancel")
                self.assertIn("❯ Cancel", shown)
                self.assertEqual(tty.data.count(ALT_OUT), 0)
                self.assertEqual(installed.read_text(), "User edit\n")
                tty.send(ENTER)
                if "skill" not in question:
                    visible(tty, "❯ [U] Update", "Esc exit")
                    tty.send(b"s")
                    self.ready_frame(tty, "skill", "[!]", "Space replace")
                    tty.send(b" " + RIGHT + ENTER)
            visible(tty, "[!]", "Space replace")
            tty.send(ESC)
            self.expect_main(tty)
            tty.send(ESC)
            self.assert_restored(tty)

    def test_menu_closes_when_its_installation_changes(self):
        for change, notice in (("0.5.0\n", "Version changed from 0.4.0 to 0.5.0. Open afk again."),
                               (None, "Could not verify the installed version. Open afk again.")):
            with self.subTest(change):
                shutil.rmtree(self.fake / "checkout with spaces", ignore_errors=True)
                afk = self.copy_command()
                version = afk.parents[1] / "share/afk-bt/version"
                version.write_text("0.4.0\n")
                with self.panel(commands=[afk]) as tty:
                    self.expect_main(tty)
                    self.wait_for_refresh(tty)
                    if change:
                        version.write_text(change)
                    else:
                        version.unlink()
                    self.assert_restored(tty)
                    self.assertEqual(tty_text(tty.data.rsplit(ALT_OUT, 1)[-1]).strip(), notice)

    @contextmanager
    def skill_panel(self, afk, folder, code="en", **env):
        """Open the grid from a folder; the menu is closed by the test.

        Without color the focused cell has brackets, which can be read in the text of the screen.
        """
        lang = partial(locales.translate, LANGUAGES, code)
        command = ["bash", "-c", 'cd "$1" && exec "$2"', "start", str(folder), str(afk)]
        with self.panel(commands=command, AFK_LANG=code, **(env or {"NO_COLOR": "1"})) as tty:
            self.ready_frame(tty, "main", "[Q] " + lang("menu.exit"), "Esc " + lang("key.exit"))
            tty.send(b"s")
            self.ready_frame(tty, "skill", "❯ Claude Code", "Enter " + lang("key.apply"))
            yield tty, lang

    def project_folder(self, name="project"):
        folder = self.fake / "home" / name
        folder.mkdir()
        return folder

    def close_grid(self, tty, lang=ENGLISH):
        tty.send(ESC)
        frame = visible(tty, "❯ [S] " + lang("menu.skill"), "Esc " + lang("key.exit"))
        tty.send(ESC)
        self.assert_restored(tty)
        return frame

    def skill_changes(self):
        return re.findall(r"(?m)^skill (?:install|remove).*", self.read("calls"))

    def test_skill_grid_installs_and_removes_in_both_columns_and_languages(self):
        afk, share = self.preference_fixture()
        (self.fake / "home/.claude").mkdir()
        folder = self.project_folder()
        copies = [base / ".claude/skills/afk-bt/SKILL.md" for base in (self.fake / "home", folder)]
        foreign = self.fake / "home/.agents/skills/afk-bt"
        foreign.parent.mkdir(parents=True)
        foreign.write_text("Someone else's skill\n")
        for code in ("en", "es"):
            with self.subTest(language=code), self.skill_panel(afk, folder, code) as (tty, lang):
                shared = lang("skill.shared")
                shown = visible(tty, lang("skill.scope.user"), lang("skill.folder", path="~/project"))
                self.assertRegex(shown, rf"❯ Claude Code +\[◯\] +◯\n +{re.escape(shared)} +\? +◯\n +Kimi Code +· +◯\n")
                tty.send(DOWN + b" ")
                visible(tty, "❯ " + shared, "[?]", lang("help.skill.foreign"), lang("help.skill.shared"))
                tty.send(DOWN + b" ")
                visible(tty, "❯ Kimi Code", "[·]", lang("help.skill.missing"))
                tty.send(ENTER)
                visible(tty, lang("action.skill.unchanged"))
                tty.send(UP * 2 + b" ")
                visible(tty, "❯ Claude Code", "[+]", lang("skill.pending", count=1, added=1, removed=0),
                        lang("help.skill.pending.install"))
                tty.send(RIGHT + b" ")
                shown = visible(tty, lang("skill.pending", count=2, added=2, removed=0),
                                "Enter " + lang("key.apply-count", count=2))
                self.assertRegex(shown, r"❯ Claude Code +\+ +\[\+\]")
                self.assertEqual(self.skill_changes(), [])
                tty.send(ENTER)
                shown = self.ready_frame(tty, "skill", lang("action.skill.applied", count=2))
                self.assertRegex(shown, r"❯ Claude Code +◉ +\[◉\]")
                for copy in copies:
                    self.assertEqual(copy.read_bytes(), (share / "skill/afk-bt/SKILL.md").read_bytes())
                tty.send(b" ")
                visible(tty, "[-]", lang("skill.pending", count=1, added=0, removed=1),
                        lang("help.skill.pending.remove"))
                tty.send(b" ")
                visible(tty, "[◉]", lang("help.skill.current"))
                tty.send(ESC)
                visible(tty, "❯ [S] " + lang("menu.skill"), lang("skill.count", count=2))
                tty.send(ENTER)
                self.ready_frame(tty, "skill", "[◉]")
                tty.send(b" " + LEFT + b" " + ENTER)
                shown = self.ready_frame(tty, "skill", lang("action.skill.applied", count=2))
                self.assertRegex(shown, r"❯ Claude Code +\[◯\] +◯")
                self.assertFalse(any(copy.exists() for copy in copies))
                self.assertIn(lang("skill.count", count=0), self.close_grid(tty, lang))
            project = f" --project {os.path.realpath(folder)}"
            self.assertEqual(self.skill_changes(), [
                "skill install --agent claude", "skill install --agent claude" + project,
                "skill remove --agent claude", "skill remove --agent claude" + project])
            self.write("calls", "")
        self.assertEqual(foreign.read_text(), "Someone else's skill\n")
        self.assertFalse((self.fake / "home/.kimi-code").exists())

    def test_grid_in_color_reverses_the_focused_cell_instead_of_adding_brackets(self):
        afk, _ = self.preference_fixture()
        (self.fake / "home/.claude").mkdir()
        self.assertEqual(self.run_script(afk, "skill", "install", "--agent", "claude").returncode, 0)
        reverse = rb"\x1b\[(?:[0-9]+;)*%s(?:;[0-9]+)*;7m %s "
        with self.skill_panel(afk, self.project_folder(), COLORTERM="truecolor") as (tty, _):
            for keys, color, mark in ((b"", b"38;2;13;148;136", "◉"), (b" ", b"38;2;229;72;77", "-"),
                                      (RIGHT, b"38;2;122;130;142", "◯"), (b" ", b"38;2;202;138;4", "+")):
                with self.subTest(mark=mark):
                    if keys:
                        tty.send(keys)
                    pattern = re.compile(reverse % (color, re.escape(mark.encode())))
                    deadline = time.monotonic() + 25
                    while not pattern.search(tty.data, tty.position):
                        self.assertLess(time.monotonic(), deadline, tty.data[tty.position:])
                        tty.read(0.1)
            shown = visible(tty, "Pending changes: 2 (+1 -1)")
            self.assertRegex(shown, r"❯ Claude Code +- +\+\n")
            self.assertNotRegex(shown, r"[\[\]]")
            tty.send(ESC)
            visible(tty, "❯ Keep editing")
            tty.send(RIGHT + ENTER)
            self.expect_main(tty)
            tty.send(ESC)
            self.assert_restored(tty)

    def test_leaving_the_grid_with_pending_changes_asks_first_in_both_languages(self):
        afk, _ = self.preference_fixture()
        (self.fake / "home/.claude").mkdir()
        folder = self.project_folder()
        for code in ("en", "es"):
            with self.subTest(language=code), self.skill_panel(afk, folder, code) as (tty, lang):
                tty.send(b" ")
                visible(tty, "[+]")
                tty.send(ESC + b"[C" + ESC)
                visible(tty, lang("question.unapplied.title"), lang("question.unapplied.help", count=1),
                        "❯ " + lang("question.keep"))
                tty.send(ENTER)
                visible(tty, "[◯]", lang("skill.pending", count=1, added=1, removed=0))
                tty.send(ESC)
                visible(tty, "❯ " + lang("question.keep"))
                tty.send(RIGHT + ENTER)
                visible(tty, "❯ [S] " + lang("menu.skill"))
                tty.send(ENTER)
                self.assertNotIn("+", self.ready_frame(tty, "skill", "[◯]", "Enter " + lang("key.apply")))
                self.close_grid(tty, lang)
        self.assertEqual(self.skill_changes(), [])

    def test_folder_column_is_disabled_at_home_even_through_a_link(self):
        afk, _ = self.preference_fixture()
        home = self.fake / "home"
        (home / ".claude").mkdir()
        (self.fake / "home-link").symlink_to(home)
        for code, folder in (("en", home), ("es", self.fake / "home-link")):
            with self.subTest(language=code), self.skill_panel(afk, folder, code) as (tty, lang):
                shown = visible(tty, lang("skill.folder.home"), lang("skill.folder", path="~"), "↑↓ ")
                self.assertRegex(shown, r"❯ Claude Code +\[◯\] +·\n")
                tty.send(RIGHT + b" ")
                shown = visible(tty, lang("skill.pending", count=1, added=1, removed=0), lang("skill.folder.home"))
                self.assertRegex(shown, r"❯ Claude Code +\[\+\] +·\n")
                tty.send(b" ")
                visible(tty, "[◯]")
                self.close_grid(tty, lang)
        self.assertNotIn("--project", self.read("calls"))

    def test_skill_updates_an_old_copy_and_requires_confirmation_to_replace_edits(self):
        afk, share = self.preference_fixture()
        (self.fake / "home/.claude").mkdir()
        folder = self.project_folder()
        packaged = share / "skill/afk-bt/SKILL.md"
        for args in ((), ("--project", str(folder))):
            result = self.run_script(afk, "skill", "install", "--agent", "claude", *args)
            self.assertEqual(result.returncode, 0, result.stderr)
        packaged.write_text("New skill\n")
        edited = folder / ".claude/skills/afk-bt/SKILL.md"
        edited.write_text("User edit\n")
        self.write("calls", "")
        with self.skill_panel(afk, folder) as (tty, _):
            visible(tty, "[↻]", "Update available", "Space update")
            tty.send(b" " + RIGHT)
            visible(tty, "[!]", "Space replace")
            tty.send(b" ")
            visible(tty, "Replace skill for Claude Code?", "❯ Cancel")
            tty.send(ENTER)
            visible(tty, "[!]", "Pending changes: 1 (+1 -0)")
            tty.send(ENTER)
            self.ready_frame(tty, "skill", "[!]", "Applied 1 change.")
            self.assertEqual(edited.read_text(), "User edit\n")
            self.assertEqual((self.fake / "home/.claude/skills/afk-bt/SKILL.md").read_text(), "New skill\n")
            self.assertNotIn("--force", self.read("calls"))
            tty.send(b" ")
            visible(tty, "❯ Cancel")
            tty.send(RIGHT + ENTER)
            visible(tty, "[+]", "Pending changes: 1 (+1 -0)", "Press Enter to replace it")
            self.assertEqual(edited.read_text(), "User edit\n")
            tty.send(ENTER)
            self.ready_frame(tty, "skill", "[◉]", "Applied 1 change.")
            self.assertEqual(edited.read_text(), "New skill\n")
            self.assertEqual(self.skill_changes(), [
                "skill install --agent claude",
                f"skill install --agent claude --project {os.path.realpath(folder)} --force"])
            self.close_grid(tty)

    def test_grid_with_all_the_agents_says_which_copy_an_agent_already_reads(self):
        afk, _ = self.preference_fixture()
        for name in (".codex", ".kimi-code"):
            (self.fake / "home" / name).mkdir()
        self.assertEqual(self.run_script(afk, "skill", "install").returncode, 0)
        folder = self.project_folder()
        for code in ("en", "es"):
            lang = partial(locales.translate, LANGUAGES, code)
            command = ["bash", "-c", 'cd "$1" && exec "$2"', "start", str(folder), str(afk)]
            with self.subTest(language=code), self.panel(columns=67, commands=command, AFK_LANG=code, NO_COLOR="1") as tty:
                visible(tty, "[Q] " + lang("menu.exit"), lang("skill.count", count=1), columns=67)
                self.ready_frame(tty, "main")
                tty.send(b"s")
                shown = visible(tty, "Enter " + lang("key.apply"), columns=67)
                self.ready_frame(tty, "skill")
                positions = [shown.index(label) for label in (lang("skill.shared"), *list(state.AGENTS.values())[2:])]
                self.assertEqual(positions, sorted(positions))
                tty.send(DOWN * 2)
                visible(tty, "❯ Kimi Code", "[◯]", lang("help.skill.covered", agents=lang("skill.shared")),
                        lang("key.name.space") + " " + lang("key.install"), columns=67)
                tty.send(RIGHT)
                visible(tty, "[◯]", lang("help.skill.absent"), columns=67)
                tty.send(ESC)
                visible(tty, "❯ [S] " + lang("menu.skill"), columns=67)
                tty.send(ESC)
                self.assert_restored(tty)

    def test_skill_that_changed_after_it_was_marked_is_left_alone(self):
        afk, _ = self.preference_fixture()
        (self.fake / "home/.claude").mkdir()
        folder = self.project_folder()
        with self.skill_panel(afk, folder) as (tty, _):
            tty.send(b" " + RIGHT + b" " + LEFT)
            visible(tty, "[+]", "Pending changes: 2")
            self.assertEqual(self.run_script(afk, "skill", "install", "--agent", "claude",
                                             "--project", str(folder)).returncode, 0)
            edited = folder / ".claude/skills/afk-bt/SKILL.md"
            edited.write_text("User edit\n")
            self.write("calls", "")
            tty.send(ENTER)
            shown = self.ready_frame(tty, "skill", "The skill state changed.")
            self.assertRegex(shown, r"❯ Claude Code +\+ +\[!\]")
            self.assertEqual(self.skill_changes(), [])
            self.assertEqual(edited.read_text(), "User edit\n")
            tty.send(ENTER)
            self.ready_frame(tty, "skill", "Applied 1 change.")
            self.assertEqual(self.skill_changes(), ["skill install --agent claude"])
            self.close_grid(tty)

    @unittest.skipUnless(shutil.which("git"), "needs git")
    def test_grid_asks_once_whether_to_exclude_the_folder_copies_from_git(self):
        afk, _ = self.preference_fixture()
        for code in ("en", "es"):
            folder = self.project_folder("project-" + code)
            subprocess.run(["git", "init", "-q", str(folder)], check=True, env=self.env)
            exclude = folder / ".git/info/exclude"
            before = exclude.read_bytes() if exclude.exists() else None
            self.write("calls", "")
            with self.subTest(language=code), self.skill_panel(afk, folder, code) as (tty, lang):
                note = lang("skill.tracked")
                tty.send(RIGHT + b" " + DOWN + b" ")
                visible(tty, "❯ " + lang("skill.shared"), lang("skill.pending", count=2, added=2, removed=0))
                question = (lang("question.exclude.title"), lang("question.exclude.detail"),
                            "❯ " + lang("question.exclude.keep"), lang("action.skill.applied", count=2))
                tty.send(ENTER)
                self.ready_frame(tty, "skill", *question)
                self.assertIn("Esc " + lang("key.cancel"), visible(tty, *question))
                tty.send(ENTER)
                visible(tty, "❯ " + lang("skill.shared"), "[◉]", lang("help.skill.current"), note)
                self.assertNotIn("--git-exclude", self.read("calls"))
                self.assertEqual(exclude.read_bytes() if exclude.exists() else None, before)
                tty.send(b" " + UP + b" " + ENTER)
                self.assertNotIn(note, self.ready_frame(tty, "skill", "[◯]", lang("action.skill.applied", count=2)))
                tty.send(b" " + DOWN + b" " + ENTER)
                self.ready_frame(tty, "skill", *question)
                tty.send(RIGHT + ENTER)
                self.ready_frame(tty, "skill", "❯ " + lang("skill.shared"), "[◉]", lang("action.skill.excluded"))
                for agent in (".claude", ".agents"):
                    subprocess.run(["git", "-C", str(folder), "check-ignore", "-q", f"{agent}/skills/afk-bt"],
                                   check=True, env=self.env)
                self.assertEqual(self.skill_changes()[-2:], [
                    f"skill install --agent {agent} --project {os.path.realpath(folder)} --git-exclude"
                    for agent in ("claude", "agents")])
                tty.send(UP)
                self.assertNotIn(note, visible(tty, "❯ Claude Code", "[◉]", lang("help.skill.current")))
                self.close_grid(tty, lang)

    @unittest.skipUnless(shutil.which("git"), "needs git")
    def test_grid_does_not_ask_about_a_copy_that_git_already_has(self):
        afk, share = self.preference_fixture()
        folder = self.project_folder()
        subprocess.run(["git", "init", "-q", str(folder)], check=True, env=self.env)
        self.assertEqual(self.run_script(afk, "skill", "install", "--agent", "claude",
                                         "--project", str(folder)).returncode, 0)
        subprocess.run(["git", "-C", str(folder), "add", ".claude"], check=True, env=self.env)
        (share / "skill/afk-bt/SKILL.md").write_text("New skill\n")
        for code in ("en", "es"):
            with self.subTest(language=code), self.skill_panel(afk, folder, code) as (tty, lang):
                if code == "en":
                    tty.send(RIGHT + b" " + ENTER)
                    self.ready_frame(tty, "skill", "[◉]", lang("action.skill.applied-one"), lang("skill.committed"))
                    tty.send(LEFT)
                    wait_for_frame(tty, lambda frame: "[·]" in frame and lang("skill.committed") not in frame)
                tty.send(RIGHT)
                visible(tty, "[◉]", lang("help.skill.current"), lang("skill.committed"))
                self.close_grid(tty, lang)
        self.assertNotIn("--git-exclude", self.read("calls"))

    @unittest.skipUnless(shutil.which("git"), "needs git")
    def test_grid_reports_when_the_copy_could_not_be_excluded(self):
        afk, _ = self.preference_fixture()
        folder = self.project_folder()
        subprocess.run(["git", "init", "-q", str(folder)], check=True, env=self.env)
        exclude = folder / ".git/info/exclude"
        exclude.unlink(missing_ok=True)
        exclude.parent.mkdir(exist_ok=True)
        exclude.symlink_to(self.fake / "elsewhere")
        with self.skill_panel(afk, folder) as (tty, _):
            tty.send(RIGHT + b" " + ENTER)
            self.ready_frame(tty, "skill", "Exclude it from git in this folder?", "❯ No")
            tty.send(RIGHT + ENTER)
            self.ready_frame(tty, "skill", "[◉]", "Could not complete afk skill install", "not excluded from git")
            tty.send(LEFT + RIGHT)
            visible(tty, "[◉]", "Git does not ignore it")
            self.close_grid(tty)
        self.assertFalse((self.fake / "elsewhere").exists())

    def test_unreadable_folder_column_is_reported_and_leaves_the_user_column_working(self):
        afk, _ = self.preference_fixture()
        (self.fake / "home/.claude").mkdir()
        folder = self.project_folder()
        afk.write_text(afk.read_text().replace(
            "  skill) exec", '''  skill)
    if [[ $* == *--project* ]]; then
      if [[ -e $FAKE/bad-json ]]; then echo '{"claude": {"state": "current"}}'; exit 0; fi
      echo "Folder failure" >&2
      exit 1
    fi
    exec'''))
        with self.skill_panel(afk, folder) as (tty, _):
            shown = visible(tty, "Could not complete afk skill status --json --project", "Folder failure")
            self.assertRegex(shown, r"❯ Claude Code +\[◯\] +·\n")
            self.write("bad-json", "")
            tty.send(ESC)
            visible(tty, "❯ [S] Agent skill", "Unavailable")
            tty.send(ENTER)
            self.ready_frame(tty, "skill", "Could not complete afk skill status --json --project")
            tty.send(RIGHT + b" ")
            visible(tty, "[·]", "Could not read the skill state.")
            tty.send(LEFT + b" " + ENTER)
            self.ready_frame(tty, "skill", "[◉]", "Applied 1 change.")
            self.close_grid(tty)

    def test_skill_does_not_report_a_successful_change_until_it_reads_it_back(self):
        afk, _ = self.preference_fixture()
        for name in (".claude", ".agents", ".kimi-code"):
            (self.fake / "home" / name).mkdir()
        folder = self.project_folder()
        # Only the change for the shared folder goes wrong, between two others.
        afk.write_text(afk.read_text().replace(
            '  skill) exec', '''  skill)
    if [[ $1 == install && $3 == agents ]]; then
      [[ ! -e "$FAKE/failed-skill" ]] || { echo "Skill install failed" >&2; exit 1; }
      echo "Installed the skill"
      exit 0
    fi
    exec''',
        ))
        shared, kimi = "skill install --agent agents", "skill install --agent kimi"
        with self.skill_panel(afk, folder) as (tty, _):
            tty.send(b" " + DOWN + b" " + DOWN + b" ")
            visible(tty, "❯ Kimi Code", "Pending changes: 3")
            tty.send(ENTER)
            shown = self.ready_frame(tty, "skill", "Could not verify the change to the skill.", "Enter apply 2")
            self.assertRegex(shown, r"   Claude Code +◉ .*\n ❯ Shared \(\.agents\) +\[\+\] .*\n   Kimi Code +\+ ")
            self.assertEqual(self.skill_changes(), ["skill install --agent claude", shared])
            self.write("failed-skill", "")
            tty.send(ENTER)
            self.ready_frame(tty, "skill", "Could not complete " + "afk " + shared, "Skill install failed", "Enter apply 2")
            (self.fake / "home/.agents").rmdir()
            tty.send(ENTER)
            self.ready_frame(tty, "skill", "Could not find ~/.agents, ~/.codex or ~/.gemini.", "❯ Shared (.agents)", "Enter apply 1")
            self.assertEqual(self.skill_changes(), ["skill install --agent claude", shared, shared])
            tty.send(ENTER)
            self.ready_frame(tty, "skill", "Applied 1 change.")
            self.assertEqual(self.skill_changes()[-1], kimi)
            self.assertIn("2 installed", self.close_grid(tty))

    def test_menu_opens_and_arrows_move_the_color_and_cursor(self):
        with self.panel() as tty:
            shown = self.expect_main(tty)
            self.assertIn("● PROTECTED", shown)
            self.assertIn("❯     Activity", shown)
            self.assertIn(b"38;2;59;130;246", tty.data)
            tty.send(UP)
            visible(tty, "❯ [B] Turn the lock off")
            tty.send(UP)
            visible(tty, "❯ [Q] Exit")
            self.assertIn(b"38;2;202;138;4", tty.data)
            tty.send(DOWN * 2 + RIGHT + ENTER)
            visible(tty, "History is empty.", "Esc back")
            tty.send(ESC)
            visible(tty, "❯     Activity", "Esc exit")
            self.assertEqual(tty.data.count(ALT_IN), 1)
            self.assertEqual(tty.data.count(ALT_OUT), 0)
            tty.send(b"Q")
            self.assert_restored(tty)
        self.assertNotRegex(self.read("calls"), r"systemctl (start|stop)")

    def test_initial_status_is_read_after_settings_and_explains_a_missing_state(self):
        self.add_command("timeout", 'if [[ $* == "-s KILL 1 systemctl is-active -q afk-bt.service" ]]; then\n'
                         '  echo damaged > "$AFK_RUN_DIR/state"\nfi\nexec /usr/bin/timeout "$@"')
        with self.panel() as tty:
            shown = self.expect_main(tty)
            self.assertIn("▲ NOT PROTECTED", shown)
            self.assertIn("The service state is missing or invalid.", shown)
            self.assertNotIn("Looking for the phone", shown)
            self.assertNotIn("will lock", shown)
            tty.send(ESC)
            self.assert_restored(tty)

    def test_idle_refresh_redraws_only_changes_preserves_focus_and_shows_query_failure(self):
        afk = self.copy_command()
        afk.write_text(afk.read_text().replace("status_json; exit;", '''
          if [ -e "$FAKE/observe" ]; then echo queried > "$FAKE/queries"; fi
          if [ -e "$FAKE/fail-status" ]; then exit 1; fi
          status_json; exit
        '''))
        with fifo(self.fake / "queries") as queries, self.panel(commands=[afk]) as tty:
            self.expect_main(tty)
            tty.send(DOWN)
            visible(tty, "❯ [A] Settings")
            self.write("observe", "")
            for _ in range(2):
                self.assertTrue(select.select([queries], [], [], 20)[0], "No idle status query")
                self.assertEqual(queries.readline(), b"queried\n")
            self.write("run/state", "present 5 5\n")
            visible(tty, "▲ NOT PROTECTED", "❯ [A] Settings", "[Q] Exit")
            self.assertEqual(tty_text(tty.data).count("● PROTECTED"), 1)
            self.write("fail-status", "")
            visible(tty, "○ UNKNOWN", "❯ [A] Settings")
            tty.send(ESC)
            self.assert_restored(tty)

    def test_running_menu_refreshes_when_the_service_fails(self):
        with self.panel() as tty:
            self.assertIn("● PROTECTED", self.expect_main(tty))
            self.write("service-properties", "ActiveState=failed\nSubState=failed\n")
            visible(tty, "▲ NOT PROTECTED", "The lock service failed.", "See afk log for the reason.",
                    "[B] Turn the lock on", "❯     Activity")
            tty.send(ESC)
            self.assert_restored(tty)

    def test_escape_control_c_and_enter_cancel_a_running_refresh_and_its_command(self):
        self.add_command("systemctl",
                         'if [[ $1 == show && -e "$FAKE/hold-query" ]]; then\n'
                         '  echo "$$" > "$FAKE/query-started"\n'
                         '  read -r -t 30 release <> "$FAKE/release-query" || exit 1\n'
                         'fi\n' + scripts.FAKES["systemctl"])
        self.add_command("timeout",
                         'if [[ $* == "--foreground -k 1 3 systemctl show -p ActiveState,SubState afk-bt.service" ]]; then\n'
                         '  shift 4; exec /usr/bin/timeout --foreground -k 1 30 "$@"\n'
                         'fi\nexec /usr/bin/timeout "$@"')
        for keys in (ESC, CTRL_C, ENTER):
            with self.subTest(keys=keys):
                for name in ("release-query", "query-started"):
                    (self.fake / name).unlink(missing_ok=True)
                with (fifo(self.fake / "release-query") as release,
                      fifo(self.fake / "query-started") as started, self.panel() as tty):
                    try:
                        self.expect_main(tty)
                        self.write("hold-query", "")
                        self.assertTrue(select.select([started], [], [], 20)[0], "No idle status query")
                        pid = int(started.readline())
                        tty.send(keys)
                        if keys == ENTER:
                            visible(tty, "There are no recent events.")
                            self.assert_stopped(pid)
                            (self.fake / "hold-query").unlink()
                            tty.send(ESC)
                            self.expect_main(tty)
                            tty.send(ESC)
                        self.assert_restored(tty)
                        self.assert_stopped(pid)
                    finally:
                        (self.fake / "hold-query").unlink(missing_ok=True)
                        release.write(b"ready\n")

    def assert_stopped(self, pid):
        deadline = time.monotonic() + 20
        while True:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return
            self.assertLess(time.monotonic(), deadline, f"Process {pid} was not reaped")
            time.sleep(0.02)

    def test_keys_pasted_before_the_main_question_cannot_switch_the_lock(self):
        self.add_command("timeout", 'if [[ $* == "-s KILL 1 systemctl is-active -q afk-bt.service" ]]; then\n'
                         '  read -r -t 25 ready <> "$FAKE/config-ready" || exit 1\n'
                         'fi\nexec /usr/bin/timeout "$@"')
        with fifo(self.fake / "config-ready") as ready, self.panel() as tty:
            tty.expect("Checking the lock")
            tty.send(b"b" + ENTER)
            ready.write(b"ready\n")
            shown = self.expect_main(tty)
            self.assertIn("❯     Activity", shown)
            tty.send(DOWN)
            visible(tty, "❯ [A] Settings")
            tty.send(ESC)
            self.assert_restored(tty)
        self.assertNotIn("systemctl stop", self.read("calls"))

    def test_split_navigation_sequences_cannot_choose_a_menu_action(self):
        sequences = [ESC + prefix + bytes([key]) for prefix in (b"[", b"O") for key in b"ABCDHF"]
        sequences += [ESC + b"[" + bytes([key]) + b"~" for key in b"145678"]
        sequences += [ESC + b"OS", ESC + b"[117u"]
        with self.panel() as tty:
            self.expect_main(tty)
            for sequence in sequences:
                for split in range(1, len(sequence)):
                    tty.send(b"l")
                    visible(tty, "Language", "Esc back")
                    start = time.monotonic()
                    tty.send(sequence[:split])
                    self.expect_main(tty)
                    self.assertGreater(time.monotonic() - start, 0.05, (sequence, split))
                    tty.send(sequence[split:] + DOWN)
                    visible(tty, "❯ [S] Agent skill")
                    self.assertNotRegex(self.read("calls"), r"systemctl (start|stop)")
            tty.send(ESC)
            self.assert_restored(tty)

    def test_broken_prefixes_never_free_the_last_letter_of_a_sequence(self):
        with self.panel() as tty:
            for pieces in ((b"[", ESC, b"[B"), (b"O", ESC, b"[B"), (b"[", DOWN, ESC), (ESC + b"[", b"[B")):
                self.expect_main(tty)
                tty.send(b"l")
                visible(tty, "Language", "Esc back")
                for piece in pieces:
                    tty.send(piece)
                    deadline = time.monotonic() + 0.15
                    while time.monotonic() < deadline:
                        tty.read(0.02)
            self.expect_main(tty)
            tty.send(b"q")
            self.assert_restored(tty)
        self.assertNotRegex(self.read("calls"), r"systemctl (start|stop)")

    def test_failed_refresh_keeps_the_menu_and_the_draft(self):
        afk = self.copy_command()
        afk.write_text(afk.read_text().replace("1:--json) config_json; exit ;;", '''1:--json)
            if [[ -e $FAKE/fail-config ]]; then
              echo failed >> "$FAKE/failures"
              echo unavailable >&2
              exit 1
            fi
            config_json; exit ;;
        '''))
        with self.panel(commands=[afk]) as tty:
            self.expect_main(tty)
            self.enter_settings(tty)
            tty.send(RIGHT)
            visible(tty, "Enter save 1")
            self.write("fail-config", "")
            deadline = time.monotonic() + 25
            while not (self.fake / "failures").exists() or self.read("failures").count("\n") < 2:
                self.assertLess(time.monotonic(), deadline)
                tty.read(0.1)
            (self.fake / "fail-config").unlink()
            tty.send(ENTER)
            visible(tty, "Saved 1 change.")
            tty.send(ESC)
            self.expect_main(tty)
            tty.send(ESC)
            self.assert_restored(tty)

    def test_question_is_answered_only_after_it_was_drawn(self):
        with self.panel() as tty:
            self.expect_main(tty)
            self.enter_settings(tty)
            tty.send(END + b"0" + ENTER)
            visible(tty, "Enter save 1")
            fcntl.ioctl(tty.slave, termios.TIOCSWINSZ, struct.pack("HHHH", 6, 20, 0, 0))
            tty.send(ENTER)
            visible(tty, "Use a larger", columns=20, rows=6)
            tty.send(RIGHT + ENTER)
            fcntl.ioctl(tty.slave, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 80, 0, 0))
            visible(tty, "❯ Keep editing")
            tty.send(ESC)
            visible(tty, "Enter save 1")
            tty.send(ESC)
            visible(tty, "Unsaved changes: 1.")
            tty.send(RIGHT + ENTER)
            self.expect_main(tty)
            tty.send(ESC)
            self.assert_restored(tty)
        self.assertNotIn("set-config", self.read("calls"))

    def test_split_sequence_started_while_busy_stays_ignored_after_the_switch(self):
        self.add_command("systemctl", 'if [[ $1 == stop ]]; then\n'
                         '  read -r -t 25 ready <> "$FAKE/release-switch" || exit 1\n'
                         '  rm "$FAKE/active"\nfi\n' + scripts.FAKES["systemctl"])
        with fifo(self.fake / "release-switch") as release, self.panel() as tty:
            self.expect_main(tty)
            tty.send(b"b")
            visible(tty, "Turning the lock off")
            tty.send(ESC + b"[")
            # The prefix must outlast the VT100 parser's Escape timeout.
            deadline = time.monotonic() + 0.15
            while time.monotonic() < deadline:
                tty.read(max(0, deadline - time.monotonic()))
            release.write(b"ready\n")
            visible(tty, "Turned the lock off.", "○ OFF")
            tty.send(b"B" + DOWN)
            visible(tty, "❯ [A] Settings")
            tty.send(ESC)
            self.assert_restored(tty)
        self.assertNotIn("systemctl start", self.read("calls"))

    def test_input_is_discarded_at_the_first_ready_frame_and_after_a_command(self):
        afk = self.copy_command()
        screen = afk.parents[1] / "share/afk-bt/menu/screen.py"
        screen.write_text(screen.read_text().replace("    def draw(self):\n", """    def draw(self):
        directory = os.environ["FAKE"]
        request = directory + "/hold-draw"
        if self.ready and os.path.exists(request):
            with open(request) as marker:
                phase = marker.read()
            if phase == "finished" and (self.menu.notice is None or self.menu.notice[1] != "action.off.done"):
                return self.original_draw()
            os.unlink(request)
            with open(directory + "/draw-started", "w") as started:
                started.write("ready\\n")
            with open(directory + "/release-draw") as release:
                release.readline()
        return self.original_draw()

    def original_draw(self):
"""))
        self.add_command("systemctl", 'if [[ $1 == stop ]]; then rm "$FAKE/active"; fi\n'
                         + scripts.FAKES["systemctl"])
        with (fifo(self.fake / "draw-started") as started,
              fifo(self.fake / "release-draw") as release):
            self.write("hold-draw", "")
            with self.panel(commands=[afk]) as tty:
                try:
                    for phase in ("startup", "after switching"):
                        self.assertTrue(select.select([started], [], [], 20)[0], phase)
                        self.assertEqual(started.readline(), b"ready\n")
                        # Half a paste must not swallow the keys that come after it.
                        tty.send(b"b" + b"\x1b[200~" + b"b" * 3000 + b"\x1b[201~")
                        release.write(b"ready\n")
                        if phase == "startup":
                            self.expect_main(tty)
                        else:
                            visible(tty, "Turned the lock off.")
                        tty.send(DOWN)
                        visible(tty, "❯ [A] Settings")
                        if phase == "startup":
                            self.assertNotIn("systemctl stop", self.read("calls"))
                            self.write("hold-draw", "finished")
                            tty.send(b"b")
                    tty.send(ESC)
                    self.assert_restored(tty)
                finally:
                    release.write(b"ready\n")
        self.assertEqual(self.read("calls").count("systemctl stop"), 1)
        self.assertNotIn("systemctl start", self.read("calls"))

    def test_one_process_group_interrupt_goes_back_once(self):
        with self.panel() as tty:
            self.expect_main(tty)
            tty.send(b"l")
            visible(tty, "Language", "Esc back")
            os.killpg(tty.process.pid, signal.SIGINT)
            self.expect_main(tty)
            tty.send(UP)
            visible(tty, "❯     Change the phone")
            self.enter_settings(tty)
            tty.send(b"9")
            visible(tty, "‹ 9 ›", "Enter accept")
            tty.send(CTRL_C * 3)
            visible(tty, "‹ 5 ›", "Enter save")
            tty.send(ESC)
            self.expect_main(tty)
            tty.send(ESC)
            self.assert_restored(tty)

    def test_control_z_leaves_like_escape(self):
        with self.panel() as tty:
            self.expect_main(tty)
            self.enter_settings(tty)
            tty.send(b"\x1a")
            visible(tty, "❯ [A] Settings", "Esc exit")
            tty.send(b"\x1a")
            self.assert_restored(tty)

    def test_refresh_never_puts_the_opposite_switch_under_the_cursor(self):
        self.add_command("systemctl", 'if [ "$1" = stop ]; then rm "$FAKE/active"; fi\n' + scripts.FAKES["systemctl"])
        with self.panel() as tty:
            self.expect_main(tty)
            tty.send(b"b")
            visible(tty, "Turned the lock off.", "❯     Activity")
            tty.send(UP)
            visible(tty, "❯ [B] Turn the lock on")
            self.write("active", "")
            redraw = visible(tty, "● PROTECTED", "❯     Activity")
            self.assertNotIn("Turned the lock off", redraw)
            tty.send(ESC)
            self.assert_restored(tty)

    def test_typeahead_from_one_question_does_not_answer_the_next(self):
        with self.panel() as tty:
            self.expect_main(tty)
            tty.send(b"a" + ENTER * 2)
            visible(tty, "❯ Failures before locking", "Enter save", "From 2 to 20.")
            tty.send(DOWN)
            shown = visible(tty, "❯ Seconds between pings")
            self.assertNotIn("No changes to save.", shown)
            tty.send(ESC)
            self.expect_main(tty)
            tty.send(ESC)
            self.assert_restored(tty)

    def test_control_c_and_queued_keys_during_a_switch_do_not_interrupt_or_choose(self):
        self.add_command("systemctl", 'if [ "$1" = stop ]; then\n'
                         '  trap \'echo "Switch interrupted"; exit 1\' INT\n'
                         '  echo ready > "$FAKE/switch-started"\n'
                         '  read -r -t 25 ready <> "$FAKE/release-switch" || exit 1\n'
                         '  rm "$FAKE/active"\nfi\n' + scripts.FAKES["systemctl"])
        with (fifo(self.fake / "switch-started") as started,
              fifo(self.fake / "release-switch") as release, self.panel() as tty):
            self.expect_main(tty)
            tty.send(b"b")
            visible(tty, "Turning the lock off")
            self.assertTrue(select.select([started], [], [], 20)[0], "Switch did not start")
            self.assertEqual(started.readline(), b"ready\n")
            tty.send(CTRL_C + ENTER + b"q")
            release.write(b"ready\n")
            shown = visible(tty, "Turned the lock off.", "❯     Activity", "○ OFF")
            self.assertNotIn("Switch interrupted", shown)
            tty.send(ESC)
            self.assert_restored(tty)
        self.assertFalse((self.fake / "active").exists())
        self.assertNotIn("journalctl", self.read("calls"))

    def test_successful_slow_switch_reads_the_real_state_and_moves_to_activity(self):
        gate = self.fake / "release"
        self.add_command(
            "systemctl", 'if [[ $1 == stop ]]; then\n'
            '  read -r -t 30 ready <> "$FAKE/release" || exit 1; rm "$FAKE/active"\n'
            'fi\n' + scripts.FAKES["systemctl"],
        )
        with fifo(gate) as release, self.panel() as tty:
            before = self.expect_main(tty)
            tty.send(UP + ENTER)
            pending = visible(tty, "Turning the lock off")
            self.assertTrue((self.fake / "active").exists())
            release.write(b"ready\n")
            after = visible(tty, "Turned the lock off.", "❯     Activity", "○ OFF")
            for label in ("Activity", "[A] Settings", "[Q] Exit"):
                self.assertEqual([next(i for i, line in enumerate(frame.splitlines()) if label in line)
                                  for frame in (before, pending, after)].count(
                                      next(i for i, line in enumerate(before.splitlines()) if label in line)), 3)
            tty.send(ENTER)
            visible(tty, "There are no recent events.")
            tty.send(CTRL_C)
            visible(tty, "❯     Activity", "Esc exit")
            tty.send(CTRL_C)
            self.assert_restored(tty)
        self.assertIn("systemctl stop", self.read("calls"))
        self.assertNotIn("systemctl start", self.read("calls"))

    def test_switch_error_shows_command_diagnostic_and_real_state(self):
        self.write("denied", "")
        with self.panel() as tty:
            self.expect_main(tty)
            tty.send(b"B")
            visible(tty, "Could not complete afk off", "is the polkit rule installed?", "● PROTECTED")
            tty.send(ESC)
            self.assert_restored(tty)

    def test_switch_shows_checking_with_the_same_options_until_the_state_is_known(self):
        self.add_command("systemctl", 'if [[ $1 == stop ]]; then rm "$FAKE/active"; fi\n'
                         + scripts.FAKES["systemctl"])
        self.add_command("notify-send", 'read -r -t 25 ready <> "$FAKE/release-notice"')
        with fifo(self.fake / "release-notice") as release:
            for code in ("en", "es"):
                self.write("active", "")
                lang = partial(locales.translate, LANGUAGES, code)
                with self.panel(AFK_LANG=code) as tty:
                    self.expect_main(tty, lang)
                    tty.send(b"b")
                    shown = visible(tty, "○ " + lang("state.checking"), lang("action.off.working"))
                    self.assertIn("[B] " + lang("menu.off"), shown)
                    self.assertIn("[A] " + lang("menu.settings"), shown)
                    self.assertNotIn(lang("state.protected"), shown)
                    release.write(b"ready\n")
                    visible(tty, "○ " + lang("state.off"), lang("action.off.done"))
                    self.assertNotIn(lang("state.protected"), tty_text(tty.data[tty.position:]))
                    tty.send(ESC)
                    self.assert_restored(tty)

    def test_returning_from_settings_never_draws_stale_protection(self):
        with self.panel() as tty:
            self.expect_main(tty)
            self.enter_settings(tty)
            (self.fake / "active").unlink()
            self.wait_for_refresh(tty)
            tty.send(ESC)
            visible(tty, "○ OFF", "Esc exit")
            self.assertNotIn("PROTECTED", tty_text(tty.data[tty.position:]))
            tty.send(ESC)
            self.assert_restored(tty)

    def test_old_status_becomes_checking_while_a_query_is_still_running(self):
        afk = self.copy_command()
        afk.write_text(afk.read_text().replace("status_json; exit;", '''
            if [[ -e $FAKE/hold-status ]]; then
              read -r -t 25 release <> "$FAKE/release-status" || exit 1
            fi
            status_json; exit
        '''))
        with fifo(self.fake / "release-status") as release, self.panel(commands=[afk]) as tty:
            self.expect_main(tty)
            self.write("hold-status", "")
            shown = visible(tty, "○ CHECKING", "Esc exit", "[B] Turn the lock off")
            self.assertNotIn("PROTECTED", shown)
            (self.fake / "hold-status").unlink()
            release.write(b"ready\n")
            visible(tty, "● PROTECTED")
            tty.send(ESC)
            self.assert_restored(tty)

    def test_comparison_refreshes_the_current_limit_and_times_without_moving_the_cursor(self):
        self.history.write_text(absence(NOW, 7, locked=5, returned=NOW + 180))
        with self.panel(TZ="UTC") as tty:
            self.open_history(tty, ENGLISH, b"c")
            visible(tty, "75 s", "current", "This is the limit in use.")
            self.write_settings("FAILURES=6\nINTERVAL=20\n")
            self.write("run/state", "present 0 6\n")
            shown = visible(tty, "125 s", "150 s", "Locks 25 s sooner.")
            self.assertRegex(shown, r"❯ +5 +125 s")
            self.assertRegex(shown, r"\n +6 +150 s .*● current")
            tty.send(ESC)
            visible(tty, "Locks after 6 failures, in about 150 s.", "6 failures · 150 s", "Esc exit")
            tty.send(ESC)
            self.assert_restored(tty)

    def test_switch_requires_the_expected_state_even_if_the_command_succeeded(self):
        self.add_command("sleep", ":")
        for action, header, output in (
            ("off", "● PROTECTED", "OFF until turned on again"), ("on", "○ OFF", "OFF"),
        ):
            with self.subTest(action=action):
                if action == "on":
                    (self.fake / "active").unlink()
                with self.panel() as tty:
                    self.expect_main(tty)
                    tty.send(b"b")
                    shown = visible(tty, f"Could not complete afk {action}", header, "\n " + output)
                    self.assertNotIn(f"Turned the lock {action}.", shown)
                    tty.send(ESC)
                    self.assert_restored(tty)

    def test_settings_use_current_values_and_save_only_the_two_draft_entries(self):
        with self.panel() as tty:
            self.expect_main(tty)
            self.write_settings("FAILURES=9\n")
            self.assertIn("135 s", self.enter_settings(tty))
            tty.send(b"6" + ENTER + DOWN + RIGHT)
            visible(tty, "* before 9", "* before 10 s", "Enter save 2", "Locks in about 120 s")
            self.write_settings("FAILURES=9\nWARN_AFTER=60\n")
            visible(tty, "60 s", "* before 9", "* before 10 s", "Enter save 2")
            tty.send(ENTER)
            visible(tty, "Saved 2 changes.", "60 s")
            self.assertEqual(self.settings.read_text(), "FAILURES=6\nINTERVAL=15\nWARN_AFTER=60\n")
            self.assertEqual(self.read("calls").count("pkexec "), 1)
            self.assertIn("FAILURES 6 INTERVAL 15", self.read("calls"))
            tty.send(ESC)
            visible(tty, "❯ [A] Settings", "Esc exit")
            tty.send(ESC)
            self.assert_restored(tty)

    def test_settings_invalid_value_leaving_an_edit_and_switching_a_boolean(self):
        with self.panel() as tty:
            self.expect_main(tty)
            self.assertIn("75 s", self.enter_settings(tty))
            tty.send(b"999" + ENTER)
            visible(tty, "Enter a whole number from 2 to 20.", "‹ 999 ›", "Enter accept")
            self.assertFalse(self.settings.exists())
            tty.send(ESC)
            visible(tty, "❯ Failures before locking", "‹ 5 ›")
            tty.send(b"6" + ENTER)
            visible(tty, "Enter save 1", "* before 5")
            tty.send(DOWN * 3 + b" ")
            visible(tty, "● Yes  ○ No", "Enter save 2")
            tty.send(ENTER)
            visible(tty, "Saved 2 changes.")
            self.assertEqual(self.settings.read_text(), "FAILURES=6\nLOCK_ON_BLUETOOTH_FAILURE=yes\n")
            tty.send(ESC)
            visible(tty, "❯ [A] Settings", "Esc exit")
            tty.send(ESC)
            self.assert_restored(tty)

    def test_failed_save_keeps_the_draft_for_retry_and_unverified_save_never_reports_success(self):
        helper = scripts.FAKES["pkexec"]
        self.add_command("pkexec", 'if [ -e "$FAKE/deny-write" ]; then echo "Permission denied" >&2; exit 1; fi\n'
                         'if [ -e "$FAKE/fake-write" ]; then echo changed; exit 0; fi\n' + helper)
        with self.panel() as tty:
            self.expect_main(tty)
            self.enter_settings(tty)
            self.write("deny-write", "")
            tty.send(RIGHT + ENTER)
            visible(tty, "Could not complete afk config set FAILURES 6", "Permission denied", "Enter save 1")
            (self.fake / "deny-write").unlink()
            self.write("fake-write", "")
            tty.send(ENTER)
            shown = visible(tty, "Could not verify the saved settings", "Enter save 1")
            self.assertNotIn("Saved 1 change", shown)
            (self.fake / "fake-write").unlink()
            tty.send(ENTER)
            visible(tty, "Saved 1 change.")
            tty.send(ESC)
            self.expect_main(tty)
            tty.send(ESC)
            self.assert_restored(tty)

    def test_save_removes_a_missing_setting_and_leaves_the_rest_for_the_next_save(self):
        afk = self.copy_command()
        afk.write_text(afk.read_text().replace("1:--json) config_json; exit ;;", '''1:--json)
          if [[ -e $FAKE/omit-interval ]]; then
            config_json | "$AFK_PYTHON" -c 'import json, sys; data = json.load(sys.stdin); del data["INTERVAL"]; print(json.dumps(data))'
          else config_json; fi
          exit ;;'''))
        with self.panel(commands=[afk]) as tty:
            self.expect_main(tty)
            self.enter_settings(tty)
            tty.send(RIGHT + DOWN + RIGHT)
            visible(tty, "Enter save 2", "* before 10 s")
            self.write("omit-interval", "")
            tty.send(ENTER)
            shown = visible(tty, "Settings no longer available: INTERVAL.", "Enter save 1")
            self.assertNotIn("Seconds between pings", shown)
            self.assertNotIn("pkexec ", self.read("calls"))
            tty.send(ENTER)
            visible(tty, "Saved 1 change.")
            self.assertEqual(self.settings.read_text(), "FAILURES=6\n")
            tty.send(ESC)
            self.expect_main(tty)
            tty.send(ESC)
            self.assert_restored(tty)

    def test_already_saved_values_do_not_count_as_changes(self):
        for phase in ("before reading", "before writing", "history already off"):
            with self.subTest(phase=phase):
                self.write_settings("FAILURES=5\n")
                self.write("calls", "")
                if phase == "before writing":
                    self.add_command("pkexec", 'printf "FAILURES=6\\n" > "$AFK_ROOT/etc/afk-bt/settings"\n'
                                     + scripts.FAKES["pkexec"])
                with self.panel() as tty:
                    self.expect_main(tty)
                    self.enter_settings(tty)
                    history = phase == "history already off"
                    tty.send(END + b"0" + ENTER if history else RIGHT)
                    visible(tty, "Enter save 1")
                    if phase == "before reading":
                        self.write_settings("FAILURES=6\n")
                    if history:
                        self.write_settings("FAILURES=5\nHISTORY_DAYS=0\n")
                    tty.send(ENTER)
                    visible(tty, "No changes to save.", "‹ 0 d ›" if history else "‹ 6 ›", "Enter save   Esc back")
                    self.assertEqual(self.read("calls").count("pkexec "), int(phase == "before writing"))
                    tty.send(ESC)
                    self.expect_main(tty)
                    tty.send(ESC)
                    self.assert_restored(tty)
    def test_returns_from_events_and_language_and_translates_the_next_screen(self):
        self.write("journal", journal(
            (1, "Phone present: armed", "first"),
            (8, "No answer from phone (1/1) after 5s: Host is down", "first"),
            (8, "Sessions locked", "first"), (22, "Phone present: armed", "first"),
        ))
        lang = partial(locales.translate, LANGUAGES, "es")
        with self.panel(TZ="UTC") as tty:
            self.expect_main(tty)
            tty.send(b"E")
            visible(tty, "The phone answered 14 s after the lock.", "1970-01-01 00:00:22", "Esc back")
            tty.send(b"b" + DOWN * 2)
            visible(tty, "Host is down", "1970-01-01 00:00:08", "● PROTECTED")
            tty.send(ESC)
            visible(tty, "❯     Activity", "Esc exit")
            tty.send(b"l")
            visible(tty, LANGUAGES["es"]["language"], "Esc back")
            tty.send(ESC)
            visible(tty, "❯ [L] Language", "Esc exit")
            tty.send(ENTER)
            visible(tty, LANGUAGES["es"]["language"], "Enter choose")
            tty.send(DOWN + ENTER)
            self.expect_main(tty, lang)
            tty.send(ESC)
            self.assert_restored(tty)
        self.assertEqual(self.read("home/.config/afk-bt/language"), "es\n")
        self.assertNotIn("systemctl stop", self.read("calls"))

    def test_events_distinguishes_no_journal_access_from_no_events(self):
        for notice, script in (
            ("There are no recent events.", 'echo "No journal files were found." >&2'),
            ("Could not read the journal.", 'echo "Permission denied" >&2; exit 1'),
        ):
            with self.subTest(notice=notice):
                self.add_command("journalctl", script)
                with self.panel() as tty:
                    self.expect_main(tty)
                    tty.send(b"e")
                    visible(tty, notice, "Esc back")
                    if "Permission denied" in script:
                        visible(tty, "afk log --no-pager -o json -n 200", "Permission denied")
                    tty.send(ESC)
                    self.expect_main(tty)
                    tty.send(ESC)
                    self.assert_restored(tty)
        self.assertIn("journalctl -u afk-bt.service -n 50 --no-pager -o json -n 200", self.read("calls"))

    def open_history(self, tty, text, view_key=b"h"):
        self.expect_main(tty, text)
        for attempt in range(3):
            # On a loaded machine the first key can still arrive too early. Repeating it changes nothing.
            tty.send(view_key)
            try:
                return wait_for_frame(tty, lambda frame: text("menu.activity") in frame
                                      and "Esc " + text("key.back") in frame, timeout=8)
            except AssertionError:
                if attempt == 2:
                    raise

    def test_history_marks_and_undoes_a_lock_with_the_same_cursor_and_updates_counts(self):
        self.history.write_text(absence(NOW, 5, locked=5, returned=NOW + 800)
                                + absence(NOW + 1200, 6, locked=5, returned=NOW + 1291))
        afk = self.copy_command()
        afk.write_text(afk.read_text().replace(
            "  mark-false) exec", '  mark-false) printf "%s\\n" "$*" >> "$FAKE/mark-calls"; exec',
        ))
        for code in ("en", "es"):
            with self.subTest(language=code), self.panel(commands=[afk], AFK_LANG=code, TZ="UTC") as tty:
                lang = partial(locales.translate, LANGUAGES, code)
                self.open_history(tty, lang)
                visible(tty, lang("history.summary", count=2, false=1))
                tty.send(DOWN)
                row = time.strftime("%Y-%m-%d %H:%M", time.gmtime(NOW + 75))
                visible(tty, f"❯ {row}")
                tty.send(ENTER)
                visible(tty, lang("history.summary", count=2, false=2), lang("history.marked"), f"❯ {row}")
                tty.send(ENTER)
                shown = visible(tty, lang("history.summary", count=2, false=1), f"❯ {row}")
                self.assertNotIn(lang("history.marked"), shown)
                tty.send(b"C")
                shown = visible(tty, lang("history.column.unknown"), lang("history.current"))
                self.assertRegex(shown, r"❯\s+5\s+75 s\s+2\s+1\s+0")
                tty.send(LEFT)
                visible(tty, f"❯ {row}", lang("history.summary", count=2, false=1))
                tty.send(ESC)
                visible(tty, f"❯     {lang('menu.activity')}", "[Q] " + lang("menu.exit"))
                tty.send(ESC)
                self.assert_restored(tty)
        self.assertEqual(self.read("mark-calls"), f"{NOW + 75}\n{NOW + 75} --undo\n" * 2)

    def test_finished_mark_clears_its_progress_notice_when_history_is_turned_off(self):
        self.history.write_text(absence(NOW, 5, locked=5, returned=NOW + 90))
        with self.panel() as tty:
            self.open_history(tty, ENGLISH)
            visible(tty, "1 of 1", "Enter mark false")
            self.write_settings("HISTORY_DAYS=0\n")
            tty.send(ENTER)
            # The terminal can deliver the top of a frame before the line with the notice.
            wait_for_frame(tty, lambda frame: "History is off." in frame and "Esc back" in frame
                           and "Updating the mark" not in frame)
            tty.send(ESC)
            self.expect_main(tty)
            tty.send(ESC)
            self.assert_restored(tty)

    def test_history_distinguishes_off_empty_and_denied_in_both_languages(self):
        afk = self.copy_command()
        afk.write_text(afk.read_text().replace(
            "  stats) history_stats", '''  stats)
  if [[ -e "$FAKE/deny-history" ]]; then echo '{"status":"denied","locks":[]}'; exit 1; fi
  history_stats''',
        ))
        for code, status in product(("en", "es"), ("off", "empty", "denied")):
            with self.subTest(language=code, status=status):
                lang = partial(locales.translate, LANGUAGES, code)
                (self.fake / "deny-history").unlink(missing_ok=True)
                self.write_settings(f"HISTORY_DAYS={0 if status == 'off' else 7}\n")
                if status == "denied":
                    self.write("deny-history", "")
                with self.panel(commands=[afk], AFK_LANG=code) as tty:
                    self.open_history(tty, lang)
                    visible(tty, lang(f"history.{status}"))
                    tty.send(RIGHT)
                    visible(tty, lang(f"history.{status}"), lang("menu.activity"))
                    tty.send(ESC)
                    self.expect_main(tty, lang)
                    tty.send(ESC)
                    self.assert_restored(tty)

    def test_long_history_can_reach_oldest_and_newest_at_eighty_columns(self):
        self.history.write_text("".join(absence(NOW + 3600 * index, 5, locked=5) for index in range(25)))
        newest = time.strftime("%Y-%m-%d %H:%M", time.gmtime(NOW + 75 + 24 * 3600))
        oldest = time.strftime("%Y-%m-%d %H:%M", time.gmtime(NOW + 75))
        for code in ("en", "es"):
            with self.subTest(language=code), self.panel(AFK_LANG=code, TZ="UTC") as tty:
                lang = partial(locales.translate, LANGUAGES, code)
                self.open_history(tty, lang)
                visible(tty, f"❯ {newest}", lang("activity.position", index=1, count=25))
                tty.send(UP)
                visible(tty, f"❯ {oldest}", lang("activity.position", index=25, count=25))
                tty.send(DOWN)
                visible(tty, f"❯ {newest}")
                tty.send(END)
                visible(tty, f"❯ {oldest}")
                tty.send(HOME)
                visible(tty, f"❯ {newest}")
                tty.send(ESC)
                self.expect_main(tty, lang)
                tty.send(ESC)
                self.assert_restored(tty)

    def test_history_explains_unreadable_marks_in_both_languages(self):
        self.history.write_text(absence(NOW, 5, locked=5))
        (self.fake / "home/.local/state/afk-bt/false-locks").mkdir(parents=True)
        for code in ("en", "es"):
            with self.subTest(language=code), self.panel(AFK_LANG=code) as tty:
                lang = partial(locales.translate, LANGUAGES, code)
                self.open_history(tty, lang)
                visible(tty, lang("history.marks-unreadable"))
                tty.send(ESC)
                self.expect_main(tty, lang)
                tty.send(ESC)
                self.assert_restored(tty)

    def test_history_setting_has_its_own_group_and_can_be_disabled_after_confirming(self):
        for code in ("en", "es"):
            with self.subTest(language=code), self.panel(AFK_LANG=code) as tty:
                lang = partial(locales.translate, LANGUAGES, code)
                self.write_settings("HISTORY_DAYS=7\n")
                self.expect_main(tty, lang)
                tty.send(b"a")
                visible(tty, f"── {lang('settings.history')} ──", lang("edit.range", min=2, max=20, default=5))
                tty.send(END)
                visible(tty, f"❯ {lang('setting.HISTORY_DAYS')}")
                tty.send(b"0" + ENTER + ENTER)
                visible(tty, lang("question.history.help"), "❯ " + lang("question.keep"))
                tty.send(ENTER)
                visible(tty, "‹ 0 d ›", "* " + lang("settings.before", value="7 d"))
                self.assertEqual(self.settings.read_text(), "HISTORY_DAYS=7\n")
                tty.send(ENTER)
                visible(tty, lang("question.history.help"), "❯ " + lang("question.keep"))
                for attempt in range(3):
                    # On a loaded machine the keys can arrive before the question accepts them.
                    tty.send(RIGHT + ENTER)
                    try:
                        wait_for_frame(tty, lambda frame: lang("action.config.saved-one") in frame, timeout=8)
                        break
                    except AssertionError:
                        if attempt == 2:
                            raise
                tty.send(ESC)
                self.expect_main(tty, lang)
                tty.send(ESC)
                self.assert_restored(tty)
                self.assertEqual(self.settings.read_text(), "HISTORY_DAYS=0\n")

    def test_unknown_integer_can_be_edited_and_null_value_is_shown(self):
        afk = self.copy_command()
        afk.write_text(afk.read_text().replace(
            "config_json() {",
            '''config_json() {
  printf '{"NEW_SETTING":{"value":%s,"default":3,"type":"integer","min":1,"max":9}}\\n' "$(cat "$FAKE/value")"
  return
''',
        ).replace(
            "set_config() {",
            '''set_config() {
  [[ $1 == NEW_SETTING && $2 == 7 ]] || return 1
  echo "$2" > "$FAKE/value"
  return
''',
        ))
        self.write("value", "null\n")
        with self.panel(commands=[afk]) as tty:
            self.expect_main(tty)
            tty.send(b"a")
            visible(tty, "NEW_SETTING", "Unavailable", "From 1 to 9. Default: 3.")
            tty.send(b"7" + ENTER)
            visible(tty, "Enter save 1")
            tty.send(ENTER)
            visible(tty, "Saved 1 change.")
            tty.send(CTRL_C)
            self.expect_main(tty)
            tty.send(ESC)
            self.assert_restored(tty)
        self.assertEqual(self.read("value"), "7\n")

    def test_added_language_appears_and_can_be_selected_even_with_an_override(self):
        folder = self.fake / "home/.config/afk-bt/locales"
        folder.mkdir(parents=True)
        (folder / "pt.json").write_text(
            '{"language":"New language","texts":{"menu.off":"Stop the lock"}}')
        (folder / "xx.json").write_text("{")
        with self.panel(AFK_LANG="en") as tty:
            self.expect_main(tty)
            tty.send(b"l")
            visible(tty, "New language", "Some language files have problems.", "Run 'afk language'")
            tty.send(DOWN * 2 + ENTER)
            visible(tty, "Stop the lock", "New language", "Esc exit")
            tty.send(ESC)
            self.assert_restored(tty)
        self.assertEqual(self.read("home/.config/afk-bt/language"), "pt\n")

    def test_eighty_columns_and_narrow_no_color_layout_in_both_languages(self):
        for code, columns, plain in product(("en", "es"), (80, 40), (False, True)):
            with self.subTest(language=code, columns=columns, plain=plain):
                lang = partial(locales.translate, LANGUAGES, code)
                env = {"AFK_LANG": code, "NO_COLOR": ""}
                if plain:
                    env["TERM"] = "linux"
                with self.panel(columns=columns, **env) as tty:
                    shown = visible(tty, lang("menu.exit"), "Esc " + lang("key.exit"), columns=columns)
                    self.assertIn(("*" if plain else "●") + " " + lang("state.protected"), shown)
                    self.assertIn(lang("reason.answers"), shown)
                    self.assertIn("75 s", shown)
                    self.assertIn("* " + lang("view.events"), shown)
                    for sgr in re.findall(rb"\x1b\[([0-9;]*)m", tty.data):
                        self.assertTrue(set(sgr.split(b";")) <= {b"", b"0", b"1", b"22", b"24", b"4", b"39", b"49"})
                    logo = (SHARE / "logo/logo.txt").read_text().splitlines()
                    if not plain and columns == 80:
                        self.assertIn(logo[0] + "   ●", shown)
                    elif not plain:
                        self.assertNotIn(logo[-1], shown)
                    tty.send(b"a")
                    visible(tty, lang("setting.FAILURES"), lang("value.seconds", seconds=300),
                            lang("edit.range", min=2, max=20, default=5), columns=columns)
                    tty.send(ESC)
                    visible(tty, "Esc " + lang("key.exit"), columns=columns)
                    tty.send(ESC)
                    self.assert_restored(tty)

    def test_resize_preserves_the_draft_and_number_while_service_state_changes(self):
        self.write("conf", f"BT_MAC={MAC}\nFAILURES=5\n")
        with self.panel() as tty:
            self.expect_main(tty)
            self.enter_settings(tty)
            tty.send(RIGHT + DOWN + b"25")
            visible(tty, "* before 5", "‹ 25 s ›", "Enter accept")
            self.write("denied", "")
            (self.fake / "active").unlink()
            self.wait_for_refresh(tty)
            fcntl.ioctl(tty.slave, termios.TIOCSWINSZ, struct.pack("HHHH", 12, 40, 0, 0))
            visible(tty, "* before 5", "‹ 25 s ›", "Enter accept", columns=40, rows=12)
            tty.send(ENTER)
            visible(tty, "Enter save 2", columns=40, rows=12)
            tty.send(ESC)
            visible(tty, "Unsaved changes: 2.", "Keep editing", columns=40, rows=12)
            tty.send(RIGHT + ENTER)
            visible(tty, "○ OFF", "Esc exit", columns=40, rows=12)
            self.assertNotIn("PROTECTED", tty_text(tty.data[tty.position:]))
            tty.send(ESC)
            self.assert_restored(tty)

    def test_shrunken_history_question_only_accepts_going_back(self):
        with self.panel() as tty:
            self.expect_main(tty)
            self.enter_settings(tty)
            tty.send(END + b"0" + ENTER * 2)
            visible(tty, "❯ Keep editing")
            tty.send(RIGHT)
            visible(tty, "❯ Save and delete")
            fcntl.ioctl(tty.slave, termios.TIOCSWINSZ, struct.pack("HHHH", 6, 20, 0, 0))
            wait_for_frame(tty, lambda frame: "Use a larger terminal." in " ".join(frame.split()), 20, 6)
            tty.send(LEFT + RIGHT + ENTER + ESC)
            visible(tty, "Settings", columns=20, rows=6)
            fcntl.ioctl(tty.slave, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 80, 0, 0))
            visible(tty, "Enter save 1", "* before 7 d")
            self.assertFalse(self.settings.exists())
            tty.send(ESC)
            visible(tty, "Unsaved changes: 1.")
            tty.send(RIGHT + ENTER)
            self.expect_main(tty)
            tty.send(ESC)
            self.assert_restored(tty)

    def test_state_refresh_on_activity_languages_and_question_does_not_change_selection(self):
        self.write("journal", journal((1, "One event", "run"), (2, "Another event", "run")))
        with self.panel() as tty:
            self.expect_main(tty)
            tty.send(b"e")
            visible(tty, "Another event", "1 of 2")
            tty.send(DOWN)
            visible(tty, "2 of 2")
            self.write("journal", journal((3, "A new event", "run")))
            (self.fake / "active").unlink()
            shown = visible(tty, "○ OFF", "2 of 2", "One event")
            self.assertNotIn("A new event", shown)
            tty.send(ESC)
            self.expect_main(tty)
            tty.send(b"l" + DOWN)
            visible(tty, "Language", "❯ ○ " + LANGUAGES["es"]["language"])
            self.write("active", "")
            visible(tty, "● PROTECTED", "❯ ○ " + LANGUAGES["es"]["language"])
            tty.send(ESC)
            self.expect_main(tty)
            tty.send(UP + ENTER)
            visible(tty, "❯ Cancel", "Esc cancel")
            tty.send(RIGHT)
            visible(tty, "❯ Continue")
            (self.fake / "active").unlink()
            visible(tty, "○ OFF", "❯ Continue")
            tty.send(ESC)
            self.expect_main(tty)
            tty.send(b"e")
            shown = visible(tty, "A new event", "1 of 1")
            self.assertNotIn("One event", shown)
            tty.send(ESC)
            self.expect_main(tty)
            tty.send(ESC)
            self.assert_restored(tty)

    def test_exception_and_signal_restore_the_alternate_screen_and_terminal_mode(self):
        for signum in (signal.SIGTERM, signal.SIGHUP):
            with self.subTest(signum=signum), self.panel() as tty:
                self.expect_main(tty)
                tty.process.send_signal(signum)
                self.assert_restored(tty, 128 + signum)
        afk = self.copy_command()
        afk.write_text(afk.read_text().replace("config_json; exit", 'echo "broken JSON"; exit'))
        with self.panel(commands=[afk]) as tty:
            self.assert_restored(tty, 1)
            diagnostic = tty_text(tty.data.split(ALT_OUT)[-1])
            self.assertEqual(diagnostic.count("\n"), 1)
            self.assertIn("Could not run the menu", diagnostic)

    def test_signal_during_a_callback_that_discards_exceptions_still_closes_the_menu(self):
        afk = self.copy_command()
        screen = afk.parent.parent / "share/afk-bt/menu/screen.py"
        source = screen.read_text()
        changed = source.replace("            await asyncio.sleep(2.5)\n", """\
            await asyncio.sleep(0)
            with suppress(BaseException):
                os.kill(os.getpid(), signal.SIGTERM)
                sum(range(1000))
            await asyncio.sleep(2.5)
""")
        self.assertNotEqual(changed, source)
        screen.write_text(changed)
        with self.panel(commands=[afk]) as tty:
            self.assert_restored(tty, 143)

    def test_second_signal_during_cleanup_cannot_interrupt_terminal_restoration(self):
        afk = self.copy_command()
        screen = afk.parent.parent / "share/afk-bt/menu/screen.py"
        source = screen.read_text()
        changed = source.replace("            with suppress(termios.error):\n                termios.tcsetattr",
                                 "            os.kill(os.getpid(), signal.SIGTERM)\n"
                                 "            with suppress(termios.error):\n                termios.tcsetattr")
        self.assertNotEqual(changed, source)
        screen.write_text(changed)
        with self.panel(commands=[afk]) as tty:
            self.expect_main(tty)
            tty.process.send_signal(signal.SIGTERM)
            self.assert_restored(tty, 143)

    def test_closed_terminal_ends_the_menu(self):
        afk = self.copy_command()
        afk.write_text(afk.read_text().replace("status_json; exit;", '''
          if [ -e "$FAKE/hold-query" ]; then
            echo "$$" > "$FAKE/query-started"
            read -r -t 60 release <> "$FAKE/release-query"
          fi
          status_json; exit
        '''))
        with (fifo(self.fake / "query-started") as started,
              fifo(self.fake / "release-query") as release, self.panel(commands=[afk]) as tty):
            try:
                self.expect_main(tty)
                self.write("hold-query", "")
                self.assertTrue(select.select([started], [], [], 20)[0], "No idle status query")
                pid = int(started.readline())
                os.close(tty.master)
                tty.master = None
                self.assertIn(tty.process.wait(timeout=25), (0, 1, 129, -signal.SIGHUP))
                self.assert_stopped(pid)
            finally:
                release.write(b"ready\n")

    def test_ascii_plain_mode_removes_combining_marks(self):
        text = partial(locales.translate, LANGUAGES, "es")
        name = unicodedata.normalize("NFKD", LANGUAGES["es"]["language"]).encode("ascii", "ignore").decode("ascii")
        yes = unicodedata.normalize("NFKD", text("value.yes")).encode("ascii", "ignore").decode("ascii")
        with self.panel(LC_ALL="C", TERM="linux", AFK_LANG="es") as tty:
            visible(tty, name, "[Q] " + text("menu.exit"))
            tty.send(b"a")
            shown = visible(tty, "Enter " + text("key.save"), "o " + yes,
                            text("edit.range", min=2, max=20, default=5))
            self.assertTrue(shown.isascii())
            tty.send(ESC)
            self.expect_main(tty, text)
            tty.send(ESC)
            self.assert_restored(tty)

    def test_interrupting_setup_after_the_config_write_reports_interruption(self):
        self.write("paired", f"Device {OTHER_PHONE} New phone\n")
        self.write("pings", "ok\n")
        config = self.root / "etc/default/afk-bt"
        config.parent.mkdir(parents=True)
        config.write_text(f"BT_MAC={MAC}\n")
        self.add_command("systemctl", 'if [[ $* == "restart afk-bt.service" ]]; then\n'
                         '  echo "Restarting the service"\n'
                         '  read -r -t 25 release <> "$FAKE/release-restart"\n'
                         'fi\n' + scripts.FAKES["systemctl"])
        with fifo(self.fake / "release-restart") as release, self.panel() as tty:
            try:
                self.expect_main(tty)
                tty.send(DOWN * 2 + ENTER)
                visible(tty, "❯ Cancel", "The menu leaves the terminal")
                tty.send(RIGHT + ENTER)
                tty.expect("Which one is your phone?")
                tty.send(b"1\n")
                tty.expect("Restarting the service")
                self.assertIn(OTHER_PHONE, config.read_text())
                tty.send(CTRL_C)
                shown = visible(tty, "Setup was interrupted.", "Esc exit")
                self.assertNotIn("Nothing changed.", shown)
                tty.send(ESC)
                self.assert_restored(tty)
            finally:
                release.write(b"ready\n")

    def test_phone_setup_uses_the_real_terminal_for_success_cancellation_and_errors(self):
        self.write("paired", f"Device {OTHER_PHONE} New phone\n")
        config = self.root / "etc/default/afk-bt"
        config.parent.mkdir(parents=True)
        config.write_text(f"BT_MAC={MAC}\n")
        for outcome, notice in (
            ("cancelled", "Nothing changed."),
            ("unreachable", "Could not complete afk setup --choose"),
            ("success", "Phone set up."),
        ):
            with self.subTest(outcome=outcome):
                self.write("pings", "no\n" if outcome == "unreachable" else "ok\n")
                action = ('echo "Password cancelled"; exit 1' if outcome == "cancelled" else scripts.FAKES["sudo"])
                self.add_command("sudo", '[[ -t 0 && -t 1 && -t 2 ]] || exit 99\n' + action)
                with self.panel() as tty:
                    self.expect_main(tty)
                    tty.send(DOWN * 2 + ENTER)
                    visible(tty, "❯ Cancel", "The menu leaves the terminal")
                    tty.send(ENTER)
                    self.expect_main(tty)
                    self.assertNotIn("afk setup --choose", tty_text(tty.data))
                    tty.send(ENTER)
                    visible(tty, "❯ Cancel", "The menu leaves the terminal")
                    tty.send(RIGHT + ENTER)
                    tty.expect("afk setup --choose")
                    tty.expect("Which one is your phone?")
                    self.assertGreater(tty.data.rfind(ALT_OUT), tty.data.rfind(ALT_IN))
                    tty.send(b"1\n")
                    if outcome == "unreachable":
                        tty.expect("The phone does not answer")
                        tty.expect("Press Enter to return to the menu.")
                        self.assertGreater(tty.data.rfind(ALT_OUT), tty.data.rfind(ALT_IN))
                        tty.send(ENTER)
                    shown = visible(tty, notice, "● PROTECTED", "Esc exit")
                    if outcome == "cancelled":
                        self.assertIn("○ Nothing changed.", shown)
                    self.assertNotIn(OTHER_PHONE.encode(), tty.data)
                    self.assertNotIn(MAC.encode(), tty.data)
                    tty.send(ESC)
                    self.assert_restored(tty)
                self.assertIn(OTHER_PHONE if outcome == "success" else MAC, config.read_text())

    def test_term_during_phone_selection_restores_the_menu_terminal_mode(self):
        self.write("paired", f"Device {OTHER_PHONE} New phone\n")
        with self.panel() as tty:
            self.expect_main(tty)
            tty.send(DOWN * 2 + ENTER)
            visible(tty, "❯ Cancel", "The menu leaves the terminal")
            tty.send(RIGHT + ENTER)
            tty.expect("Which one is your phone?")
            tty.process.send_signal(signal.SIGTERM)
            self.assert_restored(tty, 143)

    def test_phone_setup_ignores_control_z_and_finishes(self):
        self.write("paired", f"Device {OTHER_PHONE} New phone\n")
        self.add_command("sudo", "exit 1")
        with self.panel() as tty:
            self.expect_main(tty)
            tty.send(DOWN * 2 + ENTER)
            visible(tty, "❯ Cancel", "The menu leaves the terminal")
            tty.send(RIGHT + ENTER)
            tty.expect("Which one is your phone?")
            setup_group = os.tcgetpgrp(tty.master)
            self.assertNotEqual(setup_group, tty.process.pid)
            try:
                tty.send(b"\x1a")
                tty.send(b"1\n")
                visible(tty, "Nothing changed.", "Esc exit")
                tty.send(ESC)
                self.assert_restored(tty)
            finally:
                with suppress(ProcessLookupError):
                    os.killpg(setup_group, signal.SIGKILL)

    def test_uv_entry_point_uses_its_own_python_environment(self):
        self.add_command("python3", "exit 69")
        bootstrap = (
            "import sys; sys.path.insert(0, sys.argv.pop(1)); "
            "from afk_bt import main; main()"
        )
        with self.panel(commands=[sys.executable, "-B", "-c", bootstrap, str(REPO / "src")],
                        AFK_PYTHON=str(self.fake / "bin/python3")) as tty:
            self.expect_main(tty)
            tty.send(ESC)
            self.assert_restored(tty)
        self.assertNotIn("python3", self.read("calls"))
