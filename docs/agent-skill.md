# Agent skill

afk-bt ships a skill for coding agents (`SKILL.md`) that teaches how to check
whether the PC is protected, explain a lock, judge the settings from `afk stats --json`
and change settings with `afk`. It tells the agent to ask before turning the lock off,
deleting history, changing the phone, updating or changing settings it was not asked
to change, and never to edit files, run `sudo` or claim the PC is protected without
`afk status --json` saying `protected` is true.

Manage it in your home with `afk` (as your user, not root):

```bash
afk skill install [--agent NAME] [--project [DIR] [--git-exclude]]
afk skill status [--agent NAME] [--json] [--project [DIR]]
afk skill remove [--agent NAME] [--force] [--project [DIR]]
```

`NAME` is one of the names in this table, or `all`; `codex` is another name for `agents`.
The skill goes in the `afk-bt` folder inside the one shown. If the variable is set, the
user folder is `$VARIABLE/skills`.

| Name | Agent | User folder | Variable | Project folder | Also reads |
|---|---|---|---|---|---|
| `claude` | Claude Code | `~/.claude/skills` | `CLAUDE_CONFIG_DIR` | `.claude/skills` | |
| `agents` | Shared (Codex, Antigravity, Goose and Freebuff) | `~/.agents/skills` | | `.agents/skills` | |
| `kimi` | Kimi Code | `~/.kimi-code/skills` | `KIMI_CODE_HOME` | `.kimi-code/skills` | `agents` |
| `opencode` | OpenCode | `~/.config/opencode/skills` | | `.opencode/skills` | `claude`, `agents` |
| `cline` | Cline | `~/.cline/skills` | `CLINE_DIR` | `.cline/skills` | `agents` |
| `kilo` | Kilo | `~/.kilo/skills` | | `.kilo/skills` | `claude`, `agents` |
| `lumo` | Lumo | `~/.lumo/skills` | `LUMO_HOME` | `.lumo/skills` | in a project: `claude`, `agents` |
| `pi` | Pi | `~/.pi/agent/skills` | `PI_CODING_AGENT_DIR` | `.pi/skills` | `agents` |
| `qwen` | Qwen Code | `~/.qwen/skills` | `QWEN_HOME` | `.qwen/skills` | `agents` |
| `grok` | Grok | `~/.grok/skills` | `GROK_HOME` | `.grok/skills` | `claude`; for the user, also `agents` |
| `kiro` | Kiro | `~/.kiro/skills` | `KIRO_HOME` | `.kiro/skills` | |

This list was read from the documentation of each agent on 2026-12-27; it was not tried
with each one. Codex, Antigravity, Goose and Freebuff share `.agents`, which most of the
others read too, so one copy there is often enough.

Without `--agent`, `install` covers the agents that you have, except those that already
read the copy of another one that it covers; it says which ones it skips. You have an agent
if the folder that contains its `skills` exists (`~/.pi` for Pi; `~/.agents`, `~/.codex`,
`$CODEX_HOME` or `~/.gemini` for the shared one). `status` and `remove` cover the whole
table. `--agent NAME` and `--agent all` skip nothing.

With `--project`, the three commands use the skills of one project instead of your
user's. Which agents load that copy depends on each agent's own rules; most read it only
when started in that project. `DIR` is the project folder;
without it, the current folder. There, `install` without `--agent` covers the agents whose
folder (`.claude`, `.agents` and so on) the project already has, with the same exception.
If the project is a git repository
that does not ignore the skill folder, `install` says so, because the skill would be
committed with it. Add `--git-exclude` to exclude only that folder in the repository's
local exclude file (`.git/info/exclude`), which is not committed; all the worktrees of the
repository share it. `.gitignore` is never changed. Excluding has no effect on files that
git already tracks. `remove --project` also removes the lines that `--git-exclude` added.

In the menu, Agent skill is a grid with a row for each agent and a column for your user
and another for the folder where you opened the menu. Move with the arrows, mark changes
with Space and apply them with Enter; Esc asks before discarding them. The marks are `◉`
installed, `◯` not installed, `↻` update available, `!` edited, `?` not an afk-bt skill,
`·` not available, `+` to install, update or replace and `-` to remove. If you open the
menu in your home, only the user column is available. After an install that git would
commit, the menu asks whether to exclude it as `--git-exclude` does. An agent without a
copy that already reads another one says which.

`afk skill status` reports `absent`, `current`, `outdated` (an earlier unedited version)
or `modified` for each agent. An unedited `outdated` copy is replaced by `afk skill install`
without `--force`. Anything added to the folder counts as a change. A `modified` copy is left unchanged by install and remove unless you
pass `--force`. A symlink, a plain file, a folder without afk-bt's seal
(`.afk-bt-skill.json`) or a folder whose seal lacks a valid hash and version is never replaced or deleted,
even with `--force`; symlinks in parent directories (such as `skills` itself) are followed.
If the file system cannot replace a folder in one step, `install` leaves an existing copy
as it is and shows how to remove it and install it again.
Removal never deletes the agent's `skills` directory or anything outside the skill folder.

`afk skill status --json` prints one object keyed by the names in the table
(only the chosen one with `--agent NAME`). Each value has `state` (`absent`, `current`,
`outdated` or `modified`), `path` (the skill folder), `version` (version in the seal,
or `null`), `present` (whether the agent's configuration directory, or its folder in the project, exists),
`foreign` (true for a link, file or unrecognized folder), `tracked` (with `--project`,
true if there is something in the skill folder's place and git does not ignore it),
`committed` (with `--project`, true if the git index already has files in that place) and
`covered_by` (the names whose installed copy this agent already reads there, or an empty
list). A copy moved with `CLAUDE_CONFIG_DIR` does not count for the other agents.

Updating afk-bt does not rewrite installed copies of the skill: run `afk skill status`
and then `afk skill install` to bring `outdated` copies up to date (with `--agent NAME` for
an agent that it skips). On uv or checkout
installations, rerun `afk setup` after upgrading so the updated `skill.py` and `skill/`
files are in `/usr/local/share/afk-bt`; the Debian package installs them directly.

[Back to the README](../README.md)
