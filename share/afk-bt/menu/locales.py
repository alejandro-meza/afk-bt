"""Load menu translations and manage the desktop user's language choice."""

import json
import os
import re
import stat
import sys
import tempfile
import unicodedata
from pathlib import Path

LOCALES = Path(__file__).resolve().parents[1] / "locales"
CODE = re.compile(r"[A-Za-z][A-Za-z0-9_-]*")
PLACEHOLDER = re.compile(r"\{([^{}]+)\}")
ADDRESS = re.compile(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}", re.IGNORECASE)
MAX_LOCALE_SIZE = 64 * 1024
MAX_TEXT_LENGTH = 500


def read_regular(path, limit):
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError("Expected a regular file")
    # The entry could have changed since lstat. Never wait for a FIFO to open.
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb") as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("Expected a regular file")
        if info.st_size > limit:
            raise ValueError(f"File exceeds {limit} bytes")
        data = source.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"File exceeds {limit} bytes")
    return data.decode("utf-8")


def read_language(path, default_name=None):
    try:
        locale = json.loads(read_regular(path, MAX_LOCALE_SIZE))
    except json.JSONDecodeError as error:
        raise ValueError(f"Invalid JSON at line {error.lineno}, column {error.colno}: {error.msg}") from None
    except RecursionError:
        raise ValueError("JSON is nested too deeply") from None
    if not isinstance(locale, dict) or not isinstance(locale.get("texts"), dict):
        raise ValueError("Expected a 'texts' object")
    if not all(isinstance(value, str) for value in locale["texts"].values()):
        raise ValueError("Each entry in 'texts' must be a string")
    name = locale.get("language", default_name)
    if not isinstance(name, str) or not visible(name):
        raise ValueError("Expected a visible 'language' name")
    if locale.keys() - {"language", "texts"}:
        raise ValueError("Unexpected fields outside 'language' and 'texts'")
    locale["language"] = name
    return locale


def load_languages(directory=LOCALES, user_directory=None, problems=None):
    if problems is None:
        problems = []
    languages = {}
    for folder in (directory, user_directory):
        if folder is None:
            continue
        user = folder == user_directory
        if user:
            if "en" not in languages:
                break
            reference = languages["en"]["texts"]
        try:
            paths = sorted(folder.iterdir())
        except FileNotFoundError:
            continue
        except OSError as error:
            problems.append(display(f"{folder}: {error.strerror}"))
            continue
        for path in paths:
            if not path.name.endswith(".json"):
                continue
            code = path.stem
            installed = languages.get(code, {}) if user else {}
            try:
                if not CODE.fullmatch(code):
                    raise ValueError("Invalid language code in filename")
                locale = read_language(path, installed.get("language"))
                if code == "en" and not user and not all(map(visible, locale["texts"].values())):
                    raise ValueError("The English menu texts must be visible")
            except (OSError, ValueError) as error:
                detail = error.strerror if isinstance(error, OSError) else str(error)
                problems.append(display(f"{path}: {detail}"))
                continue
            if user:
                overrides = {}
                for key, value in locale["texts"].items():
                    if key not in reference:
                        problems.append(display(f"{path}: unknown text '{key}'"))
                        continue
                    if len(value) > MAX_TEXT_LENGTH:
                        problems.append(display(f"{path}: '{key}' has more than {MAX_TEXT_LENGTH} characters"))
                        continue
                    if visible(value):
                        if sorted(PLACEHOLDER.findall(value)) != sorted(PLACEHOLDER.findall(reference[key])):
                            problems.append(display(f"{path}: placeholders differ for '{key}'"))
                        overrides[key] = value
                locale["texts"] = installed.get("texts", {}) | overrides
                if code == "en":
                    locale["reference"] = reference
            languages[code] = locale
    if "en" not in languages:
        raise ValueError("The English menu texts are missing or invalid")
    return dict(sorted(languages.items()))


def clean(text):
    return "".join(char for char in text if unicodedata.category(char) not in {"Cc", "Cf", "Cs", "Zl", "Zp"})


def visible(text):
    return any(char.isprintable() and not char.isspace()
               and char not in "\u115f\u1160\u2800\u3164\uffa0"
               and not unicodedata.category(char).startswith("M") for char in text)


def display(text):
    return ADDRESS.sub("[address omitted]", clean(text))


def translate(languages, code, key, **values):
    english_locale = languages["en"]
    english = english_locale.get("reference", english_locale["texts"]).get(key)
    if english is None:
        return clean(key)
    text = languages[code]["texts"].get(key, "")
    if not visible(text):
        text = english_locale["texts"].get(key, english)
    allowed = set(PLACEHOLDER.findall(english))
    result = PLACEHOLDER.sub(
        lambda match: display(str(values[match[1]]))
        if match[1] in allowed and match[1] in values else match[0],
        text,
    )
    return display(result)


def preference_file():
    directory = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(directory) / "afk-bt" / "language"


def current_language(languages):
    override = os.environ.get("AFK_LANG")
    if override in languages:
        return override
    try:
        saved = read_regular(preference_file(), 256).strip()
    except (OSError, ValueError):
        saved = ""
    return saved if saved in languages else "en"


def language_command(languages, args, problems):
    for problem in problems:
        print(problem, file=sys.stderr)
    if not args:
        print(current_language(languages))
        return 0
    if len(args) != 1 or args[0] not in languages:
        print("Choose a language from: " + " ".join(languages), file=sys.stderr)
        return 2
    path = preference_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8",
                                     delete=False) as output:
        pending = Path(output.name)
        try:
            output.write(args[0] + "\n")
            output.close()
            pending.replace(path)
        finally:
            pending.unlink(missing_ok=True)
    return 0
