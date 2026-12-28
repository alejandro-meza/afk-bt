"""Decide what a key changes and which command, if any, the menu needs."""

from model import main_actions, next_number, valid_number
from skill import AGENTS as SKILL_AGENTS

VIEWS = ("events", "locks", "compare")
VIEW_KEYS = dict(zip("ehc", VIEWS))
MAIN_KEYS = {"on": "B", "off": "B", "settings": "A", "language": "L", "skill": "S", "update": "U", "exit": "Q"}
BACK_KEYS = ("escape", "c-c", "c-z")
MOVEMENT = ("up", "down", "home", "end", "pageup", "pagedown")
EVENTS = ("log", "--no-pager", "-o", "json", "-n", "200")
STATS = ("stats", "--json")
CONFIG = ("config", "--json")
SAVE = ("config", "set")
STATUS = ("status", "--json")
PHONE = ("setup", "--choose")
UPDATE = ("update",)
UPDATE_CACHE = ("update", "--cached")
SKILL_STATUS = ("skill", "status", "--json")
AGENTS = {name: agent.label for name, agent in SKILL_AGENTS.items()}
SCOPES = ("user", "folder")
SKILL_ACTIONS = {"absent": "install", "current": "remove", "outdated": "update", "modified": "replace"}
SETTING_GROUPS = (
    ("detection", ("FAILURES", "INTERVAL", "TIMEOUT", "LOCK_ON_BLUETOOTH_FAILURE")),
    ("notifications", ("WARN_AFTER", "NOTIFY_SWITCH", "NOTIFY_EVENTS", "UPDATE_CHECK")),
    ("history", ("HISTORY_DAYS",)),
)


def grouped_settings(settings):
    known = {name for _, group in SETTING_GROUPS for name in group}
    for section, group in SETTING_GROUPS:
        names = [name for name in group if name in settings]
        if section == "detection":
            names.extend(name for name in settings if name not in known)
        if names:
            yield section, names


class Menu:
    def __init__(self, languages, code, problems=(), folder=None, home=None):
        self.languages, self.code, self.problems = languages, code, problems
        self.page, self.tab = "main", "events"
        self.status, self.settings = {"service": "unknown"}, {}
        self.focus = {"main": "retry", "settings": None, "language": code, "skill": next(iter(AGENTS))}
        self.folder, self.home = folder, home
        # In the home, the folder would be a second way to the user's own skills.
        self.scopes = SCOPES if folder not in (None, home) else SCOPES[:1]
        self.scope = "user"
        self.skills, self.update = {}, {}
        self.excluding = []  # the cells that the question about git covers
        self.marks = {}  # (agent, scope) -> the state it had when it was marked
        self.indices = dict.fromkeys(VIEWS, 0)
        self.scroll = {}
        self.events, self.history = None, None
        self.event_error = None
        self.draft, self.typing = {}, None
        self.question, self.answer = None, 0
        self.notice, self.busy, self.done = None, False, False
        self.checking = False

    def say(self, style, key, detail="", **values):
        self.notice = style, key, values, detail

    def set_status(self, status, initial=False):
        self.status = status
        actions = main_actions(status["service"])
        if initial:
            self.focus["main"] = "activity" if status["service"] == "on" else actions[0]
        elif self.focus["main"] not in actions:
            self.focus["main"] = "activity"

    def set_settings(self, settings):
        self.settings = settings
        self.draft = {name: value for name, value in self.draft.items()
                      if name not in settings or settings[name]["value"] != value}
        if self.focus["settings"] not in settings:
            self.focus["settings"] = next(iter(self.setting_names()), None)
            self.typing = None

    def setting_names(self):
        return [name for _, names in grouped_settings(self.settings) for name in names]

    def items(self):
        if self.page == "main":
            return main_actions(self.status["service"])
        if self.page == "settings":
            return self.setting_names()
        if self.page == "language":
            return list(self.languages)
        if self.page == "skill":
            return list(AGENTS)
        if self.tab == "events":
            return self.events or []
        if self.history is not None:
            return self.history.get("locks" if self.tab == "locks" else "comparison", [])
        return []

    def selected(self):
        items = self.items()
        if self.page == "activity":
            return items[self.indices[self.tab]] if items else None
        return self.focus[self.page]

    def value(self, name):
        return self.draft.get(name, self.settings[name]["value"])

    def change(self, value):
        name = self.focus["settings"]
        if value == self.settings[name]["value"]:
            self.draft.pop(name, None)
        else:
            self.draft[name] = value

    def save(self):
        args = list(SAVE)
        for name, value in self.draft.items():
            args.extend((name, "yes" if value is True else "no" if value is False else str(value)))
        return tuple(args)

    def show_activity(self, tab):
        if self.page == "main":
            self.events = self.history = None
            self.event_error = None
            self.indices = dict.fromkeys(VIEWS, 0)
            for view in VIEWS:
                self.scroll.pop(view, None)
            self.focus["main"] = "activity"
        self.page, self.tab = "activity", tab
        if tab == "events":
            return EVENTS if self.events is None else None
        return STATS if self.history is None else None

    def move(self, key, page_size):
        items = self.items()
        if not items:
            return
        index = self.indices[self.tab] if self.page == "activity" else items.index(self.selected())
        if key in ("up", "down"):
            index = (index + (1 if key == "down" else -1)) % len(items)
        else:
            index = {
                "home": 0, "end": len(items) - 1,
                "pageup": max(0, index - page_size), "pagedown": min(len(items) - 1, index + page_size),
            }[key]
        if self.page == "activity":
            self.indices[self.tab] = index
        else:
            self.focus[self.page] = items[index]

    def side(self, direction):
        if self.page == "activity" or (self.page == "main" and self.selected() == "activity"):
            index = min(len(VIEWS) - 1, max(0, VIEWS.index(self.tab) + direction))
            tab = VIEWS[index]
            if self.page == "activity":
                return self.show_activity(tab)
            self.tab = tab
        elif self.page == "skill":
            index = self.scopes.index(self.scope) + direction
            self.scope = self.scopes[min(len(self.scopes) - 1, max(0, index))]
        elif self.page == "settings":
            name = self.selected()
            if name is not None:
                setting = self.settings[name]
                value = direction < 0 if setting["type"] == "boolean" else next_number(
                    name, setting, self.value(name), direction)
                self.change(value)
        return None

    def write_number(self, key, page_size):
        setting = self.settings[self.selected()]
        if key in BACK_KEYS:
            self.typing = None
        elif key == "backspace":
            self.typing = self.typing[:-1]
        elif key in "0123456789":
            self.typing += key
        elif key in ("enter", "up", "down"):
            if not valid_number(self.typing, setting):
                self.say("error", "edit.invalid", min=setting["min"], max=setting["max"])
                return
            self.change(int(self.typing))
            self.typing = None
            if key != "enter":
                self.move(key, page_size)

    def ask(self, question):
        self.question, self.answer = question, 0

    def cell(self):
        return self.focus["skill"], self.scope

    def focus_cell(self, cell):
        self.focus["skill"], self.scope = cell

    def skill_state(self, cell):
        agent, scope = cell
        entry = self.skills.get(scope, {}).get(agent)
        if not entry:
            return "unknown"
        # A project gets the agent's folder with its first skill.
        if scope == "user" and not entry["present"]:
            return "missing"
        return "foreign" if entry["foreign"] else entry["state"]

    def skill_git(self, cell):
        """Tell whether git already has the installed copy, or would commit it."""
        agent, scope = cell
        if self.skill_state(cell) in ("unknown", "missing", "absent"):
            return None
        entry = self.skills[scope][agent]
        return "committed" if entry["committed"] else "tracked" if entry["tracked"] else None

    def skill_help(self, cell):
        state = self.skill_state(cell)
        return "help.skill.missing.shared" if state == "missing" and cell[0] == "agents" else "help.skill." + state

    def skill_covered(self, cell):
        """Return the agents whose copy already serves a cell without one of its own."""
        agent, scope = cell
        return self.skills[scope][agent]["covered_by"] if self.skill_state(cell) == "absent" else []

    def exclude_command(self, cell):
        return "skill", "install", "--agent", cell[0], "--project", self.folder, "--git-exclude"

    def skill_count(self):
        """Count the installed copies, or return None if a column could not be read."""
        if any(scope not in self.skills for scope in self.scopes):
            return None
        return sum(self.skill_state((agent, scope)) in ("current", "outdated", "modified")
                   for agent in AGENTS for scope in self.scopes)

    def set_skills(self, skills):
        self.skills = skills
        self.marks = {cell: state for cell, state in self.marks.items()
                      if self.skill_state(cell) in (state, "unknown")}

    def toggle_skill(self):
        cell = self.cell()
        state = self.skill_state(cell)
        if cell in self.marks:
            del self.marks[cell]
        elif state == "modified":
            self.ask("skill")
        elif state in SKILL_ACTIONS:
            self.marks[cell] = state

    def marked_cells(self):
        return [(agent, scope) for agent in AGENTS for scope in SCOPES if (agent, scope) in self.marks]

    def skill_command(self, cell):
        agent, scope = cell
        action = SKILL_ACTIONS[self.marks[cell]]
        return ("skill", "remove" if action == "remove" else "install", "--agent", agent,
                *(("--project", self.folder) if scope == "folder" else ()),
                *(("--force",) if action == "replace" else ()))

    def answer_question(self, key):
        if key in ("left", "right"):
            self.answer = int(key == "right")
        elif key in BACK_KEYS or key == "enter":
            question, self.question = self.question, None
            if key == "enter" and self.answer:
                if question == "phone":
                    return PHONE
                if question == "update":
                    return UPDATE
                if question == "skill":
                    self.marks[self.cell()] = "modified"
                    return None
                if question == "exclude":
                    return self.exclude_command(self.excluding[0])
                if question == "history":
                    return SAVE
                (self.marks if question == "unapplied" else self.draft).clear()
                self.page = "main"
        return None

    def enter(self):
        selected = self.selected()
        if self.page == "main":
            if selected == "exit":
                self.done = True
            elif selected in ("on", "off", "retry"):
                return STATUS if selected == "retry" else (selected,)
            elif selected in ("phone", "choose"):
                self.ask("phone")
            elif selected == "update":
                self.ask("update")
            elif selected == "activity":
                return self.show_activity(self.tab)
            else:
                self.page = selected
                if selected == "settings":
                    self.focus["settings"] = next(iter(self.setting_names()), None)
                    self.scroll.pop("settings", None)
                    return CONFIG
                if selected == "skill":
                    self.skills = {}
                    return SKILL_STATUS
                self.focus["language"] = self.code
        elif self.page == "settings":
            if not self.draft:
                self.say("muted", "action.settings.unchanged")
            else:
                return SAVE
        elif self.page == "activity" and self.tab == "locks" and selected is not None:
            return ("mark-false", str(selected["id"]), *(("--undo",) if selected["marked"] else ()))
        elif self.page == "language":
            if selected != self.code:
                return ("language", selected)
            self.page = "main"
        elif self.page == "skill":
            if self.marks:
                return self.skill_command(self.marked_cells()[0])
            self.say("muted", "action.skill.unchanged")
        return None

    def press(self, key, page_size=10):
        if self.busy:
            return None
        self.notice = None
        key = key.lower()
        if self.question is not None:
            return self.answer_question(key)
        if self.typing is not None:
            self.write_number(key, page_size)
        elif key in BACK_KEYS:
            if self.page == "main":
                self.done = True
            elif self.page == "settings" and self.draft:
                self.ask("discard")
            elif self.page == "skill" and self.marks:
                self.ask("unapplied")
            else:
                self.page = "main"
        elif key in VIEW_KEYS and self.page in ("main", "activity"):
            return self.show_activity(VIEW_KEYS[key])
        elif self.page == "main" and key.upper() in MAIN_KEYS.values():
            for action in self.items():
                if MAIN_KEYS.get(action) == key.upper():
                    self.focus["main"] = action
                    return self.enter()
        elif key in MOVEMENT:
            self.move(key, page_size)
        elif key in ("left", "right"):
            return self.side(1 if key == "right" else -1)
        elif key == "enter":
            return self.enter()
        elif self.page == "skill":
            if key == "space":
                self.toggle_skill()
        elif self.page == "settings" and self.selected() is not None:
            name = self.selected()
            if key == "space" and self.settings[name]["type"] == "boolean":
                self.change(not self.value(name))
            elif key in "0123456789" and self.settings[name]["type"] == "integer":
                self.typing = key
        return None
