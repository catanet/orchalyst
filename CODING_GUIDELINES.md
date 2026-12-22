<p>
  <a id="top"></a>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset=".github/assets/guidelines-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset=".github/assets/guidelines-light.svg">
    <img src=".github/assets/guidelines-light.svg" alt="orchalyst coding guidelines: a checklist whose items are ticked in red one by one" width="100%">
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

The rules orchalyst's code follows. Most protect one of its [safety guarantees](ARCHITECTURE.md#safety-guarantees); a pull request that breaks one needs a stronger reason than the promise. [DEV.md](DEV.md) has the setup, and [CONTRIBUTING.md](CONTRIBUTING.md) the review process.

## 1. Know which inputs you cannot trust

Every change states which of these inputs it touches.

| Input | Why it is untrusted | The rule |
| --- | --- | --- |
| **Daemon responses** | They carry settings, instructions and session metadata that people and agents edit. | Read them through `Host.get`, and check shape and identity before use, as `Host.project` checks the status, the ID and that `config` is a mapping. An unexpected shape stops the operation rather than being guessed; keep any default explicit, as `Host.project` does by reading an absent `config` as an empty mapping. |
| **Project instructions and files** | Instructions, `AGENTS.md`, `CLAUDE.md` and the rules file are free text in a folder anyone may write to. | Read them only inside the resolved project folder, within the size limit, and only to detect a profile. A managed marker that is not exactly one complete block stops the operation. |
| **Project IDs and host aliases** | They become command arguments or request bodies. | CLI project arguments must pass `valid_project()`; inventory reads project IDs from the daemon and sends them in JSON. Accept only SSH aliases that match the host pattern, so none can be read as an option. Pass argument lists to `subprocess`, never `shell=True`, and quote remote arguments with `shlex.join`. |
| **Backups** | A backup is a file the user picks, and anyone with access can edit it. | Refuse a backup file that is a symbolic link, and accept only one whose resolved path sits directly in one of the two backup folders, neither reached through a symbolic link. Check the record's shape with `valid_backup()`, which limits `before` to the managed keys the record lists and checks the role, reviewer and agent configuration mappings and the types of agent, model, effort and approval when present, not every nested field, and holds its applied record to the rules of the current one and to the backup's own folder. Then check its project and folder hash. Accept the managed fields at the expected state or at their saved values, and recognize an interrupted operation only when the same chat and the exact synced settings match the recorded transition. These checks cover shape and types, not that the values are the ones setup wrote, so treat them as user input and preview what they change, the applied record included. |
| **Settings file and applied records** | People edit `config.json` by hand, and anyone with access can edit both. | Read them through `settings.load()` and `settings.load_applied()`, which raise `Issue` naming the file and the problem. Never fall back to a default, which can be looser than what the user chose. |
| **Hook input** | It carries commands and briefs that agents and people wrote. | Read it as data, in `hooks.py` and `starts.py` only: never run, expand or store it, and repeat only the agent, model, effort and approval mode it asks for. A start hidden in it is refused when a value it needs cannot be read, and text that only mentions a start is left alone. |
| **Values shown in a terminal** | Project IDs, session IDs, notes and model labels are data, not markup. | Pass every value through `text.clean()`, or print it with `text.print_line()`; both drop control characters and line and paragraph separators, and the app and the commands share them. Print through `rich.text.Text`, never as markup. JSON output escapes control characters instead. |

## 2. Fail closed, and say why

- **Stop rather than guess.** An unexpected response, an ambiguous marker, a concurrent edit or a readback mismatch raises `Issue` with one short sentence, and nothing after it runs.
- **Separate host failures from command failures.** Inventory warns and continues after an ordinary project `Issue`. A grant refusal or a handled host error (`Issue`, `OSError`, `ValueError` or `KeyError`) ends that host visit, and the other hosts are still visited. With at least one readable host, warnings or project flags produce exit 1. With none, `inventory` exits 3. Handled runtime errors exit 3. An ordinary catalog read failure ends neither the visit nor the command: it is a flag in `check` and a warning in `inventory` when the settings can use that agent, and a note otherwise.
- **Refuse a start you cannot check, and never hold up a turn.** Where a project has an applied record, `hook start` turns any failure into a refusal with the reason and the way to turn the plugin off; `hook turn` turns it into one line. Both exit 0 and stay below the timeouts in `hooks/hooks.json`, after which Claude Code runs the call.
- **Report reasons, not content.** Failed subprocesses normally report the action and a fixed reason (`GRANT_REFUSED`, `busy`, `not found` and similar) and exit code, or the exception type. A busy switch is handled as a deferral, and record inspection errors identify the affected file. Never echo a command payload, stderr, settings, instructions or prompts.
- **Keep the exit codes.** `0` for a clean check, a completed preview without deferral, or a completed operation, including a no-op; `1` for flags or incomplete coverage, a deferred chat even during preview, or an incomplete apply; `2` for invalid usage; `3` for a runtime failure, possibly after a backup, switch or submitted save, or another apply holding the project's lock; `130` for an interruption. Only `check`, `inventory` and `config` accept `--json`; with it, usage and handled runtime errors print an object on standard output with `error` set to `usage_error` or `runtime_error` and a string `message`. Scripts and agents rely on these codes; the app returns `0`, and the Windows launcher returns `2` with a text diagnostic when it cannot find Python or the archive. Keep option abbreviations disabled.

## 3. Previews and writes

- **A preview never writes.** Setup and restore without `--apply` make only read calls; `test_dryrun_no_writes` pins it. `config` saves at once because it writes only orchalyst's own file.
- **The confirmation runs what it showed.** The app passes the preview's digest back to `setup()`, which refuses a stale one. Before writing, the app recomputes the plan and compares the project ID, the resolved settings, the configuration and applied record before and after, the planned chat ID and selections, and whether alignment was deferred. The digest excludes the project path, revision, pending record, preview notes and the details of a deferred chat; extend it when a new input can change the operation. Confirmation repeats the change summary, which lists approval changes but omits instruction text and other nested role settings, and **Apply** unlocks once every wrapped line on that screen has been visible. The CLI recomputes on every run. Keep the docs honest about what the summary leaves out.
- **Write locally, freshly and once.** Only the local `Host` writes; `Host.cli` refuses anything but the read calls on WSL and SSH. Before taking the backup, reread the configuration and stop if its values changed. Immediately before submitting a changed configuration, compare both configuration and revision against the read used for that save, and require and send `baseRevision` when the schema supports it. After a switch-first operation, use a new read and accept only the old configuration or the exact expected agent and model sync. A chat-only operation can skip configuration submission. Without `baseRevision`, the window between the last read and the save stays open; keep it short. If the save command fails, one readback reports the settings as written, unchanged, different from the request or unverifiable; never retry the save. Compare readbacks with `same()`, which ignores the empty sections Orchestrator adds and drops by itself.
- **Keep what you do not manage.** Change only the seven `MANAGED` keys, and keep other keys, other `agentConfig` and reviewer fields and the text around the managed block. Before resubmitting a changed configuration, refuse custom `env` values and top-level keys the daemon's schema does not list; these checks guard resubmission, so they run only when a save is needed.
- **Hold the apply lock.** Run every apply inside `apply_lock()`, from the first read to the last write, and keep previews out of it. Refuse on contention with a remedy, and name a process only as the lock file's last recorded note, which can be stale; never wait, and never delete, break or expire a lock file, since the operating system releases the lock with its process. Set the file to exactly 0600 through its descriptor, whatever the umask. `settings.save()` holds a lock of its own through the same `hold_lock()`, so change `config.json` only through it.
- **Back up first.** Take the snapshot before changing settings or switching a chat, refusing a symbolic link in its path, creating a missing folder with exactly 0700 through `private_dir()` and requesting 0600 for the file, with an exclusive create and an fsync. If the plan changes neither the project nor its chat, orchalyst skips the backup but can still save setup's options, write the applied record and remove a resolved switch record. If it includes a change, a later deferral can leave a backup even when nothing changes.
- **Make partial outcomes visible.** A deferred chat, even during preview, or an incomplete apply, including one that waits on a pending chat switch, exits 1, and the settings may already be saved, withheld or unchanged; a runtime failure after a backup, switch or submitted save exits 3. Keep such outcomes distinct and documented.
- **Never force a chat.** Switch a chat only while `is_idle()` holds and it still shows the selection the run first read, never with `--force`. Save first unless the switch could overwrite the intended default; then switch first and save once the switch is visible, accepting only the old configuration or the exact sync. Write the pending-switch record before sending the switch, without a turn ID, and add the last completed turn as `turnAfterSwitch` only from the read taken after the command returns, since a turn read before submission proves nothing about the queued request. Turn evidence exists only when the daemon reports completed-turn IDs; without them a record clears on a change of selection or through `clear-pending`. Never clear protection on the earlier `turn` field. Report an unchanged readback as pending, never as complete, and stop on an unexpected selection. Defer a busy chat.

## 4. Two versions

- **The application version** is `__version__` in `orchalyst/__init__.py`. Releases, the installer's check and `--version` use it.
- **The policy version** is `POLICY_VERSION` in `core.py`, and it versions the managed rules. Change it only when the rules change, so an application update does not make existing enrollments look stale.
- **Both marker generations stay readable.** `rule_parts()` recognizes `orchalyst` and `orch-policy` blocks, and backups in both folders stay listed, and restorable when their record is compatible.

## 5. Hosts and identity

- **A project ID only means something on its host.** Keep the host with every result, and run setup and restore only through the local host.
- **Settings win on four values.** On agent, model, effort and approval, a project's orchalyst settings win over `CLAUDE.md`, `AGENTS.md` and similar files.
- **Approval means the mode in effect.** Read it through `approval_in_effect()`, never from the role alone, and say where it comes from: a role without its own takes the project-wide mode, and a worker with neither its coordinator's.
- **Judge a start by what the user approved.** The hooks compare it with the applied record of its own project, never with `config.json`, and a refusal says what passes instead.
- **Keep the project's own restrictions on everything else.** Preserve `relay` and `inherit` profiles exactly, and never widen what a project's instructions allow.
- **Connect only where asked.** Open SSH only for an alias the user passes, and WSL only for running distributions on Windows. Desktop host labels never start a connection.

## 6. Privacy

- **Backups are private.** They can hold instructions and model selections. Request 0600 for new backups, pending records, applied records, plugin notes and the settings file, set lock files to exactly 0600, and create missing state directories with exactly 0700 through `private_dir()`, whatever the umask; the umask or inherited permissions can further restrict backup and record files, existing directory permissions are unchanged, and Windows uses the folder's access controls. Refuse a symbolic link in the path, and never print their content.
- **New pending-switch records store only hashes,** under `~/.orchalyst`. Routine pending notices name no file; an error about a record that cannot be inspected names the file, never its content.
- **Diagnostics hold reasons, IDs and counts**, never raw daemon responses, instructions or command payloads.
- **No telemetry and no network code.** orchalyst reaches Orchestrator through `ao`, and another host only through `ssh` or `wsl.exe`.

## 7. Portability

- **Python 3.10 or newer.** The commands and `core.py` use the standard library only. In the installed program only `orchalyst/app/` loads the vendored libraries, after `launcher.load_vendor()`; the capture script and the UI tests also use them. `test_automation_no_ui_dependencies` pins that the commands do not load them.
- `pathlib` for paths, `encoding="utf-8"` for text files, argument lists for `subprocess`. Windows-only paths and commands sit behind `core.WIN`.
- `install.sh` is POSIX `sh` that hands over to `python3 -I -S`, `hooks/launch.sh` is POSIX `sh`, and `orchalyst.cmd` is plain `cmd`. Tools in `scripts/` run only on a maintainer's machine or in CI.

## 8. Types

- Pyright 1.1.414 in standard mode (`pyrightconfig.json`) must report zero errors on `orchalyst`, `scripts` and `tests`; only a run shows that it does.
- Fix types honestly: narrow optional values and type test doubles. A `# pyright: ignore[<rule>]` is a last resort, with the rule named and a reason on the same line. Never a bare `# type: ignore`, never a lower mode.

## 9. Tests

Tests use `unittest` in `tests/`.

- **Write the test first.** A fix comes with a test that failed before it.
- **Fake the host.** Use `Fixture` from `tests/test_policy.py`, patch `core.Host`, or run against the synthetic `ao` in `tests/fixtures/bin` through `tests/helpers.py`. No test may need a live daemon, a GitHub account or an SSH connection.
- **Isolate every run.** `tests/__init__.py` gives the run a temporary home and a scrubbed environment, and its audit hook stops any subprocess that a test has not allowed with `allow_program()`. Run discovery with `-t .` so it loads. Install tests use a throwaway home with an explicit environment, as `tests/test_release.py` does.
- **Test the failure paths:** stale previews, concurrent edits, ambiguous markers, busy chats, refused backups and damaged installers.
- **Run the hooks as Claude Code does:** through `hooks/launch.sh`, with their input on standard input.
- **Try the skill on an agent.** Tests cannot tell whether an agent follows `SKILL.md`. After a change, give it to a fresh agent with the synthetic `ao`, and read what it ran and asked.
- **Keep data synthetic:** project `p`, host `demo`, made-up model IDs.

## 10. Releases and dependencies

- **The archive is reproducible from a clean checkout.** Inputs are sorted and entries have fixed timestamps and modes. The builder checks the selected zipapp inputs for redirected paths, so a symbolic link or a path outside the repository stops the build; it reads the installer template and the Windows launcher separately. Inputs are selected by pattern (`*.py` directly in the package and app folders, and the files of each vendored module), so an untracked file that matches would be included. Besides the checksums, a repeat-build comparison in one environment and two license paths, `test_integrity` screens content only by checking that no member path contains `backups/` or `__pycache__`, so building from a clean checkout and reading the archive list stay separate release steps.
- **The installer replaces only its own link and payload.** It counts `~/.local/bin/orchalyst` as its own only when it is a symbolic link to exactly `~/.orchalyst/orchalyst.pyz`. It checks the payload's digest and the staged version before replacing anything, never edits shell profiles, and creates a missing `~/.orchalyst` under umask 077 and new PATH directories with at most 0755 minus the caller's umask, removing excess inherited mode bits while leaving stricter permissions and existing directories alone. It keeps its one function call on the last line, so a download cut off before that line, for example inside the function body, never makes the call.
- **Update a vendored library in one change:** the pin and digest in `scripts/vendor.py`, the vendored tree, `VENDORED.json`, metadata and licenses.

## 11. Writing

- **Docs and comments describe the code as it is now**, briefly. Version history belongs in [CHANGELOG.md](CHANGELOG.md).
- **US English** (color, behavior, initialize, canceled). Do not rename an identifier only to change its spelling.
- **Every tracked file is public.** No personal names beyond the author attribution, and no machine paths, real project IDs, hostnames, session data or backups.
- **Each doc has one reader.** The README serves people who use orchalyst; SECURITY.md serves everyone; ARCHITECTURE.md explains how it works; CONTRIBUTING.md, DEV.md and this guide serve contributors. Put a fact in the one doc whose reader needs it, and link to it from the others.
- **Keep docs laconic**, and keep command help, the README and the terminal preview in step with what users see.

<p><sub><a href="#top">Back to top</a></sub></p>
