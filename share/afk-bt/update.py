"""Find a new version and install it the way this copy was installed.

It runs as the desktop user. Only sudo and 'afk setup' ask for more. Everything is
imported here because uv replaces this file while it runs.
"""

import argparse
import hashlib
import http.client
import json
import os
import queue
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

API = "https://api.github.com/"
REPOSITORY = "alejandro-meza/afk-bt"
RELEASES = f"repos/{REPOSITORY}/releases"
# Together they leave a margin in the 20 seconds that a query may take.
HTTP_SECONDS = 8
GH_SECONDS = 6
DOWNLOAD_SECONDS = 120
MAX_ANSWER = 1 << 20
MAX_PACKAGE = 20 << 20
PROTECTION_SECONDS = 90
POLL_SECONDS = 2
VERSION = r"(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){2}"

ROOT = Path(os.environ.get("AFK_ROOT") or "/")  # only the tests set it
PACKAGE, LOCAL = ROOT / "usr", ROOT / "usr/local"
UNIT = "lib/systemd/system/afk-bt.service"
# The running service writes the version of its own code here, after publishing its first state.
# systemd deletes it when the service stops.
RUNNING_VERSION = Path(os.environ.get("AFK_RUN_DIR") or "/run/afk-bt") / "version"
FIRST_WITH_UPDATE = "0.4.0"
# Without sources, apt cannot download anything. It rejects --no-download with a local file.
FILE_ONLY = ("--no-install-recommends", "-o", "Dir::Etc::SourceList=/dev/null", "-o", "Dir::Etc::SourceParts=/dev/null",
             "-o", "Dir::Cache::pkgcache=", "-o", "Dir::Cache::srcpkgcache=")


CHANGED = 96  # the file is not the one that was checked
# Runs as root: $1 is the SHA-256 that was checked, $2 the file and the rest goes to apt-get install.
# It installs its own copy, which only root can change, and only if it still has that SHA-256.
INSTALL_AS_ROOT = f"""set -eu
digest=$1 source=$2
shift 2
umask 022
directory=$(mktemp -d)
trap 'rm -rf -- "$directory"' EXIT
# Ctrl+C is for apt: go on, to report how it ended and to clean.
trap : INT
trap 'exit 143' TERM HUP
copy=$directory/afk-bt.deb
head -c {MAX_PACKAGE + 1} -- "$source" > "$copy"
# apt reads it as another user.
chmod 755 "$directory"
chmod 644 "$copy"
[ "$(sha256sum < "$copy" | cut -d' ' -f1)" = "$digest" ] || exit {CHANGED}
apt-get install "$@" "$copy"
"""


class UpdateError(Exception):
    pass


class InstallationError(Exception):
    """An installer failed after changing the installed version."""


def say(message):
    # The commands that follow write to the same terminal.
    print(message, flush=True)


def number(version):
    return tuple(map(int, version.split(".")))


# --- Query ---

class HttpsRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, file, code, message, headers, url):
        if not url.lower().startswith("https://"):
            raise urllib.error.URLError("redirection to an address without https")
        return super().redirect_request(request, file, code, message, headers, url)


def within(seconds, read):
    """Bound the whole operation: a socket timeout covers neither DNS nor a slow sender."""
    results = queue.SimpleQueue()

    def work():
        try:
            results.put((read(), None))
        except Exception as error:
            results.put((None, error))

    threading.Thread(target=work, daemon=True).start()
    try:
        value, error = results.get(timeout=seconds)
    except queue.Empty:
        raise TimeoutError from None
    if error is not None:
        raise error
    return value


def ask_github(path, accept, limit, seconds):
    """Return the answer, or None if GitHub says that it does not exist."""
    request = urllib.request.Request(API + path, headers={"Accept": accept, "User-Agent": "afk-bt"})
    opener = urllib.request.build_opener(HttpsRedirects)

    def read():
        with opener.open(request, timeout=seconds) as answer:
            return answer.read(limit + 1)

    try:
        return within(seconds, read)
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return None
        raise UpdateError(f"GitHub refused the query (HTTP {error.code}).") from None
    except (OSError, http.client.HTTPException, ValueError) as error:
        reason = getattr(error, "reason", error)
        if isinstance(reason, TimeoutError):
            raise UpdateError("GitHub did not answer in time.") from None
        raise UpdateError(f"Could not reach GitHub: {reason or type(reason).__name__}.") from None


def ask_gh(path, accept, limit, seconds):
    """Ask through GitHub CLI, which has the user's access to a private repository."""
    command = ["gh", "api", "--hostname", "github.com", "-H", f"Accept: {accept}", path]
    try:
        process = subprocess.Popen(
            command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env=os.environ | {"GH_PROMPT_DISABLED": "1"}, start_new_session=True)
    except OSError:
        process = None
    if process is not None:
        with process:
            try:
                data = within(seconds, lambda: process.stdout.read(limit + 1))
                if len(data) > limit:
                    return data
                process.wait(1)
            except (TimeoutError, subprocess.TimeoutExpired):
                raise UpdateError("GitHub CLI did not answer in time.") from None
            finally:
                if process.poll() is None:
                    os.killpg(process.pid, signal.SIGKILL)
        if process.returncode == 0:
            return data
    raise UpdateError("Could not read the latest release. If the repository is private, install GitHub CLI (gh) "
                      "and run 'gh auth login' with an account that can read it.")


def latest_release():
    path, accept = f"{RELEASES}/latest", "application/vnd.github+json"
    data = ask_github(path, accept, MAX_ANSWER, HTTP_SECONDS)
    private = data is None
    if private:
        data = ask_gh(path, accept, MAX_ANSWER, GH_SECONDS)
    try:
        if len(data) > MAX_ANSWER:
            raise ValueError
        release = json.loads(data)
        tag = re.fullmatch(f"v({VERSION})", release["tag_name"])
        if tag is None or release.get("draft") or release.get("prerelease"):
            raise ValueError
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        raise UpdateError("The answer is not a valid release.") from None
    return {"version": tag[1], "private": private, "assets": release.get("assets")}


# --- The last result, for the menu and the daily query ---

def cache_directory():
    directory = os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache"
    return Path(directory) / "afk-bt"


def write_file(path, data):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as output:
        pending = Path(output.name)
        try:
            output.write(data)
            output.close()
            pending.replace(path)
        finally:
            pending.unlink(missing_ok=True)


def last_result():
    try:
        fd = os.open(cache_directory() / "update.json", os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as source:
            if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                return {}
            data = source.read(MAX_ANSWER + 1)
        if len(data) > MAX_ANSWER:
            return {}
        result = json.loads(data)
    except (OSError, ValueError, RecursionError):
        return {}
    if not isinstance(result, dict):
        return {}
    latest, announced = result.get("latest"), result.get("announced")
    checked_at = result.get("checked_at", 0)
    if (not isinstance(latest, str) or not re.fullmatch(VERSION, latest)
            or announced is not None and (not isinstance(announced, str) or not re.fullmatch(VERSION, announced))
            or type(checked_at) is not int or checked_at < 0):
        return {}
    return {"checked_at": checked_at, "latest": latest, "announced": announced}


def store_result(latest, checked_at, announced):
    result = {"checked_at": checked_at, "latest": latest, "announced": announced}
    write_file(cache_directory() / "update.json", json.dumps(result).encode() + b"\n")


def query():
    release = latest_release()
    try:
        store_result(release["version"], int(time.time()), last_result().get("announced"))
    except OSError as error:
        print(f"Could not store the result: {error}", file=sys.stderr)
    return release


# --- This installation ---

def has_unit(prefix):
    return (prefix / UNIT).is_file()


def owned_by_package(path):
    try:
        result = subprocess.run(["dpkg-query", "--search", path], stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, timeout=2)
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0 and result.stdout.startswith("afk-bt:")


def uv_tool():
    # The same places as uv, which may not be on the PATH.
    data = os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share"
    return Path(os.environ.get("UV_TOOL_DIR") or Path(data) / "uv/tools").resolve() / "afk-bt"


def install_method(program):
    share = program.parents[1] / "share/afk-bt"
    in_uv = program.is_relative_to(uv_tool())
    # 'afk setup' from uv refuses to install next to the package.
    if has_unit(PACKAGE) and (has_unit(LOCAL) or in_uv):
        return "conflict"
    if share == PACKAGE / "share/afk-bt" and owned_by_package(share / "update.py"):
        return "deb"
    if in_uv or (share == LOCAL / "share/afk-bt" and uv_tool().is_dir()):
        return "uv"
    return "checkout"


def read_version(path):
    try:
        version = path.read_text(encoding="ascii").strip()
    except (OSError, ValueError):
        return None
    return version if re.fullmatch(VERSION, version) else None


def setup_unfinished():
    return (LOCAL / "share/afk-bt/.setup-in-progress").exists()


def version_in(prefix):
    if prefix == LOCAL and setup_unfinished():
        return None  # its files may be of two versions
    return read_version(prefix / "share/afk-bt/version")


def installed_version(program):
    """Return the version of the copy that the service uses, or of this one if there is none."""
    if has_unit(LOCAL) or setup_unfinished() and not has_unit(PACKAGE):
        version = version_in(LOCAL)
        if version is None:
            raise UpdateError("A setup did not finish, so the installed version is not known. To finish it, run: "
                              + ("afk setup" if uv_tool().is_dir() else "bin/afk setup, in the checkout"))
        return version
    version = version_in(PACKAGE if has_unit(PACKAGE) else program.parents[1])
    if version is None:
        raise UpdateError("Could not read the installed version.")
    return version


def afk_output(program, *args, seconds=10):
    try:
        return subprocess.run([program, *args], stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, timeout=seconds).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def running_process():
    """Return the version that the service published and what tells that file from another one."""
    try:
        with RUNNING_VERSION.open(encoding="ascii") as file:
            version, entry = file.read(64).strip(), os.fstat(file.fileno())
    except (OSError, ValueError):
        return None, None
    return (version if re.fullmatch(VERSION, version) else None), (entry.st_ino, entry.st_mtime_ns)


def service_status(program):
    """Ask again if systemd did not answer: one failed query must not look like a change."""
    for attempt in range(3):
        status = afk_json(program, "status")
        if status.get("service") not in (None, "unknown"):
            break
        if attempt < 2:
            time.sleep(POLL_SECONDS)
    return status


def afk_json(program, *args, seconds=10):
    try:
        data = json.loads(afk_output(program, *args, "--json", seconds=seconds))
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def explain_conflict(program):
    uv = uv_tool().is_dir()
    local, package = has_unit(LOCAL), version_in(PACKAGE) or "unknown version"
    other = LOCAL / "share/afk-bt" if local else program.parents[1]
    version = version_in(LOCAL if local else program.parents[1]) or "unknown version"
    say("There are two copies of afk-bt, so nothing was changed:")
    say(f"  {other} ({version}, from {'uv' if uv else 'a checkout'})"
        + (", which the service uses" if local else ""))
    say(f"  {PACKAGE / 'share/afk-bt'} ({package}, from the Debian package)"
        + ("" if local else ", which the service uses"))
    keep_package = [*(["/usr/bin/afk setup"] if local else []), *(["uv tool uninstall afk-bt"] if uv else [])]
    say(f"To keep the package, run: {' && '.join(keep_package)}")
    say("To keep the other one, run 'sudo apt remove afk-bt' and then "
        + ("'afk setup' from uv." if uv else "'bin/afk setup' in the checkout."))


# --- Installation ---

def confirm(yes):
    if yes:
        return
    if not sys.stdin.isatty():
        raise UpdateError("Nothing changed: without a terminal, add --yes to install it.")
    try:
        answer = input("Install it? [y/N] ")
    except EOFError:
        say("")
        answer = ""
    if answer.strip().lower() not in ("y", "yes"):
        raise UpdateError("Nothing changed.")


def run_attached(*command):
    """Run a command on the terminal. Ctrl+C is for it: it must not leave it alone halfway."""
    previous = signal.signal(signal.SIGINT, lambda *_: None)
    try:
        return subprocess.run(command).returncode
    except OSError as error:
        print(f"Could not run {command[0]}: {error.strerror}", file=sys.stderr)
        return 127
    finally:
        signal.signal(signal.SIGINT, previous)


def package_name(version):
    return f"afk-bt_{version}_all.deb"


def download_package(release):
    name = package_name(release["version"])
    try:
        (asset,) = [asset for asset in release["assets"] if asset["name"] == name]
        size, identifier = asset["size"], asset["id"]
        digest = re.fullmatch("sha256:([0-9a-f]{64})", asset["digest"])[1]
        if type(size) is not int or type(identifier) is not int or not 0 < size <= MAX_PACKAGE:
            raise ValueError
    except (ValueError, TypeError, KeyError):
        raise UpdateError(f"The release has no {name} that can be checked.") from None
    say(f"Downloading {name}")
    fetch = ask_gh if release["private"] else ask_github
    data = fetch(f"{RELEASES}/assets/{identifier}", "application/octet-stream", size, DOWNLOAD_SECONDS)
    if data is None:
        raise UpdateError("GitHub no longer has the file of the release.")
    if len(data) != size:
        raise UpdateError("The size of the downloaded file is not the published one.")
    if hashlib.sha256(data).hexdigest() != digest:
        raise UpdateError("The SHA-256 of the downloaded file is not the published one.")
    return data


def read_package(name):
    path = Path(name)
    try:
        if not path.is_file():
            raise UpdateError(f"{name} is not a file.")
        with path.open("rb") as file:
            data = file.read(MAX_PACKAGE + 1)
    except OSError as error:
        raise UpdateError(f"Could not read {name}: {error.strerror}.") from None
    if len(data) > MAX_PACKAGE:
        raise UpdateError(f"{name} is too large to be afk-bt.")
    return data


def package_version(path):
    """Return the version of a package that is afk-bt."""
    try:
        result = subprocess.run(["dpkg-deb", "--field", path, "Package", "Version", "Architecture"],
                                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)
    except (OSError, ValueError, subprocess.SubprocessError):
        raise UpdateError("Could not read the package.") from None
    fields = dict(line.split(": ", 1) for line in result.stdout.splitlines() if ": " in line)
    version = fields.get("Version", "")
    if (result.returncode != 0 or fields.get("Package") != "afk-bt" or fields.get("Architecture") != "all"
            or not re.fullmatch(VERSION, version)):
        raise UpdateError("The file is not a package of afk-bt.")
    return version


def keep_package(data, version, previous):
    """Keep this package for the next update, and the previous one to go back to it."""
    directory = cache_directory() / "packages"
    try:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        directory.chmod(0o700)
        write_file(directory / package_name(version), data)
        for path in directory.glob("afk-bt_*_all.deb"):
            if path.name not in (package_name(version), package_name(previous)):
                path.unlink()
    except OSError as error:
        print(f"Could not keep the package: {error}", file=sys.stderr)


def describe_change(program, installed, version, before):
    say(f"afk-bt {installed} → {version}")
    if before.get("service") == "off":
        say("The lock is off, and will stay off.")
    elif before.get("service") == "failed":
        say(afk_output(program, "status"))
    elif before.get("service") == "on" and (not before.get("protected") or before.get("failures")):
        say(f"The phone is not answering now. {afk_output(program, 'status')}")


def update_package(program, installed, release, options):
    before = service_status(program)
    if release is not None:
        describe_change(program, installed, release["version"], before)
        confirm(options.yes)
        data = download_package(release)
    else:
        data = read_package(options.file)
    with tempfile.TemporaryDirectory(prefix="afk-bt-") as directory:
        # Nobody else reads this copy: root makes its own.
        path = Path(directory) / "afk-bt.deb"
        with open(path, "wb", opener=lambda name, flags: os.open(name, flags | os.O_EXCL, 0o600)) as output:
            output.write(data)
        version = package_version(path)
        if release is not None and version != release["version"]:
            raise UpdateError(f"The package is version {version}, not {release['version']}.")
        if version == installed:
            raise UpdateError(f"{version} is already installed.")
        older = number(version) < number(installed)
        if release is None:
            by_hand = ("sudo apt install " + ("--allow-downgrades " if older else "")
                       + shlex.quote(str(Path(options.file).absolute())))
            if number(version) < number(FIRST_WITH_UPDATE):
                raise UpdateError(f"Nothing changed: {version} does not have 'afk update' to come back from it. "
                                  f"To install it by hand, run: {by_hand}\n"
                                  "The lock may come back on, even if it is off now.")
        if older and not options.allow_downgrade:
            raise UpdateError(f"{version} is older than the installed {installed}. "
                              "To go back to it, add --allow-downgrade.")
        if release is None:
            describe_change(program, installed, version, before)
            confirm(options.yes)
        kept = cache_directory() / "packages" / package_name(installed)
        if kept.is_file():
            back = f"afk update {shlex.quote(str(kept))}" + ("" if older else " --allow-downgrade")
        else:
            back = (f"afk update {package_name(installed)}{'' if older else ' --allow-downgrade'}, with the file "
                    f"from https://github.com/{REPOSITORY}/releases/tag/v{installed}")
        options.started = PACKAGE, back
        status = run_attached("sudo", "/bin/sh", "-c", INSTALL_AS_ROOT, "afk-bt-install",
                              hashlib.sha256(data).hexdigest(), path, "--yes", "--no-remove",
                              *(FILE_ONLY if release is None else []),
                              *(["--allow-downgrades"] if older else []))
    if status == CHANGED and version_in(PACKAGE) == installed:
        raise UpdateError("Nothing changed: the package is not the one that was checked.")
    if status == 1 and version_in(PACKAGE) == installed:
        raise UpdateError("Nothing changed: sudo did not give permission.")
    if status != 0 and release is None and version_in(PACKAGE) == installed:
        raise UpdateError(f"apt ended with status {status} and nothing was installed. If a package that afk-bt "
                          f"needs is missing, this command would download it: {by_hand}")
    check_installer("apt", status, PACKAGE, installed)
    keep_package(data, version, installed)
    return finish(PACKAGE, version, before, back)


def update_uv(program, installed, release, options):
    before = service_status(program)
    version = release["version"]
    describe_change(program, installed, version, before)
    # A private repository is read through SSH, a public one through HTTPS.
    origin = "git+ssh://git@github.com/" if release["private"] else "git+https://github.com/"
    try:
        bin_directory = subprocess.run(["uv", "tool", "dir", "--bin"], stdin=subprocess.DEVNULL,
                                       capture_output=True, text=True, timeout=10, check=True).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        raise UpdateError("Nothing changed: could not run uv, which installed this copy.") from None
    confirm(options.yes)
    # Ask for the password first: without it, uv must not change its copy either.
    if run_attached("sudo", "true") != 0:
        raise UpdateError("Nothing changed: sudo did not give permission.")
    install = ["uv", "tool", "install", "--force"]
    back = f"{shlex.join(install)} {origin}{REPOSITORY}@v{installed} && afk setup"
    options.started = LOCAL, back
    check_installer("uv", run_attached(*install, f"{origin}{REPOSITORY}@v{version}"), LOCAL, installed)
    new_program = Path(bin_directory) / "afk"
    copied = afk_output(new_program, "version")
    if copied != version:
        raise UpdateError(f"uv installed version {copied or 'unknown'}, not {version}, so its setup did not run. "
                          f"The service still has version {version_in(LOCAL) or 'unknown'}.\nTo go back, run: {back}")
    check_installer("'afk setup'", run_attached(new_program, "setup"), LOCAL, installed,
                    "\nTo finish the update, run: afk setup")
    return finish(LOCAL, version, before, back)


def check_installer(command, status, prefix, installed, hint=""):
    if status == 0:
        return
    message = f"{command} ended with status {status}."
    # An interrupted installer may have changed files before the version.
    interrupted = status < 0 or status in (128 + signal.SIGINT, 128 + signal.SIGTERM)
    if version_in(prefix) == installed and not interrupted:
        raise UpdateError(f"{message} The service still has version {installed}.{hint}")
    raise InstallationError(message + hint)


def finish(prefix, version, before, back):
    """Wait for the new version to protect the PC and say the result."""
    program = prefix / "bin/afk"

    def check_version():
        if version_in(prefix) != version:
            raise UpdateError(f"The installation ended, but {version} is not the installed version.\n"
                              f"To go back, run: {back}")

    check_version()
    service = service_status(program).get("service")
    was = before.get("service")
    protected = False
    if was == "off" and service in (None, "unknown"):
        say(f"{version} is installed. The lock was off, and it could not be verified that it stayed off. "
            "To see it, run: afk status")
    elif was == "off" and service != "off":
        say(f"{version} is installed. The lock was off before the update and did not stay off: "
            f"now its state is '{service or 'unknown'}'. To turn it off, run: afk off")
    elif service in ("off", "unconfigured") and was in (service, None, "unknown"):
        say(f"{version} is installed. " + ("To choose the phone, run: afk setup" if service == "unconfigured"
            else ("The lock was off and stays off." if was == "off" else "The lock is off.")
            + " To turn it on, run: afk on"))
        protected = None
    else:
        say(f"{version} is installed. Waiting for the phone to answer")
        deadline = time.monotonic() + PROTECTION_SECONDS
        while True:
            # The same process has to be there before and after, or the state may be of another one.
            earlier = running_process()
            status = afk_json(program, "status", seconds=max(1, min(10, deadline - time.monotonic())))
            later = running_process()
            running = later[0]
            check_version()
            protected = (earlier == later and running == version and status.get("service") == "on"
                         and status.get("protected") is True and status.get("failures") == 0)
            left = deadline - time.monotonic()
            if protected or left <= 0:
                break
            time.sleep(min(POLL_SECONDS, left))
        if protected:
            say(f"The PC is protected by version {version}.")
        elif status.get("service") == "on" and running != version:
            say(f"{version} is installed, but the service "
                + (f"still runs version {running}" if running else "has not said that it runs it")
                + f", so the new version does not protect the PC. {afk_output(program, 'status')}")
        else:
            say(f"{version} is installed, but the PC is not protected. {afk_output(program, 'status')}")
        if not protected:
            say("To see the reason, run: afk log")
    say(f"To go back to the previous version, run: {back}")
    return 3 if protected is False else 0


# --- Commands ---

def check(program, as_json):
    method = install_method(program)
    installed = latest = error = None
    try:
        installed = installed_version(program)
        latest = query()["version"]
    except UpdateError as problem:
        error = str(problem)
    available = latest is not None and number(latest) > number(installed)
    if as_json:
        say(json.dumps({"installed": installed, "latest": latest, "available": available, "method": method,
                        "checked_at": int(time.time()), "error": error}))
    elif installed is None:
        print(error, file=sys.stderr)
    elif error is not None:
        print(f"Installed version: {installed}. Could not check for a new one. {error}", file=sys.stderr)
    elif available:
        say(f"Installed version: {installed}. New version: {latest}. To install it, run: afk update")
    else:
        say(f"Installed version: {installed}. It is up to date.")
    return 0 if error is None else 1


def update(program, options):
    method = install_method(program)
    if method == "conflict":
        explain_conflict(program)
        return 1
    installed, release = installed_version(program), None
    if method == "checkout":
        say("This copy comes from a checkout, so nothing was changed. "
            "Update the checkout and run 'bin/afk setup' in it.")
        return 1
    if options.file is not None and method != "deb":
        raise UpdateError("Nothing changed: a file can only update the Debian package.")
    if options.file is None:
        try:
            release = query()
        except UpdateError as error:
            raise UpdateError(f"Could not check for a new version. {error}") from None
        if number(release["version"]) <= number(installed):
            say(f"Installed version: {installed}. It is up to date.")
            return 0
    return (update_package if method == "deb" else update_uv)(program, installed, release, options)


def scheduled(program):
    def enabled(name):
        return afk_json(program, "config").get(name, {}).get("value") is True

    if not enabled("UPDATE_CHECK"):
        return 0
    try:
        latest, installed = query()["version"], installed_version(program)
    except UpdateError as error:
        # Only for the journal: tomorrow it looks again.
        print(f"Could not check for a new version. {error}", file=sys.stderr)
        return 0
    result = last_result()
    announced = result.get("announced")
    if number(latest) <= number(installed) or announced == latest or not enabled("NOTIFY_EVENTS"):
        return 0
    try:
        # Before the notification: one that cannot be remembered would come back every day.
        store_result(latest, result.get("checked_at"), latest)
    except OSError:
        return 0
    try:
        subprocess.run(["notify-send", "-a", "AFK", "-i", "software-update-available", "Bluetooth lock",
                        f"Version {latest} is available. To install it, run: afk update"],
                       stdin=subprocess.DEVNULL, timeout=10, check=True)
    except (OSError, subprocess.SubprocessError):
        store_result(latest, result.get("checked_at"), announced)
    return 0


def main(program, *arguments):
    parser = argparse.ArgumentParser(prog="afk update", allow_abbrev=False,
                                     description="Find a new version and install it.")
    parser.add_argument("file", nargs="?", metavar="FILE.deb", help="install this package, without network")
    parser.add_argument("--check", action="store_true", help="only look for a new version")
    parser.add_argument("--json", action="store_true", help="with --check, print JSON")
    parser.add_argument("--yes", action="store_true", help="do not ask")
    parser.add_argument("--allow-downgrade", action="store_true", help="accept a FILE.deb with an older version")
    parser.add_argument("--scheduled", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--cached", action="store_true", help=argparse.SUPPRESS)
    options = parser.parse_args(arguments)
    if options.cached and len(arguments) != 1:
        parser.error("--cached cannot be combined with other arguments")
    looking = options.check or options.scheduled
    if looking and (options.file is not None or options.yes or options.allow_downgrade):
        parser.error("--check only looks: it installs nothing")
    if options.json and not options.check:
        parser.error("--json needs --check")
    if options.allow_downgrade and options.file is None:
        parser.error("--allow-downgrade needs FILE.deb")
    options.started = None  # Once an installation starts: its prefix and how to go back.
    program = Path(program).resolve()
    try:
        if options.cached:
            installed = installed_version(program)
            result = last_result()
            latest = result.get("latest")
            say(json.dumps(result | {"installed": installed, "latest": latest,
                                     "available": latest is not None and number(latest) > number(installed)}))
            return 0
        if options.scheduled:
            return scheduled(program)
        if options.check:
            return check(program, options.json)
        return update(program, options)
    except UpdateError as error:
        print(error, file=sys.stderr)
        return 1
    except (Exception, KeyboardInterrupt) as error:
        cancelled = isinstance(error, KeyboardInterrupt)
        if options.started is not None:
            prefix, back = options.started
            print("\nCancelled." if cancelled else error if isinstance(error, InstallationError)
                  else f"Could not finish: {error or type(error).__name__}.",
                  f"The installed version is {version_in(prefix) or 'unknown'}, and it was not confirmed that "
                  f"the PC is protected. To see it, run: afk status\nTo go back, run: {back}",
                  sep="\n", file=sys.stderr)
            return 3
        if not cancelled and not isinstance(error, OSError):
            raise
        print("\nNothing changed." if cancelled else f"Could not finish: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main(*sys.argv[1:]))
