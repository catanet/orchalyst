<p>
  <a href="README.md"><b>README</b></a> ·
  <a href="ARCHITECTURE.md"><b>Architecture</b></a> ·
  <a href="DEV.md"><b>Development</b></a> ·
  <a href="CONTRIBUTING.md"><b>Contributing</b></a> ·
  <a href="CODING_GUIDELINES.md"><b>Guidelines</b></a> ·
  <a href="SECURITY.md"><b>Security</b></a>
</p>

# Changelog

The notable changes in each release. The application version is set in `orchalyst/__init__.py`. The managed policy version, `1.1`, is separate and changes only when the managed rules do.

## 1.1.0 - 2026-12-22

Adjustable settings for each role. **Setup now turns on Bypass permissions by default:** coordinator and worker sessions that start afterward run commands and change files without their normal approval prompts. To leave each project's approval modes as they are, run `orchalyst config --worker --approval keep --orchestrator --approval keep` before setup, and again with `--project PROJECT` for a project with an approval setting of its own.

### Upgrading from 1.0

Installing 1.1 changes no project. `check` shows `REVIEW` for every project that 1.0 set up until you run setup for it again. That setup can make three changes 1.0 did not, so read its preview first:

- **Bypass permissions** for the coordinator and workers, in place of a mode such as `accept-edits`. The command above keeps that mode; `default` in place of `keep` returns each agent to its own permission settings.
- **xHigh effort** for the coordinator, in place of High. With this default, `check` also flags a chat at High until it is switched, which `orchalyst setup PROJECT --align-idle --apply` does for an idle one. `orchalyst config --orchestrator --effort high` keeps High, and `check` then expects High from the chat too.
- **Your reviewer setting** in place of the project's reviewer: Claude Code with the newest Opus at Max, unless you choose another, as in `orchalyst config --reviewer --agent codex`.

### Added

- **Settings.** `orchalyst config` sets each role's agent, model, effort and approval mode, for every project or for one, and shows which values you set. `--only MODEL` runs every worker on one model, `--prefer opus` or `--prefer astra` keeps every tier to that line, and an exact model ID pins a version. `setup` takes the same options and saves them with `--apply`. After a change, `config` names each project that keeps a value of its own or needs setup. The settings are in `~/.orchalyst/config.json`.
- **Approval modes and the reviewer.** `check` and `setup` cover the approval mode in effect for the coordinator and worker, and the project's reviewer. Setup replaces the reviewer a project has with your setting, but leaves a list of several alone. Both native review triggers stay off.
- **Claude Code plugin.** In the sessions Orchestrator starts, it refuses a worker, a switch, a fork or an automation that does not fit the project's settings, and any built-in review. It tells a coordinator which settings are in force, and has it ask you when they change. `orchalyst allow` lets one start through, and `orchalyst answer` records a Later. Install it in each Claude account.
- **Terminal app.** A project's page and **Model routing** show the settings in use.

### Changed

- **Effort.** The coordinator's default is xHigh instead of High, and a live coordinator must match its configured effort exactly. High, xHigh and Max all passed before.
- **Precedence.** The managed instructions put these settings above `CLAUDE.md`, `AGENTS.md` and other project files on agent, model, effort and approval.
- **Policy version.** The managed rules are now `1.1`.
- **Backups.** They cover the reviewer too, seven settings instead of six, unless the project lists several reviewers. Backups from 1.0 and `orch-policy` still restore, and leave the reviewer alone.
- **Other hosts.** `inventory` compares a project read over WSL or SSH with the built-in defaults, and a difference that its own settings can explain is a note instead of a flag.
- **Missing models.** `check` flags an agent or model family that the catalog lacks only when your settings can use it, and notes it otherwise.
- **Bundled libraries.** markdown-it-py and mdurl, which the app never used, are no longer included.

### Fixed

- **Projects without saved settings.** Setup no longer stops with `Readback mismatch` on a project that had no saved settings, and neither does a restore to that state.
- **Error pages in the app.** A refused setup or restore also shows the notes that name the cause, such as a model catalog that could not be read. The page for a damaged backup says where to choose another.

## 1.0.0 - 2026-12-21

The first packaged release.

### Added

- **Terminal app.** A keyboard-driven Rich app covers projects, model routing and native review activity. With stdin and stdout on terminals, `CI` unset and `TERM` other than `dumb`, running `orchalyst` without arguments opens the app. Otherwise it prints help. Setup and restore show a summary. **Apply** stays locked until every line on the confirmation screen has been visible.
- **Checks.** `orchalyst check` compares a project's saved defaults, managed instructions, review triggers and live coordinator chat with the newest models on its host, and `--worker` checks a running worker against its tier. `orchalyst inventory` covers this host, running WSL distributions on Windows, and SSH hosts you name, read-only. Normal command codes are `0` for success, `1` for flags, partial coverage, a deferral, or an apply waiting on a pending chat switch, `2` for invalid usage and `3` for a runtime failure, and an interruption can return `130`. With `--json`, `check` and `inventory` print usage and handled runtime errors as JSON objects.
- **Setup and restore.** Both print a summary preview by default. `--apply` takes a backup before changing settings or switching a chat, saves and verifies the configuration, and reports a chat switch it cannot confirm as pending. `--align-idle` switches an idle coordinator chat, never a busy one, and the CLI-only `clear-pending` archives the record of a switch that will not resolve. A pending record clears on a change of selection or through `clear-pending`; a chat turn completed after the switch was sent clears it only on a daemon that reports turn IDs, which the current Orchestrator daemon does not in our tests. Applies to one project run one at a time among orchalyst processes that share `~/.orchalyst`: a second apply is refused before changing anything, with exit `3` from the CLI, and the lock ends with the process that held it.
- **Installer.** One self-contained installer for Linux and WSL carries the program, Rich, prompt-toolkit and their dependencies. Windows runs the same `orchalyst.pyz` through `orchalyst.cmd`.

### From orch-policy

- Setup recognizes the managed blocks the earlier `orch-policy` command wrote and replaces them in place.
- Backups in `~/.orch-policy/backups` stay where they are and are offered for restore; one restores when its record is compatible and the project still matches it. New backups go to `~/.orchalyst/backups`.
- The installer leaves the earlier command and its backups untouched.
