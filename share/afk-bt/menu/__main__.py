"""Entry point for the full-screen menu and the standalone language command."""

import os
import sys
from pathlib import Path


def report(message):
    try:
        print(message, file=sys.stderr, flush=True)
    except OSError:
        pass


def main(args):
    # In isolated mode Python omits the script directory from sys.path.
    directory = Path(__file__).resolve().parent
    sys.path[:0] = [str(directory), str(directory.parent)]
    try:
        # Before loading the rest: files replaced meanwhile must not pass for the ones that are running.
        version = (directory.parent / "version").read_text(encoding="ascii").strip()
    except (OSError, ValueError):
        version = None
    from locales import current_language, display, language_command, load_languages, preference_file, translate

    operation, *arguments = args
    if operation == "panel":
        try:
            if os.tcgetpgrp(sys.stdin.fileno()) != os.getpgrp():
                return 75
        except OSError:
            return 75
        try:
            from screen import Screen
        except ModuleNotFoundError as error:
            if error.name == "prompt_toolkit":
                return 69
            raise
    problems = []
    languages = load_languages(user_directory=preference_file().parent / "locales", problems=problems)
    if operation == "language":
        return language_command(languages, arguments, problems)
    code = current_language(languages)
    try:
        Screen(arguments[0], languages, code, problems, version).run()
    except Exception as error:
        detail = display(" ".join(str(error).splitlines())) or type(error).__name__
        report(translate(languages, code, "menu.error", detail=detail))
        return 1
    return 0


if __name__ == "__main__":
    try:
        status = main(sys.argv[1:])
    except (KeyboardInterrupt, BrokenPipeError):
        status = 1
    except Exception as error:
        detail = "".join(char for char in " ".join(str(error).splitlines()) if char.isprintable())
        report(f"Could not run afk: {detail or type(error).__name__}")
        status = 1
    raise SystemExit(status)
