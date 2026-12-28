"""Check the packaged agent skill, `afk skill` and how setup and packages carry it."""

import hashlib
import importlib.util
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
import unittest
from functools import partial
from pathlib import Path
from unittest import mock

from test_afk_bt import MAC, REPO, ScriptTest

SHARE = REPO / "share/afk-bt"
SKILL_MD = SHARE / "skill/afk-bt" / "SKILL.md"
SKILL_PY = SHARE / "skill.py"
# name: folder with "skills" in the home, variable, the one in a project, what it also reads in each place.
ROWS = {
    "claude": (".claude", "CLAUDE_CONFIG_DIR", ".claude", [], []),
    "agents": (".agents", None, ".agents", [], []),
    "kimi": (".kimi-code", "KIMI_CODE_HOME", ".kimi-code", ["agents"], ["agents"]),
    "opencode": (".config/opencode", None, ".opencode", ["claude", "agents"], ["claude", "agents"]),
    "cline": (".cline", "CLINE_DIR", ".cline", ["agents"], ["agents"]),
    "kilo": (".kilo", None, ".kilo", ["claude", "agents"], ["claude", "agents"]),
    "lumo": (".lumo", "LUMO_HOME", ".lumo", [], ["claude", "agents"]),
    "pi": (".pi/agent", "PI_CODING_AGENT_DIR", ".pi", ["agents"], ["agents"]),
    "qwen": (".qwen", "QWEN_HOME", ".qwen", ["agents"], ["agents"]),
    "grok": (".grok", "GROK_HOME", ".grok", ["claude", "agents"], ["claude"]),
    "kiro": (".kiro", "KIRO_HOME", ".kiro", [], []),
}
AGENTS = tuple(ROWS)
AGENT_DEFAULT_DIR = {agent: row[0] for agent, row in ROWS.items()}
AGENT_ENV = {agent: row[1] for agent, row in ROWS.items() if row[1]}
FOUR_STATES = {"absent", "current", "outdated", "modified"}
SKILL_NOTE = "Agent skills in your home are kept. Remove them with: afk skill remove"


def load_skill_module():
    spec = importlib.util.spec_from_file_location("afk_packaged_skill", SKILL_PY)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def skill_spans(text):
    spans = re.findall(r"`([^`]+)`", text)
    fenced = []
    for block in re.findall(r"```[^\n]*\n(.*?)```", text, re.S):
        for line in block.splitlines():
            line = line.strip()
            if line.startswith("afk "):
                fenced.append(line)
    return spans, fenced


def dispatched_commands(source):
    """Return the commands that bin/afk handles, from its own dispatcher and nowhere else."""
    dispatcher = source.partition("\ncommand=$1\n")[2]
    labels = re.findall(r"^  ([a-z][a-z|-]*)\)", dispatcher, re.M)
    return {command for label in labels for command in label.split("|")}


def check_skill_references(text, context):
    """Return a list of named problems with afk commands, options and JSON fields."""
    spans, fenced = skill_spans(text)
    errors = []
    for span in spans:
        if re.fullmatch(r"[a-z]+(_[a-z]+)+", span) and span not in context["fields"]:
            errors.append(f"unknown JSON field in skill: {span}")
    snippets = [span for span in spans if span.startswith("afk ")] + fenced
    for span in snippets:
        tokens = shlex.split(span)
        if tokens[0] != "afk":
            errors.append(f"not an afk command: {span}")
            continue
        if len(tokens) == 1:
            continue
        command = tokens[1]
        rest = tokens[2:]
        if command not in context["commands"]:
            errors.append(f"unknown afk command in skill: {span}")
            continue
        if command in ("on", "off", "toggle"):
            if rest:
                errors.append(f"unexpected arguments for afk {command}: {span}")
        elif command == "log":
            if rest or "-f" in span:
                errors.append(f"afk log in skill must not follow or pass unverified options: {span}")
        elif command == "status":
            if rest not in ([], ["--json"]):
                errors.append(f"unknown afk status option in skill: {span}")
        elif command == "stats":
            if rest not in ([], ["--json"]):
                errors.append(f"unknown afk stats option in skill: {span}")
        elif command == "config":
            if rest in ([], ["--json"]):
                continue
            if rest and rest[0] == "set":
                pairs = rest[1:]
                if len(pairs) % 2 != 0:
                    errors.append(f"incomplete afk config set in skill: {span}")
                    continue
                for name, value in zip(pairs[::2], pairs[1::2]):
                    if name == "NAME" and value == "VALUE":
                        continue
                    if name not in context["config"]:
                        errors.append(f"unknown setting in skill: {name} ({span})")
                        continue
                    spec = context["config"][name]
                    if spec["type"] == "integer":
                        if not (value.isdigit() and spec["min"] <= int(value) <= spec["max"]):
                            errors.append(f"out-of-range setting value in skill: {name} {value}")
                    elif value not in ("yes", "no"):
                        errors.append(f"non-boolean setting value in skill: {name} {value}")
            else:
                errors.append(f"unknown afk config option in skill: {span}")
        elif command == "mark-false":
            args = [token for token in rest if token != "--undo"]
            if len(args) != len(rest) - rest.count("--undo") or len(args) > 1:
                errors.append(f"repeated option in skill: {span}")
            for token in args:
                if token != "ID" and not token.isdigit():
                    errors.append(f"unknown mark-false argument in skill: {token} ({span})")
            for option in rest:
                if option.startswith("-") and option != "--undo":
                    errors.append(f"unknown mark-false option in skill: {option}")
        elif command == "setup":
            for option in rest:
                if option.startswith("-") and option not in context["setup_options"]:
                    errors.append(f"unknown afk setup option in skill: {option}")
                elif not option.startswith("-") and option != context.get("placeholder_mac"):
                    errors.append(f"unexpected setup argument in skill: {span}")
        elif command == "skill":
            sub = rest[0] if rest else ""
            if sub not in ("install", "status", "remove"):
                errors.append(f"unknown afk skill subcommand in skill: {span}")
                continue
            help_text = context["skill_help"][sub]
            for token in rest[1:]:
                if token.startswith("-") and token not in help_text:
                    errors.append(f"unknown afk skill option in skill: {token}")
                elif token in AGENTS or token == "all":
                    pass
        elif command == "update":
            if rest:
                errors.append(f"unverified afk update arguments in skill: {span}")
    for span in spans:
        first = span.split(" ", 1)[0]
        if first in ("sudo", "pkexec", "journalctl") or span.startswith(("rm ", "sed ", "vi ", "nano ")):
            errors.append(f"forbidden direct command in skill: {span}")
    return errors


class SkillDocumentTest(ScriptTest):
    def setUp(self):
        super().setUp()
        self.env["XDG_STATE_HOME"] = str(self.fake / "xdg-state")
        self.text = SKILL_MD.read_text(encoding="utf-8") if SKILL_MD.exists() else ""

    def real_context(self):
        now = int(time.time())
        history = (
            f"{now - 3 * 86400} armed\n{now - 3 * 86400 + 15} failed 1\n"
            f"{now - 3 * 86400 + 45} failed 2\n{now - 3 * 86400 + 45} locked\n"
            f"{now - 3 * 86400 + 60} returned\n"
        )
        path = self.root / "var/lib/afk-bt/history"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(history)
        status = subprocess.run([REPO / "bin/afk", "status", "--json"], env=self.env,
                                capture_output=True, text=True, timeout=20)
        self.assertEqual(status.returncode, 0, status.stderr)
        config = subprocess.run([REPO / "bin/afk", "config", "--json"], env=self.env,
                                capture_output=True, text=True, timeout=20)
        self.assertEqual(config.returncode, 0, config.stderr)
        stats = subprocess.run([REPO / "bin/afk", "stats", "--json"], env=self.env,
                               capture_output=True, text=True, timeout=20)
        self.assertEqual(stats.returncode, 0, stats.stderr)
        status_data = json.loads(status.stdout)
        config_data = json.loads(config.stdout)
        stats_data = json.loads(stats.stdout)
        self.assertTrue(stats_data["comparison"], "expected comparison rows in fixture")
        self.assertTrue(stats_data["locks"], "expected lock rows in fixture")

        fields = set(status_data) | set(stats_data) | set(stats_data["period"])
        fields.update(stats_data["comparison"][0])
        fields.update(stats_data["locks"][0])
        fields.update(next(iter(config_data.values())))

        commands = dispatched_commands((REPO / "bin/afk").read_text())
        self.assertIn("skill", commands, "bin/afk does not dispatch 'skill'")

        setup_source = (SHARE / "setup").read_text()
        setup_options = set(re.findall(r"--[a-z][a-z-]+(?=\))", setup_source))

        skill_help = {}
        for sub in ("install", "status", "remove"):
            result = subprocess.run([REPO / "bin/afk", "skill", sub, "--help"], env=self.env,
                                    capture_output=True, text=True, timeout=20)
            self.assertEqual(result.returncode, 0, f"afk skill {sub} --help failed: {result.stderr}")
            skill_help[sub] = result.stdout

        return dict(fields=fields, commands=commands, config=config_data,
                    setup_options=setup_options, skill_help=skill_help,
                    status=status_data, stats=stats_data,
                    status_values={"present", "absent", "waiting", "unseen", "paused", "unavailable"})

    def test_frontmatter_length_and_required_guidance(self):
        self.assertTrue(self.text, "missing SKILL.md")
        lines = self.text.splitlines()
        self.assertLess(len(lines), 150)
        self.assertEqual(lines[0], "---")
        header_end = lines[1:].index("---") + 1
        header = lines[1:header_end]
        self.assertIn("name: afk-bt", header)
        descriptions = [line for line in header if line.startswith("description:")]
        self.assertEqual(len(descriptions), 1)
        for phrase in ("lock", "false locks", "phone", "Bluetooth"):
            self.assertIn(phrase.lower(), descriptions[0].lower())

        for phrase in (
            "afk status --json", "afk config --json", "afk stats --json", "afk mark-false",
            "not enough data yet", "7 days", "10 locks", "usual_seconds", "unknown",
            "looks false", "shows when the user was away", "copied",
        ):
            self.assertIn(phrase, self.text)
        lowered = self.text.lower()
        for target in ("turning the lock off", "changing the phone", "updating afk-bt"):
            self.assertIn(target, lowered)

    def test_every_named_command_option_and_json_field_exists(self):
        context = self.real_context()
        errors = check_skill_references(self.text, context)
        self.assertEqual(errors, [], "\n".join(errors))

        for name in ("service", "state", "protected", "bluetooth", "failures", "max_failures",
                     "lock_failed", "lock_on_bluetooth_failure"):
            self.assertIn(name, context["status"])
            self.assertIn(f"`{name}`", self.text)
        for name in ("value", "default", "type", "min", "max"):
            self.assertIn(name, next(iter(context["config"].values())))
            self.assertIn(f"`{name}`", self.text)

        spans, _ = skill_spans(self.text)
        allowed_placeholders = {"NAME", "VALUE", "ID"}
        for span in spans:
            if re.fullmatch(r"[A-Z][A-Z_]+", span) and span not in allowed_placeholders:
                self.assertIn(span, context["config"], f"unknown setting or constant: {span}")

    def test_checker_fails_and_names_removed_commands_and_missing_fields(self):
        context = self.real_context()
        bad_text = (
            "`afk status-gone --json` and `afk config --bogus` and `afk skill frobnicate` "
            "and `made_up_field` and `sudo rm -rf /etc`"
        )
        errors = check_skill_references(bad_text, context)
        joined = "\n".join(errors)
        for expected in ("afk status-gone --json", "--bogus", "afk skill frobnicate",
                         "made_up_field", "sudo"):
            self.assertIn(expected, joined)
        self.assertEqual(check_skill_references("`afk stats --json` uses `usual_seconds`", context), [])

    def test_each_command_of_the_skill_is_required_from_the_dispatcher(self):
        context = self.real_context()
        source = (REPO / "bin/afk").read_text()
        spans, _ = skill_spans(self.text)
        named = {span.split()[1] for span in spans if span.startswith("afk ")}
        self.assertLessEqual({"status", "stats", "config", "log", "mark-false", "setup", "update"}, named)
        for command in named:
            with self.subTest(command):
                without = re.sub(rf"(?m)^  {command}\)", "  other-command)", source)
                errors = check_skill_references(self.text, context | {"commands": dispatched_commands(without)})
                self.assertIn(f"unknown afk command in skill: afk {command}", "\n".join(errors))

    def test_armed_with_failures_and_both_notification_settings_are_explained(self):
        lines = self.text.splitlines()
        (failures,) = [line for line in lines if line.startswith("- `failures`:")]
        for text in ("still armed", "did not answer the last checks", "may lock soon"):
            self.assertIn(text, failures)
        self.assertNotIn("the phone is answering", self.text)
        (switch,) = [line for line in lines if line.startswith("- `NOTIFY_SWITCH`:")]
        (events,) = [line for line in lines if line.startswith("- `NOTIFY_EVENTS`:")]
        self.assertIn("turning the lock on or off", switch)
        self.assertIn("independent", events)
        self.assertNotIn("silences desktop notifications", self.text)

    def test_skill_tells_agent_not_to_edit_or_use_sudo_or_other_journal_tools(self):
        self.assertNotRegex(self.text, r"`(?:sudo|pkexec|journalctl)\b")
        self.assertIn("journalctl", self.text)
        self.assertRegex(self.text.lower(), r"do not[^\n]*journalctl")
        self.assertRegex(self.text.lower(), r"do not[^\n]*sudo")


class SkillCommandBase(ScriptTest):
    def setUp(self):
        super().setUp()
        self.home = Path(self.env["HOME"])
        for name in (*AGENT_ENV.values(), "CODEX_HOME"):
            self.env.pop(name, None)
        self.skill_module = load_skill_module()
        self.packaged_bytes = SKILL_MD.read_bytes()

    def afk(self, *args):
        return self.run_script("bin/afk", "skill", *args)

    def target(self, agent):
        return self.home / AGENT_DEFAULT_DIR[agent] / "skills" / "afk-bt"

    def status(self, *args):
        result = self.afk("status", "--json", *args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def installed_hashes(self, target):
        module = self.skill_module
        files = module._installed_files(target)
        seal = module._read_seal(target)
        self.assertIsNotNone(seal)
        self.assertEqual(seal["hash"], module.content_hash(files))
        return seal


class SkillCommandTest(SkillCommandBase):
    def test_install_without_agent_only_for_present_agents_and_says_where(self):
        (self.home / ".claude").mkdir()
        (self.home / ".codex").mkdir()
        result = self.afk("install")
        self.assertEqual(result.returncode, 0, result.stderr)
        for agent in ("claude", "agents"):
            target = self.target(agent)
            self.assertIn(str(target), result.stdout)
            self.assertIn(agent, result.stdout)
            self.assertEqual((target / "SKILL.md").read_bytes(), self.packaged_bytes)
            seal = self.installed_hashes(target)
            self.assertEqual(seal["version"], (SHARE / "version").read_text().strip())
        self.assertFalse((self.home / ".kimi-code").exists())
        self.assertFalse(self.target("kimi").exists())

        states = self.status()
        self.assertEqual({a: states[a]["state"] for a in AGENTS},
                         dict.fromkeys(AGENTS, "absent") | {"claude": "current", "agents": "current"})
        self.assertFalse(states["kimi"]["present"])
        self.assertTrue(states["claude"]["present"])
        plain = self.afk("status")
        self.assertEqual(plain.returncode, 0)
        self.assertIn("claude", plain.stdout)
        self.assertIn("current", plain.stdout)
        self.assertIn("absent", plain.stdout)

        marker = self.target("claude") / "SKILL.md"
        before_stat = marker.stat().st_mtime_ns
        again = self.afk("install")
        self.assertEqual(again.returncode, 0)
        self.assertEqual(marker.stat().st_mtime_ns, before_stat)

    def test_explicit_agent_and_all_install_even_without_agent_directory(self):
        for agent in AGENTS:
            with self.subTest(agent=agent):
                self.assertFalse(self.target(agent).exists())
                result = self.afk("install", "--agent", agent)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual((self.target(agent) / "SKILL.md").read_bytes(), self.packaged_bytes)
        self.assertEqual(self.status("--agent", "all")["claude"]["state"], "current")
        result = self.afk("install", "--agent", "all")
        self.assertEqual(result.returncode, 0)
        for agent in AGENTS:
            self.assertEqual(self.status()[agent]["state"], "current")

    def test_table_of_the_agents_and_their_folders_in_both_places(self):
        project = self.fake / "proj-table"
        project.mkdir()
        table = self.skill_module.AGENTS
        self.assertEqual(list(table), list(ROWS))
        here, there = self.status(), self.status("--project", str(project))
        self.assertEqual((list(here), list(there)), (list(ROWS), list(ROWS)))
        for agent, (user, variable, folder, user_reads, project_reads) in ROWS.items():
            with self.subTest(agent=agent):
                self.assertEqual(here[agent]["path"], str(self.home / user / "skills/afk-bt"))
                self.assertEqual(there[agent]["path"], str(project / folder / "skills/afk-bt"))
                self.assertEqual(table[agent].variable, variable)
                self.assertEqual((list(table[agent].user_reads), list(table[agent].project_reads)),
                                 (user_reads, project_reads))
                self.assertEqual((here[agent]["present"], here[agent]["covered_by"]), (False, []))

    def test_codex_is_another_name_for_the_shared_folder(self):
        self.env["CODEX_HOME"] = str(self.fake / "codex-home")
        self.assertEqual(self.afk("install", "--agent", "codex").returncode, 0)
        self.assertTrue((self.target("agents") / "SKILL.md").is_file())
        self.assertFalse((self.home / ".codex").exists() or (self.fake / "codex-home").exists())
        self.assertEqual(self.status("--agent", "codex")["agents"]["state"], "current")
        self.assertIn("codex", self.afk("install", "--help").stdout)
        self.assertEqual(self.afk("remove", "--agent", "codex").returncode, 0)
        self.assertFalse(self.target("agents").exists())

    def test_presence_follows_the_folders_of_each_agent(self):
        def present():
            return [agent for agent, entry in self.status().items() if entry["present"]]

        for agent, folder in (("agents", ".agents"), ("agents", ".codex"), ("agents", ".gemini"), ("pi", ".pi"),
                              ("opencode", ".config/opencode"), ("grok", ".grok")):
            with self.subTest(folder=folder):
                path = self.home / folder
                path.mkdir(parents=True)
                self.assertEqual(present(), [agent])
                path.rmdir()
        (self.home / ".config").mkdir(exist_ok=True)
        self.assertEqual(present(), [])
        moved = self.fake / "moved"
        moved.mkdir()
        for agent, variable in (("agents", "CODEX_HOME"), ("pi", "PI_CODING_AGENT_DIR")):
            self.env[variable] = str(moved)
            self.assertEqual(present(), [agent])
            del self.env[variable]
        (self.home / ".pi").mkdir()
        self.env["PI_CODING_AGENT_DIR"] = str(self.fake / "nowhere")
        self.assertEqual(present(), [])

    def installed(self, base, column):
        return [agent for agent, row in ROWS.items() if (base / row[column] / "skills/afk-bt").exists()]

    def test_default_install_skips_the_agents_that_already_read_another_copy(self):
        project = self.fake / "proj-all"
        for base, column, args, expected in (
            (self.home, 0, (), ["claude", "agents", "lumo", "kiro"]),
            (project, 2, ("--project", str(project)), ["claude", "agents", "kiro"]),
        ):
            with self.subTest(args=args):
                for row in ROWS.values():
                    (base / row[column]).mkdir(parents=True)
                result = self.afk("install", *args)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.installed(base, column), expected)
                skipped = re.findall(r"(?m)^(\w+): skipped, it already reads the copy in (.+)$", result.stdout)
                self.assertEqual(skipped, [(agent, " and ".join(row[column // 2 + 3])) for agent, row in ROWS.items()
                                           if agent not in expected])

    def test_covered_agent_is_installed_alone_or_when_it_is_named(self):
        (self.home / ".kimi-code").mkdir()
        self.assertNotIn("skipped", self.afk("install").stdout)
        self.assertEqual(self.installed(self.home, 0), ["kimi"])
        (self.home / ".codex").mkdir()
        self.make_outdated("kimi")
        self.assertRegex(self.afk("install").stdout, r"kimi: skipped, .* is outdated, use --agent kimi")
        self.assertEqual(self.installed(self.home, 0), ["agents", "kimi"])
        self.assertEqual(self.status()["kimi"]["state"], "outdated")
        self.assertIn("kimi: updated", self.afk("install", "--agent", "kimi").stdout)

    def test_covered_by_names_the_installed_copies_that_each_agent_reads(self):
        project = self.fake / "proj-covered"
        project.mkdir()
        for column, base, args in ((3, self.home, ()), (4, project, ("--project", str(project)))):
            for agents in (["claude"], ["agents"], ["claude", "agents"]):
                with self.subTest(args=args, agents=agents):
                    for agent in agents:
                        self.assertEqual(self.afk("install", "--agent", agent, *args).returncode, 0)
                    self.assertEqual({agent: entry["covered_by"] for agent, entry in self.status(*args).items()},
                                     {agent: [other for other in row[column] if other in agents]
                                      for agent, row in ROWS.items()})
                    self.assertEqual(self.afk("remove", *args).returncode, 0)
            # An edited copy still serves; something that is not from afk-bt does not.
            shared = base / ".agents/skills/afk-bt"
            self.assertEqual(self.afk("install", "--agent", "agents", *args).returncode, 0)
            (shared / "SKILL.md").write_text("edited\n")
            self.assertEqual(self.status("--agent", "kimi", *args)["kimi"]["covered_by"], ["agents"])
            shutil.rmtree(shared)
            shared.mkdir()
            self.assertEqual(self.status("--agent", "kimi", *args)["kimi"]["covered_by"], [])

    def test_a_moved_claude_folder_does_not_cover_the_others(self):
        self.env["CLAUDE_CONFIG_DIR"] = str(self.fake / "claude-moved")
        (self.fake / "claude-moved").mkdir()
        (self.home / ".kilo").mkdir()
        self.assertNotIn("skipped", self.afk("install").stdout)
        self.assertTrue((self.target("kilo") / "SKILL.md").is_file())
        self.assertEqual(self.status()["kilo"]["covered_by"], [])

    def test_invalid_skill_arguments_exit_2_and_change_nothing(self):
        (self.home / ".claude").mkdir()
        for args in ((), ("install", "--agent", "emacs"), ("bogus",),
                     ("install", "--unknown"), ("status", "extra"), ("install", "--force", "yes")):
            with self.subTest(args=args):
                result = self.afk(*args)
                self.assertEqual(result.returncode, 2, result.stdout)
        self.assertFalse(self.target("claude").exists())

    def test_no_present_agent_install_reports_nothing_to_do(self):
        result = self.afk("install")
        self.assertEqual(result.returncode, 1)
        self.assertIn("agent", result.stderr.lower())
        for agent in AGENTS:
            self.assertFalse(self.target(agent).exists())

    def test_environment_variables_relocate_each_agent_home(self):
        for agent, env_name in AGENT_ENV.items():
            for name in AGENT_ENV.values():
                self.env.pop(name, None)
            custom = self.fake / f"custom-{agent}"
            self.env[env_name] = str(custom)
            with self.subTest(agent=agent):
                # Missing custom directory means this agent is not present for default install.
                self.assertFalse(custom.exists())
                skipped = self.afk("install")
                self.assertEqual(skipped.returncode, 1, skipped.stdout)
                self.assertFalse((custom / "skills").exists())
                entry = self.status("--agent", agent)[agent]
                self.assertFalse(entry["present"])
                self.assertEqual(Path(entry["path"]), custom / "skills/afk-bt")

                custom.mkdir()
                installed = self.afk("install")
                self.assertEqual(installed.returncode, 0, installed.stderr)
                self.assertTrue((custom / "skills/afk-bt/SKILL.md").is_file())
                self.assertFalse((self.home / AGENT_DEFAULT_DIR[agent] / "skills/afk-bt").exists())
                self.assertTrue(self.status("--agent", agent)[agent]["present"])

    def make_outdated(self, agent):
        self.assertEqual(self.afk("install", "--agent", agent).returncode, 0)
        target = self.target(agent)
        module = self.skill_module
        old_content = {"SKILL.md": b"# Older afk-bt skill\n"}
        seal = {"version": "0.3.0", "hash": module.content_hash(old_content)}
        (target / "SKILL.md").write_bytes(old_content["SKILL.md"])
        (target / module.SEAL).write_text(json.dumps(seal) + "\n")
        return target

    def test_outdated_skill_updates_without_force_and_shows_version(self):
        for agent in AGENTS:
            with self.subTest(agent=agent):
                target = self.make_outdated(agent)
                entry = self.status("--agent", agent)[agent]
                self.assertEqual(entry["state"], "outdated")
                self.assertEqual(entry["version"], "0.3.0")
                result = self.afk("install", "--agent", agent)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("updated", result.stdout)
                self.assertEqual((target / "SKILL.md").read_bytes(), self.packaged_bytes)
                self.assertEqual(self.status("--agent", agent)[agent]["state"], "current")

    def test_outdated_remove_needs_no_force(self):
        target = self.make_outdated("agents")
        result = self.afk("remove", "--agent", "agents")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(target.exists())
        self.assertTrue(target.parent.is_dir(), "the agent's skills directory is kept")

    def test_modified_skill_requires_force_and_force_install_cleans_extras(self):
        for agent in AGENTS:
            with self.subTest(agent=agent):
                self.assertEqual(self.afk("install", "--agent", agent).returncode, 0)
                target = self.target(agent)
                extra = target / "user-notes.txt"
                extra.write_text("my notes\n")

                self.assertEqual(self.status("--agent", agent)[agent]["state"], "modified")
                for args in (("install", "--agent", agent), ("remove", "--agent", agent)):
                    refused = self.afk(*args)
                    self.assertNotEqual(refused.returncode, 0)
                    self.assertIn("modified", refused.stderr)
                    self.assertIn("--force", refused.stderr)
                    self.assertTrue(target.is_dir())
                    self.assertEqual(extra.read_text(), "my notes\n")

                replaced = self.afk("install", "--agent", agent, "--force")
                self.assertEqual(replaced.returncode, 0, replaced.stderr)
                self.assertEqual(self.status("--agent", agent)[agent]["state"], "current")
                self.assertFalse(extra.exists(), "replaced folder keeps only packaged files")
                self.assertEqual((target / "SKILL.md").read_bytes(), self.packaged_bytes)

                (target / "SKILL.md").write_text("edited again\n")
                removed = self.afk("remove", "--agent", agent, "--force")
                self.assertEqual(removed.returncode, 0, removed.stderr)
                self.assertFalse(target.exists())
                self.assertTrue(target.parent.is_dir())

    def assert_foreign_left_alone(self, agent, target, check_untouched):
        for args in (("install",), ("install", "--force"), ("remove",), ("remove", "--force")):
            with self.subTest(agent=agent, args=args):
                result = self.afk(*args, "--agent", agent)
                self.assertNotEqual(result.returncode, 0, f"{args} unexpectedly succeeded")
                self.assertIn(str(target), result.stderr + result.stdout)
                self.assertTrue(check_untouched(), f"destination changed after {args}")
        for args in (("status",), ("status", "--json")):
            result = self.afk(*args, "--agent", agent)
            self.assertEqual(result.returncode, 0, result.stderr)
            if "--json" in args:
                entry = json.loads(result.stdout)[agent]
                self.assertIn(entry["state"], FOUR_STATES)
            else:
                self.assertIn("not an afk-bt skill", result.stdout)
        self.assertTrue(check_untouched())

    def test_symlink_at_destination_is_never_followed_or_removed(self):
        for agent in AGENTS:
            with self.subTest(agent=agent):
                target = self.target(agent)
                target.parent.mkdir(parents=True)
                elsewhere = self.fake / f"elsewhere-{agent}"
                elsewhere.mkdir()
                (elsewhere / "keep.txt").write_text("precious\n")
                target.symlink_to(elsewhere, target_is_directory=True)
                self.assert_foreign_left_alone(
                    agent, target,
                    lambda: target.is_symlink() and (elsewhere / "keep.txt").read_text() == "precious\n")
                target.unlink()

                missing_pointee = self.fake / f"missing-{agent}"
                target.symlink_to(missing_pointee)
                self.assert_foreign_left_alone(
                    agent, target, lambda: target.is_symlink() and not missing_pointee.exists())

    def test_file_or_foreign_folder_at_destination_is_left_alone(self):
        for agent in AGENTS:
            with self.subTest(agent=agent):
                target = self.target(agent)
                target.parent.mkdir(parents=True)
                target.write_text("not a skill folder\n")
                self.assert_foreign_left_alone(agent, target, lambda: target.read_text() == "not a skill folder\n")
                target.unlink()

                target.mkdir()
                (target / "SKILL.md").write_text("someone else's skill\n")
                (target / "other.txt").write_text("other\n")
                self.assert_foreign_left_alone(
                    agent, target,
                    lambda: (target / "SKILL.md").read_text() == "someone else's skill\n"
                    and (target / "other.txt").read_text() == "other\n")
                shutil.rmtree(target)

                target.mkdir()
                (target / "SKILL.md").write_bytes(self.packaged_bytes)
                (target / self.skill_module.SEAL).write_text("not json\n")
                self.assert_foreign_left_alone(
                    agent, target, lambda: (target / self.skill_module.SEAL).read_text() == "not json\n")
                shutil.rmtree(target)

    def test_same_content_without_a_seal_is_left_alone(self):
        target = self.target("claude")
        target.mkdir(parents=True)
        (target / "SKILL.md").write_bytes(self.packaged_bytes)
        self.assert_foreign_left_alone(
            "claude", target, lambda: [path.name for path in target.iterdir()] == ["SKILL.md"])
        self.assertTrue(self.status()["claude"]["foreign"])

    def test_folder_with_an_invalid_seal_is_left_alone(self):
        target = self.target("claude")
        self.assertEqual(self.afk("install", "--agent", "claude").returncode, 0)
        seal = target / self.skill_module.SEAL
        good = json.loads(seal.read_text())
        broken = [{"hash": good["hash"]}, {"version": good["version"]}, good | {"hash": good["hash"][:-1]},
                  *(good | {"version": version} for version in ([1], None, 4, "", "0.4", "0.4.0\n", "v0.4.0"))]
        for text in (*map(json.dumps, broken), "[" * 200000):
            with self.subTest(text[:120]):
                seal.write_text(text)
                self.assertTrue(self.status()["claude"]["foreign"])
                self.assert_foreign_left_alone("claude", target, lambda: seal.read_text() == text)

    def test_content_that_the_seal_does_not_describe_is_modified(self):
        target = self.make_outdated("claude")
        (target / "SKILL.md").write_bytes(self.packaged_bytes)
        entry = self.status()["claude"]
        self.assertEqual((entry["state"], entry["foreign"], entry["version"]), ("modified", False, "0.3.0"))
        self.assertEqual(self.afk("remove", "--agent", "claude").returncode, 1)
        self.assertTrue(target.exists())

    def test_copy_without_a_valid_version_installs_nothing(self):
        copy = self.fake / "copy"
        shutil.copytree(SHARE, copy)
        (copy / "version").write_text("unknown\n")
        result = subprocess.run([sys.executable, "-B", copy / "skill.py", "install", "--agent", "claude"],
                                env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("version", result.stderr)
        self.assertFalse(self.target("claude").exists())

    def test_everything_added_to_the_skill_counts_as_a_change(self):
        target = self.target("claude")
        for name in ("__pycache__/notes.txt", "notes/__pycache__/x", f"notes/{self.skill_module.SEAL}",
                     "empty/", "__pycache__/", "notes/empty/"):
            with self.subTest(name):
                self.assertEqual(self.afk("install", "--agent", "claude").returncode, 0)
                path = target / name
                if name.endswith("/"):
                    path.mkdir(parents=True)
                else:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text("mine\n")
                self.assertEqual(self.status()["claude"]["state"], "modified")
                result = self.afk("remove", "--agent", "claude")
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertTrue(path.exists())
                self.assertEqual(self.afk("remove", "--agent", "claude", "--force").returncode, 0)

    def test_without_an_atomic_exchange_the_skill_is_left_and_explained(self):
        self.write("skill-driver.py", f'''
import importlib.util, sys
spec = importlib.util.spec_from_file_location("skill", {str(SKILL_PY)!r})
skill = importlib.util.module_from_spec(spec)
spec.loader.exec_module(skill)
def unsupported(*_):
    raise skill.ExchangeUnsupported
skill._rename_exchange = unsupported
sys.exit(skill.main(["install", "--agent", "agents", *sys.argv[1:]]))
''')
        target = self.make_outdated("agents")
        for edited, option in ((False, ""), (True, " --force")):
            with self.subTest(edited=edited):
                if edited:
                    (target / "SKILL.md").write_text("edited\n")
                before = (target / "SKILL.md").read_bytes(), target.stat().st_ino
                result = subprocess.run([sys.executable, "-B", self.fake / "skill-driver.py", *option.split()],
                                        env=self.env, capture_output=True, text=True, timeout=30)
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn(f"{target} was left as it is", result.stderr)
                self.assertIn(f"afk skill remove --agent agents{option} && afk skill install --agent agents\n",
                              result.stderr)
                self.assertEqual(((target / "SKILL.md").read_bytes(), target.stat().st_ino), before)
                self.assertEqual([path.name for path in target.parent.iterdir()], ["afk-bt"])

    def test_remove_absent_is_successful_noop(self):
        for agent in AGENTS:
            result = self.afk("remove", "--agent", agent)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_symlinks_in_parent_directories_resolve_safely(self):
        # Agent config directory itself is a symlink chain.
        real_config = self.fake / "real-claude-config"
        real_config.mkdir()
        middle = self.fake / "middle-link"
        middle.symlink_to(real_config, target_is_directory=True)
        (self.home / ".claude").symlink_to(middle, target_is_directory=True)

        # The shared skills directory is a symlink to an external store.
        skills_store = self.fake / "skills-store"
        skills_store.mkdir()
        (self.home / ".agents").mkdir()
        (self.home / ".agents/skills").symlink_to(skills_store, target_is_directory=True)

        result = self.afk("install")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((real_config / "skills/afk-bt/SKILL.md").is_file())
        self.assertTrue((skills_store / "afk-bt/SKILL.md").is_file())
        self.assertTrue((self.home / ".claude").is_symlink())
        self.assertTrue((self.home / ".agents/skills").is_symlink())

        removed = self.afk("remove", "--agent", "agents")
        self.assertEqual(removed.returncode, 0, removed.stderr)
        self.assertFalse((skills_store / "afk-bt").exists())
        self.assertTrue(skills_store.is_dir())
        self.assertTrue((self.home / ".agents/skills").is_symlink())

    def test_inner_symlinks_are_removed_without_touching_their_targets(self):
        self.assertEqual(self.afk("install", "--agent", "claude").returncode, 0)
        precious = self.fake / "precious.txt"
        precious.write_text("keep me\n")
        target = self.target("claude")
        (target / "link-to-precious").symlink_to(precious)
        (target / "link-dir").symlink_to(precious.parent, target_is_directory=True)
        self.assertEqual(self.status("--agent", "claude")["claude"]["state"], "modified")

        result = self.afk("remove", "--agent", "claude", "--force")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(target.exists())
        self.assertEqual(precious.read_text(), "keep me\n")

    def project_target(self, project, agent):
        return project / ROWS[agent][2] / "skills" / "afk-bt"

    def test_project_install_status_and_remove_leave_the_home_alone(self):
        project = self.fake / "proj-work/pc docs"
        (project / ".claude").mkdir(parents=True)
        (self.home / ".codex").mkdir()
        result = self.afk("install", "--project", str(project))
        self.assertEqual(result.returncode, 0, result.stderr)
        target = self.project_target(project, "claude")
        self.assertIn(f"claude: installed at {target}", result.stdout)
        self.assertEqual((target / "SKILL.md").read_bytes(), self.packaged_bytes)
        self.installed_hashes(target)
        # Only the agents that the project has, and nothing in the home.
        self.assertFalse((project / ".agents").exists())
        self.assertFalse((project / ".kimi-code").exists())
        for agent in AGENTS:
            self.assertFalse(self.target(agent).exists())

        states = self.status("--project", str(project))
        self.assertEqual({a: states[a]["state"] for a in AGENTS},
                         dict.fromkeys(AGENTS, "absent") | {"claude": "current"})
        self.assertEqual(states["claude"]["path"], str(target))
        self.assertEqual([a for a in AGENTS if states[a]["present"]], ["claude"])
        self.assertEqual({a: v["state"] for a, v in self.status().items()}, dict.fromkeys(AGENTS, "absent"))

        self.assertEqual(self.afk("install", "--agent", "codex").returncode, 0)
        removed = self.afk("remove", "--project", str(project))
        self.assertEqual(removed.returncode, 0, removed.stderr)
        self.assertFalse(target.exists())
        self.assertTrue((project / ".claude/skills").is_dir())
        self.assertTrue(self.target("agents").is_dir())

    def test_project_defaults_to_the_current_folder_and_each_agent_has_its_place(self):
        project = self.fake / "proj-repo"
        project.mkdir()
        result = subprocess.run(["bash", str(REPO / "bin/afk"), "skill", "install", "--project", "--agent", "all"],
                                cwd=project, env=self.env, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        for agent in AGENTS:
            self.assertEqual((self.project_target(project, agent) / "SKILL.md").read_bytes(), self.packaged_bytes)
        self.assertFalse((project / ".codex").exists())

    def test_project_without_agents_or_missing_installs_nothing(self):
        project = self.fake / "proj-empty"
        project.mkdir()
        result = self.afk("install", "--project", str(project))
        self.assertEqual(result.returncode, 1)
        for row in ROWS.values():
            self.assertIn(str(project / row[2]), result.stderr)
        self.assertEqual(list(project.iterdir()), [])
        missing = self.afk("install", "--agent", "claude", "--project", str(self.fake / "proj-nowhere"))
        self.assertEqual(missing.returncode, 1)
        self.assertIn("Project folder not found", missing.stderr)
        self.assertFalse((self.fake / "proj-nowhere").exists())

    def test_project_keeps_the_rules_about_foreign_and_modified_copies(self):
        project = self.fake / "proj-repo"
        target = self.project_target(project, "claude")
        target.mkdir(parents=True)
        (target / "SKILL.md").write_text("mine\n")
        result = self.afk("install", "--agent", "claude", "--project", str(project), "--force")
        self.assertEqual(result.returncode, 1)
        self.assertEqual((target / "SKILL.md").read_text(), "mine\n")
        shutil.rmtree(target)
        self.assertEqual(self.afk("install", "--agent", "claude", "--project", str(project)).returncode, 0)
        (target / "SKILL.md").write_text("edited\n")
        kept = self.afk("install", "--agent", "claude", "--project", str(project))
        self.assertEqual(kept.returncode, 1)
        self.assertIn("--force", kept.stderr)
        self.assertEqual((target / "SKILL.md").read_text(), "edited\n")

    @unittest.skipUnless(shutil.which("git"), "needs git")
    def test_project_install_says_when_git_would_commit_the_skill(self):
        project = self.fake / "proj-repo"
        project.mkdir()
        subprocess.run(["git", "init", "-q", str(project)], check=True, env=self.env)
        args = ("install", "--agent", "claude", "--project", str(project))
        first = self.afk(*args)
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertIn("git does not ignore", first.stderr)
        self.assertIn("git does not ignore", self.afk(*args).stderr)

        def tracked(*options):
            return {agent: entry["tracked"] for agent, entry in self.status(*options).items()}

        nothing = dict.fromkeys(AGENTS, False)
        # The other folders are not ignored either, but there is nothing to commit.
        self.assertEqual(tracked("--project", str(project)), nothing | {"claude": True})
        (project / ".gitignore").write_text(".claude/skills/\n")
        ignored = self.afk(*args)
        self.assertEqual((ignored.returncode, ignored.stderr), (0, ""))
        self.assertEqual(tracked("--project", str(project)), nothing)
        plain = self.fake / "proj-plain"
        plain.mkdir()
        outside = self.afk("install", "--agent", "claude", "--project", str(plain))
        self.assertEqual((outside.returncode, outside.stderr), (0, ""))
        self.assertEqual(tracked("--project", str(plain)), nothing)
        # In the home, nothing is said about git.
        subprocess.run(["git", "init", "-q", str(self.home)], check=True, env=self.env)
        self.assertEqual(self.afk("install", "--agent", "claude").stderr, "")
        self.assertEqual(tracked(), nothing)


@unittest.skipUnless(shutil.which("git"), "needs git")
class SkillGitExcludeTest(SkillCommandBase):
    PAIR = "# afk-bt skill\n/.claude/skills/afk-bt/\n"

    def setUp(self):
        super().setUp()
        self.project = self.repository("proj-repo")
        self.exclude = self.project / ".git/info/exclude"
        self.exclude.parent.mkdir(exist_ok=True)
        self.exclude.write_text("# mine\n*.log\n")

    def git(self, folder, *args):
        return subprocess.run(["git", "-C", str(folder), "-c", "user.name=Test", "-c", "user.email=test@example.com",
                               *args], env=self.env, text=True, capture_output=True)

    def repository(self, name):
        folder = self.fake / name
        folder.mkdir()
        self.assertEqual(self.git(folder, "init", "-q").returncode, 0)
        return folder

    def ignored(self, folder, path=".claude/skills/afk-bt"):
        return self.git(folder, "check-ignore", "-q", "--", path).returncode == 0

    def install(self, folder, *options):
        result = self.afk("install", "--agent", "claude", "--project", str(folder), *options)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((folder / ".claude/skills/afk-bt/SKILL.md").is_file())
        return result

    def remove(self, folder):
        result = self.afk("remove", "--agent", "claude", "--project", str(folder))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((folder / ".claude/skills/afk-bt").exists())
        return result

    def test_excludes_only_the_skill_folder_once_and_keeps_the_rest(self):
        plain = self.install(self.project)
        self.assertIn("--git-exclude", plain.stderr)
        self.assertFalse(self.ignored(self.project))
        self.assertEqual(self.exclude.read_text(), "# mine\n*.log\n")
        self.exclude.chmod(0o640)
        for _ in range(2):  # Also over a copy that is already current.
            self.assertEqual(self.install(self.project, "--git-exclude").stderr, "")
            self.assertEqual(self.exclude.read_text(), "# mine\n*.log\n" + self.PAIR)
        self.assertEqual(self.exclude.stat().st_mode & 0o777, 0o640)
        self.assertEqual([path.name for path in self.exclude.parent.glob(".exclude*")], [])
        self.assertTrue(self.ignored(self.project))
        self.assertFalse(self.ignored(self.project, ".claude/skills/other"))
        self.assertFalse((self.project / ".gitignore").exists())
        self.assertFalse(self.status("--project", str(self.project))["claude"]["tracked"])

    def test_missing_file_and_missing_final_newline(self):
        shutil.rmtree(self.exclude.parent)
        self.install(self.project, "--git-exclude")
        self.assertEqual(self.exclude.read_text(), self.PAIR)
        self.exclude.write_text("*.log")
        self.install(self.project, "--git-exclude")
        self.assertEqual(self.exclude.read_text(), "*.log\n" + self.PAIR)

    def test_folder_inside_the_repository_with_special_characters(self):
        folder = self.project / "a[b] *c"
        folder.mkdir()
        self.install(folder, "--git-exclude")
        self.assertTrue(self.ignored(folder))
        (self.project / "ab xc/.claude/skills/afk-bt").mkdir(parents=True)
        self.assertFalse(self.ignored(self.project / "ab xc"))
        self.remove(folder)
        self.assertEqual(self.exclude.read_text(), "# mine\n*.log\n")

    def test_nothing_is_written_when_git_already_ignores_it(self):
        (self.project / ".gitignore").write_text(".claude/\n")
        self.install(self.project, "--git-exclude")
        self.assertEqual(self.exclude.read_text(), "# mine\n*.log\n")

    def test_a_rule_that_includes_it_again_is_reported_and_the_line_is_not_repeated(self):
        (self.project / ".gitignore").write_text("!/.claude/skills/afk-bt/\n")
        for _ in range(2):
            self.assertIn("still does not ignore", self.install(self.project, "--git-exclude").stderr)
            self.assertEqual(self.exclude.read_text(), "# mine\n*.log\n" + self.PAIR)

    def test_removal_takes_only_the_exact_pair_even_without_the_skill(self):
        similar = "# afk-bt skill\n/.claude/skills/other/\n/.claude/skills/afk-bt/\n"
        for skill_there in (True, False):
            self.exclude.write_text("# mine\n")
            self.install(self.project, "--git-exclude")
            self.exclude.write_text(self.exclude.read_text() + similar)
            if not skill_there:
                shutil.rmtree(self.project / ".claude")
            self.assertEqual(self.remove(self.project).stderr, "")
            self.assertEqual(self.exclude.read_text(), "# mine\n" + similar)

    def test_a_copy_that_stays_keeps_its_line(self):
        self.install(self.project, "--git-exclude")
        (self.project / ".claude/skills/afk-bt/SKILL.md").write_text("edited\n")
        self.assertEqual(self.afk("remove", "--agent", "claude", "--project", str(self.project)).returncode, 1)
        self.assertTrue(self.ignored(self.project))

    def test_worktree_uses_the_exclude_file_that_git_reads(self):
        self.assertEqual(self.git(self.project, "commit", "-q", "--allow-empty", "-m", "first").returncode, 0)
        worktree = self.fake / "proj-worktree"
        self.assertEqual(self.git(self.project, "worktree", "add", "-q", str(worktree)).returncode, 0)
        self.install(worktree)
        self.assertFalse(self.ignored(worktree))
        self.install(worktree, "--git-exclude")
        self.assertTrue(self.ignored(worktree))
        self.remove(worktree)
        self.assertFalse(self.ignored(worktree))

    def test_linked_exclude_file_is_left_alone(self):
        outside = self.fake / "my-excludes"
        outside.write_text(self.PAIR.replace("claude", "other"))
        self.exclude.unlink()
        self.exclude.symlink_to(outside)
        self.assertIn("is a link", self.install(self.project, "--git-exclude").stderr)
        outside.write_text(self.PAIR)
        self.assertIn("is a link", self.remove(self.project).stderr)
        self.assertTrue(self.exclude.is_symlink())
        self.assertEqual(outside.read_text(), self.PAIR)

    def test_committed_skill_is_reported_and_not_excluded(self):
        self.install(self.project)
        status = partial(self.status, "--project", str(self.project))
        self.assertFalse(status()["claude"]["committed"])
        self.assertEqual(self.git(self.project, "add", ".claude").returncode, 0)
        self.assertEqual({agent: entry["committed"] for agent, entry in status().items()},
                         dict.fromkeys(AGENTS, False) | {"claude": True})
        self.assertFalse(self.status()["claude"]["committed"])
        self.assertIn("already tracks files", self.install(self.project, "--git-exclude").stderr)
        self.assertEqual(self.exclude.read_text(), "# mine\n*.log\n")

    def test_without_a_project_nothing_is_installed(self):
        result = self.afk("install", "--agent", "claude", "--git-exclude")
        self.assertEqual(result.returncode, 2)
        self.assertIn("--git-exclude needs --project", result.stderr)
        self.assertFalse(self.target("claude").exists())

    def test_without_a_repository_or_git_it_installs_and_removes_and_says_so(self):
        plain = self.fake / "proj-plain"
        plain.mkdir()
        self.assertIn("not in a git work tree", self.install(plain, "--git-exclude").stderr)
        self.assertIn("not in a git work tree", self.remove(plain).stderr)
        everything = self.afk("remove", "--project", str(plain))
        self.assertEqual((everything.returncode, everything.stderr.count("\n")), (0, 1), everything.stderr)
        self.add_command("git", "exit 127")
        self.assertIn("not in a git work tree", self.install(plain, "--git-exclude").stderr)
        with mock.patch.object(self.skill_module.subprocess, "run", side_effect=FileNotFoundError):
            with self.assertRaisesRegex(OSError, "could not run git"):
                self.skill_module._exclude_entry(plain / "afk-bt")
        (self.fake / "bin/git").unlink()
        self.exclude.unlink()
        self.exclude.mkdir()
        self.assertIn("not a regular file", self.install(self.project, "--git-exclude").stderr)
        self.assertIn("not a regular file", self.remove(self.project).stderr)


class SkillInterruptionTest(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.home = self.base / "home"
        (self.home / ".claude").mkdir(parents=True)

    def child_install(self, fault, with_previous):
        home = self.base / f"home-{fault}-{with_previous}"
        (home / ".claude").mkdir(parents=True)
        packaged = self.base / f"pkg-{fault}-{with_previous}"
        (packaged / "afk-bt").mkdir(parents=True)
        new_bytes = b"# New complete skill\nline 2\nline 3\n"
        (packaged / "afk-bt/SKILL.md").write_bytes(new_bytes)

        env = dict(os.environ, HOME=str(home))
        script = r'''
import importlib.util, os, signal, sys
from pathlib import Path
skill_py, pkg_dir, fault, with_previous = sys.argv[1:5]
spec = importlib.util.spec_from_file_location("skill_under_test", skill_py)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
m.packaged_dir = lambda: Path(pkg_dir) / "afk-bt"
m.packaged_version = lambda: "9.9.9"

def die():
    os.kill(os.getpid(), signal.SIGKILL)

parent = Path.home() / ".claude/skills"
target = parent / "afk-bt"
if with_previous == "yes":
    old = {"SKILL.md": b"# Previous complete skill\nline a\nline b\n"}
    m._put_in_place(parent, target, True, old, {"version": "0.0.1", "hash": m.content_hash(old)})

if fault == "write":
    orig = m._write_tree
    def hooked(folder, content, seal):
        orig(folder, content, seal)
        die()
    m._write_tree = hooked
elif fault == "before-swap":
    orig = m._rename_exchange
    def hooked(a, b):
        die()
    m._rename_exchange = hooked
elif fault == "after-swap":
    orig = m._rename_exchange
    def hooked(a, b):
        orig(a, b)
        die()
    m._rename_exchange = hooked
elif fault == "cleanup":
    orig = m._remove_own_tree
    def hooked(folder, par, name):
        die()
    m._remove_own_tree = hooked
elif fault == "rename-absent":
    orig = os.rename
    def hooked(a, b):
        result = orig(a, b)
        die()
        return result
    os.rename = hooked

sys.exit(m.main(["install", "--agent", "claude"]))
'''
        result = subprocess.run(
            [sys.executable, "-B", "-c", script, str(SKILL_PY), str(packaged), fault,
             "yes" if with_previous else "no"],
            env=env, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, -signal.SIGKILL,
                         f"fault {fault} did not stop the child by SIGKILL: {result}")

        target = home / ".claude/skills/afk-bt"
        module = load_skill_module()
        module.packaged_dir = lambda: packaged / "afk-bt"
        if not os.path.lexists(target):
            self.assertFalse(with_previous,
                             f"{fault}: previous skill disappeared entirely instead of staying complete")
            return
        self.assertTrue(target.is_dir() and not target.is_symlink())
        data = (target / "SKILL.md").read_bytes()
        new_content = {"SKILL.md": new_bytes}
        old_content = {"SKILL.md": b"# Previous complete skill\nline a\nline b\n"}
        self.assertIn(data, (new_bytes, old_content["SKILL.md"]),
                      f"{fault}: target has partial or unexpected SKILL.md")
        seal = module._read_seal(target)
        self.assertIsNotNone(seal, f"{fault}: seal missing on surviving target")
        installed_hash = module.content_hash(module._installed_files(target))
        self.assertEqual(seal["hash"], installed_hash, f"{fault}: seal does not match surviving files")
        info = module.inspect_target(target)
        if data == new_bytes:
            self.assertEqual(info["state"], "current", fault)
        else:
            self.assertTrue(with_previous)
            self.assertEqual(info["state"], "outdated", fault)

    def test_sigkill_at_each_stage_leaves_complete_skill_or_nothing_when_absent(self):
        for with_previous in (False, True):
            for fault in ("write", "before-swap", "after-swap", "cleanup", "rename-absent"):
                if fault == "rename-absent" and with_previous:
                    continue
                if fault in ("before-swap", "after-swap", "cleanup") and not with_previous:
                    continue
                with self.subTest(with_previous=with_previous, fault=fault):
                    self.child_install(fault, with_previous)

    def test_interrupted_run_never_leaves_half_written_skill_after_cleanup(self):
        # In-process fault raising exceptions (caught by finally) for both fresh and update installs.
        module = load_skill_module()
        parent = self.home / ".claude/skills"
        target = parent / "afk-bt"
        content = module.packaged_files()
        seal = {"version": "0.4.0", "hash": module.content_hash(content)}

        with mock.patch.object(module, "_write_tree", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                module._put_in_place(parent, target, True, content, seal)
        self.assertFalse(os.path.lexists(target))

        module._put_in_place(parent, target, True, content, seal)
        before = (target / "SKILL.md").read_bytes()
        for error in (module.ExchangeUnsupported, OSError("simulated rename failure")):
            with mock.patch.object(module, "_rename_exchange", side_effect=error):
                with mock.patch.object(module.os, "rename", side_effect=AssertionError("not in one step")):
                    with self.assertRaises((module.ExchangeUnsupported, OSError)):
                        module._put_in_place(parent, target, False, {"SKILL.md": b"new\n"}, seal)
        self.assertEqual((target / "SKILL.md").read_bytes(), before)
        leftovers = [p.name for p in parent.iterdir() if p.name.startswith(".afk-bt-")]
        self.assertEqual(leftovers, [], f"staging directories left behind: {leftovers}")


class SkillSetupAndPackagingTest(ScriptTest):
    def setUp(self):
        super().setUp()
        self.write("pings", "ok\n")
        self.home = Path(self.env["HOME"])

    def test_local_setup_installs_skill_and_remove_keeps_home_skill_with_note(self):
        result = self.run_script("bin/afk", "setup", "--mac", MAC, "--no-shortcut")
        self.assertEqual(result.returncode, 0, result.stderr)
        prefix = self.root / "usr/local"
        self.assertTrue((prefix / "share/afk-bt/skill.py").is_file())
        installed_md = prefix / "share/afk-bt/skill/afk-bt/SKILL.md"
        self.assertTrue(installed_md.is_file())
        self.assertEqual(installed_md.read_bytes(), SKILL_MD.read_bytes())
        self.assertEqual((prefix / "share/afk-bt/skill.py").stat().st_mode & 0o777, 0o644)

        local_afk = prefix / "bin/afk"
        (self.home / ".claude").mkdir()
        install = self.run_script(local_afk, "skill", "install")
        self.assertEqual(install.returncode, 0, install.stderr)
        user_skill = self.home / ".claude/skills/afk-bt/SKILL.md"
        self.assertEqual(user_skill.read_bytes(), SKILL_MD.read_bytes())

        removed = self.run_script(local_afk, "setup", "--remove")
        self.assertEqual(removed.returncode, 0, removed.stderr)
        self.assertIn("afk skill remove", removed.stdout)
        self.assertIn(SKILL_NOTE, removed.stdout)
        self.assertFalse((prefix / "share/afk-bt/skill.py").exists())
        self.assertFalse((prefix / "share/afk-bt/skill").exists())
        self.assertTrue(user_skill.is_file(), "removing afk-bt must not touch skills in home")

        remove_skill = self.run_script(local_afk if local_afk.exists() else REPO / "bin/afk",
                                      "skill", "remove")
        self.assertEqual(remove_skill.returncode, 0, remove_skill.stderr)
        self.assertFalse(user_skill.parent.exists())

    def install_fake_package(self):
        for source in (
            "bin/afk", "share/afk-bt/setup", "share/afk-bt/afk-bt.conf.example",
            "share/afk-bt/bluetooth.sh", "share/afk-bt/settings.sh", "share/afk-bt/set-config",
            "share/afk-bt/history.py", "share/afk-bt/history.sh", "share/afk-bt/notice.py",
            "share/afk-bt/version", "share/afk-bt/skill.py", "share/afk-bt/skill/afk-bt/SKILL.md",
        ):
            target = self.root / "usr" / source
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(REPO / source, target)
        self.put_file("root/usr/lib/systemd/system/afk-bt.service", "")
        return self.root / "usr/bin/afk"

    def put_file(self, relative, text):
        path = self.fake / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def test_packaged_afk_skill_works_and_package_setup_remove_keeps_user_skill(self):
        packaged_afk = self.install_fake_package()
        (self.home / ".codex").mkdir()
        install = self.run_script(packaged_afk, "skill", "install")
        self.assertEqual(install.returncode, 0, install.stderr)
        user_skill = self.home / ".agents/skills/afk-bt/SKILL.md"
        self.assertEqual(user_skill.read_bytes(), SKILL_MD.read_bytes())

        removed = self.run_script(packaged_afk, "setup", "--remove")
        self.assertEqual(removed.returncode, 0, removed.stderr)
        self.assertIn("afk skill remove", removed.stdout)
        self.assertTrue(user_skill.is_file())

    def test_package_and_wheel_ship_share_tree_and_test_deb_has_checks(self):
        install_lines = (REPO / "debian/install").read_text().splitlines()
        self.assertIn("share/afk-bt usr/share", install_lines)
        pyproject = (REPO / "pyproject.toml").read_text()
        self.assertIn('share = "afk_bt/data/share"', pyproject)
        test_deb = (REPO / "scripts/test-deb").read_text()
        for fragment in ("share/afk-bt/skill.py", "share/afk-bt/skill/afk-bt/SKILL.md",
                         "afk skill install", "afk skill remove", "afk skill status"):
            self.assertIn(fragment, test_deb)
        for script in (REPO / "scripts/test-deb", REPO / "share/afk-bt/setup", REPO / "bin/afk"):
            result = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, f"{script}: {result.stderr}")


if __name__ == "__main__":
    unittest.main()
