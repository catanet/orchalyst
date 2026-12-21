<p>
  <a href="README.md"><b>README</b></a> ·
  <a href="ARCHITECTURE.md"><b>Architecture</b></a> ·
  <a href="DEV.md"><b>Development</b></a> ·
  <a href="CONTRIBUTING.md"><b>Contributing</b></a> ·
  <a href="CODING_GUIDELINES.md"><b>Guidelines</b></a> ·
  <a href="SECURITY.md"><b>Security</b></a>
</p>

# Changelog

The notable changes in each release. The application version is set in `orchalyst/__init__.py`. The managed policy version, `1.0`, is separate and changes only when the managed rules do.

## 1.1.0 (unreleased)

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
