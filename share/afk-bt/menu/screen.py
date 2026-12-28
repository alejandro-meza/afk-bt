"""Run the full-screen menu and its afk commands."""

import asyncio
import json
import locale
import os
import select
import signal
import subprocess
import sys
import tempfile
import termios
from contextlib import contextmanager, suppress
from pathlib import Path

from prompt_toolkit.application import Application, in_terminal
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.keys import Keys
from prompt_toolkit.layout import FormattedTextControl, Layout, Window
from prompt_toolkit.output import ColorDepth
from prompt_toolkit.output.vt100 import Vt100_Output
from prompt_toolkit.utils import get_cwidth

from locales import display
from model import journal_events, journal_unreadable, status_value
from state import (AGENTS, BACK_KEYS, CONFIG, EVENTS, PHONE, SAVE, SKILL_ACTIONS, SKILL_STATUS,
                   STATS, STATUS, UPDATE, UPDATE_CACHE, Menu)
from view import STYLE, View

READ_LIMIT = 16 * 1024 * 1024
VERSION_FILE = Path(__file__).resolve().parents[1] / "version"


def foreground(fd, group):
    previous = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTTOU})
    try:
        os.tcsetpgrp(fd, group)
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, previous)


def own_version():
    try:
        return display(VERSION_FILE.read_text(encoding="ascii").strip()) or None
    except (OSError, ValueError):
        return None


def start_folders():
    """Return the folder where the menu was started and the home, or None for one that is not there."""
    folder = home = None
    with suppress(OSError):
        folder = os.path.realpath(os.getcwd())
    with suppress(OSError, RuntimeError):
        home = os.path.realpath(Path.home())
    return folder, home


def take_foreground():
    signal.signal(signal.SIGTSTP, signal.SIG_IGN)
    os.setpgrp()
    foreground(0, os.getpgrp())


@contextmanager
def return_foreground(fd, terminal):
    try:
        yield
    finally:
        if terminal:
            with suppress(OSError):
                foreground(fd, os.getpgrp())


def command_message(result):
    return " · ".join(display(line) for part in (result.stdout, result.stderr)
                      for line in part.splitlines() if line.strip())


def read_json(result, args):
    try:
        value = json.loads(result.stdout)
        if isinstance(value, dict):
            return value
    except (ValueError, RecursionError):
        pass
    raise ValueError("afk " + " ".join(args) + ": " + (command_message(result) or "Invalid JSON"))


class Screen:
    def __init__(self, afk, languages, code, problems, version=False):
        self.afk = afk
        self.menu = Menu(languages, code, problems, *start_folders())
        self.menu.busy = True
        self.version = own_version() if version is False else (display(version) or None) if version else None
        self.fd = sys.stdin.fileno()
        self.mode = termios.tcgetattr(self.fd)
        encoding = locale.nl_langinfo(locale.CODESET).lower()
        self.ascii_only = encoding in ("ansi_x3.4-1968", "us-ascii", "ascii")
        self.plain = encoding not in ("utf-8", "utf8") or os.environ.get("TERM") == "linux"
        self.no_color = "NO_COLOR" in os.environ
        depth = None
        if self.no_color:
            depth = ColorDepth.DEPTH_1_BIT
        elif os.environ.get("COLORTERM") in ("truecolor", "24bit"):
            depth = ColorDepth.TRUE_COLOR
        output = Vt100_Output.from_pty(sys.stdout, term=os.environ.get("TERM"))
        output.enable_cpr = False
        keys = KeyBindings()
        keys.add(Keys.Any)(self.ignore_key)
        keys.add(Keys.BracketedPaste)(self.ignore_key)
        for key in ("up", "down", "left", "right", "home", "end", "pageup", "pagedown",
                    "enter", "space", "escape", "backspace", "c-c", "c-z",
                    *"0123456789behcalsuqBEHCALSUQ"):
            keys.add(key)(self.binding(key))
        window = Window(FormattedTextControl(self.draw, show_cursor=False), always_hide_cursor=True)
        self.app = Application(layout=Layout(window), key_bindings=keys, full_screen=True,
                               output=output, color_depth=depth, erase_when_done=True,
                               after_render=self.after_render)
        self.app.ttimeoutlen = self.app.timeoutlen = 0.05
        self.loop = self.refresh = self.action_task = None
        self.in_handoff = self.ready = False
        self.exit_notice = ""
        self.resume_input = self.in_sequence = self.interrupted = False
        self.expire_status = self.interrupt_timer = None
        self.question_cut = self.question_was_cut = self.question_undrawn = False
        self.received = None
        self.page_size = 10

    def app_exit(self, exception=None):
        if self.app.is_running and not self.app.is_done:
            self.app.exit(exception=exception)

    def view(self, columns):
        return View(self.menu, columns, plain=self.plain, no_color=self.no_color,
                    ascii_only=self.ascii_only, measure=get_cwidth)

    def draw(self):
        try:
            size = self.app.output.get_size()
            view = self.view(size.columns)
            if not self.ready:
                return [("fg:#7a828e", " " + view.printable(view.text("action.status.working")))]
            self.question_cut = bool(self.menu.question) and not view.question_fits(size.rows)
            rows, name, top, self.page_size = view.layout(size.rows)
            self.menu.scroll[name] = top
            fragments = []
            for index, row in enumerate(rows):
                if index:
                    fragments.append(("", "\n"))
                fragments.extend((STYLE.get(style, style), words) for style, words in row)
            return fragments
        except Exception as error:
            asyncio.get_running_loop().call_soon(self.app_exit, error)
            return []

    def sequence_piece(self, data):
        if self.in_sequence:
            if len(data) == 1 and " " <= data <= "~":
                # A second "[" is part of some function keys, not their end.
                self.in_sequence = data < "@" or data == "["
                return True
            self.in_sequence = False
        if data in ("[", "O"):
            self.in_sequence = True
            return True
        return False

    def ignore_key(self, event):
        if not self.sequence_piece(event.data) and not self.menu.busy:
            self.menu.notice = None

    def binding(self, key):
        def handle(event):
            try:
                if not self.sequence_piece(event.data):
                    self.press(key)
            except Exception as error:
                self.app_exit(error)
        return handle

    def press(self, key):
        menu = self.menu
        if menu.busy or self.question_undrawn:
            return
        if key in ("c-c", "c-z"):
            if self.interrupted:
                return
            self.interrupted = True
        if menu.question and key not in BACK_KEYS:
            size = self.app.output.get_size()
            # After enlarging the terminal, the question has to be drawn before it can be answered.
            if self.question_was_cut or not self.view(size.columns).question_fits(size.rows):
                return
        answering = menu.question
        args = menu.press(key, self.page_size)
        self.question_undrawn = menu.question is not None and answering is None
        if menu.done:
            self.app_exit()
        elif args:
            menu.busy = True
            if args in (STATUS, PHONE, UPDATE, ("on",), ("off",)):
                menu.checking = True
            if self.refresh is not None:
                self.refresh.cancel()
            self.action_task = self.app.create_background_task(
                self.work(args, answering == "history"))

    def flush_input(self):
        # Read it instead of dropping it, or half a paste would swallow every later key.
        while not self.app.input.closed and select.select([self.fd], [], [], 0)[0]:
            for key in self.app.input.read_keys():
                self.sequence_piece(key.data)
        for key in self.app.input.flush_keys():
            self.sequence_piece(key.data)
        termios.tcflush(self.fd, termios.TCIFLUSH)

    def after_render(self, _app):
        self.interrupted = False
        question_appeared = self.question_undrawn or self.question_was_cut and not self.question_cut
        self.question_undrawn = False
        self.question_was_cut = self.question_cut
        if question_appeared or self.resume_input:
            with suppress(termios.error):
                self.flush_input()
        if self.resume_input:
            self.resume_input = False
            self.menu.busy = False

    async def run_command(self, args, *, terminal=False):
        with (return_foreground(self.fd, terminal),
              tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors):
            try:
                process = subprocess.Popen(
                    [self.afk, *args], start_new_session=not terminal,
                    preexec_fn=take_foreground if terminal else None,
                    stdin=None if terminal else subprocess.DEVNULL,
                    stdout=None if terminal else output, stderr=None if terminal else errors,
                )
            except (OSError, subprocess.SubprocessError) as error:
                return subprocess.CompletedProcess(args, 1, "", str(error))
            try:
                while process.poll() is None:
                    await asyncio.sleep(0.025)
            finally:
                if process.poll() is None:
                    with suppress(ProcessLookupError):
                        os.killpg(process.pid, signal.SIGKILL)
                    process.wait(timeout=5)
            if terminal:
                return subprocess.CompletedProcess(args, process.returncode, "", "")
            output.seek(0)
            errors.seek(0)
            return subprocess.CompletedProcess(args, process.returncode,
                                               output.read(READ_LIMIT).decode("utf-8", "replace"),
                                               errors.read(READ_LIMIT).decode("utf-8", "replace"))

    async def settings(self):
        result = await self.run_command(CONFIG)
        if result.returncode:
            raise ValueError(command_message(result) or "Could not read afk config --json")
        return read_json(result, CONFIG)

    async def status(self):
        result = await self.run_command(STATUS)
        return status_value(result.returncode, result.stdout)

    async def update_info(self):
        result = await self.run_command(UPDATE_CACHE)
        if result.returncode == 0:
            with suppress(ValueError):
                data = read_json(result, UPDATE_CACHE)
                if isinstance(data.get("installed"), str):
                    latest = data.get("latest")
                    return {"installed": display(data["installed"]),
                            "available": data.get("available") is True and isinstance(latest, str),
                            "latest": display(latest) if isinstance(latest, str) else None}
        return {}

    async def load_skills(self, *, report=True):
        commands = {scope: SKILL_STATUS + (("--project", self.menu.folder) if scope == "folder" else ())
                    for scope in self.menu.scopes}
        results = await asyncio.gather(*map(self.run_command, commands.values()))
        skills, failures = {}, []
        for (scope, args), result in zip(commands.items(), results):
            try:
                if result.returncode == 0:
                    data = read_json(result, args)
                    if all(isinstance(entry, dict) and entry.get("state") in SKILL_ACTIONS
                           and all(type(entry.get(name)) is bool for name in ("present", "foreign", "tracked", "committed"))
                           and isinstance(entry.get("covered_by"), list) and set(entry["covered_by"]) <= AGENTS.keys()
                           for entry in (data.get(agent) for agent in AGENTS)):
                        skills[scope] = data
                        continue
            except (ValueError, TypeError):
                pass
            failures.append((args, result))
        self.menu.set_skills(skills)
        if failures and report:
            args, result = failures[0]
            self.failed(args, result, command_message(result) or View(self.menu, 80).text("help.skill.unknown"))
        return not failures

    def set_status(self, status, *, initial=False):
        if self.expire_status is not None:
            self.expire_status.cancel()
        self.expire_status = self.loop.call_later(10, self.status_expired)
        self.menu.set_status(status, initial=initial)
        self.menu.checking = False

    def status_expired(self):
        self.menu.checking = True
        self.app.invalidate()

    async def snapshot(self):
        try:
            return await self.settings(), await self.status()
        except (OSError, ValueError):
            return None  # The state turns into "checking" if this goes on.

    def close_if_replaced(self):
        """Close the menu if its files are not the ones it started with."""
        version = own_version()
        if version is not None and version == self.version:
            return False
        view = self.view(80)
        key = "action.update.changed" if version and self.version else "action.update.unverified"
        self.exit_notice = view.printable(view.text(key, before=self.version, after=version))
        self.app_exit()
        return True

    async def poll_status(self):
        while True:
            await asyncio.sleep(2.5)
            if self.menu.busy:
                continue
            if self.close_if_replaced():
                return
            self.refresh = self.app.create_background_task(self.snapshot())
            try:
                snapshot = await self.refresh
            except asyncio.CancelledError:
                if self.app.is_done:
                    raise
                continue
            finally:
                self.refresh = None
            if self.menu.busy or snapshot is None:
                continue
            settings, updated = snapshot
            changed = self.menu.checking or updated != self.menu.status or settings != self.menu.settings
            if updated["service"] != self.menu.status["service"] and self.menu.notice:
                if self.menu.notice[1] in ("action.on.done", "action.off.done"):
                    self.menu.notice = None
            self.menu.set_settings(settings)
            self.set_status(updated)
            if changed:
                self.app.invalidate()

    async def start(self):
        try:
            self.flush_input()
            self.menu.set_settings(await self.settings())
            self.menu.update = await self.update_info()
            await self.load_skills(report=False)
            self.set_status(await self.status(), initial=True)
            self.ready = True
            self.resume_input = True
            self.app.invalidate()
            await self.poll_status()
        except Exception as error:
            self.app_exit(error)

    def failed(self, args, result, detail=""):
        text = View(self.menu, 80).text
        self.menu.say("error", "action.failed",
                      detail or command_message(result) or text("action.no-message", status=result.returncode),
                      command="afk " + " ".join(args))

    async def load_activity(self, args, lock_id=None):
        result = await self.run_command(args)
        if args == EVENTS:
            groups = journal_events(result.stdout)
            self.menu.events = [event for group in groups for event in group]
            if journal_unreadable(result.returncode, result.stderr, groups):
                self.menu.event_error = command_message(result)
        else:
            try:
                self.menu.history = read_json(result, STATS)
            except ValueError:
                self.menu.history = {"status": "error"}
                self.failed(args, result)
            locks = self.menu.history.get("locks", [])
            old = self.menu.indices["locks"]
            self.menu.indices["locks"] = next((i for i, entry in enumerate(locks) if entry["id"] == lock_id),
                                            max(0, min(old, len(locks) - 1)))
            limit = self.menu.settings.get("FAILURES", {}).get("value")
            comparison = self.menu.history.get("comparison", [])
            if lock_id is None:
                self.menu.indices["compare"] = next((i for i, row in enumerate(comparison)
                                                    if row["failures"] == limit), 0)
            else:
                self.menu.indices["compare"] = max(0, min(self.menu.indices["compare"], len(comparison) - 1))

    async def handoff(self, args):
        view = View(self.menu, 80, plain=self.plain, ascii_only=self.ascii_only)
        self.in_handoff = True
        try:
            async with in_terminal():
                self.flush_input()
                print("afk " + " ".join(args), flush=True)
                result = await self.run_command(args, terminal=True)
                status = result.returncode
                termios.tcsetattr(self.fd, termios.TCSANOW, self.mode)
                if (args == UPDATE and not result.stderr
                        or args == PHONE and status > 0 and status != 125 and status - 128 not in signal.valid_signals()):
                    self.flush_input()
                    print(view.printable(view.text("action.phone.continue")), flush=True)
                    self.continue_handoff = self.loop.create_future()
                    self.loop.add_reader(self.fd, self.read_continue)
                    try:
                        await self.continue_handoff
                    finally:
                        self.loop.remove_reader(self.fd)
                return result
        finally:
            self.in_handoff = False

    def read_continue(self):
        try:
            line = os.read(self.fd, 4096)
        except OSError:
            self.shutdown()
            return
        if not line or line.endswith(b"\n"):
            if not self.continue_handoff.done():
                self.continue_handoff.set_result(None)

    async def run_update(self):
        menu = self.menu
        result = await self.handoff(UPDATE)
        if self.close_if_replaced():
            return
        menu.update = await self.update_info()
        menu.set_settings(await self.settings())
        self.set_status(await self.status())
        if result.returncode:
            self.failed(UPDATE, result)
        else:
            menu.notice = None

    def skill_changed(self, cell):
        state = self.menu.skill_state(cell)
        self.menu.focus_cell(cell)
        if state != "unknown":  # load_skills already said why it could not read it.
            self.menu.say("warning", "action.skill.changed" if state in SKILL_ACTIONS else self.menu.skill_help(cell))

    async def apply_skills(self):
        """Apply the marks in order and stop at the first problem, leaving the rest marked."""
        menu = self.menu
        marks = {cell: menu.marks[cell] for cell in menu.marked_cells()}
        commands = {cell: menu.skill_command(cell) for cell in marks}
        menu.say("muted", "action.skill.applying")
        await self.load_skills()
        for cell, state in marks.items():
            if menu.skill_state(cell) != state:
                self.skill_changed(cell)
                return
        for cell, state in marks.items():
            # It can also change while the others are applied.
            if menu.skill_state(cell) != state:
                self.skill_changed(cell)
                return
            args = commands[cell]
            result = await self.run_command(args)
            await self.load_skills()
            self.app.invalidate()
            after = menu.skill_state(cell)
            if result.returncode:
                menu.focus_cell(cell)
                self.failed(args, result)
                return
            if after != ("absent" if args[1] == "remove" else "current"):
                menu.focus_cell(cell)
                if after != "unknown":
                    self.failed(args, result, View(menu, 80).text("action.skill.unverified"))
                return
        count = len(marks)
        committed = any(menu.skill_git(cell) == "committed" for cell in marks)
        menu.say("good", "action.skill.applied-one" if count == 1 else "action.skill.applied",
                 View(menu, 80).text("skill.committed") if committed else "", count=count)
        menu.excluding = [cell for cell in marks if menu.skill_git(cell) == "tracked"]
        if menu.excluding:
            menu.ask("exclude")

    async def exclude_skills(self):
        menu = self.menu
        menu.say("muted", "action.skill.applying")
        await self.load_skills()
        for cell in menu.excluding:
            # The same command would also install or update a copy that is not current.
            if menu.skill_state(cell) != "current":
                self.skill_changed(cell)
                return
            args = menu.exclude_command(cell)
            result = await self.run_command(args)
            await self.load_skills()
            if result.returncode or menu.skill_state(cell) == "current" and menu.skill_git(cell):
                menu.focus_cell(cell)
                self.failed(args, result)
                return
            if menu.skill_state(cell) != "current":
                self.skill_changed(cell)
                return
        menu.say("good", "action.skill.excluded")

    async def work(self, args, confirmed_history):
        menu = self.menu
        action = args[0]
        message = {EVENTS: "events", STATS: "history", STATUS: "status",
                   CONFIG: "settings", SAVE: "settings", PHONE: "phone"}.get(args, action)
        menu.say("muted", f"action.{message}.working")
        self.app.invalidate()
        try:
            if self.refresh is not None:
                with suppress(asyncio.CancelledError):
                    await self.refresh
            if args == CONFIG:
                menu.set_settings(await self.settings())
                menu.notice = None
                return
            if args in (EVENTS, STATS):
                await self.load_activity(args)
                if menu.notice and menu.notice[0] == "muted":
                    menu.notice = None
                return
            if args == STATUS:
                menu.set_settings(await self.settings())
                self.set_status(await self.status())
                menu.notice = None
                return
            if args == UPDATE:
                await self.run_update()
                return
            if args == SKILL_STATUS:
                if await self.load_skills():
                    menu.notice = None
                return
            if action == "skill":
                await (self.exclude_skills() if "--git-exclude" in args else self.apply_skills())
                self.set_status(await self.status())
                return

            if args == SAVE:
                menu.set_settings(await self.settings())
                missing = [name for name in menu.draft if name not in menu.settings]
                for name in list(menu.draft):
                    if name in missing or menu.draft[name] == menu.settings[name]["value"]:
                        del menu.draft[name]
                if missing:
                    menu.say("warning", "action.settings.removed", names=", ".join(missing))
                    return
                if not menu.draft:
                    menu.say("muted", "action.settings.unchanged")
                    return
                if menu.draft.get("HISTORY_DAYS") == 0 and not confirmed_history:
                    menu.ask("history")
                    menu.notice = None
                    return
                args = menu.save()
                menu.say("muted", "action.config.working")
                self.app.invalidate()
            if args == PHONE:
                result = await self.handoff(PHONE)
                menu.set_settings(await self.settings())
            else:
                result = await self.run_command(args)
            self.set_status(await self.status())

            if args == PHONE:
                status = result.returncode
                if status == 125:
                    menu.say("idle", "action.phone.cancel")
                elif status < 0 or status - 128 in signal.valid_signals():
                    menu.say("warning", "action.phone.interrupted")
                elif status:
                    self.failed(args, result)
                else:
                    menu.say("good", "action.phone.done")
                return
            if action == "mark-false":
                await self.load_activity(STATS, int(args[1]))
            if action == "config":
                menu.set_settings(await self.settings())
            if action in ("off", "on"):
                menu.focus["main"] = "activity"

            if result.returncode or action in ("off", "on") and menu.status["service"] != action:
                self.failed(args, result)
            elif action == "config":
                if all(menu.settings.get(name, {}).get("value") == value for name, value in menu.draft.items()):
                    unchanged = set(result.stdout.splitlines())
                    count = sum(f"{name} is already {value}" not in unchanged
                                for name, value in zip(args[2::2], args[3::2]))
                    menu.draft.clear()
                    if count:
                        menu.say("good", "action.config.saved-one" if count == 1 else "action.config.saved", count=count)
                    else:
                        menu.say("muted", "action.settings.unchanged")
                else:
                    self.failed(args, result, View(menu, 80).text("action.config.unverified"))
            elif action == "language":
                menu.code = args[1]
                menu.page = "main"
                menu.say("good", "action.language.done", language=menu.languages[menu.code]["language"])
            elif action == "mark-false":
                if menu.notice and menu.notice[0] == "muted":
                    menu.notice = None
            else:
                menu.say("good" if action == "on" else "warning", f"action.{action}.done")
        except Exception as error:
            self.failed(args, subprocess.CompletedProcess(args, 1, "", ""), display(str(error)))
        finally:
            if not self.app.is_done:
                self.resume_input = True
                self.app.invalidate()

    def interrupt(self):
        self.interrupt_timer = None
        try:
            self.press("c-c")
        except Exception as error:
            self.app_exit(error)
        self.app.invalidate()

    def queue_interrupt(self):
        # The launcher can forward the same SIGINT the process group received.
        if not self.menu.busy:
            if self.interrupt_timer is None:
                self.interrupt_timer = self.loop.call_later(self.app.ttimeoutlen, self.interrupt)

    def signal_received(self, signum, _frame):
        self.received = self.received or signum
        if self.loop is not None:
            with suppress(RuntimeError):
                self.loop.call_soon_threadsafe(self.shutdown)

    def shutdown(self, exception=None):
        if self.in_handoff and self.action_task is not None:
            self.action_task.cancel()
        self.app_exit(exception)

    def run(self):
        def ready():
            self.loop = asyncio.get_running_loop()
            self.loop.add_signal_handler(signal.SIGINT, self.queue_interrupt)
            self.loop.set_exception_handler(
                lambda _loop, context: self.shutdown() if self.received else self.shutdown(
                    context.get("exception") or RuntimeError(context["message"])))
            if self.received:
                self.loop.call_soon(self.app_exit)
            self.app.create_background_task(self.start())

        handlers = (signal.SIGTERM, signal.SIGHUP)
        previous_int = signal.signal(signal.SIGINT, signal.SIG_IGN)
        previous = {signum: signal.signal(signum, self.signal_received) for signum in handlers}
        try:
            self.app.run(pre_run=ready, handle_sigint=False, set_exception_handler=False)
        except EOFError:
            pass
        finally:
            with suppress(termios.error):
                termios.tcsetattr(self.fd, termios.TCSANOW, self.mode)
            if self.loop is not None and not self.loop.is_closed():
                self.loop.remove_signal_handler(signal.SIGINT)
            signal.signal(signal.SIGINT, previous_int)
            for signum, handler in previous.items():
                signal.signal(signum, handler)
            if self.received:
                signal.raise_signal(self.received)
        if self.exit_notice:
            print(self.exit_notice, flush=True)
