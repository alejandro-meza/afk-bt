"""Exercise afk update against a local server and fake system commands."""

import hashlib
import importlib.util
import json
import os
import pty
import re
import shutil
import stat
import subprocess
import sys
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from test_afk_bt import MAC, REPO, ScriptTest

LATEST = "/repos/alejandro-meza/afk-bt/releases/latest"
ASSET = "/repos/alejandro-meza/afk-bt/releases/assets/7"
RELEASE_PAGE = "https://github.com/alejandro-meza/afk-bt/releases/tag/"
TIMER = "usr/local/lib/systemd/user/afk-bt-update.timer"

specification = importlib.util.spec_from_file_location("update", REPO / "share/afk-bt/update.py")
update = importlib.util.module_from_spec(specification)
specification.loader.exec_module(update)

# Runs the update.py of the copy under test with a local server and short waits.
DRIVER = '''
import importlib.util, os, sys
specification = importlib.util.spec_from_file_location("update", sys.argv[1])
update = importlib.util.module_from_spec(specification)
specification.loader.exec_module(update)
update.API = os.environ["FAKE_API"]
update.POLL_SECONDS = .05
for name in ("HTTP_SECONDS", "GH_SECONDS", "PROTECTION_SECONDS"):
    setattr(update, name, float(os.environ.get("FAKE_" + name, 15)))
raise SystemExit(update.main(*sys.argv[2:]))
'''
INSTALL_VERSION = '''
[ ! -e "$FAKE/fail-{0}" ] || exit "$(<"$FAKE/fail-{0}")"
echo "$version" > "$AFK_ROOT/{1}/share/afk-bt/version"
echo "$version" > "$AFK_RUN_DIR/version"  # the installer restarts the service
[ ! -e "$FAKE/after-install" ] || . "$FAKE/after-install"
'''


def package(version="0.5.0", name="afk-bt", architecture="all"):
    """The fake dpkg-deb reads the fields from the text of the file."""
    return f"Package: {name}\nVersion: {version}\nArchitecture: {architecture}\n".encode()


class UpdateTest(ScriptTest):
    def setUp(self):
        super().setUp()
        self.requests, self.answers = [], {}
        test = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                test.requests.append((self.path, dict(self.headers)))
                answer = test.answers.get(self.path, (404, b"{}"))
                if callable(answer):
                    answer(self)
                    return
                status, body, *headers = answer
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                for header in headers:
                    self.send_header(*header)
                self.end_headers()
                try:
                    self.wfile.write(body)
                except OSError:  # the client may stop reading at its limit
                    pass

            def log_message(self, *_):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.address = f"http://127.0.0.1:{self.server.server_port}"
        thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": .02}, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.write("driver.py", DRIVER)
        self.add_command("update-python", f'''
if [[ ${{3:-}} != */update.py ]]; then exec "{sys.executable}" "$@"; fi
shift 2
exec "{sys.executable}" -B "$FAKE/driver.py" "$@"''')
        self.env.update(AFK_PYTHON=str(self.fake / "bin/update-python"), FAKE_API=self.address + "/")
        self.add_command("gh", "exit 4")
        self.add_command("dpkg-query", '[[ -e $FAKE/package-installed ]] && echo "afk-bt: $2"')
        self.add_command("dpkg-deb", 'cat -- "$2"')
        self.add_command("apt-get", 'cp -- "${!#}" "$FAKE/installed.deb"\nstat -c %a "${!#}" > "$FAKE/installed.mode"\n'
                         "version=$(sed -n 's/^Version: //p' \"${!#}\")\n" + INSTALL_VERSION.format("apt", "usr"))
        self.cache = self.fake / "home/.cache/afk-bt"
        self.result = self.cache / "update.json"
        self.packages = self.cache / "packages"
        self.write("active", "")
        self.write("run/state", "present 0 3\n")
        self.write("run/version", "0.4.0\n")

    def install_copy(self, prefix, version="0.4.0", unit=True):
        """Lay out a copy and return its afk command."""
        prefix = self.fake / prefix
        for directory in ("bin", "share/afk-bt"):
            shutil.copytree(REPO / directory, prefix / directory, dirs_exist_ok=True)
        (prefix / "share/afk-bt/version").write_text(version + "\n")
        if unit:
            path = prefix / "lib/systemd/system/afk-bt.service"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        return prefix / "bin/afk"

    def install_package(self, version="0.4.0"):
        self.write("package-installed", "")
        return self.install_copy("root/usr", version)

    def publish(self, version="0.5.0", data=None, **changes):
        data = package(version) if data is None else data
        asset = {"name": f"afk-bt_{version}_all.deb", "id": 7, "size": len(data),
                 "digest": "sha256:" + hashlib.sha256(data).hexdigest()} | changes
        self.answers[LATEST] = 200, json.dumps({"tag_name": f"v{version}", "draft": False,
                                                "prerelease": False, "assets": [asset]}).encode()
        self.answers[ASSET] = 200, data

    def update(self, afk, *args, answer=None):
        if answer is None:
            return self.run_script(afk, "update", *args)
        master, slave = pty.openpty()
        with os.fdopen(master, "wb", buffering=0) as terminal, os.fdopen(slave, "rb", buffering=0) as stdin:
            terminal.write(answer)
            return self.run_script(afk, "update", *args, stdin=stdin)

    def check_json(self, afk):
        result = self.update(afk, "--check", "--json")
        return json.loads(result.stdout)

    def assert_nothing_installed(self, afk, version="0.4.0"):
        self.assertNotRegex(self.read("calls"), r"(?m)^(sudo|apt-get|uv tool install)")
        self.assertEqual((afk.parents[1] / "share/afk-bt/version").read_text(), version + "\n")


class CheckTest(UpdateTest):
    def setUp(self):
        super().setUp()
        self.afk = self.install_package()

    def test_new_version_is_reported_without_installing_it(self):
        self.publish()
        result = self.update(self.afk, "--check")
        self.assertEqual(result.returncode, 0, result.stderr)
        for text in ("0.4.0", "0.5.0", "afk update"):
            self.assertIn(text, result.stdout)
        self.assert_nothing_installed(self.afk)
        self.assertEqual(json.loads(self.result.read_text())["latest"], "0.5.0")

    def test_same_or_older_release_is_up_to_date_and_compared_as_numbers(self):
        for installed, latest, available in (("0.4.0", "0.4.0", False), ("0.4.0", "0.3.9", False),
                                             ("0.10.0", "0.9.0", False), ("0.9.0", "0.10.0", True)):
            with self.subTest(installed=installed, latest=latest):
                self.install_package(installed)
                self.publish(latest)
                result = self.update(self.afk, "--check")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual("up to date" in result.stdout, not available)

    def assert_check_fails(self, reason):
        result = self.update(self.afk, "--check")
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertEqual(result.stdout, "")
        self.assertIn("Could not check", result.stderr)
        self.assertRegex(result.stderr, reason)
        self.assertNotIn("Traceback", result.stderr)

    def test_failed_queries_say_why_and_keep_the_last_result(self):
        self.cache.mkdir(parents=True)
        previous = '{"checked_at": 1, "latest": "0.4.0", "announced": null}\n'
        self.result.write_text(previous)
        release = {"tag_name": "v0.5.0"}
        answers = {
            "refused": ((403, b"{}"), "refused the query .*403"),
            "server error": ((500, b"{}"), "HTTP 500"),
            "not JSON": ((200, b"<html>"), "not a valid release"),
            "nested": ((200, b"[" * 200000), "not a valid release"),
            "another structure": ((200, b"[]"), "not a valid release"),
            "huge": ((200, json.dumps(release).encode() + b" " * update.MAX_ANSWER), "not a valid release"),
            "prerelease": ((200, json.dumps(release | {"prerelease": True}).encode()), "not a valid release"),
            "http": ((302, b"", ("Location", self.address + "/other")), "without https"),
        }
        for tag in ("0.5.0", "v0.5", "v0.5.0-rc1", "v0.05.0", "v0.5.0\n", 5, None):
            answers[f"tag {tag!r}"] = (200, json.dumps({"tag_name": tag}).encode()), "not a valid release"
        for name, (answer, reason) in answers.items():
            with self.subTest(name):
                self.answers[LATEST] = answer
                self.assert_check_fails(reason)
                self.assertEqual(self.result.read_text(), previous)
        self.assertNotIn("/other", [path for path, _ in self.requests])

    def test_no_network(self):
        self.env["FAKE_API"] = "http://127.0.0.1:1/"
        self.assert_check_fails("Could not reach GitHub: .*refused")

    def test_a_server_that_sends_slowly_is_bounded(self):
        stop = threading.Event()
        self.addCleanup(stop.set)

        def drip(handler):
            handler.send_response(200)
            handler.end_headers()
            while not stop.wait(.05):
                try:
                    handler.wfile.write(b" ")
                except OSError:
                    return

        self.answers[LATEST] = drip
        self.env["FAKE_HTTP_SECONDS"] = "0.5"
        self.assert_check_fails("did not answer in time")

    def test_an_endless_answer_is_cut_at_the_limit(self):
        def flood(handler):
            handler.send_response(200)
            handler.end_headers()
            try:
                while True:
                    handler.wfile.write(b" " * 65536)
            except OSError:
                return

        self.answers[LATEST] = flood
        self.env["FAKE_HTTP_SECONDS"] = "8"
        self.assert_check_fails("not a valid release")

    def test_the_limits_fit_in_twenty_seconds(self):
        # Besides these: one second for gh to end, two for dpkg.
        self.assertLess(update.HTTP_SECONDS + update.GH_SECONDS + 3, 20)

    def test_https_redirection_is_followed_and_others_are_refused(self):
        request = urllib.request.Request("https://example.test/file")
        redirect = update.HttpsRedirects().redirect_request
        self.assertEqual(redirect(request, None, 302, "", {}, "https://example.test/next").full_url,
                         "https://example.test/next")
        for url in ("http://example.test/next", "ftp://example.test/next"):
            with self.subTest(url), self.assertRaises(urllib.error.URLError):
                redirect(request, None, 302, "", {}, url)

    def test_private_repository_is_asked_through_github_cli(self):
        self.write("release", json.dumps({"tag_name": "v0.5.0"}))
        self.add_command("gh", 'cat "$FAKE/release"')
        result = self.update(self.afk, "--check")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("0.5.0", result.stdout)
        self.assertIn(f"gh api --hostname github.com -H Accept: application/vnd.github+json {LATEST[1:]}\n",
                      self.read("calls"))

    def test_private_repository_without_access_says_what_is_needed(self):
        self.assert_check_fails("private.*gh auth login")

    def test_github_cli_that_hangs_is_bounded_and_ended(self):
        # Its child also holds the pipe.
        self.add_command("gh", '/bin/sleep 300 &\necho "$!" > "$FAKE/gh_child"\nwait')
        self.env["FAKE_GH_SECONDS"] = "2"
        self.assert_check_fails("GitHub CLI did not answer")
        child = Path("/proc") / self.read("gh_child").strip()
        deadline = time.monotonic() + 10
        while child.exists():
            self.assertLess(time.monotonic(), deadline, "The child of gh is still running")
            time.sleep(.02)

    def test_query_uses_the_proxy(self):
        self.publish()
        # The test server is the proxy, so it gets the whole address.
        self.answers["http://api.example.test" + LATEST] = self.answers[LATEST]
        self.env.update(FAKE_API="http://api.example.test/", http_proxy=self.address)
        result = self.update(self.afk, "--check")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("0.5.0", result.stdout)

    def test_query_carries_nothing_of_this_pc(self):
        self.publish()
        self.write_settings("FAILURES=17\n")
        self.update(self.afk, "--check")
        ((path, headers),) = self.requests
        self.assertEqual(path, LATEST)
        self.assertEqual(headers, {
            "Accept": "application/vnd.github+json", "User-Agent": "afk-bt", "Accept-Encoding": "identity",
            "Host": self.address.removeprefix("http://"), "Connection": "close",
        })

    def test_json_for_programs(self):
        self.publish()
        before = int(time.time())
        data = self.check_json(self.afk)
        self.assertTrue(before <= data.pop("checked_at") <= time.time())
        self.assertEqual(data, {"installed": "0.4.0", "latest": "0.5.0", "available": True,
                                "method": "deb", "error": None})
        self.answers[LATEST] = 403, b""
        result = self.update(self.afk, "--check", "--json")
        self.assertEqual(result.returncode, 1)
        data = json.loads(result.stdout)
        self.assertIs(type(data.pop("checked_at")), int)
        self.assertIn("403", data.pop("error"))
        self.assertEqual(data, {"installed": "0.4.0", "latest": None, "available": False, "method": "deb"})

    def test_invalid_options_and_root_are_refused_without_a_query(self):
        for args in (["--json"], ["--check", "x.deb"], ["--check", "--yes"], ["--allow-downgrade"], ["--other"],
                     ["--scheduled", "--yes"]):
            with self.subTest(args):
                self.assertEqual(self.update(self.afk, *args).returncode, 2)
        self.env["FAKE_UID"] = "0"
        result = self.update(self.afk, "--check")
        self.assertEqual(result.returncode, 1)
        self.assertIn("without sudo", result.stderr)
        self.assertEqual(self.requests, [])


class MethodTest(UpdateTest):
    def setUp(self):
        super().setUp()
        self.publish()
        self.tool = self.fake / "home/.local/share/uv/tools/afk-bt"

    def test_each_way_to_install(self):
        self.assertEqual(self.check_json(REPO / "bin/afk")["method"], "checkout")
        local = self.install_copy("root/usr/local")
        self.assertEqual(self.check_json(local)["method"], "checkout")
        uv = self.install_copy(self.tool / "lib/python3/site-packages/afk_bt/data", unit=False)
        self.assertEqual(self.check_json(uv)["method"], "uv")
        self.assertEqual(self.check_json(local)["method"], "uv")
        shutil.rmtree(self.root / "usr")
        package_afk = self.install_copy("root/usr")
        self.assertEqual(self.check_json(package_afk)["method"], "checkout", "dpkg does not own it")
        self.write("package-installed", "")
        self.assertEqual(self.check_json(package_afk)["method"], "deb")
        self.assertEqual(self.check_json(uv)["method"], "conflict")

    def test_uv_directory_of_the_user(self):
        self.env["UV_TOOL_DIR"] = str(self.fake / "tools")
        afk = self.install_copy("tools/afk-bt/lib/data", unit=False)
        self.assertEqual(self.check_json(afk)["method"], "uv")

    def test_installed_version_is_the_one_that_the_service_uses(self):
        uv = self.install_copy(self.tool / "lib/data", "0.5.0", unit=False)
        self.install_copy("root/usr/local", "0.4.0")
        data = self.check_json(uv)
        self.assertEqual((data["installed"], data["available"]), ("0.4.0", True))

    def test_unfinished_setup_is_never_up_to_date(self):
        # The uv copy already has the version of the release.
        uv = self.install_copy(self.tool / "lib/data", "0.5.0", unit=False)
        local = self.install_copy("root/usr/local", "0.5.0")
        share = local.parents[1] / "share/afk-bt"
        unit = local.parents[1] / "lib/systemd/system/afk-bt.service"
        marker = share / ".setup-in-progress"
        for name, change in (("mark", marker.touch), ("mark without unit", unit.unlink),
                             ("no version", lambda: (marker.unlink(), unit.touch(), (share / "version").unlink())),
                             ("damaged version", lambda: (share / "version").write_text("5\n"))):
            change()
            for afk in (uv, local):
                for args in (["--check"], ["--yes"]):
                    with self.subTest(name, afk=afk, args=args):
                        result = self.update(afk, *args)
                        self.assertEqual((result.returncode, result.stdout), (1, ""))
                        self.assertIn("A setup did not finish", result.stderr)
                        self.assertIn("run: afk setup\n", result.stderr)
            data = self.check_json(uv)
            self.assertEqual((data["installed"], data["latest"], data["available"]), (None, None, False))
            self.assertIn("A setup did not finish", data["error"])
            self.assertEqual(self.update(uv, "--cached").stdout, "")
        shutil.rmtree(self.tool)
        self.assertIn("run: bin/afk setup, in the checkout\n", self.update(local, "--check").stderr)
        self.assertNotRegex(self.read("calls"), r"(?m)^(sudo|uv) ")
        self.assertEqual(self.requests, [])

    def test_unreadable_version_of_the_package_is_not_taken_from_uv(self):
        package_afk = self.install_package()
        (package_afk.parents[1] / "share/afk-bt/version").unlink()
        uv = self.install_copy(self.tool / "lib/data", "0.5.0", unit=False)
        data = self.check_json(uv)
        self.assertEqual((data["installed"], data["error"]), (None, "Could not read the installed version."))

    def test_checkout_only_says_what_to_do(self):
        result = self.update(REPO / "bin/afk", "--yes")
        self.assertEqual(result.returncode, 1)
        self.assertIn("bin/afk setup", result.stdout)
        self.assertEqual(self.requests, [])
        self.assertNotRegex(self.read("calls"), "sudo|uv ")

    def test_two_copies_are_named_and_nothing_changes(self):
        package_afk = self.install_package("0.5.0")
        local = self.install_copy("root/usr/local", "0.4.0")
        for afk in (package_afk, local):
            for uv in (False, True):
                with self.subTest(afk=afk, uv=uv):
                    if uv:
                        self.tool.mkdir(parents=True)
                    self.assertEqual(self.check_json(afk)["method"], "conflict")
                    result = self.update(afk, "--yes")
                    self.assertEqual(result.returncode, 1)
                    self.assertRegex(result.stdout, rf"{self.root}/usr/local/share/afk-bt \(0\.4\.0, .*\), which the service uses\n")
                    self.assertRegex(result.stdout, rf"{self.root}/usr/share/afk-bt \(0\.5\.0, .*\)\n")
                    self.assertIn("/usr/bin/afk setup", result.stdout)
                    self.assertEqual("uv tool uninstall afk-bt" in result.stdout, uv)
                    self.assertIn("sudo apt remove afk-bt", result.stdout)
                    if uv:
                        self.tool.rmdir()
        self.assertNotIn("sudo", self.read("calls"))

    def test_uv_copy_next_to_the_package_names_the_one_in_use(self):
        self.install_package()
        uv = self.install_copy(self.tool / "lib/data", unit=False)
        result = self.update(uv, "--yes")
        self.assertEqual(result.returncode, 1)
        self.assertRegex(result.stdout, rf"{self.root}/usr/share/afk-bt \(.*\), which the service uses\n")
        self.assertIn("uv tool uninstall afk-bt\n", result.stdout)


class PackageUpdateTest(UpdateTest):
    def setUp(self):
        super().setUp()
        self.afk = self.install_package()

    def put_package(self, name="new.deb", data=None):
        path = self.fake / name
        path.write_bytes(package() if data is None else data)
        return path

    def assert_refused(self, result, reason, installed="0.4.0"):
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertRegex(result.stderr, reason)
        self.assertNotIn("Traceback", result.stderr)
        self.assert_nothing_installed(self.afk, installed)

    def test_confirmed_release_is_downloaded_checked_and_installed(self):
        self.publish()
        result = self.update(self.afk, answer=b"y\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("0.4.0 → 0.5.0", result.stdout)
        self.assertIn("The PC is protected by version 0.5.0.", result.stdout)
        self.assertEqual((self.fake / "installed.deb").read_bytes(), package())
        self.assertEqual(self.read("installed.mode"), "644\n")
        calls = self.read("calls")
        digest = hashlib.sha256(package()).hexdigest()
        asked = re.search(rf"(?m)^ afk-bt-install {digest} (/\S+/afk-bt\.deb) --yes --no-remove$", calls)
        self.assertIsNotNone(asked, calls)
        self.assertEqual(calls.count("sudo /bin/sh -c "), 1)
        installed = re.search(r"(?m)^apt-get install --yes --no-remove (/\S+/afk-bt\.deb)$", calls)
        self.assertIsNotNone(installed, calls)
        # Root installs its own copy, and both are gone afterwards.
        self.assertNotEqual(installed[1], asked[1])
        self.assertFalse(Path(installed[1]).parent.exists())
        self.assertFalse(Path(asked[1]).parent.exists())
        self.assertLess(calls.index("dpkg-deb --field"), calls.index("sudo"))
        self.assertEqual([path for path, _ in self.requests], [LATEST, ASSET])
        self.assertEqual(self.requests[1][1]["Accept"], "application/octet-stream")

    def test_private_release_is_downloaded_through_github_cli(self):
        self.publish()
        self.write("release", self.answers.pop(LATEST)[1].decode())
        self.write("asset", package().decode())
        self.add_command("gh", 'case "${!#}" in */latest) cat "$FAKE/release" ;; */assets/7) cat "$FAKE/asset" ;; esac')
        result = self.update(self.afk, "--yes")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.fake / "installed.deb").read_bytes(), package())
        self.assertEqual([path for path, _ in self.requests], [LATEST])

    def test_cancelled_question_changes_nothing(self):
        self.publish()
        for answer in (b"\n", b"n\n", b"\x04", b"\x03"):
            with self.subTest(answer):
                if answer == b"\x03":
                    # Without a controlling terminal the key sends no signal: send it.
                    self.write("driver.py", DRIVER.replace(
                        "raise SystemExit", "import builtins, signal\n"
                        "builtins.input = lambda *_: signal.raise_signal(signal.SIGINT)\nraise SystemExit"))
                self.assert_refused(self.update(self.afk, answer=answer), "Nothing changed")
        self.assertNotIn(ASSET, [path for path, _ in self.requests])

    def test_without_a_terminal_it_needs_yes(self):
        self.publish()
        self.assert_refused(self.update(self.afk), "--yes")

    def test_package_changed_while_sudo_asks_is_not_installed(self):
        other = package("0.5.0").replace(b"Package: afk-bt", b"Package: afk-bt\nX-Changed: yes")
        self.assertIn(b"X-Changed", other)
        # The password prompt: the file that afk left is replaced before root reads it.
        swap = '''copy=
for argument; do case $argument in */afk-bt.deb) copy=$argument ;; esac; done
stat -c %a "$copy" "${copy%/*}" > "$FAKE/user-modes"
rm -f -- "$copy"
cp -- "$FAKE/other.deb" "$copy"
exec "$@"'''
        for source in ("release", "file"):
            with self.subTest(source):
                self.install_package()
                (self.fake / "installed.deb").unlink(missing_ok=True)
                self.write("calls", "")
                (self.fake / "other.deb").write_bytes(other)
                self.add_command("sudo", swap)
                if source == "release":
                    self.publish()
                    result = self.update(self.afk, "--yes")
                else:
                    result = self.update(self.afk, str(self.put_package()), "--yes")
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn("Nothing changed: the package is not the one that was checked.", result.stderr)
                self.assertNotIn("Traceback", result.stderr)
                self.assertEqual((self.root / "usr/share/afk-bt/version").read_text(), "0.4.0\n")
                self.assertFalse((self.fake / "installed.deb").exists())
                self.assertNotRegex(self.read("calls"), r"(?m)^apt-get install --")
                self.assertEqual(self.read("user-modes"), "600\n700\n")
                self.assertFalse(self.packages.exists())
                copies = re.findall(r"(/\S+)/afk-bt\.deb", self.read("calls"))
                self.assertTrue(copies)
                self.assertFalse(any(Path(copy).exists() for copy in copies))

    def test_kept_packages_are_private(self):
        self.packages.mkdir(parents=True)
        self.packages.chmod(0o755)
        self.publish()
        result = self.update(self.afk, "--yes")
        self.assertEqual(result.returncode, 0, result.stderr)
        kept = self.packages / "afk-bt_0.5.0_all.deb"
        self.assertEqual((stat.S_IMODE(self.packages.stat().st_mode), stat.S_IMODE(kept.stat().st_mode)), (0o700, 0o600))

    def test_refused_password_changes_nothing(self):
        self.publish()
        self.add_command("sudo", "exit 1")
        result = self.update(self.afk, "--yes")
        self.assertEqual(result.returncode, 1)
        self.assertIn("Nothing changed", result.stderr)
        self.assertEqual((self.root / "usr/share/afk-bt/version").read_text(), "0.4.0\n")
        self.assertFalse(self.packages.exists())

    def test_interrupt_during_the_installation_waits_for_it(self):
        self.publish()
        self.add_command("sudo", 'kill -INT "$PPID"\nexec "$@"')
        result = self.update(self.afk, "--yes")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("protected by version 0.5.0", result.stdout)

    def test_failed_installation_says_which_version_is_left(self):
        self.publish()
        self.write("fail-apt", "100\n")
        result = self.update(self.afk, "--yes")
        self.assertEqual(result.returncode, 1)
        self.assertIn("apt ended with status 100. The service still has version 0.4.0.", result.stderr)
        (self.fake / "fail-apt").unlink()

    def test_interrupted_installer_is_not_confirmed_even_with_the_previous_version(self):
        self.publish()
        for status, shown in ((130, 130), ("trap - INT; kill -INT $$", 130)):
            with self.subTest(status):
                self.install_package()
                self.write("fail-apt", f"{status}\n" if status == 130 else "0\n")
                if status != 130:
                    self.add_command("apt-get", "trap - INT; kill -INT $$")
                result = self.update(self.afk, "--yes")
                self.assertEqual(result.returncode, 3, result.stderr)
                for text in (f"apt ended with status {shown}.", "The installed version is 0.4.0", "not confirmed",
                             "run: afk status\n", "To go back, run: "):
                    self.assertIn(text, result.stderr)
                self.assertNotIn("still has version", result.stderr)

    def test_installer_that_fails_after_changing_the_version_is_not_confirmed(self):
        self.publish()
        for end, status in (("exit 100", 100), ("trap - INT; kill -INT $$; exit 9", 130)):
            with self.subTest(end):
                self.install_package()
                self.write("after-install", end + "\n")
                result = self.update(self.afk, "--yes")
                self.assertEqual(result.returncode, 3, result.stderr)
                for text in (f"apt ended with status {status}.", "The installed version is 0.5.0", "not confirmed",
                             "run: afk status\n", "To go back, run: afk update "):
                    self.assertIn(text, result.stderr)
                self.assertNotRegex(result.stdout + result.stderr, "ACTIVE|is protected by")

    def test_altered_or_unverifiable_download_is_refused(self):
        good = package()
        for name, data, changes, reason in (
            ("digest", good, {"digest": "sha256:" + "0" * 64}, "SHA-256"),
            ("shorter", good, {"size": len(good) + 1}, "size"),
            ("longer", good, {"size": len(good) - 1}, "size"),
            ("no digest", good, {"digest": None}, "can be checked"),
            ("another digest", good, {"digest": "md5:" + "0" * 32}, "can be checked"),
            ("too large", good, {"size": update.MAX_PACKAGE + 1}, "can be checked"),
            ("identifier", good, {"id": "../../other"}, "can be checked"),
            ("another name", good, {"name": "other.deb"}, "can be checked"),
            ("another package", package(name="other"), {}, "not a package of afk-bt"),
            ("another architecture", package(architecture="amd64"), {}, "not a package of afk-bt"),
            ("another version", package("0.6.0"), {}, "0.6.0, not 0.5.0"),
        ):
            with self.subTest(name):
                self.publish(data=data, **changes)
                self.assert_refused(self.update(self.afk, "--yes"), reason)

    def test_up_to_date_installs_nothing(self):
        self.publish("0.4.0")
        result = self.update(self.afk, "--yes")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("up to date", result.stdout)
        self.assert_nothing_installed(self.afk)

    def test_failed_query_installs_nothing(self):
        self.answers[LATEST] = 500, b""
        self.assert_refused(self.update(self.afk, "--yes"), "Could not check")

    def test_file_with_a_missing_dependency_is_explained(self):
        path = self.put_package("new version.deb")
        self.write("fail-apt", "100\n")
        self.assert_message_for_missing_dependency(path, "sudo apt install ")
        self.install_package("0.6.0")
        self.assert_message_for_missing_dependency(path, "sudo apt install --allow-downgrades ", "--allow-downgrade")

    def assert_message_for_missing_dependency(self, path, command, *options):
        result = self.update(self.afk, str(path), "--yes", *options)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("apt ended with status 100 and nothing was installed.", result.stderr)
        self.assertIn(f"would download it: {command}'{path}'\n", result.stderr)

    def test_file_is_installed_without_network(self):
        result = self.update(self.afk, str(self.put_package()), answer=b"y\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("0.4.0 → 0.5.0", result.stdout)
        self.assertEqual((self.root / "usr/share/afk-bt/version").read_text(), "0.5.0\n")
        self.assertEqual(self.requests, [])
        self.assertRegex(self.read("calls"), r"(?m)^apt-get install --yes --no-remove "
                                             r"--no-install-recommends -o Dir::Etc::SourceList=/dev/null "
                                             r"-o Dir::Etc::SourceParts=/dev/null -o Dir::Cache::pkgcache= "
                                             r"-o Dir::Cache::srcpkgcache= /\S+/afk-bt\.deb$")

    def test_the_checked_file_is_the_installed_one(self):
        path = self.put_package()
        self.add_command("dpkg-deb", 'cat -- "$2"; echo replaced > "$FAKE/new.deb"')
        result = self.update(self.afk, str(path), "--yes")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(path.read_text(), "replaced\n")
        self.assertEqual((self.fake / "installed.deb").read_bytes(), package())

    def test_unusable_files_are_refused(self):
        for name, data, reason in (
            ("other", package(name="other"), "not a package"), ("text", b"text\n", "not a package"),
            ("version", package("0.5.0-1"), "not a package"), ("same", package("0.4.0"), "already installed"),
        ):
            with self.subTest(name):
                self.assert_refused(self.update(self.afk, str(self.put_package(data=data)), "--yes"), reason)
        self.assert_refused(self.update(self.afk, str(self.fake / "missing.deb"), "--yes"), "not a file")

    def test_older_file_needs_the_option(self):
        self.install_package("0.5.0")
        path = str(self.put_package(data=package("0.4.0")))
        self.assert_refused(self.update(self.afk, path, "--yes"), "older.*--allow-downgrade", "0.5.0")
        result = self.update(self.afk, path, "--yes", "--allow-downgrade")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertRegex(self.read("calls"), r"(?m)^apt-get install .*--allow-downgrades /")

    def test_versions_without_the_update_command_are_left_to_apt(self):
        path = self.put_package("old version.deb", package("0.3.0"))
        for options in ((), ("--allow-downgrade",)):
            with self.subTest(options):
                result = self.update(self.afk, str(path), "--yes", *options)
                self.assert_refused(result, f"run: sudo apt install --allow-downgrades '{path}'\n")
                self.assertIn("The lock may come back on", result.stderr)

    def test_file_is_only_for_the_package(self):
        shutil.rmtree(self.root / "usr")
        (self.fake / "home/.local/share/uv/tools/afk-bt").mkdir(parents=True)
        self.afk = self.install_copy("root/usr/local")
        self.assert_refused(self.update(self.afk, str(self.put_package()), "--yes"), "Debian package")


class ResultTest(UpdateTest):
    def setUp(self):
        super().setUp()
        self.afk = self.install_package()
        self.publish()

    def test_waits_until_the_phone_answers(self):
        self.write("after-install", 'echo "waiting 0 3" > "$AFK_RUN_DIR/state"\n: > "$FAKE/calls"\n')
        # The phone answers when somebody has asked twice.
        self.add_command("bluetoothctl", 'echo "Powered: yes"\n'
                         '[ "$(grep -c "bluetoothctl show" "$FAKE/calls")" -lt 2 ] || echo "present 0 3" > "$AFK_RUN_DIR/state"')
        result = self.update(self.afk, "--yes")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("The PC is protected by version 0.5.0.", result.stdout)

    def test_phone_that_does_not_answer_ends_with_status_3(self):
        for state in ("waiting 0 3", "present 1 3"):
            with self.subTest(state):
                self.install_package()
                self.write("after-install", f'echo "{state}" > "$AFK_RUN_DIR/state"\n')
                self.env["FAKE_PROTECTION_SECONDS"] = "0.3"
                result = self.update(self.afk, "--yes")
                self.assertEqual(result.returncode, 3, result.stderr)
                self.assertIn("0.5.0 is installed, but the PC is not protected.", result.stdout)
                self.assertNotIn("is protected by", result.stdout)
                self.assertIn("afk log", result.stdout)
                self.assertIn("To go back to the previous version, run: ", result.stdout)
        self.assertEqual(update.PROTECTION_SECONDS, 90)

    def test_previous_version_still_running_is_not_taken_for_the_new_one(self):
        self.write("after-install", 'echo 0.4.0 > "$AFK_RUN_DIR/version"\n')
        self.env["FAKE_PROTECTION_SECONDS"] = "0.3"
        result = self.update(self.afk, "--yes")
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertNotIn("is protected by", result.stdout)
        self.assertIn("0.5.0 is installed, but the service still runs version 0.4.0", result.stdout)
        self.assertNotIn("when the phone answers", result.stdout)
        # The new process writes its version after somebody has asked twice.
        self.install_package()
        self.write("calls", "")
        del self.env["FAKE_PROTECTION_SECONDS"]
        self.add_command("bluetoothctl", 'echo "Powered: yes"\n'
                         '[ "$(grep -c "bluetoothctl show" "$FAKE/calls")" -lt 3 ] || grep -qx 0.5.0 "$AFK_RUN_DIR/version" '
                         '|| echo 0.5.0 > "$AFK_RUN_DIR/version"')
        result = self.update(self.afk, "--yes")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("The PC is protected by version 0.5.0.", result.stdout)

    def test_missing_or_damaged_running_version_is_not_confirmed(self):
        self.env["FAKE_PROTECTION_SECONDS"] = "0.3"
        for change in ('rm "$AFK_RUN_DIR/version"', ': > "$AFK_RUN_DIR/version"'):
            with self.subTest(change):
                self.install_package()
                self.write("after-install", change + "\n")
                result = self.update(self.afk, "--yes")
                self.assertEqual(result.returncode, 3, result.stderr)
                self.assertIn("the service has not said that it runs it", result.stdout)
                self.assertNotIn("is protected by", result.stdout)

    def test_running_version_is_read_before_the_state(self):
        # The service changes right after answering, so that state was of the previous version.
        self.write("after-install", 'echo 0.4.0 > "$AFK_RUN_DIR/version"\n')
        self.write("driver.py", DRIVER.replace("raise SystemExit", """
from pathlib import Path
query, run, calls = update.afk_json, Path(os.environ["AFK_RUN_DIR"]), []
def afk_json(*args, **options):
    status = query(*args, **options)
    calls.append(args)
    if len(calls) == 3:  # before installing, after it, and the first one that waits for the phone
        (run / "state").write_text("waiting 0 3\\n")
        (run / "version").write_text("0.5.0\\n")
    return status
update.afk_json = afk_json
raise SystemExit"""))
        self.env["FAKE_PROTECTION_SECONDS"] = "1"
        result = self.update(self.afk, "--yes")
        self.assertEqual(result.returncode, 3, result.stdout)
        self.assertNotIn("is protected by", result.stdout)

    def change_during_the_first_wait(self, path, version):
        self.write("driver.py", DRIVER.replace("raise SystemExit", f"""
from pathlib import Path
query, calls = update.afk_json, []
def afk_json(*args, **options):
    status = query(*args, **options)
    calls.append(args)
    if len(calls) == 3:  # before installing, after it, and the first one that waits for the phone
        Path({str(path)!r}).write_text("{version}\\n")
    return status
update.afk_json = afk_json
raise SystemExit"""))

    def test_another_process_after_the_state_is_not_confirmed(self):
        self.change_during_the_first_wait(self.fake / "run/version", "0.6.0")
        self.env["FAKE_PROTECTION_SECONDS"] = "1"
        result = self.update(self.afk, "--yes")
        self.assertEqual(result.returncode, 3, result.stdout)
        self.assertNotIn("is protected by", result.stdout)
        self.assertIn("runs version 0.6.0", result.stdout)

    def test_another_process_of_the_same_version_is_not_confirmed(self):
        # The state that was read may be of the process that was there before.
        self.write("driver.py", DRIVER.replace("raise SystemExit", f"""
import os
from pathlib import Path
query = update.afk_json
def afk_json(*args, **options):
    status = query(*args, **options)
    path = Path({str(self.fake / "run/version")!r})
    if path.exists():
        path.unlink()
        path.write_text("0.5.0\\n")
    return status
update.afk_json = afk_json
raise SystemExit"""))
        self.env["FAKE_PROTECTION_SECONDS"] = "1"
        result = self.update(self.afk, "--yes")
        self.assertEqual(result.returncode, 3, result.stdout)
        self.assertNotIn("is protected by", result.stdout)

    def test_another_installation_during_the_wait_is_not_confirmed(self):
        self.change_during_the_first_wait(self.root / "usr/share/afk-bt/version", "0.6.0")
        result = self.update(self.afk, "--yes")
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertNotIn("is protected by", result.stdout)
        self.assertIn("0.5.0 is not the installed version", result.stderr)

    def test_release_without_a_version_file_is_an_error(self):
        self.write("after-install", 'rm "$AFK_ROOT/usr/share/afk-bt/version"\n')
        result = self.update(self.afk, "--yes")
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("0.5.0 is not the installed version", result.stderr)
        self.assertIn("To go back, run: ", result.stderr)

    def test_interruption_after_installing_never_says_that_nothing_changed(self):
        for error, reason in (("KeyboardInterrupt", "Cancelled."), ("OSError('full')", "Could not finish: full."),
                              ("ValueError('text')", "Could not finish: text.")):
            for function, at in (("keep_package", 1), ("afk_json", 2), ("afk_json", 3)):
                with self.subTest(error=error, function=function, at=at):
                    self.install_package()
                    self.write("driver.py", DRIVER.replace("raise SystemExit", f"""
original, calls = update.{function}, []
def fail(*args, **options):
    calls.append(args)
    if len(calls) == {at}:
        raise {error}
    return original(*args, **options)
update.{function} = fail
raise SystemExit"""))
                    result = self.update(self.afk, "--yes")
                    self.assertEqual(result.returncode, 3, result.stderr)
                    self.assertNotIn("Nothing changed", result.stdout + result.stderr)
                    self.assertNotIn("Traceback", result.stderr)
                    for text in (reason, "The installed version is 0.5.0", "not confirmed", "run: afk status\n",
                                 "To go back, run: afk update "):
                        self.assertIn(text, result.stderr)

    def test_service_that_does_not_start_is_not_taken_for_one_that_was_off(self):
        self.write("after-install", 'rm "$FAKE/active"\n')
        self.env["FAKE_PROTECTION_SECONDS"] = "0.3"
        self.assertEqual(self.update(self.afk, "--yes").returncode, 3)

    def test_lock_that_was_off_stays_off(self):
        (self.fake / "active").unlink()
        result = self.update(self.afk, "--yes")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("The lock was off and stays off.", result.stdout)
        self.assertNotIn("is protected by", result.stdout)
        self.assertNotRegex(self.read("calls"), "systemctl (re)?start")

    def test_lock_that_was_off_and_cannot_be_asked_about_is_not_said_to_be_back(self):
        (self.fake / "active").unlink()
        self.write("after-install", 'printf "ActiveState=reloading\\nSubState=reload\\n" > "$FAKE/service-properties"\n')
        result = self.update(self.afk, "--yes")
        self.assertEqual(result.returncode, 3, result.stdout)
        self.assertIn("could not be verified that it stayed off", result.stdout)
        self.assertNotIn("did not stay off", result.stdout)

    def test_lock_that_was_off_and_comes_back_is_said(self):
        for change, state in ((': > "$FAKE/active"', "on"),
                              ('printf "ActiveState=failed\\nSubState=failed\\n" > "$FAKE/service-properties"', "failed")):
            with self.subTest(state):
                self.install_package()
                for name in ("active", "service-properties"):
                    (self.fake / name).unlink(missing_ok=True)
                self.write("after-install", change + "\n")
                result = self.update(self.afk, "--yes")
                self.assertEqual(result.returncode, 3, result.stdout)
                self.assertIn(f"did not stay off: now its state is '{state}'", result.stdout)
                self.assertIn("run: afk off\n", result.stdout)
                self.assertNotIn("is protected by", result.stdout)

    def test_unconfigured_package_asks_for_setup(self):
        (self.fake / "conf").unlink()
        result = self.update(self.afk, "--yes")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("afk setup", result.stdout)

    def test_pings_that_fail_are_mentioned_before_the_question(self):
        for state, shown in (("present 0 3", False), ("present 2 3", True), ("absent 0 3", True)):
            with self.subTest(state):
                self.write("run/state", state + "\n")
                result = self.update(self.afk, answer=b"n\n")
                self.assertEqual("The phone is not answering now." in result.stdout.split("Install it?")[0], shown)
                self.assertIn("Install it?", result.stdout)

    def test_previous_package_is_kept_and_the_command_goes_back_to_it(self):
        result = self.update(self.afk, "--yes")
        self.assertIn(f"{RELEASE_PAGE}v0.4.0", result.stdout)
        self.publish("0.6.0")
        result = self.update(self.afk, "--yes")
        self.assertEqual(result.returncode, 0, result.stderr)
        previous = self.packages / "afk-bt_0.5.0_all.deb"
        self.assertEqual(previous.read_bytes(), package("0.5.0"))
        self.assertIn(f"run: afk update {previous} --allow-downgrade\n", result.stdout)
        self.publish("0.7.0")
        self.update(self.afk, "--yes")
        self.assertEqual({path.name for path in self.packages.iterdir()},
                         {"afk-bt_0.6.0_all.deb", "afk-bt_0.7.0_all.deb"})
        result = self.update(self.afk, str(self.packages / "afk-bt_0.6.0_all.deb"), "--allow-downgrade", "--yes")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / "usr/share/afk-bt/version").read_text(), "0.6.0\n")

    def test_installer_that_changes_nothing_is_an_error(self):
        self.add_command("apt-get", "exit 0")
        result = self.update(self.afk, "--yes")
        self.assertEqual(result.returncode, 1)
        self.assertIn("0.5.0 is not the installed version", result.stderr)


class UvUpdateTest(UpdateTest):
    def setUp(self):
        super().setUp()
        self.publish()
        tool = self.fake / "home/.local/share/uv/tools/afk-bt/lib/data"
        self.afk = self.install_copy(tool, unit=False)
        self.install_copy("root/usr/local")
        # Like uv, delete the running copy before the new one is ready.
        self.add_command("uv", f'''
if [[ $* == "tool dir --bin" ]]; then echo "$FAKE/uv-bin"; exit; fi
[ ! -e "$FAKE/fail-uv" ] || exit 2
rm -r "{tool}"
version=${{!#}}
[ ! -e "$FAKE/uv-version" ] || version=@v$(<"$FAKE/uv-version")
printf '#!/bin/bash\\nversion=%s\\nif [ "$1" = version ]; then echo "$version"; exit; fi\\necho "new-afk $*" >> "$FAKE/calls"\\n. "$FAKE/new-setup"\\n' "${{version##*@v}}" > "$FAKE/uv-bin/afk"
chmod 755 "$FAKE/uv-bin/afk"''')
        (self.fake / "uv-bin").mkdir()
        self.write("new-setup", INSTALL_VERSION.format("setup", "usr/local"))

    def install_calls(self):
        return [line for line in self.read("calls").splitlines()
                if line.startswith(("sudo", "uv tool install", "new-afk"))]

    def test_uv_installs_the_tag_and_the_new_copy_runs_setup(self):
        result = self.update(self.afk, answer=b"y\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        source = "git+https://github.com/alejandro-meza/afk-bt"
        self.assertEqual(self.install_calls(), [
            "sudo true", f"uv tool install --force {source}@v0.5.0", "new-afk setup",
        ])
        self.assertIn("protected by version 0.5.0", result.stdout)
        self.assertIn(f"uv tool install --force {source}@v0.4.0 && afk setup\n", result.stdout)

    def test_private_repository_is_installed_through_ssh(self):
        self.write("release", self.answers.pop(LATEST)[1].decode())
        self.add_command("gh", 'cat "$FAKE/release"')
        result = self.update(self.afk, "--yes")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("uv tool install --force git+ssh://git@github.com/alejandro-meza/afk-bt@v0.5.0",
                      self.install_calls())

    def test_refused_password_or_question_leaves_the_uv_copy(self):
        self.assertIn("Nothing changed", self.update(self.afk, answer=b"n\n").stderr)
        self.assertEqual(self.install_calls(), [])
        self.add_command("sudo", "exit 1")
        result = self.update(self.afk, "--yes")
        self.assertEqual(result.returncode, 1)
        self.assertIn("Nothing changed", result.stderr)
        self.assertEqual(self.install_calls(), ["sudo true"])
        self.assertTrue(self.afk.exists())

    def test_failed_steps_say_what_is_left(self):
        self.write("fail-uv", "")
        result = self.update(self.afk, "--yes")
        self.assertEqual(result.returncode, 1)
        self.assertIn("uv ended with status 2. The service still has version 0.4.0.", result.stderr)
        self.assertNotIn("new-afk setup", self.install_calls())
        (self.fake / "fail-uv").unlink()
        self.write("fail-setup", "1\n")
        result = self.update(self.afk, "--yes")
        self.assertEqual(result.returncode, 1)
        self.assertIn("The service still has version 0.4.0.", result.stderr)
        self.assertIn("To finish the update, run: afk setup", result.stderr)

    def test_setup_that_fails_after_changing_files_is_not_confirmed(self):
        for change, installed in (("exit 1", "0.5.0"),
                                  ('echo 0.4.0 > "$AFK_ROOT/usr/local/share/afk-bt/version"\n'
                                   ': > "$AFK_ROOT/usr/local/share/afk-bt/.setup-in-progress"\nexit 1', "unknown")):
            with self.subTest(installed):
                self.install_copy(self.afk.parents[1].relative_to(self.fake), unit=False)
                self.install_copy("root/usr/local")
                self.write("after-install", change + "\n")
                result = self.update(self.afk, "--yes")
                self.assertEqual(result.returncode, 3, result.stderr)
                for text in ("To finish the update, run: afk setup\n", f"The installed version is {installed}",
                             "not confirmed", "run: afk status\n", "@v0.4.0 && afk setup\n"):
                    self.assertIn(text, result.stderr)
                self.assertNotIn("ACTIVE", result.stdout + result.stderr)

    def test_another_version_from_uv_does_not_run_its_setup(self):
        for delivered, shown in (("0.6.0", "0.6.0"), ("", "unknown")):
            with self.subTest(delivered):
                self.install_copy(self.afk.parents[1].relative_to(self.fake), unit=False)
                self.write("uv-version", delivered)
                result = self.update(self.afk, "--yes")
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn(f"uv installed version {shown}, not 0.5.0", result.stderr)
                self.assertIn("The service still has version 0.4.0.", result.stderr)
                self.assertIn("@v0.4.0 && afk setup\n", result.stderr)
                self.assertNotIn("new-afk setup", self.install_calls())

    def test_interruption_after_uv_says_what_is_installed(self):
        self.write("driver.py", DRIVER.replace("raise SystemExit", """
def finish(*_):
    raise KeyboardInterrupt
update.finish = finish
raise SystemExit"""))
        result = self.update(self.afk, "--yes")
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertNotIn("Nothing changed", result.stderr)
        self.assertIn("The installed version is 0.5.0", result.stderr)
        self.assertIn("@v0.4.0 && afk setup\n", result.stderr)

    def test_missing_uv_changes_nothing(self):
        self.add_command("uv", "exit 127")
        result = self.update(self.afk, "--yes")
        self.assertEqual(result.returncode, 1)
        self.assertIn("could not run uv", result.stderr)
        self.assertEqual(self.install_calls(), [])


class ScheduledTest(UpdateTest):
    def setUp(self):
        super().setUp()
        self.afk = self.install_package()
        self.publish()

    def look(self):
        result = self.update(self.afk, "--scheduled")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        return result

    def notifications(self):
        return [line for line in self.read("calls").splitlines() if line.startswith("notify-send")]

    def test_no_query_unless_the_setting_is_yes(self):
        for settings in (None, "UPDATE_CHECK=no\n", "UPDATE_CHECK=1\n"):
            with self.subTest(settings):
                if settings:
                    self.write_settings(settings)
                self.look()
        self.settings.unlink()
        self.settings.mkdir()  # unreadable
        self.look()
        self.assertEqual(self.requests, [])
        self.assertNotRegex(self.read("calls"), r"(?m)^(gh|notify-send)")
        self.assertFalse(self.result.exists())

    def test_setting_is_saved_and_the_next_query_is_made(self):
        for path in ("share/afk-bt/set-config", "share/afk-bt/settings.sh"):
            self.assertTrue((self.root / "usr" / path).exists())
        root_bin = self.root / "usr/local/bin"
        root_bin.mkdir(parents=True)
        (root_bin / "id").symlink_to(self.fake / "bin/id")
        result = self.run_script(self.afk, "config", "set", "UPDATE_CHECK", "yes")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "UPDATE_CHECK: no → yes\n")
        self.assertIn("pkexec", self.read("calls"))
        self.look()
        self.assertEqual(len(self.requests), 1)

    def test_one_notification_for_each_version(self):
        self.write_settings("UPDATE_CHECK=yes\n")
        self.look()
        self.look()
        self.update(self.afk, "--check")
        self.look()
        self.assertEqual(len(self.requests), 4)
        (notification,) = self.notifications()
        self.assertIn("0.5.0", notification)
        self.publish("0.6.0")
        self.look()
        self.assertEqual(len(self.notifications()), 2)

    def test_installed_version_is_not_announced(self):
        self.write_settings("UPDATE_CHECK=yes\n")
        self.publish("0.4.0")
        self.look()
        self.assertEqual(self.notifications(), [])

    def test_silence_covers_new_versions_until_it_ends(self):
        self.write_settings("UPDATE_CHECK=yes\nNOTIFY_EVENTS=no\n")
        self.look()
        self.assertEqual(self.notifications(), [])
        self.assertEqual(json.loads(self.result.read_text())["latest"], "0.5.0")
        self.write_settings("UPDATE_CHECK=yes\n")
        self.look()
        self.assertEqual(len(self.notifications()), 1)

    def test_failed_query_is_silent_and_the_last_result_keeps_its_date(self):
        self.write_settings("UPDATE_CHECK=yes\n")
        self.cache.mkdir(parents=True)
        previous = '{"checked_at": 1, "latest": "0.4.0", "announced": null}\n'
        self.result.write_text(previous)
        self.answers[LATEST] = 500, b""
        self.assertIn("HTTP 500", self.look().stderr)
        self.assertEqual(self.notifications(), [])
        self.assertEqual(self.result.read_text(), previous)

    def test_undelivered_notification_is_sent_the_next_day(self):
        self.write_settings("UPDATE_CHECK=yes\n")
        self.add_command("notify-send", "exit 1")
        self.look()
        self.add_command("notify-send", "")
        self.look()
        self.look()
        self.assertEqual(len(self.notifications()), 2)

    def test_damaged_or_unwritable_result_does_not_repeat_the_notification(self):
        self.write_settings("UPDATE_CHECK=yes\n")
        self.cache.mkdir(parents=True)
        self.result.write_text("[1")
        self.look()
        self.assertEqual(len(self.notifications()), 1)
        shutil.rmtree(self.cache)
        self.cache.write_text("")
        self.look()
        self.assertEqual(len(self.notifications()), 1)

    def test_service_and_notifier_do_not_use_the_update_command(self):
        for path in ("sbin/afk-bt", "share/afk-bt/history.sh", "share/afk-bt/notice.py", "share/afk-bt/set-config"):
            self.assertNotIn("update.py", (REPO / path).read_text())
        unit = (REPO / "systemd/afk-bt.service.in").read_text()
        self.assertIn("\nRestrictAddressFamilies=AF_UNIX AF_BLUETOOTH\n", unit)


class TimerTest(ScriptTest):
    def test_timer_runs_the_scheduled_query_once_a_day(self):
        timer = (REPO / "systemd/afk-bt-update.timer").read_text()
        for line in ("OnCalendar=daily", "RandomizedDelaySec=2h", "Persistent=true", "WantedBy=timers.target"):
            self.assertIn(f"\n{line}\n", timer)
        service = (REPO / "systemd/afk-bt-update.service.in").read_text()
        self.assertIn("\nExecStart=@PREFIX@/bin/afk update --scheduled\n", service)

    def test_local_setup_enables_the_timer_and_removal_disables_it(self):
        self.write("pings", "ok\n")
        result = self.run_script("bin/afk", "setup", "--mac", MAC, "--no-shortcut")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.root / TIMER).exists())
        calls = self.read("calls")
        self.assertLess(calls.index("systemctl --user daemon-reload"),
                        calls.index("systemctl --user enable afk-bt-update.timer"))
        self.assertIn("systemctl --user restart afk-bt-update.timer", calls)
        self.write("calls", "")
        result = self.run_script("bin/afk", "setup", "--remove")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.root / TIMER).exists())
        for action in ("stop", "disable"):
            self.assertIn(f"systemctl --user {action} afk-bt-update.timer", self.read("calls"))


if __name__ == "__main__":
    unittest.main()
