<p>
  <a id="top"></a>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset=".github/assets/architecture-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset=".github/assets/architecture-light.svg">
    <img src=".github/assets/architecture-light.svg" alt="orchalyst architecture: read, compare and apply, three steps joined by a red pulse" width="100%">
  </picture>
</p>

<p>
  <a href="README.md"><b>README</b></a> ·
  <a href="ARCHITECTURE.md"><b>Architecture</b></a> ·
  <a href="DEV.md"><b>Development</b></a> ·
  <a href="CONTRIBUTING.md"><b>Contributing</b></a> ·
  <a href="CODING_GUIDELINES.md"><b>Guidelines</b></a> ·
  <a href="SECURITY.md"><b>Security</b></a>
</p>

This is how orchalyst reads a project, compares it with the policy and changes it, and what keeps each step safe. The [README](README.md) covers installing and using it; [DEV.md](DEV.md) covers working on the code.

## Overview

```mermaid
flowchart LR
  subgraph entry [orchalyst]
    direction TB
    cli["Commands<br/>cli.py"]
    app["Terminal app<br/>app/"]
  end
  entry --> core["Policy engine<br/>core.py"]
  core --> settings["Settings<br/>settings.py"]
  settings --> config[(config.json)]
  core --> local["This host<br/>ao"]
  core -. read only .-> wsl["WSL distributions<br/>wsl.exe, then ao"]
  core -. read only .-> ssh["SSH aliases<br/>ssh, then ao"]
  local --> daemon[(Orchestrator)]
  wsl -.-> daemon
  ssh -.-> daemon
  core --> backups[(Private backups)]

  classDef step fill:#0B0B0B,stroke:#C1121F,stroke-width:2px,color:#F5F5F5
  classDef data fill:#C1121F,stroke:#C1121F,stroke-width:2px,color:#FFFFFF
  class cli,app,core,settings,local,wsl,ssh step
  class daemon,config,backups data
  style entry fill:none,stroke:#C1121F,stroke-width:1.5px,stroke-dasharray:4 3,color:#C1121F
  linkStyle default stroke:#C1121F,stroke-width:2px
```

The commands and the terminal app share one policy engine, `core.py`, so a preview in the app is the same computation as `orchalyst setup PROJECT`. `settings.py` says what each role should run, and the engine compares projects with it. The engine reaches Orchestrator only through its CLI, `ao`, on the host that owns the project. It writes only through the local host, and only with `--apply` or the app's confirmation.

## Hosts

`Host` wraps one Orchestrator CLI:

- **Local.** `ao` in `~/.local/bin`, then on Windows in `%ProgramFiles%\agent-orchestrator\resources\daemon`, then in each absolute folder on `PATH`. A folder that resolves to the current directory is skipped, on POSIX the file must be executable, and the child process receives the absolute path.
- **WSL.** `wsl.exe -d DISTRO --exec`, with `ao` at `~/.local/bin/ao` under the distribution user's home.
- **SSH.** `ssh -T` with `BatchMode=yes`, `StrictHostKeyChecking=yes`, `UpdateHostKeys=no`, `ClearAllForwardings=yes`, `ForwardAgent=no` and `ConnectTimeout=6`, running `~/.local/bin/ao` through the remote shell with `shlex`-quoted arguments. These clear configured port forwards and disable agent forwarding; other SSH settings, including X11 forwarding, still come from the user's configuration. An alias must match `[a-zA-Z0-9][a-zA-Z0-9._-]*`, so a value such as `-oProxyCommand` is refused.

A WSL or SSH host accepts six read calls: `project ls`, and `call` with `project.get`, `session.list`, `session.get`, `agent.models` or `session.reviews`. Anything else raises before a command runs. Each command has an 18-second timeout. A failed command normally becomes its action, a fixed reason (`GRANT_REFUSED`, `busy`, `not found` and similar) and its exit code, or its action and the exception type when it cannot start or times out. Its payload, stderr and connection details are never echoed. A busy switch is handled as a deferral, and record inspection errors identify the affected file.

A project ID only has meaning on its host, so `check`, `setup` and `restore` use the local host, and a handled runtime error stops them with exit 3. CLI project arguments must pass `valid_project()`; inventory reads project IDs from the daemon and sends them in JSON. `inventory` visits the local host (named `windows` on Windows), then each running WSL distribution on Windows, skipping Docker Desktop's, then each `--ssh` alias. `--ssh ALIAS` uses the alias as its own label, a blank label or an explicitly empty alias is a usage error, and an alias outside the host pattern fails that host visit. Hosts the Orchestrator desktop app lists in `~/.ao/remotes.json` become rows marked as not inspected, unless a WSL distribution or `--ssh` label of the same name was already visited, even unsuccessfully; nothing connects to them. Inventory warns and continues after an ordinary project `Issue`. A grant refusal or a handled host error (`Issue`, `OSError`, `ValueError` or `KeyError`) ends that host visit with a warning row, and the other hosts are still visited. With at least one readable host, warnings or project flags produce exit 1; a desktop row not inspected counts as a warning. With none, `inventory` exits 3. Handled runtime errors exit 3. Ordinary catalog read failures can produce notes that `check` reports as flags. `--local` skips WSL and desktop rows and cannot be combined with `--ssh`.

## Settings

The built-in defaults, `BUILT_IN`, are in `settings.py`; the [README](README.md#settings) lists them. `~/.orchalyst/config.json` holds only what the user changed, as one layer for every project and one per project:

```json
{
  "version": 1,
  "defaults": {"worker": {"effort": "high"}},
  "projects": {
    "demo": {"mode": "only", "prefer": "", "worker": {"agent": "claude-code", "model": "opus"}}
  }
}
```

A layer maps `orchestrator`, `worker` and `reviewer` to the fields it overrides (`agent`, `model`, `effort` and `approval`), and can hold `mode` (`by-task` or `only`) and `prefer` (`opus`, `astra` or empty). `edit()` always stores an agent with its model, and `mode` with `prefer`, so two layers never combine into a pair nobody chose.

- **Resolution.** `resolve()` settles each value on its own, and the first match wins: the project's layer, `defaults`, the built-in default. It records where each value came from as `project`, `defaults` or `built-in`.
- **Reading.** A missing file means no changes. A symbolic link for the folder or the file, bad JSON, an unknown or repeated key, an unknown version or value, or half of a pair raises `Issue`, which names the file and the problem. The file is never read as the defaults, which can be looser than what the user chose.
- **Saving.** `config` saves at once, and setup saves its options only with `--apply`. `save()` requests mode 0600, replaces the file atomically, and refuses the same symbolic links and a file that no longer holds what the command read. `config` then compares this host's enrolled projects with the new settings, or with `--project` only that one, enrolled or not. If Orchestrator cannot be reached, the save stands and `config` says they were not checked.
- **Other hosts.** The file covers this host's projects only. A project on a WSL or SSH host is compared with the built-in defaults, and differences are notes rather than flags.
- **Applied record.** After its final check, an apply writes `~/.orchalyst/applied-KEY.json`, where `KEY` is a hash of the project ID, with the same protections. It holds the settings applied to the project, the exact model IDs and tier choices they stood for, the policy version and a hash of the project folder. An apply with nothing else to change still writes it when it is missing or different. So `config.json` says what the next setup would apply, and this record what the last one did. A record that names another project is refused.

## The catalog

For each agent, `codex` and `claude-code`, `catalog()` asks `agent.models` for the catalog only. A stale answer is retried once after a short pause. A catalog that stays stale, belongs to the wrong agent or cannot be read becomes a note, which `check` reports as a flag. A grant refusal propagates instead: it stops `check` and `setup` and, in `inventory`, ends that host's row with a warning.

Models marked disabled or hidden are skipped first. The remaining IDs are parsed into a family and a numeric version: `gpt-X.Y-astra`, `-sol` or `-terra` for Codex, and `claude-opus-X-Y`, `claude-sonnet-X-Y` or `claude-haiku-X-Y` for Claude Code. An ID with a suffix, such as `[1m]` or `[thinking]`, does not parse, so it never counts as the newest of a family. Every offered ID is kept, so a pinned one can be checked, even one outside the six families. Versions compare as numbers, so 6.10 ranks above 6.9, and a family offered by the wrong agent is skipped. The `opus` alias counts as the newest Opus when its label, such as `Opus 5.5`, names the newest numeric version. Only the coordinator's saved default and live chat accept the verified alias, and only while Opus is not pinned; worker tiers compare exact versioned IDs. A family missing from the catalog is reported as unverified.

`targets()` turns the [settings](#settings) into one exact model per role: the newest version of a family, or the pinned ID. A role whose model or effort the catalog does not offer gets no target, and setup then stops and names the role, the model and the effort, even when a tier could fall back to its other family. A pin also stands for its family in the tiers and in roles that are not pinned. When roles pin different versions, each keeps its own, and everything else takes the worker's first, then the coordinator's, then the reviewer's.

`routes()` gives the choices of each tier from its two families: `complex` allows High, xHigh and Max; `standard` allows Low, Medium and High; `mechanical` allows the lowest of None, Minimal, Low and Medium that the model supports. A preference leaves one family per tier: Opus, Sonnet and Haiku, or Astra, Sol and Terra. In `only` mode every tier is the worker target.

## Checks

Each check builds one report from separate reads of the project, the catalog and the live sessions, and `inspect_project()` compares them. An absent `config` is read as an empty mapping.

- **Profile.** `adaptive`, `relay` or `inherit`, detected from the instructions outside the managed block and, on the local host, from `HOW-WE-WORK.md`, `AGENTS.md`, `CLAUDE.md` and the configured `orchestratorRulesFile` in the project folder. A missing file, or one that resolves outside the folder, is skipped, with a note for the latter; for the configured rules file either one stops the check, and so does any file over 2 MB. On a WSL or SSH host the files are not read, and the profile saved in the managed block is used when there is one. The detector matches specific phrases and cannot infer every convention.
- **Role defaults.** The saved agent, model, effort and approval mode of the coordinator and worker, against their targets. An approval of `keep` is never compared.
- **Reviewer.** The project's `reviewers` entry, against the reviewer target. More than one entry is a flag, since Orchestrator runs only the first.
- **Managed blocks.** The coordinator block in `orchestratorRules` and the worker block in `agentRules`, against what setup would write now. A block from the earlier `orch-policy` generation is reported as such.
- **Review triggers.** `autoReview` and `workersRequestReview` must be off, and so must each running worker's session auto-review; unknown counts as on.
- **Live coordinator.** The running coordinator chat must match the coordinator target exactly in agent, model and effort, with the model as a versioned ID or verified alias. Its approval mode is not checked, since Orchestrator does not report it. More than one live coordinator is a flag.
- **One worker.** A worker check needs a declared tier, since a model ID does not describe the assignment. `specialist` is checked first, in any profile: it passes when the worker's model ID equals `--requested-model`, whatever its agent and effort, and its note says the operator must still verify the authorization. Otherwise `default`, and every non-specialist tier in an `inherit` project, compare the worker's agent, model and effort with the saved worker default; the project's own defaults are checked separately. Any other tier needs them to match the worker target, one of the tier's routes or, for a worker whose name starts with `Review:`, the reviewer target. All three compare exact versioned IDs, so the `opus` alias never matches.

`check` adds the catalog notes, and each tier with no verified route, as flags. With `--json` it also returns the resolved `settings`. Unless `--worker` is set, it also reads `session.reviews` for the project's active, nonterminated workers that have a PR attached, skipping a worker whose PRs are all merged or closed. For each included worker and PR, a queued, pending, launching, running or canceling status on either the review entry or its latest run is a flag. `--reviews` drops that skip and adds each nonpending latest run as a note, saying whether a GitHub review ID was recorded but never the ID; the same PR can appear under more than one worker. `inventory` reads review runs only with `--reviews`. `check` exits 1 when anything is flagged.

## Managed instructions

`policy()` writes one block between `<!-- orchalyst:begin -->` and `<!-- orchalyst:end -->`, opened by a line naming the policy version and profile, such as `orchalyst 1.1 / adaptive`. The coordinator block tells the coordinator to run `orchalyst check` at the start of each assignment, coordinate on its configured agent, model and effort, route workers by tier or, in `only` mode, start each one as configured (`adaptive`), or keep the project defaults (`inherit`), and keep PR reviews private. It names a family as `the newest Opus`, and an exact ID only when pinned. Adaptive instructions ask for reviews on the reviewer setting, in a worker whose name starts with `Review:`. Without a preference, they allow the other verified family in the same tier and, with no verified choice, say to pause and ask. On agent, model, effort and approval, the block puts the project's settings above `CLAUDE.md`, `AGENTS.md` and other project files. It forbids automatic repairs, except a change to the project's settings that the user chose in that chat, previewed with `orchalyst setup` and then applied exactly. A `relay` block keeps the relay role, leaves checks and delegation to the parent, launches no review and passes private verdicts on through the parent. The worker block, `orchalyst 1.1 / private reviews`, tells a reviewing worker to report privately to its coordinator. The coordinator block states that it grants no permission for Git writes, publishing, external communication or remote changes, and the relay block that it grants no new authority.

`merged()` replaces exactly one complete block in place, or appends one when there is none, and keeps the text around it. A block from the `orch-policy` generation is recognized and replaced the same way. Two blocks, a lone marker or a mix of generations stop the operation, since the right edit cannot be known.

The policy version, `POLICY_VERSION` (now `1.1`), is separate from the application version in `orchalyst/__init__.py`. It changes only when the rules change, so an application update does not make existing enrollments look stale. The coordinator block also follows the settings, so changing those makes `check` report that the managed rules differ until setup runs again.

## Setup and restore

`setup()` serves `setup` and `restore` from both interfaces, and the CLI-only `clear-pending`:

1. **Read.** Fresh reads of the project and the live coordinator, then, for setup only, the profile and the catalog. More than one live coordinator stops the run. Restore reads neither the instruction files nor the catalog.
2. **Reconcile.** A pending-switch record for the live chat, described below, is checked first. It stops blocking alignment if the live selection differs from the original selection, or if both the recorded and current completed-turn IDs exist and differ, which needs a daemon that reports turn IDs. In our tests, the current Orchestrator daemon reports none, so there a record clears on a change of selection or through `clear-pending`. Elapsed time alone is insufficient. With a waiting record, setup with `--align-idle`, and restore with `--align-idle` for the recorded chat, return 1 before saving, even if a new switch would be unnecessary. An unreadable or invalid record makes those applies fail with 3. Other applies can save settings and still return 1. Previews go on with a note, and normal preview validation still applies.
3. **Propose.** `proposed()` sets the two role defaults to their targets, keeping a verified `opus` alias, and writes each approval mode as `agentConfig.permissions` unless it is `keep`. It writes the reviewer as the one `reviewers` entry, keeping that entry's other fields, and leaves a longer list alone. It merges both managed blocks and removes both review triggers, which the daemon reads as off. Settings options given to setup count as the project's override here, but are not saved yet. Other keys and other `agentConfig` fields are kept. A role whose agent would change while a provider-specific `mode` is set stops setup. A restore instead takes the backup's saved values, as described below.
4. **Validate.** When the configuration would change, its top-level keys are checked against the daemon's `project.configure` schema, even in a preview, and custom `env` values stop it, since resubmitting the whole configuration could lose them. The check does not look inside nested values. A preview that only aligns a chat skips it, and at apply time it runs again before any save.
5. **Preview.** A summary is printed: changed settings, such as `override worker effort max -> high`, changed role selections as agent, model and effort, each approval change on its own line, such as `worker approval auto -> bypass-permissions`, the reviewer, which instruction fields change (not their text), changed review triggers and the chat alignment. Other nested role values are not shown. When a role changes to Bypass permissions, a note says what that means and which command changes it. When neither the settings nor the chat would change, setup stops here and takes no backup, although an apply can still remove a resolved switch record or write the applied record. Before writing, the app recomputes the plan and compares the project ID, the resolved settings, old and new configuration, planned chat ID and selections, and whether alignment was deferred. The digest excludes the project path, revision, pending record, preview notes and the details of a deferred chat. The CLI keeps nothing between runs: `--apply` recomputes from a fresh read.
6. **Apply.** With `--apply`: reread the configuration before taking the backup and stop if its values changed; write the backup; save any settings options to `config.json`, before the first Orchestrator write so that a failed one can simply be retried; save and switch in the order below; read the result back and stop on any mismatch; write the applied record.

**Order of save and switch.** Setup saves and verifies the settings first, then switches the chat, unless the switch could overwrite the intended default. That is the case when the new coordinator default's agent or model differs from the chat's target, which includes an effort-only switch of a chat on the `opus` alias. Setup then switches first and, once the switch is visible, takes a new read, accepting only the old configuration or the exact expected agent and model sync before it saves. Immediately before submitting a changed configuration, setup and restore compare both configuration and revision against the read used for that save, and require and send `baseRevision` when the schema supports it; without it, an edit that lands between that check and the submission could be overwritten. A chat-only operation can skip configuration submission. If the save command fails, one readback reports the settings as written, unchanged, different from the request or unverifiable, and the run stops with exit 3; orchalyst never retries the save. A mismatched readback after a successful command is a separate failure.

**Chat alignment.** `--align-idle` switches a coordinator chat only when it is an idle chat-mode session with no pending resume, on the same agent as the target, and still in the selection the run first read. Setup writes the pending-switch record, then runs `ao session switch` with the model and effort, or the effort alone, never `--force`, and reads the session once. The record written before the command carries no turn ID; when that read shows the switch still queued, the chat's last completed turn from the same read, when the daemon reports one, is added as `turnAfterSwitch`, so only a turn completed after submission can clear the record. The target selection means done. An unchanged selection means the switch is pending: the run exits 1 and does not report itself complete. In our tests, the current Orchestrator daemon showed a chat model or effort switch in that read at once, even during a turn, so a pending record came only from an unknown outcome. Any other selection stops it with exit 3. Alignment is deferred, with exit 1 even during preview, for a busy or unavailable chat, a required agent change or an incomplete target. A busy refusal defers the switch with exit 1. orchalyst restores the prior record or removes the new one. Other switch errors or timeouts can leave the outcome unknown and the record in place, with exit 3.

**Pending-switch records.** A pending switch is recorded in `~/.orchalyst/pending-KEY.json`, where `KEY` is a hash of the project ID, the project folder and the chat ID. orchalyst requests mode 0600 for it, and the umask or inherited permissions can further restrict access. New records store only hashes: the previous and target selections, the sync proof and, once a queued switch has been read back, the chat's last completed turn from that read if the daemon reports one. A turn read before the command proves nothing about the queued request, so a record whose command timed out keeps no turn and clears automatically only on a change of selection. Records from an earlier build store such a pre-submission turn as `turn`; the field is kept for exact comparisons and recovery, and never clears protection. The record is written before the switch command, so a switch whose command timed out is still covered, and a later run that verifies the result removes it. A record for a chat that has ended is ignored, not purged. There is deliberately no wall-clock expiry: activity timestamps and elapsed time cannot prove that the chat completed a turn. A symlink in its path, a path that is not a regular file, or an unreadable or invalid record produces a message that names the file.

The CLI-only command `clear-pending PROJECT` previews archiving the current chat's record; there is no app action for it. Add `--apply` only after confirming that no switch is pending: it renames the record to `cleared-TIMESTAMP-` plus its name in the same folder and prints both paths. It keeps proof needed to resume a landed switch, and does nothing if there is no record. It rechecks a parsed record before renaming it; an unreadable or invalid regular file can be archived without that comparison. Symlinks and nonregular paths are refused, and the command leaves the chat and settings unchanged.

**Apply lock.** Every apply, including `clear-pending --apply`, runs inside `apply_lock()`: an exclusive, nonblocking operating-system lock (`fcntl.flock` on POSIX, `msvcrt.locking` on Windows) on `~/.orchalyst/apply-KEY.lock`, where `KEY` is a hash of the project ID. It is held from the first read through the pending check, the backup, the save, the switch and its record, so a second apply for the same project on this host cannot pass the pending check in between. The lock coordinates orchalyst processes that use the same `~/.orchalyst`. A contended lock raises `Issue` before anything is read or written: the CLI exits 3 and the app shows an error page, both saying another apply is in progress and to wait, then preview again. The holder writes a note with its process ID and start time after it takes the lock and clears it before releasing, so the note can be absent or stale. A contender quotes it only when it holds a positive integer process ID and a real UTC start time in the format the holder writes, and then only as the process the lock file last recorded, to confirm before stopping anything; any other note names no process. The kernel releases the lock when its process exits, crash included, so the file left behind is not a lock: there is no stale-lock cleanup and no time-based expiry, and a holder that hangs must be stopped. The file is kept for reuse, refused when `~/.orchalyst` or the file is a symbolic link, opened with `O_NOFOLLOW` where available, and checked to be the same regular file as its path. On POSIX a missing `~/.orchalyst` is created with exactly 0700 whatever the umask, and an existing one keeps its mode. The lock file is set to exactly 0600 through the open descriptor whatever the umask. If it cannot be opened, a regular file of the same user with no group or other permission bits, such as one created under umask 0277, is changed to 0600 in place; any other inaccessible file is refused unchanged with a `chmod 600` remedy. Windows applies the folder's inherited access controls. Previews never take it.

**Partial outcomes.** A chat switch and a project save are separate operations, so a run can stop between them. Exit 1 covers flags, incomplete coverage, a deferred chat even during preview, or an incomplete apply, including one that waits on a pending chat switch, and the settings may already be saved, withheld or unchanged. A pending chat-only operation may omit the save status. When the switch comes first, the output says `settings not saved`. Exit 3 can follow the backup, a switch or a submitted save. Check the output and the actual state before you retry.

**Backups.** Setup and restore write `~/.orchalyst/backups/PROJECT-TIMESTAMP.json` before changing settings or switching a chat; an apply with neither change can still remove a resolved switch record. They refuse when `~/.orchalyst` or `backups` is a symbolic link, create a missing folder with exactly mode 0700 on POSIX whatever the umask, and request 0600 for the file, which is created exclusively and synced to disk. The umask or inherited permissions can further restrict the file, existing folder permissions are unchanged, and Windows uses the folders' access controls. The record holds the project ID, a hash of the project folder's path, the seven managed fields as they were with a list of which fields it manages, the applied record it replaces, a hash of the managed fields setup expects to leave, and a hash of the whole original configuration kept as metadata (restore does not rely on it). Only for a planned switch does it also store the chat selection before and the intended target, recorded before the switch happens; otherwise both are null.

**Restore** refuses a backup file that is a symbolic link, and accepts one whose resolved path sits directly in `~/.orchalyst/backups` or `~/.orch-policy/backups`, ignoring a backup folder reached through a symbolic link. `valid_backup()` checks the record's shape: the project ID, the three hashes, both chat fields, and a `before` mapping limited to the seven managed keys. A backup that does not list its fields comes from version 1.0 or `orch-policy`: only their six are compared and restored, and the reviewer is left alone. Role validation checks the role and agent configuration mappings and the types of agent, model and effort when present; it does not validate every nested field. A missing, unreadable or incomplete file stops with `Backup file is unreadable or incomplete`. The record must name the same project and project folder.

Restore accepts the managed fields at the expected state or at their saved values, and matching the saved values leaves the settings alone. If the same chat shows the target and the model ID changed, restore also accepts the saved fields with only the target agent and model synced into the coordinator default. An effort-only sync or an interrupted reverse switch needs matching proof from the pending record. Any other difference stops it. Restore then removes the managed fields, puts back `before` and keeps every other field from the latest read. It also puts back the applied record the backup holds. It never edits `config.json`, and says so. The checks cover shape and types, not that the values are the ones setup wrote, so restore only original backups you trust. With `--align-idle`, the same chat showing the recorded target can still be switched back to its earlier selection, even when the settings already match; one already back there is left alone, and any other selection stops the restore. A different or missing chat, or a backup without a planned switch, gives restore no chat to switch back.

Undo several setups in reverse order of those setups, using the paths they printed: a restore writes its own backup first, so the newest file in the list can belong to that restore. The app lists matching regular JSON files in reverse filename order, normally newest first for standard names. It shows the local date from the name or, if needed, the file's modification time, with the filename in the entry hint.

## The terminal app

`cli.py` parses commands with `argparse`, with abbreviations disabled, and imports only the standard library, so automation never loads the UI. `options.py` turns the settings options of `config` and `setup` into one `Edit`, where each field belongs to the role named before it. A usage error exits 2 and a handled runtime failure exits 3. Only `check`, `inventory` and `config` accept `--json`; with that flag, usage and handled runtime errors print an object on standard output with `error` set to `usage_error` or `runtime_error` and a string `message`. With no arguments, it starts the app when stdin and stdout are terminals, `TERM` is not `dumb` and `CI` is unset; otherwise it prints help. `app/launcher.py` puts the vendored libraries on the import path first.

`app/screens.py` holds navigation and calls the same engine functions as the commands. Home and Help need no daemon. **Projects**, **Model routing** and **PR reviews** read the host each time they open, Ctrl+R reloads lists, **Model routing** and previews in place, and a project's detail shows the list's stored result, with the project's settings and which of them are overridden. **Model routing** shows this host's settings for the three roles, the mode and each tier's choices. The app does not edit settings. The preview turns the engine's output into labeled lines: the notes, the approval changes and the review triggers (a change to Bypass permissions and a trigger that would be turned on are prefixed `WARNING:`), the reviewer, the instruction fields, the chat switch and, for a restore, the backup's local date. Confirmation starts on **Cancel**, skips notes before the operation heading and keeps later pending-switch notes. The summary shows changed role selections, approval modes and reviewer, changed instruction fields without their text, and changed review triggers. It omits other nested role settings, so a restore that changes only a nested setting can show just the backup date and the confirmation question. The app displays **Saved** for an engine result of 0 and **Incomplete** for 1. Quitting the app returns 0. When the engine reports a withheld save, the result page leaves out the planned settings rows and marks an unverified pending switch separately. If an apply fails after the engine printed a backup path, the error page shows that path; otherwise it points to **Restore a backup** and `~/.orchalyst/backups`. Known errors get a remedy line, such as starting Orchestrator or choosing a readable backup.

`app/ui.py` runs the prompt-toolkit loop and performs each read in a worker thread, so keys stay responsive. Esc dismisses a read and discards its result, and q, Q, Ctrl+C or Ctrl+D quits without waiting for it, except during a save. A dismissed read can still finish in the background; previews and applies share a lock around output capture, so a later preview or apply waits for it. The confirmation keeps **Apply** locked until every wrapped line on that screen has been visible: Enter on a locked **Apply** jumps to the first unread line, and a resize restarts the review.

`orchalyst/text.py` holds the shared `clean()`, which drops control characters and line and paragraph separators. The app applies it to every title, line, menu entry, hint, the host label and the loading line, and the commands print text through `print_line()`, which applies it too. JSON output escapes control characters instead. `app/display.py` prints every value as plain text, never as markup. Below 13 columns or 5 rows it shows a single clipped line with the current operation or a request to enlarge the terminal.

## Distribution

`scripts/build_release.py` builds three files, each with a SHA-256 file:

- **`orchalyst.pyz`**, a zipapp of `LICENSE`, every `*.py` file directly in `orchalyst/` and `orchalyst/app/`, and, for each library in `VENDORED.json`, its module files, metadata and licenses. These inputs are chosen by pattern, not from a fixed list, so an untracked file that matches would be included; build releases from a clean checkout. Vendored modules and their `dist-info` metadata sit at the archive root, where Python's package discovery finds them. Inputs are sorted and entries have fixed timestamps and modes, so the same inputs and an equivalent toolchain give the same archive. The builder checks the selected zipapp inputs for redirected paths: one that is a symbolic link or lies outside the repository stops the build.
- **`install.sh`**, the checked-in template with the version, the archive and its SHA-256 embedded. The builder reads the template and the Windows launcher separately, without that input check. The template alone refuses to install.
- **`orchalyst.cmd`**, the Windows launcher, copied as is.

The installer decodes the payload and checks its digest. It treats an installation as its own when `~/.local/bin/orchalyst` is a symbolic link whose target is exactly `~/.orchalyst/orchalyst.pyz`. It refuses when `~/.orchalyst` or the payload path is a symbolic link, when the command is any other file or link, and when a payload exists without that link. An unmanaged payload file stops it with a hint to remove a leftover from an earlier installation. The installer creates a missing `~/.orchalyst` under umask 077. New `~/.local` and `~/.local/bin` directories get at most 0755 minus the caller's umask. It removes excess inherited mode bits and leaves stricter permissions and existing directories alone. If a missing PATH directory would lack owner write or search permission under that mask, the installer stops before creating directories and suggests `umask 022`. It stages the program inside `~/.orchalyst`, runs `--version` on the staged copy, and only then replaces the payload or links a new one. The script defines one function and calls it on its last line, so a download cut off before that line runs nothing.

Dispatch the release workflow from the default branch after comparing its head with the reviewed commit. The publish job builds the dispatch SHA, even if the branch moves later: it builds with `--tag`, checks the installer's syntax and the checksums, runs the archive's `--help` and `--version`, and runs the suite. The non-prerelease draft must target that exact SHA, and an existing tag must resolve to it. The newest `ci.yml` push run on that branch and SHA must be unambiguous and successful, and its current attempt must have exactly one `ci` job with a successful GitHub Actions check on that SHA. The job checks the draft, tag and CI before and after uploading the six assets. After publishing as latest, it resolves the tag again; a mismatch fails the run after publication.

## Safety guarantees

- **Checks never write.** `check`, `inventory`, `config` and every preview make only read calls to Orchestrator. Asking for the model catalog can lead the daemon to refresh it.
- **Writes need consent.** Setup and restore write only with `--apply` in the CLI or after confirmation in the app, whose recomputed plan must still match the preview. `config` writes only orchalyst's own settings file.
- **Settings are never guessed.** A damaged settings file, or a model or effort the catalog does not offer, stops the command. Nothing falls back to a default or another model.
- **Other hosts are read-only.** WSL and SSH connections accept the six read calls above, and setup runs only on the local host.
- **Writes are rechecked and verified.** Before taking the backup, setup and restore reread the configuration and stop if its values changed. Immediately before submitting a changed configuration, they compare configuration and revision against the read used for that save and send `baseRevision` when the schema supports it, then read the result back. Without `baseRevision` support, an edit that lands just before the save could still be overwritten. A failed save command gets one readback and is never retried.
- **A backup precedes every change to settings or the chat.** Setup and restore take one first, refusing a symbolic link in the backup path, creating a missing folder with exactly 0700 and requesting 0600 for the file. An apply with neither change can still remove a resolved switch record.
- **One apply per project at a time.** An apply holds the project's lock from its first read to its last write; a second one that uses the same `~/.orchalyst` is refused before changing anything, and the lock ends with its process.
- **Busy chats are never forced.** Only an idle chat is switched, and only when asked. A switch orchalyst cannot confirm is reported as pending, not complete. Its record keeps a later chat-touching apply from saving or switching again until the live selection differs from the original, `clear-pending` archives it, or, on a daemon that reports turn IDs, both the recorded and current completed-turn IDs exist and differ.
- **Terminal text is cleaned.** The app and the commands' text output drop control characters from every value they print; JSON output escapes them.
- **Unrelated settings and text are kept.** Setup changes only the seven managed fields and keeps the text around the managed block. Restore puts back the managed fields an unmodified, compatible backup covers and keeps the rest.
- **Diagnostics stay short.** Errors carry a fixed reason or the error type, never a command payload, stderr, settings or instructions.
- **Instructions, not enforcement.** The managed blocks tell agents how to work. orchalyst cannot intercept a publishing command, enforce a worker count or stop an agent from choosing another model, and a missing GitHub review ID does not prove that nothing was posted.

> [!NOTE]
> orchalyst has no server and no telemetry. It runs `ao` on the host, `wsl.exe` for running WSL distributions on Windows, and `ssh` only for the aliases you pass.

## Module map

| Area | Modules |
| --- | --- |
| Entry points | `orchalyst/__main__.py`, `orchalyst/cli.py` (commands, dispatch and exit codes) |
| Policy engine | `orchalyst/core.py`: hosts, catalog, profiles, managed blocks, checks, setup, restore, backups, pending-switch records and the apply lock |
| Settings | `orchalyst/settings.py`: built-in defaults, `config.json`, how values resolve, and applied records; `orchalyst/options.py`: the command options that change them |
| Private files | `orchalyst/files.py`: private folders and files, and the `Issue` error, shared by the engine and the settings |
| Terminal text | `orchalyst/text.py`: `clean()` and `print_line()`, shared by the app and the commands |
| Terminal app | `orchalyst/app/` (`launcher.py`, `ui.py`, `screens.py`, `display.py`) |
| Install and release | `install.sh`, `orchalyst.cmd`, `scripts/build_release.py`, `.github/workflows/release.yml` |
| Vendored UI libraries | `orchalyst/vendor/`, refreshed by `scripts/vendor.py` |
| README preview | `scripts/capture_app.py`, which writes `.github/assets/terminal.svg` |
| Tests | `tests/`, one file per area; `tests/__init__.py` and `tests/helpers.py` isolate every run |

Module docstrings state each module's contract; keep them true when you change the module. In the installed program only the terminal app loads the vendored libraries; the capture script and the UI tests also use them. The commands and the engine use the standard library alone.

<p><sub><a href="#top">Back to top</a></sub></p>
