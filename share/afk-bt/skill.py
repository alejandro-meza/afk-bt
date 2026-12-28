"""Install, inspect and remove the packaged afk-bt agent skill."""

import argparse
import ctypes
import errno
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import NamedTuple

SKILL_NAME = "afk-bt"
SEAL = ".afk-bt-skill.json"
EXCLUDE_COMMENT = "# afk-bt skill"


class Agent(NamedTuple):
    label: str
    user: str  # its folder in the home; the skills go in its "skills"
    variable: str | None  # moves that folder
    project: str  # its folder in a project
    user_reads: tuple = ()  # other rows whose copy it also reads
    project_reads: tuple = ()


# Read from the documentation of each agent on 2026-12-27; check it again when one of them changes.
AGENTS = {
    "claude": Agent("Claude Code", ".claude", "CLAUDE_CONFIG_DIR", ".claude"),
    # Codex, Antigravity, Goose and Freebuff have no other folder of their own.
    "agents": Agent("Shared (.agents)", ".agents", None, ".agents"),
    "kimi": Agent("Kimi Code", ".kimi-code", "KIMI_CODE_HOME", ".kimi-code", ("agents",), ("agents",)),
    "opencode": Agent("OpenCode", ".config/opencode", None, ".opencode", ("claude", "agents"), ("claude", "agents")),
    "cline": Agent("Cline", ".cline", "CLINE_DIR", ".cline", ("agents",), ("agents",)),
    "kilo": Agent("Kilo", ".kilo", None, ".kilo", ("claude", "agents"), ("claude", "agents")),
    "lumo": Agent("Lumo", ".lumo", "LUMO_HOME", ".lumo", (), ("claude", "agents")),
    "pi": Agent("Pi", ".pi/agent", "PI_CODING_AGENT_DIR", ".pi", ("agents",), ("agents",)),
    "qwen": Agent("Qwen Code", ".qwen", "QWEN_HOME", ".qwen", ("agents",), ("agents",)),
    "grok": Agent("Grok", ".grok", "GROK_HOME", ".grok", ("claude", "agents"), ("claude",)),
    "kiro": Agent("Kiro", ".kiro", "KIRO_HOME", ".kiro"),
}
ALIASES = {"codex": "agents"}
ABSENT, CURRENT, OUTDATED, MODIFIED = "absent", "current", "outdated", "modified"
HASH_PATTERN = re.compile(r"sha256:[0-9a-f]{64}")
VERSION_PATTERN = re.compile(r"(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){2}")
AT_FDCWD = -100
RENAME_EXCHANGE = 2


class ExchangeUnsupported(Exception):
    pass


def packaged_dir():
    return Path(__file__).resolve().parent / "skill" / SKILL_NAME


def packaged_version():
    version = (Path(__file__).resolve().parent / "version").read_text(encoding="utf-8", errors="replace").strip()
    if VERSION_PATTERN.fullmatch(version) is None:
        # A seal with it would not be recognized later.
        raise OSError("the version of this copy of afk-bt is not valid")
    return version


def _walk_packaged(folder, prefix, found):
    for child in sorted(folder.iterdir(), key=lambda item: item.name):
        if child.name == SEAL:
            continue
        rel = f"{prefix}{child.name}"
        if child.is_dir() and not child.is_symlink():
            _walk_packaged(child, f"{rel}/", found)
        elif child.is_file() and not child.is_symlink():
            found[rel] = child.read_bytes()


def packaged_files():
    found = {}
    _walk_packaged(packaged_dir(), "", found)
    return found


def content_hash(content):
    digest = hashlib.sha256()
    for rel in sorted(content):
        name = rel.encode("utf-8", "surrogateescape")
        data = content[rel]
        digest.update(len(name).to_bytes(8, "big") + name)
        digest.update(len(data).to_bytes(8, "big") + data)
    return f"sha256:{digest.hexdigest()}"


def _user_folder(default, variable):
    custom = os.environ.get(variable) if variable else None
    return Path(custom).expanduser() if custom else Path.home() / default


def agent_base(agent, project=None):
    row = AGENTS[agent]
    return project / row.project if project is not None else _user_folder(row.user, row.variable)


def agent_signs(agent, project=None):
    """Return the folders that say that the user, or the project, has the agent."""
    base = agent_base(agent, project)
    if project is None and agent == "agents":
        return [base, _user_folder(".codex", "CODEX_HOME"), _user_folder(".gemini", None)]
    if project is None and agent == "pi" and not os.environ.get(AGENTS["pi"].variable):
        return [base.parent]
    return [base]


def agent_present(agent, project=None):
    return any(folder.is_dir() for folder in agent_signs(agent, project))


def also_reads(agent, project=None):
    """Return the other rows whose copy the agent reads where it is now."""
    if project is not None:
        return AGENTS[agent].project_reads
    # The others look in the usual folder: they do not follow a variable that is not theirs.
    return tuple(other for other in AGENTS[agent].user_reads
                 if agent_base(other) == Path.home() / AGENTS[other].user)


def skills_parent(agent, project=None):
    # Resolve the parent once, but never resolve the skill folder itself: a link there is refused.
    return Path(os.path.realpath(agent_base(agent, project) / "skills"))


def _git(folder, *args):
    """Run git in a folder; None means that it could not run at all."""
    while not folder.is_dir() and folder != folder.parent:
        folder = folder.parent
    try:
        return subprocess.run(["git", "-C", str(folder), *args], stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return None


def _check_ignore(target):
    # 0 is ignored, 1 is not ignored, anything else is no repository or an error.
    result = _git(target.parent, "check-ignore", "-q", "--", str(target))
    return None if result is None else result.returncode


def tracked_by_git(target):
    """True only when git says the folder would be committed with its repository."""
    return _check_ignore(target) == 1


def committed_to_git(target):
    """True when the index already has files of the folder; an exclude line has no effect on them."""
    result = _git(target.parent, "--literal-pathspecs", "ls-files", "-z", "--", str(target))
    return result is not None and result.returncode == 0 and bool(result.stdout)


def _exclude_entry(target):
    """Return the local exclude file that git reads for the folder, and the lines that afk writes in it."""
    answers = []
    for question in (("--show-toplevel",), ("--git-path", "info/exclude")):
        result = _git(target.parent, "rev-parse", *question)
        if result is None:
            raise OSError("could not run git")
        if result.returncode or not result.stdout.strip():
            raise OSError("not in a git work tree")
        answers.append(Path(os.fsdecode(result.stdout.removesuffix(b"\n"))))
    top, exclude = answers
    base = target.parent
    while not base.is_dir():
        base = base.parent
    try:
        rel = target.relative_to(top).as_posix()
    except ValueError:
        raise OSError(f"{target} is not in the work tree {top}") from None
    if "\n" in rel:
        raise OSError("an exclude file cannot name a folder with a line break")
    pattern = re.sub(r"([\\*?\[])", r"\\\1", rel)
    return base / exclude, os.fsencode(f"{EXCLUDE_COMMENT}\n/{pattern}/\n")


def _read_exclude(path):
    """Return the content and mode of the exclude file, or None if there is none; never follow a link."""
    if not os.path.lexists(path):
        return None
    if path.is_symlink() or not path.is_file():
        raise OSError(f"{path} is a link or not a regular file; left alone")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as source:
        return source.read(), os.fstat(source.fileno()).st_mode & 0o7777


def _write_exclude(path, content, mode):
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, pending = tempfile.mkstemp(prefix=".exclude-afk-bt-", dir=path.parent)
    try:
        with os.fdopen(handle, "wb") as output:
            output.write(content)
            os.fchmod(output.fileno(), mode)
        os.replace(pending, path)
    except BaseException:
        os.unlink(pending)
        raise


def exclude_from_git(agent, target):
    path, entry = _exclude_entry(target)
    if _check_ignore(target) == 0:
        return
    content, mode = _read_exclude(path) or (b"", 0o644)
    if b"\n" + entry not in b"\n" + content:
        if content and not content.endswith(b"\n"):
            content += b"\n"
        _write_exclude(path, content + entry, mode)
        print(f"{agent}: excluded from git in {path}")
    if _check_ignore(target) != 0:
        raise OSError(f"{path} has the line, but git still does not ignore {target}")


def include_in_git(agent, target):
    """Remove the lines of exclude_from_git, only if they are exactly as it wrote them."""
    path, entry = _exclude_entry(target)
    found = _read_exclude(path)
    if found is None:
        return
    content, mode = found
    kept = b"\n" + content
    while b"\n" + entry in kept:
        kept = kept.replace(b"\n" + entry, b"\n", 1)
    if kept[1:] != content:
        _write_exclude(path, kept[1:], mode)
        print(f"{agent}: removed its line from {path}")


def _installed_files(target):
    found = {}
    stack = [(target, "")]
    while stack:
        folder, prefix = stack.pop()
        with os.scandir(folder) as scan:
            entries = sorted(scan, key=lambda entry: entry.name)
        if not entries:
            found[prefix] = b"\0empty\0"
        for entry in entries:
            rel = f"{prefix}{entry.name}"
            if entry.is_symlink():
                found[rel] = b"\0symlink\0" + os.fsencode(os.readlink(entry.path))
            elif entry.is_dir(follow_symlinks=False):
                stack.append((Path(entry.path), f"{rel}/"))
            elif entry.is_file(follow_symlinks=False):
                if rel != SEAL:
                    found[rel] = Path(entry.path).read_bytes()
            else:
                found[rel] = b"\0special\0"
    return found


def _read_seal(target):
    seal = target / SEAL
    if seal.is_symlink() or not seal.is_file():
        return None
    try:
        data = json.loads(seal.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(data, dict):
        return None
    for name, pattern in (("hash", HASH_PATTERN), ("version", VERSION_PATTERN)):
        if not isinstance(data.get(name), str) or pattern.fullmatch(data[name]) is None:
            return None
    return data


def _is_real_dir(path):
    return path.is_dir() and not path.is_symlink()


def inspect_target(target):
    info = {"state": ABSENT, "version": None, "foreign": False, "replaceable": True}
    if not os.path.lexists(target):
        return info
    if not _is_real_dir(target):
        return dict(info, state=MODIFIED, foreign=True, replaceable=False)
    try:
        installed_hash = content_hash(_installed_files(target))
    except OSError:
        return dict(info, state=MODIFIED, foreign=True, replaceable=False)
    seal = _read_seal(target)
    if seal is None:
        # Even with the same content, somebody else put it there.
        return dict(info, state=MODIFIED, foreign=True, replaceable=False)
    if seal["hash"] != installed_hash:
        state = MODIFIED
    else:
        state = CURRENT if installed_hash == content_hash(packaged_files()) else OUTDATED
    return dict(info, state=state, version=seal["version"])


def _write_tree(folder, content, seal):
    for rel, data in content.items():
        path = folder.joinpath(*rel.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    (folder / SEAL).write_text(json.dumps(seal, indent=2) + "\n", encoding="utf-8")


def _rename_exchange(first, second):
    try:
        renameat2 = ctypes.CDLL(None, use_errno=True).renameat2
    except AttributeError as error:
        raise ExchangeUnsupported from error
    renameat2.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    renameat2.restype = ctypes.c_int
    if renameat2(AT_FDCWD, os.fsencode(first), AT_FDCWD, os.fsencode(second), RENAME_EXCHANGE) == 0:
        return
    error = ctypes.get_errno()
    if error in (errno.ENOSYS, errno.EINVAL, errno.EOPNOTSUPP):
        raise ExchangeUnsupported
    raise OSError(error, os.strerror(error))


def _remove_own_tree(folder, parent, name):
    if folder != parent / name or folder.parent != parent or not _is_real_dir(folder):
        raise OSError(f"Refusing to delete unexpected path: {folder}")
    shutil.rmtree(folder)


def _put_in_place(parent, target, absent, content, seal):
    parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{SKILL_NAME}-new-", dir=parent))
    try:
        _write_tree(staging, content, seal)
        if absent:
            os.rename(staging, target)
        else:
            _rename_exchange(staging, target)
            _remove_own_tree(staging, parent, staging.name)
    finally:
        if _is_real_dir(staging):
            shutil.rmtree(staging, ignore_errors=True)


def _selected_agents(requested, action, project=None):
    if requested == "all":
        return list(AGENTS)
    if requested is not None:
        return [ALIASES.get(requested, requested)]
    if action != "install":
        return list(AGENTS)
    present = [agent for agent in AGENTS if agent_present(agent, project)]
    selected = []
    for agent in present:
        covering = [other for other in also_reads(agent, project) if other in present]
        if not covering:
            selected.append(agent)
            continue
        state = inspect_target(skills_parent(agent, project) / SKILL_NAME)["state"]
        own = "" if state in (ABSENT, CURRENT) else f"; its own copy is {state}, use --agent {agent} to replace it"
        print(f"{agent}: skipped, it already reads the copy in {' and '.join(covering)}{own}")
    return selected


def run_install(agent, force, project=None, exclude=False):
    parent = skills_parent(agent, project)
    target = parent / SKILL_NAME
    info = inspect_target(target)
    scope = "" if project is None else f" --project {project}"
    if info["state"] == CURRENT:
        print(f"{agent}: already current at {target}")
        _settle_git(agent, target, project, exclude)
        return True
    if info["foreign"]:
        print(f"{agent}: {target} is a link, a file or a folder not installed by afk-bt; left alone",
              file=sys.stderr)
        return False
    if info["state"] == MODIFIED and not force:
        print(f"{agent}: skill at {target} was modified; nothing changed (use --force to replace)",
              file=sys.stderr)
        return False
    content = packaged_files()
    seal = {"version": packaged_version(), "hash": content_hash(content)}
    try:
        _put_in_place(parent, target, info["state"] == ABSENT, content, seal)
    except ExchangeUnsupported:
        # Two renames could leave the agent without a skill if they are interrupted.
        option = " --force" if info["state"] == MODIFIED else ""
        print(f"{agent}: this file system cannot replace a folder in one step, so {target} was left as it is. "
              f"To replace it, run: afk skill remove --agent {agent}{scope}{option} && "
              f"afk skill install --agent {agent}{scope}",
              file=sys.stderr)
        return False
    action = {ABSENT: "installed", OUTDATED: "updated", MODIFIED: "replaced"}[info["state"]]
    print(f"{agent}: {action} at {target}")
    _settle_git(agent, target, project, exclude)
    return True


def _settle_git(agent, target, project, exclude):
    """After an install in a project, keep the skill out of its commits or say that it is not."""
    if project is None:
        return
    if committed_to_git(target):
        print(f"{agent}: note: git already tracks files in {target}, so excluding it has no effect", file=sys.stderr)
    elif exclude:
        try:
            exclude_from_git(agent, target)
        except OSError as error:
            print(f"{agent}: note: not excluded from git: {error}", file=sys.stderr)
    elif tracked_by_git(target):
        print(f"{agent}: note: git does not ignore {target}; unless you mean to commit it, add it to .gitignore "
              "or repeat this with --git-exclude, which only changes this copy of the repository",
              file=sys.stderr)


def run_remove(agent, force, project=None):
    parent = skills_parent(agent, project)
    target = parent / SKILL_NAME
    info = inspect_target(target)
    if info["state"] == ABSENT:
        print(f"{agent}: nothing to remove at {target}")
        return True
    if info["foreign"]:
        print(f"{agent}: {target} is a link, a file or a folder not installed by afk-bt; left alone",
              file=sys.stderr)
        return False
    if info["state"] == MODIFIED and not force:
        print(f"{agent}: skill at {target} was modified; nothing changed (use --force to remove)",
              file=sys.stderr)
        return False
    try:
        _remove_own_tree(target, parent, SKILL_NAME)
    except OSError as error:
        print(f"{agent}: could not remove {target}: {error}", file=sys.stderr)
        return False
    print(f"{agent}: removed from {target}")
    return True


def run_status(agent, project=None):
    target = skills_parent(agent, project) / SKILL_NAME
    info = inspect_target(target)
    tracked = project is not None and info["state"] != ABSENT and tracked_by_git(target)
    covered_by = []
    for other in also_reads(agent, project):
        copy = inspect_target(skills_parent(other, project) / SKILL_NAME)
        if copy["state"] != ABSENT and not copy["foreign"]:
            covered_by.append(other)
    return dict(state=info["state"], path=str(target), version=info["version"],
                present=agent_present(agent, project), foreign=info["foreign"], tracked=tracked,
                committed=project is not None and committed_to_git(target), covered_by=covered_by)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="afk skill", allow_abbrev=False)
    subparsers = parser.add_subparsers(dest="action", required=True)
    for name in ("install", "status", "remove"):
        sub = subparsers.add_parser(name, allow_abbrev=False)
        sub.add_argument("--agent", choices=(*AGENTS, *ALIASES, "all"), metavar="NAME",
                         help=f"one of {', '.join(AGENTS)}, or all; codex is another name for agents, "
                              "the shared .agents folder")
        sub.add_argument("--project", nargs="?", const=".", metavar="DIR",
                         help="use the skills of one project (this folder when DIR is omitted) "
                              "instead of your user's")
        if name in ("install", "remove"):
            sub.add_argument("--force", action="store_true")
            if name == "install":
                sub.add_argument("--git-exclude", action="store_true",
                                 help="with --project, also exclude the skill in the local exclude file "
                                      "of the git repository, which is not committed")
        else:
            sub.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if args.action == "install" and args.git_exclude and args.project is None:
        parser.error("--git-exclude needs --project")

    try:
        packaged_files()
    except OSError as error:
        print(f"Could not read the packaged skill: {error}", file=sys.stderr)
        return 1

    project = None
    if args.project is not None:
        project = Path(os.path.realpath(Path(args.project).expanduser()))
        if not project.is_dir():
            print(f"Project folder not found: {args.project}", file=sys.stderr)
            return 1

    selected = _selected_agents(args.agent, args.action, project)
    if args.action == "status":
        statuses = {agent: run_status(agent, project) for agent in selected}
        if args.json:
            print(json.dumps(statuses))
        else:
            for agent, entry in statuses.items():
                note = "" if entry["present"] else " (agent not found)"
                if entry["foreign"]:
                    note += " (not an afk-bt skill)"
                print(f"{agent}: {entry['state']} {entry['path']}{note}")
        return 0

    if args.action == "install" and args.agent is None and not selected:
        folders = [str(folder) for agent in AGENTS for folder in agent_signs(agent, project)]
        checked = ", ".join(folders)
        print(f"No supported agent found (checked {checked}). Pass --agent to install anyway.", file=sys.stderr)
        return 1

    ok = True
    unchecked = {}  # reason -> agents, to say it once
    for agent in selected:
        try:
            if args.action == "install":
                done = run_install(agent, args.force, project, args.git_exclude)
            else:
                done = run_remove(agent, args.force, project)
                if done and project is not None:
                    try:
                        include_in_git(agent, skills_parent(agent, project) / SKILL_NAME)
                    except OSError as error:
                        unchecked.setdefault(str(error), []).append(agent)
        except OSError as error:
            print(f"{agent}: {error.strerror or error}", file=sys.stderr)
            done = False
        ok = ok and done
    for reason, agents in unchecked.items():
        print(f"{', '.join(agents)}: note: git exclude file not checked: {reason}", file=sys.stderr)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
