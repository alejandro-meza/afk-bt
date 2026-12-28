"""Lay out menu rows in terminal cells without using a terminal."""

from functools import partial
from pathlib import Path
import re
import unicodedata

from history import timestamp
from locales import display, translate
from model import cell_width, comparison_detail, pad, setting_label, setting_value, status_text, usual_time
from state import AGENTS, MAIN_KEYS, SCOPES, SKILL_ACTIONS, VIEW_KEYS, grouped_settings

LOGO = (Path(__file__).resolve().parents[1] / "logo/logo.txt").read_text(encoding="utf-8").splitlines()
RAMP = ((37, 99, 235), (26, 108, 172), (15, 118, 110))
STYLE = {
    "": "", "strong": "bold", "leave": "bold fg:#ca8a04", "tab": "bold underline fg:#3b82f6",
    "tab idle": "bold underline", "key": "bold fg:#7a828e", "focus": "bold fg:#3b82f6",
    "good": "fg:#0d9488", "good strong": "bold fg:#0d9488", "warning": "fg:#c2700a",
    "warning strong": "bold fg:#c2700a", "error": "fg:#e5484d", "muted": "fg:#7a828e",
    "muted strong": "bold fg:#7a828e", "pending": "bold fg:#ca8a04", "idle strong": "bold fg:#7a828e",
}
SYMBOLS = {
    "pointer": ("❯", ">"), "good": ("●", "*"), "warning": ("▲", "!"), "idle": ("○", "o"),
    "lock": ("■", "#"), "done": ("✓", "+"), "error": ("✕", "x"), "rule": ("─", "-"),
    "left": ("‹", "<"), "right": ("›", ">"), "move": ("↑↓", "Up/Down"), "side": ("←→", "L/R"),
    "update": ("→", "->"), "arrows": ("↑↓←→", "Arrows"),
    "skill.current": ("◉", "*"), "skill.absent": ("◯", "o"), "skill.outdated": ("↻", "^"),
    "skill.modified": ("!", "!"), "skill.foreign": ("?", "?"), "skill.unavailable": ("·", "."),
    "skill.add": ("+", "+"), "skill.remove": ("-", "-"),
}
MARK_STYLES = {"current": "good", "absent": "muted", "outdated": "warning", "modified": "warning",
               "foreign": "warning", "add": "pending", "remove": "error"}
# The cell under the cursor, in reverse video of its own style.
STYLE.update({style + " cursor": STYLE[style] + " reverse" for style in {*MARK_STYLES.values(), "muted"}})
NUMBER_UNIT = re.compile(r"(?<=\d) (?=(?:s|d|h|min)\b)")


def row_width(row, measure=cell_width):
    return sum(measure(text) for _, text in row)


def wrap_row(row, width, measure):
    if row_width(row, measure) <= width:
        return [row]
    # Break at spaces when possible, keeping the styles on both sides.
    chars = [(style, char) for style, text in row for char in text]
    lines = []
    start = 0
    while start < len(chars):
        end, used, blank = start, 0, start
        while end < len(chars):
            char = chars[end][1]
            size = measure(char)
            if used + size > width:
                break
            used += size
            if char == " " and end > start and chars[end - 1][1] != " ":
                blank = end
            end += 1
        if end < len(chars) and chars[end][1] != " " and blank > start:
            end = blank
        end = max(start + 1, end)
        line = []
        for style, char in chars[start:end]:
            if line and line[-1][0] == style:
                line[-1] = (style, line[-1][1] + char)
            else:
                line.append((style, char))
        lines.append(line)
        start = end
        while start < len(chars) and chars[start][1] == " ":
            start += 1
    return lines


def logo_color(fraction):
    index = min(int(fraction * 2), 1)
    return "bold fg:#" + "".join(
        f"{round(first + (second - first) * (fraction * 2 - index)):02x}"
        for first, second in zip(RAMP[index], RAMP[index + 1])
    )


class View:
    def __init__(self, menu, columns, plain=False, no_color=False, ascii_only=False, measure=cell_width):
        self.menu = menu
        self.plain, self.ascii_only, self.no_color = plain, ascii_only, no_color
        self.measure = measure
        self.columns = max(2, columns - 1)
        self.text = partial(translate, menu.languages, menu.code)
        self.width = min(self.columns, len(LOGO[-1]) + 6 + measure(self.printable(self.promise())))

    def printable(self, text):
        if self.plain:
            text = text.translate(str.maketrans({"·": "-", "…": "...", "’": "'"}))
        if self.ascii_only:
            text = unicodedata.normalize("NFKD", text)
            text = "".join(char for char in text if not unicodedata.category(char).startswith("M"))
            return text.encode("ascii", errors="replace").decode("ascii")
        return text

    def symbol(self, name):
        return SYMBOLS[name][self.plain]

    def promise(self):
        settings = self.menu.settings
        limit = settings.get("FAILURES", {}).get("value")
        seconds = usual_time(settings)
        if limit is None:
            return self.text("effect.limit.unknown")
        if seconds is None:
            return self.text("effect.limit", count=limit)
        return self.text("effect.limit.time", count=limit, seconds=seconds)

    def rule(self, caption=""):
        rule = self.symbol("rule")
        head = f"{rule * 2} {caption} " if caption else ""
        return [("muted", " " + head + rule * max(0, self.width - 1 - self.measure(self.printable(head))))]

    def state(self):
        if self.menu.checking:
            return ("idle strong", self.symbol("idle") + " " + self.text("state.checking")), ("", ""), ("muted", "")
        kind, title, reason, effect = status_text(self.menu.status, self.menu.settings, self.text)
        return (kind + " strong", self.symbol(kind) + " " + title), ("", reason), ("muted", effect)

    def split(self, left, right):
        right = list(right)
        size = sum(self.measure(self.printable(text)) for _, text in [*left, *right])
        return [*left, ("", " " * max(2, self.width - size)), *right]

    def title(self, title, right=None):
        return self.split([("strong", " " + title)], [self.state()[0]] if right is None else right)

    def cursor(self, focused, style="focus"):
        return (style, f" {self.symbol('pointer')} ") if focused else ("", "   ")

    def tabs(self, active=True):
        row = []
        for letter, tab in VIEW_KEYS.items():
            label = self.text("view." + tab)
            selected = self.menu.tab == tab
            if selected and (self.no_color or self.plain):
                label = "*\u00a0" + label
            style = ("tab" if active else "tab idle") if selected else "muted"
            if row:
                row.append(("", "  "))
            row.extend([("key", f"[{letter.upper()}] "), (style, label)])
        return row

    def keys(self, pairs):
        translated = [(key, self.text("key." + verb, **values), optional) for key, verb, optional, values in pairs]
        spacing = "   "
        while True:
            row = [("", " ")]
            for key, verb, _ in translated:
                if len(row) > 1:
                    row.append(("", spacing))
                row.extend([("strong", key), ("muted", " " + verb)])
            if row_width(row, self.measure) <= self.columns:
                return row
            optional = [index for index, (_, _, can_drop) in enumerate(translated) if can_drop]
            if not optional:
                if spacing == " ":
                    return row
                spacing = " "
                continue
            del translated[optional[-1]]

    def main(self, height):
        menu, text = self.menu, self.text
        state = self.state()
        art_width = len(LOGO[0]) + 4
        head = []
        if not self.plain and self.columns >= art_width + 2 + self.measure(self.printable(self.promise())):
            head.append([])
            for art, (style, line) in zip(LOGO, state):
                logo = [(logo_color(i / (len(art) - 1)), char) for i, char in enumerate(art)]
                indent = 0 if style.endswith("strong") else 2
                head.append([("", " "), *logo, ("", " " * (3 + indent)), (style, line)])
        else:
            head.extend([[(style, (" " if style.endswith("strong") else "   ") + line)] for style, line in state])
        head.append([])
        language = display(menu.languages[menu.code]["language"])
        seconds = usual_time(menu.settings)
        summary = [] if seconds is None else [("muted", text("menu.summary",
                    count=menu.settings["FAILURES"]["value"], seconds=seconds))]
        count = menu.skill_count()
        skills = text("skill.count", count=count) if count is not None else text("value.unavailable")
        version = menu.update.get("installed", text("value.unavailable"))
        if menu.update.get("available"):
            version += f" {self.symbol('update')} {menu.update['latest']}"
        extra = {
            "activity": self.tabs(menu.selected() == "activity"),
            "settings": summary, "phone": [("muted", text("menu.password"))],
            "choose": [("muted", text("menu.password"))], "language": [("muted", language)],
            "skill": [("muted", skills)], "update": [("muted", version)],
        }
        rows, at = [], 0
        offered = menu.items()
        for index, action in enumerate((offered[0], "activity", "settings", "phone", "language", "skill", "update", "exit")):
            group = {0: "menu.lock", 2: "menu.preferences"}.get(index)
            if group or action == "exit":
                rows.append(self.rule(text(group) if group else ""))
            if action not in offered:
                rows.append([])
                continue
            focused = action == menu.selected()
            tint = "leave" if action == "exit" else "focus"
            if focused:
                at = len(rows)
            letter = f"[{MAIN_KEYS[action]}]" if action in MAIN_KEYS else "   "
            label = text("menu." + action)
            suffix = extra.get(action, [])
            if suffix:
                space = self.columns - 7 - row_width(suffix, self.measure)
                if space < self.measure(label) + 2:
                    suffix = [("", "\n       "), *suffix]
                else:
                    label = pad(label, min(20, space))
            rows.append([self.cursor(focused, tint), ("key", letter),
                         (tint if focused else "", " " + label), *suffix])
        action = menu.selected()
        help_key = "help.view." + menu.tab if action == "activity" else "help.menu." + action
        verb = {"on": "on", "off": "off", "exit": "exit", "retry": "retry"}.get(action, "open")
        keys = [(self.symbol("move"), "move", False, {})]
        if action == "activity":
            keys.append((self.symbol("side"), "view", True, {}))
        return head, rows, at, [text(help_key) if action != "exit" else "", ""], [
            *keys, ("Enter", verb, False, {}), ("Esc", "exit", False, {}),
        ]

    def settings(self):
        menu, text = self.menu, self.text
        saved = usual_time(menu.settings)
        draft = usual_time(menu.settings | {name: {"value": value} for name, value in menu.draft.items()})
        time = [("warning strong" if saved != draft else "muted", text("settings.time", seconds=draft)
                 if draft is not None else text("settings.time.unavailable"))]
        if saved != draft:
            previous = text("settings.time.before", seconds=saved) if saved is not None else text(
                "settings.time.before-unavailable")
            time.append(("muted", " " + previous))
        rows, at = [], 0
        names = menu.setting_names()
        column = min(self.columns - 17, max(
            33, max((self.measure(setting_label(name, text)) + 2 for name in names), default=0),
        ))
        for group, group_names in grouped_settings(menu.settings):
            rows.append(self.rule(text("settings." + group)))
            for name in group_names:
                on, value = name == menu.selected(), menu.value(name)
                item = menu.settings[name]
                label = setting_label(name, text)
                if on:
                    at = len(rows)
                row = [self.cursor(on), ("focus" if on else "", pad(label, max(column, self.measure(label) + 2)))]
                if item["type"] == "boolean":
                    for option in (True, False):
                        chosen = value is option
                        label = self.symbol("good" if chosen else "idle") + " " + setting_value(name, option, text)
                        row.append(("good strong" if chosen else "muted", pad(label, 7)))
                    if value is None:
                        row.append(("muted", text("value.unavailable")))
                else:
                    label = setting_value(name, value, text)
                    if on and menu.typing is not None:
                        label = setting_value(name, menu.typing, text)
                    if on and item["type"] == "integer" and (value is not None or menu.typing is not None):
                        label = f"{self.symbol('left')}\u00a0{label}\u00a0{self.symbol('right')}"
                    else:
                        label = "  " + label
                    row.append(("focus" if on else "", pad(label, 14)))
                if name in menu.draft:
                    row.extend([("warning strong", "* "), ("muted", text("settings.before",
                                value=setting_value(name, item["value"], text)))])
                rows.append(row)
        help_lines = ["", ""]
        keys = [(self.symbol("move"), "move", False, {})]
        if names:
            name = menu.selected()
            item = menu.settings[name]
            help_key = "help." + name
            help_lines[0] = text(help_key) if text(help_key) != help_key else ""
            default = setting_value(name, item["default"], text)
            keys += [(self.symbol("side"), "change", True, {})]
            if item["type"] == "integer":
                help_lines[1] = text("edit.range", min=item["min"], max=setting_value(name, item["max"], text),
                                     default=default)
                keys.append(("0-9", "write", True, {}))
            else:
                help_lines[1] = text("edit.default", default=default)
        if menu.typing is not None:
            keys = [("0-9", "write", True, {}), ("Enter", "accept", False, {}), ("Esc", "cancel", False, {})]
        else:
            count = len(menu.draft)
            keys += [("Enter", "save-count" if count else "save", False, {"count": count}),
                     ("Esc", "back", False, {})]
        return [[], self.title(text("menu.settings"), time)], rows, at, help_lines, keys

    def shorten(self, text, room, ending="…"):
        text = self.printable(text)
        if self.measure(text) <= room:
            return text
        ending = self.printable(ending)
        room -= self.measure(ending)
        if room < 0:
            return ""
        end = 0
        for char in text:
            room -= self.measure(char)
            if room < 0:
                break
            end += 1
        return text[:end].rstrip() + ending

    def event_row(self, item, on):
        stamp, kind, fields = item
        hour = stamp.split(" ", 1)[-1]
        values = fields.copy()
        detail = values.get("detail")
        if "reason" in values:
            values["reason"] = self.text("event.reason." + values["reason"])
        tint, mark = {
            "lock": ("focus", "lock"), "return": ("good strong", "good"), "present": ("good strong", "good"),
            "failure": ("warning strong", "warning"), "lock-failed": ("error", "warning"),
        }.get(kind, ("muted strong", "idle"))
        key = "event.tag." + kind
        tag = self.text(key, **values)
        tag = "" if tag == key else tag
        message = self.text("event." + kind, **values)
        label = self.symbol(mark) + " " + tag
        row = [self.cursor(on), ("muted", hour + "  "), (tint, pad(label, 14))]
        header = stamp + (" · " + tag if tag else "")
        info = [header, message + (" · " + display(detail) if detail and kind in ("failure", "lock-failed") else "")]
        return [*row, ("strong" if on else "", message)], info

    def lock_row(self, lock, on):
        seconds = lock["returned_after_seconds"]
        if seconds is None:
            duration = self.text("history.unknown-return")
        else:
            if seconds < 60:
                elapsed = self.text("value.seconds", seconds=seconds)
            elif seconds < 3600:
                elapsed = self.text("value.minutes", minutes=seconds // 60)
            else:
                elapsed = self.text("value.hours", hours=seconds // 3600, minutes=f"{seconds % 3600 // 60:02}")
            duration = self.text("history.returned", time=elapsed)
        label = timestamp(lock["time"], "%Y-%m-%d %H:%M")
        mark = ""
        style = "good" if lock["marked"] else "warning"
        if lock["marked"]:
            mark = self.symbol("done") + " " + self.text("history.marked")
        elif lock["looks_false"]:
            mark = self.symbol("warning") + " " + self.text("history.looks-false")
        return [self.cursor(on), ("focus" if on else "", label + "   "),
                ("", pad(duration, 22)), (style, mark)]

    def list_row(self, position):
        menu = self.menu
        item = menu.items()[position]
        on = position == menu.indices[menu.tab]
        row = self.event_row(item, on)[0] if menu.tab == "events" else self.lock_row(item, on)
        visible, room = [], self.columns
        for style, label in row:
            label = self.printable(label)
            size = self.measure(label)
            if size > room:
                visible.append((style, self.shorten(label, room)))
                break
            visible.append((style, label))
            room -= size
        return visible

    def comparison_rows(self, items, index, current):
        headings = [self.text("history.column." + key) for key in ("failures", "time", "locks", "false", "unknown")]
        widths = [max(minimum, self.measure(self.printable(label)) + 2)
                  for minimum, label in zip((6, 10, 12, 18, 9), headings)]
        values = []
        for item in items:
            seconds = item["usual_seconds"]
            duration = self.text("value.seconds", seconds=seconds) if seconds is not None else self.text("value.unavailable")
            values.append([str(item["failures"]), duration, *[str(item[k]) for k in ("locks", "looks_false", "unknown")]])
        for cells_in_row in values:
            for column, value in enumerate(cells_in_row):
                widths[column] = max(widths[column], self.measure(self.printable(value)) + 2)

        def cells(values):
            return "".join(" " * max(0, width - self.measure(self.printable(value))) + value
                           for width, value in zip(widths, values))

        rows = []
        for position, (item, cells_in_row) in enumerate(zip(items, values)):
            on = position == index
            live = item["failures"] == current
            label = cells(cells_in_row)
            rows.append([self.cursor(on), ("focus" if on else "strong" if live else "", label),
                         ("good", "   " + self.symbol("good") + " " + self.text("history.current") if live else "")])
        return [("muted", "   " + cells(headings))], rows

    def activity(self):
        menu, text = self.menu, self.text
        items = menu.items()
        index, tab = menu.indices[menu.tab], menu.tab
        counter = text("activity.position", index=index + 1, count=len(items)) if items else ""
        head = [[], self.title(text("menu.activity")), self.split([("", " "), *self.tabs()], [("muted", counter)])]
        keys = [(self.symbol("move"), "move", False, {})] if items else []
        keys.append((self.symbol("side"), "view", True, {}))
        rows, info = [], ["", ""]
        data = menu.history or {}
        if tab == "events":
            head.append(self.rule())
            if menu.events is not None:
                if menu.event_error is not None:
                    rows = [[("warning", " " + text("events.denied"))]]
                    info = [text("action.failed", command="afk log --no-pager -o json -n 200"), menu.event_error]
                elif not items:
                    rows = [[("muted", " " + text("events.none"))]]
                else:
                    rows = range(len(items))
                    _, info = self.event_row(items[index], True)
        else:
            status = data.get("status")
            if status in ("ok", "partial"):
                if tab == "locks":
                    head.append(self.rule(text("history.summary", count=len(items),
                                               false=sum(lock["looks_false"] for lock in items))))
                    info = [text("history.help"), text("history.since", at=timestamp(data["period"]["since"], "%Y-%m-%d %H:%M"))]
                    if items:
                        rows = range(len(items))
                        keys.append(("Enter", "undo" if items[index]["marked"] else "mark", False, {}))
                    else:
                        rows = [[("muted", " " + text("history.no-locks"))]]
                else:
                    head.append(self.rule(text("history.compare")))
                    limit = menu.settings.get("FAILURES", {}).get("value")
                    settings = menu.settings | {"FAILURES": {"value": 1}}
                    cycle = usual_time(settings)
                    items = [row | {"usual_seconds": None if cycle is None else row["failures"] * cycle}
                             for row in items]
                    headings, rows = self.comparison_rows(items, index, limit)
                    if items:
                        info = list(comparison_detail({"comparison": items, "failures": limit},
                                                      items[index]["failures"], text))
                if status == "partial":
                    head.append([("muted", " " + text("history.partial"))])
                if data.get("marks_unreadable"):
                    head.append([("warning", " " + text("history.marks-unreadable"))])
                if tab == "compare":
                    head.append(headings)
            else:
                head.append(self.rule())
                if status:
                    rows = [[("muted", " " + text("history." + status))]]
        return head, rows, index, info, [*keys, ("Esc", "back", False, {})]

    def language(self):
        menu, text = self.menu, self.text
        rows, at = [self.rule()], 1
        for code, language in menu.languages.items():
            on, current = code == menu.selected(), code == menu.code
            mark = self.symbol("good" if current else "idle")
            if on:
                at = len(rows)
            rows.append([self.cursor(on), ("good" if current else "muted", mark),
                         ("focus" if on else "", " " + display(language["language"]))])
        info = [text("language.problems"), text("language.diagnostics")] if menu.problems else ["", ""]
        return [[], self.title(text("menu.language"))], rows, at, info, [
            (self.symbol("move"), "move", False, {}), ("Enter", "choose", False, {}), ("Esc", "back", False, {}),
        ]

    def agent_label(self, agent):
        return self.text("skill.shared") if agent == "agents" else AGENTS[agent]

    def skill_mark(self, cell):
        menu = self.menu
        if cell[1] not in menu.scopes:
            return "muted", self.symbol("skill.unavailable")
        if cell in menu.marks:
            state = "remove" if SKILL_ACTIONS[menu.marks[cell]] == "remove" else "add"
        else:
            state = menu.skill_state(cell)
        return MARK_STYLES.get(state, "muted"), self.symbol(
            "skill." + (state if state in MARK_STYLES else "unavailable"))

    def folder_path(self):
        folder, home = self.menu.folder, self.menu.home
        if folder is None:
            return self.text("value.unavailable")
        if home not in (None, "/") and (folder + "/").startswith(home + "/"):
            folder = "~" + folder[len(home):]
        # The end of a long path says more than its start.
        room = self.width - 1 - self.measure(self.printable(self.text("skill.folder", path="")))
        return self.shorten(display(folder)[::-1], room)[::-1]

    def skill(self):
        menu, text = self.menu, self.text
        headings = [text("skill.scope." + scope) for scope in SCOPES]
        smallest = 5 * len(headings)  # two spaces and [x]
        labels = {agent: self.agent_label(agent) for agent in AGENTS}
        room = self.columns - 3 - smallest
        # A narrow terminal shortens the names before the headings.
        names = max(8, min(max(map(self.measure, labels.values())), max(14, room - 8), room))
        room = self.columns - 3 - names - smallest
        widths = []
        for heading in headings:
            widths.append(3 + min(max(0, room), max(0, self.measure(self.printable(heading)) - 3)))
            room -= widths[-1] - 3
        heading_row = [("", " " * (3 + names))]
        for heading, width, scope in zip(headings, widths, SCOPES):
            heading_row.append(("strong" if scope in menu.scopes else "muted",
                                "  " + pad(self.shorten(heading, width), width)))
        rows = []
        for agent, name in labels.items():
            on = agent == menu.selected()
            row = [self.cursor(on), ("focus" if on else "", pad(self.shorten(name, names), names))]
            for scope, width in zip(SCOPES, widths):
                style, mark = self.skill_mark((agent, scope))
                focused = on and scope == menu.scope
                left = (width - 3) // 2
                if not focused:
                    cell = [(style, f" {mark} ")]
                elif self.no_color or self.plain:
                    cell = [("focus", "["), (style, mark), ("focus", "]")]
                else:
                    cell = [(style + " cursor", f" {mark} ")]
                row.extend([("", "  " + " " * left), *cell, ("", " " * (width - 3 - left))])
            rows.append(row)

        cell = menu.cell()
        status, count = menu.skill_state(cell), len(menu.marks)
        marked = menu.marks.get(cell)
        covered = menu.skill_covered(cell)
        if marked:
            info = [text("help.skill.pending." + SKILL_ACTIONS[marked])]
        elif covered:
            info = [text("help.skill.covered", agents=", ".join(labels[agent] for agent in covered))]
        else:
            info = [text(menu.skill_help(cell))]
        if cell[0] == "agents":
            info.append(text("help.skill.shared"))
        if menu.scopes != SCOPES:
            info.append(text("skill.folder.missing" if menu.folder is None else "skill.folder.home"))
        elif menu.skill_git(cell):
            info.append(text("skill." + menu.skill_git(cell)))
        if count:
            removed = sum(SKILL_ACTIONS[state] == "remove" for state in menu.marks.values())
            info.append(text("skill.pending", count=count, added=count - removed, removed=removed))
        info += [""] * (2 - len(info))
        keys = [(self.symbol("move" if menu.scopes != SCOPES else "arrows"), "move", False, {})]
        if marked or status in SKILL_ACTIONS:
            keys.append((text("key.name.space"), "unmark" if marked else SKILL_ACTIONS[status], False, {}))
        keys += [("Enter", "apply-count" if count else "apply", False, {"count": count}), ("Esc", "back", False, {})]
        title = self.title(text("menu.skill"))
        head = [title] if row_width(title, self.measure) <= self.columns else [
            [self.state()[0]], [("strong", " " + text("menu.skill"))],
        ]
        path = [("muted", " " + text("skill.folder", path=self.folder_path()))]
        return [[], *head, path, self.rule(), heading_row], rows, list(AGENTS).index(menu.selected()), info, keys

    def question(self):
        menu, text = self.menu, self.text
        question = menu.question
        count = len(menu.marks if question == "unapplied" else menu.draft)
        title = text(f"question.{question}.title", agent=self.agent_label(menu.selected()) if question == "skill" else "")
        lines = [text(f"question.{question}.help", count=count)]
        if question not in ("discard", "unapplied"):
            lines.append(text(f"question.{question}.detail"))
        keep = text("question.exclude.keep" if question == "exclude" else "question.cancel" if question in ("phone", "skill", "update") else "question.keep")
        accept = text(f"question.{question}.accept")
        choices = [("", " ")]
        for index, name in enumerate((keep, accept)):
            focused = index == menu.answer
            choices.extend([("focus" if focused else "muted",
                             (self.symbol("pointer") + " " if focused else "  ") + name), ("", "    ")])
        rows = [self.rule(), *[[("", "   " + line)] for line in lines], [], choices]
        return [[], self.title(title)], rows, len(rows) - 1, ["", ""], [
            (self.symbol("side"), "choose", False, {}), ("Enter", "confirm", False, {}), ("Esc", "cancel", False, {}),
        ]

    def fit(self, row):
        lines = [[]]
        for index, (style, text) in enumerate(row):
            if index == len(row) - 1:
                text = text.rstrip()
            first, *rest = self.printable(text).split("\n")
            lines[-1].append((style, NUMBER_UNIT.sub("\u00a0", first)))
            lines.extend([[(style, NUMBER_UNIT.sub("\u00a0", part))] for part in rest])
        wrapped = [line for parts in lines for line in wrap_row(parts, self.columns, self.measure)]
        return [[(style, text.replace("\u00a0", " ")) for style, text in parts] for parts in wrapped]

    def question_fits(self, rows):
        height = min(rows, 24)
        head, body, _, _, keys = self.question()
        lines = [*filter(None, head), *body]
        return sum(len(self.fit(row)) for row in lines) + len(self.fit_keys(keys)) + (2 if height >= 16 else 0) <= height

    def fit_keys(self, keys):
        return self.fit([(style, words.replace(" ", "\u00a0") if style == "muted" else words)
                         for style, words in self.keys(keys)])

    def layout(self, rows):
        menu = self.menu
        height = rows if menu.page == "activity" and menu.question is None else min(24, rows)
        if menu.question is not None:
            if not self.question_fits(height):
                message = self.fit([("warning", self.text("question.resize"))])
                back = self.fit(self.keys([("Esc", "back", False, {})]))
                if len(message) + len(back) > height:
                    back = [[("strong", "Esc")]]
                room = max(0, height - len(back))
                return (message[:room] + [[]] * max(0, room - len(message)) + back,
                        menu.question, 0, 1)
            head, body, focus, info, keys = self.question()
        elif menu.page == "main":
            head, body, focus, info, keys = self.main(height)
        else:
            head, body, focus, info, keys = getattr(self, menu.page)()
        footer = [[("" if i == 0 else "muted", " " + line)] if line else [] for i, line in enumerate(info)]
        if menu.notice:
            style, key, values, detail = menu.notice
            mark = {"error": "error", "good": "done", "warning": "warning", "idle": "idle"}.get(style)
            message = self.text(key, **values)
            if mark:
                message = self.symbol(mark) + " " + message
            footer = [[("muted" if style == "idle" else style, " " + message)], [("", " " + detail)] if detail else []]

        fit = self.fit
        header = [line for row in head if row or height >= 16 for line in fit(row)]
        keys = self.fit_keys(keys)
        detail = [line for row in footer for line in fit(row)]
        rule = fit(self.rule()) if height >= 16 else []
        focused_rows = 1
        if height < 16 and menu.question is None and menu.page in ("main", "skill"):
            focused_rows = len(fit(body[focus]))
            compact_header = fit([self.state()[0]])
            if len(header) + focused_rows + len(keys) > height:
                header = compact_header + (fit(head[-1]) if menu.page == "skill" else [])
            if len(header) + focused_rows + len(keys) > height:
                header = compact_header
        available = max(0, height - len(header) - len(keys) - focused_rows - len(rule))
        if menu.question:
            available = max(0, available + 1 - sum(len(fit(row)) for row in body))
        detail = [line for line in detail if line or height >= 16]
        if menu.page == "activity" and menu.tab == "events" and isinstance(body, range) and not menu.notice:
            date_rows = len(fit(footer[0]))
            available = min(available, date_rows + height // 2)
            if available and len(detail) > available:
                detail = detail[:available]
                last = "".join(text for _, text in detail[-1]).rstrip()
                ending = self.printable("…")
                detail[-1] = [("muted", self.shorten(last, self.columns - self.measure(ending), "") + ending)]
        detail = detail[:available]
        foot = rule + detail + keys
        room = max(1, height - len(header) - len(foot))
        name = menu.question or (menu.tab if menu.page == "activity" else menu.page)
        if isinstance(body, range):
            top = max(0, min(menu.scroll.get(name, 0), len(body) - room, focus))
            top = max(top, focus - room + 1)
            visible = [self.list_row(index) for index in body[top:top + room]]
            return header + visible + [[]] * (room - len(visible)) + foot, name, top, room
        body_rows = [fit(row) for row in body]
        starts = [0]
        for block in body_rows:
            starts.append(starts[-1] + len(block))
        start, end = (starts[focus], starts[focus + 1]) if 0 <= focus < len(body) else (0, 0)
        top = max(0, min(menu.scroll.get(name, 0), starts[-1] - room))
        if start < top:
            top = start
        elif end > top + room:
            top = min(start, end - room)
        visible = [row for block in body_rows for row in block][top:top + room]
        return header + visible + [[]] * (room - len(visible)) + foot, name, top, room
