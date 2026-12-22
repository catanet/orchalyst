<p>
  <a id="top"></a>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset=".github/assets/security-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset=".github/assets/security-light.svg">
    <img src=".github/assets/security-light.svg" alt="orchalyst security policy: the local host can read and write, while WSL and SSH hosts are read only" width="100%">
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

orchalyst reads Orchestrator project settings, instructions and session metadata, and with `--apply` it writes project settings and private backups on the host you run it on. The instructions it manages shape how future agents in a project work, and the approval modes it writes decide what those agents may do without asking. Its Claude Code plugin reads the commands of the sessions Orchestrator starts, and refuses those that would start a built-in review, or a session outside the settings. A flaw in any of these steps could expose private instructions, change a project without consent, or overwrite newer settings.

> [!WARNING]
> **Setup turns on Bypass permissions by default** for a project's coordinator and workers. Sessions that start afterward run commands and change files as your user, without their normal approval prompts. A mistake, or an instruction hidden in something the agent reads, can then act before you see it. To leave each project's approval modes as they are, run this before setup:
>
> ```sh
> orchalyst config --worker --approval keep --orchestrator --approval keep
> ```
>
> The command names each project that keeps an approval setting of its own. Run it again with `--project PROJECT` for those. `default` in place of `keep` returns each agent to its own permission settings. It replaces a mode such as `accept-edits`, and turns Bypass permissions off where a project already has it. The setup preview shows every approval change before anything is written.

## Reporting a vulnerability

Report it privately through GitHub's private vulnerability reporting: open the repository's **Security** tab and choose **Report a vulnerability**. Never report it in a public issue, pull request or discussion.

Say what an attacker controls (a project's instructions or files, a daemon response, a backup file, an SSH alias or host, a release asset) and what they gain (a write without `--apply`, a write on another host, a lost or overwritten setting, a leaked backup or instruction, a forced chat change). Include the smallest synthetic reproduction and the orchalyst, Orchestrator, Python and OS versions. Never include real instructions, backups, session data or hostnames; if a secret was exposed, rotate it first.

Only the latest release receives security fixes. A fix ships in a new release rather than as a patch to an earlier one, so check that the problem still occurs on the latest release before you report it, and [update](README.md#updating-and-uninstalling) to receive the fix.

## Threat model

### In scope

| Threat | What should hold |
| --- | --- |
| A check, an inventory or a preview changes a project or a chat. | They make only read calls. No project or chat changes without `--apply` or the app's confirmation, and `config` writes only orchalyst's own settings file. |
| A damaged or mistyped settings file loosens what setup writes. | Bad JSON, an unknown or repeated key, an unknown version or value, or an agent without a model is refused with a message that names the problem. The file is never read as the defaults, which turn on Bypass permissions. |
| A WSL or SSH connection is used to change a project on that host. | Those hosts accept only a fixed list of read calls, and setup runs only on the local host. |
| A crafted project ID or SSH alias injects command options. | CLI project arguments must pass `valid_project()`, and no command orchalyst suggests holds an ID that fails it. Inventory sends daemon-supplied project IDs in JSON rather than as arguments. SSH aliases must match the host pattern, commands take argument lists, and remote arguments are shell-quoted. |
| A write overwrites a newer edit or a setting orchalyst does not manage. | Before taking the backup, setup and restore reread the configuration and stop if its values changed. Immediately before submitting a changed configuration they compare both configuration and revision against the read used for that save, require and send `baseRevision` when the schema supports it, and refuse custom environment values and top-level keys the schema does not list. After a switch-first operation they use a new read, accepting only the old configuration or the exact expected agent and model sync; a chat-only operation can skip configuration submission. Without `baseRevision` support, an edit in the moment before the save could still be overwritten. If the save command fails, one readback reports the settings as written, unchanged, different from the request or unverifiable, and the save is never retried. |
| A restore applies the wrong backup or undoes newer edits. | Only a backup file that is not a symbolic link, sits directly in one of the two backup folders, passes a shape check that limits its saved values to the seven managed settings, and names the same project and project folder applies. Restore accepts those settings at the expected state or at their saved values, and recognizes an interrupted operation only when the same chat and the exact synced settings match the recorded transition. Matching the saved values leaves the settings alone, though with `--align-idle` the same chat can still be switched back. Neither the saved values nor the backup's record of applied settings is proven to be what setup wrote, so read the preview and restore only originals you trust. |
| A busy chat is switched in the middle of a turn. | Only an idle chat is switched, without forcing, and the result is read back. A switch is recorded before it is sent, and one orchalyst cannot confirm is reported as pending. While that record waits, a chat-touching apply returns 1 before saving, until the live selection differs from the original, `clear-pending` archives the record, or, on a daemon that reports turn IDs, both the recorded and current completed-turn IDs exist and differ. In our tests, the current Orchestrator daemon reports none. The recorded turn is read only after the switch is sent, so a turn completed before it cannot clear the record, and a turn stored by an earlier build never clears protection; elapsed time alone does not clear it. |
| An agent starts a session outside the project's settings. | In a Claude Code session with the plugin, a start it can read is refused unless it fits the settings last applied to that project, or an unused one-time exception from the last hour. Where settings are in force, one it cannot check is refused too. The README lists [what the plugin does not cover](README.md#what-the-plugin-does-not-cover). |
| An agent starts a built-in review, which can post on the PR. | Setup turns off both review triggers, and the managed instructions forbid it. In a Claude Code session with the plugin, one it can read is refused where settings are in force, and no exception covers it. |
| Text an agent handles is run, kept or leaked by a hook. | The hooks read commands and tool input as data. They never run or expand them, keep no copy and send nothing, and an unexpected error is reported by its type, not its content. |
| Two applies on the same project interleave. | Each apply holds a per-project lock in `~/.orchalyst` from its first read to its last write, shared by orchalyst processes that use that folder. A second apply is refused before changing anything (exit 3 from the CLI); any process ID it quotes is the lock file's last note, which can be stale. The operating system releases the lock when its process ends, so a crash leaves no stale lock and no lock expires by time. |
| Project or daemon text reaches the terminal as control sequences or markup. | The app and the commands' text output strip control characters, including line and paragraph separators, and the app prints values as plain text, never as markup. JSON output escapes them. |
| A damaged, truncated or foreign installer replaces the program. | The installer checks the embedded digest and the staged version. It defines one function and calls it on its last line, so a download cut off before that line, for example inside the function body, never makes the call. It replaces a command only when that command is a symbolic link to exactly its own payload. |

### Out of scope

- **A process or person already running as your user.** It can change project settings, backups and the installed program directly, including editing a backup that a later restore would apply.
- **Orchestrator, the model providers and your SSH configuration.** orchalyst trusts `ao`, the daemon behind it, and the hosts your SSH configuration names.
- **An agent that works around the plugin.** The plugin keeps a cooperative agent on your settings. It is not a sandbox: an agent that runs commands as your user can start a session from a script, record an exception itself, edit `~/.orchalyst` or turn the plugin off.
- **What agents do with the instructions.** The managed blocks and the plugin's skill are instructions, not enforcement. orchalyst cannot intercept a publishing command or enforce a worker count, and only the plugin can stop an agent from choosing another model or starting a built-in review. A missing GitHub review ID does not prove that nothing was posted, and integrations such as CodeRabbit are not checked.
- **A profile the detector misses.** Profile detection is a heuristic; check the profile in each preview.
- **Bugs that need you to run a command with hostile arguments yourself.**

## Backups and privacy

- **Backups are private data.** New backups in `~/.orchalyst/backups`, and earlier ones in `~/.orch-policy/backups`, can hold coordinator and worker instructions, model selections and other project text. orchalyst requests 0600 for new backups and pending records, creates a missing state or backup directory with exactly 0700 on POSIX, and refuses to write a backup through a symbolic link. The umask or inherited permissions can further restrict backup and record files, existing directory permissions are unchanged, and Windows uses the folder's access controls. Check who owns and can read the folder, keep backups out of source control, and restore only originals you trust.
- **Pending-switch records.** A chat switch orchalyst has sent but not yet seen take effect is recorded in a private file in `~/.orchalyst`; new records store only hashes. After confirming that no switch is pending, use `orchalyst clear-pending PROJECT --apply` to archive a stale record. This CLI-only command moves the record to a timestamped archive beside it rather than deleting it. It can archive an unreadable or invalid regular file without comparing its contents, and refuses symlinks and nonregular paths.
- **Settings and applied records.** `~/.orchalyst/config.json` holds the settings you changed, by project ID, and one `applied-` record per project holds the settings last applied there and the project's profile. Both hold agents, models, efforts and approval modes, never instructions. orchalyst requests 0600 for them and refuses a symbolic link in their path.
- **Plugin notes.** The plugin keeps small records in `~/.orchalyst`: what each conversation was told, the answers Later and Don't manage this project, and one-time exceptions, each with its purpose in a few words of the coordinator. Apart from that they hold project and session IDs, agents, models, efforts and approval modes, never commands or messages. orchalyst requests 0600 for them. It removes an exception once it was used or has expired, and the rest after 30 days, except the answer not to manage a project, which stays until you set that project up.
- **What the plugin reads.** In a session that Orchestrator started, the input of each shell command and of the Orchestrator tools that can start a session, an automation or a review; for a start, also that project's settings and the session it acts on; on a coordinator's turn, the project, its instruction files, its sessions and the model catalog; and on the first turn of any other chat, only the project's sessions, to learn its role. Claude Code passes it each prompt as well, which it ignores.
- **What a check reads.** orchalyst's own settings file and applied records, project configuration, session metadata, the model catalog, native review entries and their latest runs for active workers with a PR attached, and the project's instruction files. It does not read pending-switch records, so a clean check does not show whether a switch is pending. Asking for the catalog can lead the daemon to refresh it. Checks do not enroll projects, message agents or post reviews.
- **What setup changes.** The project's settings on the host that owns it, including the approval mode of its coordinator and workers and instructions that affect how future agents work. Read the preview before applying. Switching a chat's model or refreshing a session can change a running session's future turns.
- **SSH.** `--ssh` uses your existing SSH configuration with batch mode, strict host key checking, `UpdateHostKeys=no`, `ClearAllForwardings=yes` and `ForwardAgent=no`. It clears configured port forwards and disables agent forwarding; other SSH settings, including X11 forwarding, still come from your configuration. Check the alias and host before you connect.

## Release integrity

Each release carries `install.sh`, `orchalyst.pyz` and `orchalyst.cmd`, each with a SHA-256 file. Comparing them detects corruption, but an installer and a checksum from the same source cannot prove who published them; verify the release origin separately. Read the installer before running it if you want to see what it writes.

The release workflow publishes only when dispatched from the default branch, and builds the dispatch SHA. It requires the newest `ci.yml` push run on that SHA to be successful, checks the draft, tag and CI before and after uploading, and resolves the tag again after publishing; a mismatch then fails the run but does not undo the release. Those checks and the publication are separate API calls, so a tag or CI change in between remains possible.

The installer refuses an existing `~/.local/bin/orchalyst` that is not a symbolic link to exactly `~/.orchalyst/orchalyst.pyz`, a redirected install folder or payload, and a payload that exists without that link. It checks the embedded program's digest and version before it installs, and replaces only that payload. It does not configure SSH, start agents, call GitHub or edit shell profiles.

## Hardening in place

The [safety guarantees](ARCHITECTURE.md#safety-guarantees) list every protection, and the [coding guidelines](CODING_GUIDELINES.md#1-know-which-inputs-you-cannot-trust) say how each is kept. A report showing one failing is in scope. The commands and the policy engine use only the standard library; the terminal app's vendored libraries are pinned by SHA-256 digest.

<p><sub><a href="#top">Back to top</a></sub></p>
