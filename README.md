<p>
  <a id="readme-top"></a>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset=".github/assets/hero-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset=".github/assets/hero-light.svg">
    <img src=".github/assets/hero-light.svg" alt="orchalyst: an open diamond around a red center. A terminal tool for Orchestrator projects: new models ship, saved defaults stay behind, and orchalyst finds the drift and previews the fix" width="100%">
  </picture>
</p>

<p>
  <a href="./README.md"><img src="https://img.shields.io/badge/orchalyst-v1.1.0%20%C2%B7%20Orchestrator%20policy%20%C2%B7%20Python%203.10%2B%20%C2%B7%20Terminal%20app%20%C2%B7%20MIT-C1121F?style=for-the-badge&labelColor=0B0B0B" alt="orchalyst v1.1.0 · Orchestrator policy · Python 3.10+ · Terminal app · MIT"></a>
</p>

<p>
  <img src="https://img.shields.io/badge/Python-%230B0B0B.svg?style=for-the-badge&logo=python&logoColor=C1121F" height="22" alt="Python"/>
  <img src="https://img.shields.io/badge/Linux-%230B0B0B.svg?style=for-the-badge&logo=linux&logoColor=C1121F" height="22" alt="Linux"/>
  <img src="https://img.shields.io/badge/Windows-%230B0B0B.svg?style=for-the-badge" height="22" alt="Windows"/>
  <img src="https://img.shields.io/badge/GitHub-%230B0B0B.svg?style=for-the-badge&logo=github&logoColor=C1121F" height="22" alt="GitHub"/>
</p>

<p>
  <a href="#see-it-run"><b>Demo</b></a> ·
  <a href="#why-orchalyst"><b>Why</b></a> ·
  <a href="#how-it-works"><b>How it works</b></a> ·
  <a href="#install"><b>Install</b></a> ·
  <a href="#first-steps"><b>First steps</b></a> ·
  <a href="#settings"><b>Settings</b></a> ·
  <a href="#model-routing"><b>Routing</b></a> ·
  <a href="#claude-code-plugin"><b>Plugin</b></a> ·
  <a href="#private-reviews"><b>Reviews</b></a> ·
  <a href="#several-hosts"><b>Hosts</b></a> ·
  <a href="#commands"><b>Commands</b></a> ·
  <a href="#updating-and-uninstalling"><b>Updating</b></a> ·
  <a href="#safety"><b>Safety</b></a> ·
  <a href="#documentation"><b>Docs</b></a>
</p>

orchalyst checks how your Orchestrator projects route models and deliver PR reviews. It compares each project's saved coordinator, worker and reviewer defaults with your [settings](#settings) and the newest models the owning host offers, compares the running coordinator chat with them, flags workers that could publish a native review, and previews one managed policy before anything is written. Run `orchalyst` for a keyboard-driven terminal app; every check also runs as a command, with JSON output. The [Claude Code plugin](#claude-code-plugin) refuses built-in reviews and any worker that does not fit the settings, and has the coordinator ask you when they change.

> [!IMPORTANT]
> Installing orchalyst changes no project. Enrolling a project is a separate step, taken on the host that owns it: `setup` and `restore` only preview until you add `--apply` or confirm in the app. By default, setup turns on **Bypass permissions** for the project's coordinator and workers: see [Settings](#settings) for what that means and how to change it.

## See it run

<p>
  <img src=".github/assets/terminal.svg" alt="The orchalyst home screen in a terminal: the header reads orchalyst v1.1.0 on a demo host, and the menu lists Projects, Model routing, PR reviews, Set up or update, Restore a backup, Help and Quit above the key hints" width="100%">
</p>

The home screen, drawn by the app's own rendering code through `scripts/capture_app.py` with a synthetic host name. Home and Help need no daemon; **Projects**, **Model routing** and **PR reviews** read the host each time you open them, and Ctrl+R reloads them in place.

## Why orchalyst

| Where projects drift | What orchalyst does |
| --- | --- |
| **Defaults fall behind new models.** | `check` resolves the newest version of each role's model on the owning host and flags saved role defaults that differ. Setup saves the new ones. |
| **Projects need different models.** | `config` sets each role's agent, model, effort and approval mode, for every project or for one. |
| **The running chat is not what was saved.** | `check` compares the live coordinator chat with its configured agent, model and effort. Setup's `--align-idle` switches it only while it is idle. |
| **Workers drift from their tier.** | `check --worker` compares a running worker with the configured worker and the models and efforts its declared tier allows, or with the saved worker default in an `inherit` project. |
| **Coordinators pick another model anyway.** | The [Claude Code plugin](#claude-code-plugin) refuses a start that does not fit the project's settings, and names the values to use. |
| **A native review can post on the PR.** | Setup turns off both built-in review triggers and asks for private verdicts instead. The [plugin](#claude-code-plugin) refuses a built-in review that a chat starts, and `check` flags a live native run for a running worker with an open PR. |
| **Projects live on several hosts.** | `inventory` covers this host and, on Windows, running WSL distributions. `--ssh` adds a host you name, read-only. |
| **A change needs a way back.** | Setup and restore take a backup before changing settings or switching a chat. Restore returns the seven managed settings to their saved values while they are still in a state it recognizes. |

## How it works

```mermaid
flowchart LR
  subgraph read [Read]
    direction TB
    ao["ao on the<br/>owning host"] --> state[("Settings, sessions,<br/>model catalog")]
  end
  subgraph compare [Compare]
    direction TB
    profile["Detect the<br/>project profile"] --> latest["Resolve your settings<br/>to exact models"] --> flags[Report flags]
  end
  subgraph apply [Setup and restore]
    direction TB
    preview["Preview,<br/>the default"] --> backup[("Private backup,<br/>with --apply")] --> save["Save and<br/>read back"]
  end
  read --> compare --> apply

  classDef step fill:#0B0B0B,stroke:#C1121F,stroke-width:2px,color:#F5F5F5
  classDef data fill:#C1121F,stroke:#C1121F,stroke-width:2px,color:#FFFFFF
  class ao,profile,latest,flags,preview,save step
  class state,backup data
  style read fill:none,stroke:#C1121F,stroke-width:1.5px,stroke-dasharray:4 3,color:#C1121F
  style compare fill:none,stroke:#C1121F,stroke-width:1.5px,stroke-dasharray:4 3,color:#C1121F
  style apply fill:none,stroke:#C1121F,stroke-width:1.5px,stroke-dasharray:4 3,color:#C1121F
  linkStyle default stroke:#C1121F,stroke-width:2px
```

1. **Read.** orchalyst calls Orchestrator's CLI (`ao`) on the host that owns the project: its settings, its live sessions, the Codex and Claude Code model catalogs, and native review runs.
2. **Compare.** It detects the project's profile from its instructions, resolves your [settings](#settings) to exact models, the newest of each family unless you pinned one, and compares saved defaults, the live coordinator chat, worker review flags and the managed instruction blocks with them. `check` and `inventory` stop here and report.
3. **Preview.** `setup` computes the proposed configuration and prints a summary: changed role selections, approval modes and reviewer, which instruction fields it would update (not their text), changed review triggers, and the chat it would align. Without `--apply`, nothing is written.
4. **Apply.** With `--apply`, it recomputes everything from a fresh read, rereads the configuration before taking the backup and stops if its values changed, then writes the backup. It saves and verifies the settings, then switches an idle coordinator chat if you asked. When the switch could overwrite the new default, it switches first and saves once the switch is visible. A switch orchalyst cannot confirm, such as one whose command timed out, stays pending.

**Profiles.** A project's own instructions can narrow the policy. When they require inherited worker settings, the `inherit` profile keeps that restriction; when they make the coordinator a relay, the `relay` profile leaves routing to the parent coordinator. Everything else is `adaptive`. Setup prints the profile it detected; check it in the preview.

[ARCHITECTURE.md](ARCHITECTURE.md) follows each step in detail.

## Install

orchalyst is built for Linux, WSL and Windows. CI runs on Ubuntu and on Windows with Python 3.10 and 3.15. Selected tests also passed locally on WSL 2 with Python 3.12.3, and tests simulate WSL discovery and SSH arguments. CI has no dedicated WSL, live SSH or macOS job. It needs Python 3.10 or newer, and Orchestrator's CLI (`ao`) available to the user who runs it. orchalyst looks for `ao` in `~/.local/bin`, then on Windows in Orchestrator's install folder, then in the absolute folders on `PATH`, skipping any folder that resolves to the current one. On Windows it finds `ssh.exe` and `wsl.exe` on `PATH` the same way.

**From a terminal.** On Linux or WSL, including a server you reach over SSH, sign in as the user who runs Orchestrator. The installer checks Python, puts the program in `~/.orchalyst` and links `~/.local/bin/orchalyst`:

```sh
curl -fsSL https://github.com/catanet/orchalyst/releases/latest/download/install.sh | sh
```

It needs a POSIX shell and a writable home folder, and no sudo, Git checkout or pip install. It creates a missing `~/.orchalyst` under umask 077. New `~/.local` and `~/.local/bin` folders get at most 0755 minus your umask; it removes excess inherited mode bits and leaves stricter permissions and existing folders alone. If a missing PATH folder would lack owner write or search permission under your umask, it stops before creating any folder and suggests `umask 022`. It leaves project settings, backups and shell profiles alone. If your shell cannot find the command afterward, run `export PATH="$HOME/.local/bin:$PATH"`.

To read it first, download `install.sh` and `install.sh.sha256` from the [latest release](https://github.com/catanet/orchalyst/releases/latest), check it with `sha256sum -c install.sh.sha256`, then run `sh install.sh`. For a specific version, replace `latest/download` with `download/v1.0.0` in the URL. To try an unreleased checkout, build the installer yourself as [DEV.md](DEV.md#test-a-release-locally) describes.

**On Windows.** There is no installer. Download `orchalyst.cmd` and `orchalyst.pyz` from the same release into `%USERPROFILE%\.local\bin` and add that folder to `PATH`; the managed instructions fall back to that location when `PATH` is incomplete. The launcher uses `orchalyst.pyz` from its own folder, or else `%USERPROFILE%\.orchalyst\orchalyst.pyz`. It visits the absolute folders on `PATH` in order and, in each, tries `py -3`, then `python3.15` down to `python3.10`, `python` and `python3`, and runs the first that reports Python 3.10 or newer. A quoted entry is one folder even when it contains a semicolon; if `PATH` has an unmatched quote, every semicolon separates entries. Extended-length (`\\?\`) and device (`\\.\`) entries are skipped. This skips Microsoft Store aliases, older versions and empty files; if none qualifies, it prints where to get Python. `cmd` cannot time out these checks, so a program with one of those names that never exits stalls the launcher. `python orchalyst.pyz` works too.

> [!TIP]
> The installer changes no project. To enroll one, follow [First steps](#first-steps) on the host that owns it.

### Upgrading from orch-policy

Install orchalyst on the host that owns the projects. The installer leaves the earlier `orch-policy` command and its backups in place, and `check` reports each project that still carries the earlier block. Preview `orchalyst setup PROJECT` for each one: applying it replaces the earlier managed block in place, so the instructions call `orchalyst` from then on. Keep the earlier command until no project or running conversation uses it.

New backups go to `~/.orchalyst/backups`. Backups in `~/.orch-policy/backups` stay where they are, and restore reads them there. One restores only if its record has the format orchalyst expects and the project still matches it, and restoring it can bring back instructions that call the earlier command. As with any backup, restore only originals you trust.

## First steps

1. **Check a project.** With Orchestrator running on the host that owns the project, run `orchalyst` and open **Projects**, or run `orchalyst check PROJECT`. Nothing is written.
2. **Preview setup.** Choose **Set up or update**, pick the project and read the preview. It is a summary: the profile it detected, changed role selections, approval modes and reviewer, which instruction fields it would update (not their text), changed review triggers and the chat it would switch. `orchalyst setup PROJECT` prints the same summary. Setup applies your [settings](#settings), which turn on Bypass permissions unless you change them first.
3. **Apply it.** Review the preview notes before continuing. Confirmation skips notes before the operation heading and keeps the later ones, such as those on a pending switch or Bypass permissions. It starts on **Cancel** and repeats the change summary; **Apply setup** unlocks once every wrapped line on that screen has been visible, and a resize restarts the review. The app refuses if the plan changed since the preview. From a shell, `--apply` recomputes from a fresh read and writes in the same run, without a confirmation step, so preview again if anything may have changed. orchalyst takes a backup, and prints its path, before changing settings or switching a chat. If the plan changes neither the project nor its chat, orchalyst skips the backup but can still save the settings options you gave, write its record of the applied settings or remove a resolved switch record. If it includes a change, a later deferral can leave a backup even when nothing changes.
4. **Check the result.** The app displays **Saved** for an engine result of `0` and **Incomplete** for `1`. Quitting the app returns `0`. From a shell, `setup` exits `1` when the chat switch is pending or was deferred; read the output to see whether the settings were saved. For a pending switch, see [A pending chat switch](#a-pending-chat-switch). If an apply fails after writing its backup, the app's error screen shows that backup's path; otherwise it points to **Restore a backup** and `~/.orchalyst/backups`. Orchestrator applies project settings when a session starts, so conversations that were already running may need an idle refresh to pick up the new instructions. Repeat for each project, on its own host.

### The terminal app

Move with ↑ and ↓, or j and k. PgUp and PgDn move the selection by a page in lists, and scroll the text on detail, preview and confirmation screens. Enter opens the selection; when the selection has scrolled out of view, the first Enter brings it back. Esc or Backspace goes back, and Esc also dismisses a read that is still loading, discarding its result. Ctrl+R reloads the current list, **Model routing** or a preview; a project's detail shows the list's last read, so go back and press Ctrl+R there. q, Q, Ctrl+C or Ctrl+D quits, except while a change is being saved. Below 13 columns or 5 rows the app shows a single clipped line with the current operation or a request to enlarge the terminal. Set `NO_COLOR=1` for monochrome.

- **Projects.** Every project on this host, and on Windows in running WSL distributions, with its saved defaults, active coordinator and flags. A project on this host also shows its settings, and which values come from the project or from your defaults. The app shows settings; `orchalyst config` changes them.
- **Model routing.** Your settings for all projects: the three roles, how workers are chosen, and the models and efforts each tier allows. A project's own settings are on its page.
- **PR reviews.** The latest native review run per PR, for running workers with a PR attached, and whether it recorded a GitHub review ID.
- **Set up or update** and **Restore a backup.** A preview, an optional idle chat alignment, then a confirmation. Review the preview notes before continuing. Confirmation starts on **Cancel** and repeats the change summary. **Apply** unlocks once every wrapped line on that screen has been visible, and a resize restarts the review. The summary omits instruction text and any nested role setting other than model, effort and approval mode, so a restore that changes only such a setting lists no change; use only a backup you trust. A role's change to Bypass permissions is marked `WARNING:`, and so is a review trigger that a restore would turn back on.

### Restore a backup

Setup prints the path of each backup it writes. `orchalyst restore PROJECT BACKUP` previews the return to that backup, and `--apply` writes it. In the app, **Restore a backup** lists the project's matching regular JSON files from both folders in reverse filename order, normally newest first for standard names, skipping symbolic links. It displays the local date from the name or, if needed, the file's modification time, and the filename appears in the entry hint; the preview names the backup's date. Use the path your setup printed.

Before it restores, orchalyst checks that the file is not a symbolic link, sits directly in `~/.orchalyst/backups` or `~/.orch-policy/backups`, and is a complete backup record whose saved values cover only the seven managed settings (both instruction texts, both role settings, the reviewer and both review triggers). The record must name the same project and the same project folder. Restore accepts the managed fields at the expected state (the one that setup left) or at their saved values. It can also recognize an interrupted operation when the same chat and the exact synced settings match the recorded transition. Matching the saved values leaves the settings alone. Any other change to those seven settings stops it. It puts back the backup's saved values and keeps every other setting from the latest read. It also puts back orchalyst's own record of the settings last applied there, and the preview lists what changes in it. A backup from version 1.0 or `orch-policy`, or of a project that listed several reviewers, does not cover the reviewer, so restoring it leaves the reviewer alone. Restore reads neither the project's instruction files nor the model catalog.

- **Undo several setups in reverse order.** Each backup matches only the state its own setup produced, so restore the backups your setups printed, the latest setup's first, and preview each. Do not choose by date alone: a restore writes a backup of its own, so the newest file in the list can belong to that restore, and restoring it would redo the change you just undid.
- **Later edits block it.** Changing a role's permissions, or the instruction text around a managed block, after setup changes those settings, so restore refuses; review the differences by hand. Unrelated settings changed since are kept.
- **Your settings file stays as it is.** Restore changes the project, not `~/.orchalyst/config.json`, so `check` can flag the restored project against settings you have not changed back. `orchalyst config --project PROJECT --reset` drops every setting saved for that project.
- **Restore only original backups you trust.** orchalyst checks the record's shape and value types, not that its saved values are the ones setup wrote, so an edited file could propose other values for those seven settings and for the record of what was applied. The same holds for earlier `orch-policy` backups, which restore only when their record is complete. Read the preview before applying.
- **The chat comes back only if it is the same chat.** With `--align-idle`, the same chat can still be switched back if it shows the recorded target, even when the settings already match the saved values. One already back at its earlier selection is left alone, and the same chat in any other selection stops the restore. A different or missing chat, or a backup without a planned switch, gives restore no chat to switch back. If the switch back is pending, see [A pending chat switch](#a-pending-chat-switch).
- **After an apply stops partway,** read its output and check the project first. Restoring that apply's backup accepts the state it intended or the saved values, and recognizes an interrupted switch only while the same chat and the exact synced settings match the recorded transition. If that chat is gone, a model-only difference can still stop the restore.

## Settings

`orchalyst config` sets each role's agent, model, effort and approval mode, for every project or for one. Setup writes these defaults unless you change them:

| Role | Agent | Model | Effort | Approval |
| --- | --- | --- | --- | --- |
| Coordinator (`--orchestrator`) | Claude Code | Newest Opus | xHigh | Bypass permissions |
| Worker (`--worker`) | Codex | Newest Astra | Max | Bypass permissions |
| Reviewer (`--reviewer`) | Claude Code | Newest Opus | Max | Left alone (`keep`) |

> [!WARNING]
> **Setup turns on Bypass permissions by default.** Coordinator and worker sessions that start afterward run commands and change files as your user, without their normal approval prompts. To leave each project's approval modes as they are, run this before setup:
>
> ```sh
> orchalyst config --worker --approval keep --orchestrator --approval keep
> ```
>
> The command names each project that keeps an approval setting of its own. Run it again with `--project PROJECT` for those. `default` in place of `keep` returns each agent to its own permission settings. It replaces a mode such as `accept-edits`, and turns Bypass permissions off where a project already has it.

```sh
orchalyst config                                      # show every value and which ones you set
orchalyst config --project PROJECT                    # the same, for one project
orchalyst config --worker --effort high               # change one field for every project
orchalyst config --project PROJECT --only opus        # every worker in this project runs Opus
orchalyst config --prefer astra                       # pick by task, within Astra, Sol and Terra
orchalyst config --by-task                            # back to picking by task, with no preference
orchalyst config --project PROJECT --worker --reset   # drop this project's worker settings
orchalyst setup PROJECT --only opus                   # preview the change; --apply saves and applies it
```

- **Order.** A project's own setting wins, then your default for every project, then the built-in one. Yours are in `~/.orchalyst/config.json`, which holds only the values you set, even one that equals the built-in default.
- **Saving.** `config` saves at once and changes no project. It prints each change as `old -> new`, then names the projects that keep a value of their own and the enrolled ones that no longer match, each with the command to run; with `--json` it prints only the new settings. `setup` takes the same options and saves them, for its project only, with `--apply`. Its preview saves none of them and ends with the command that does. If another command changes the settings at the same moment, yours saves nothing and says to run it again.
- **Fields.** Name a role, then its `--agent` (`claude-code` or `codex`), `--model`, `--effort` (`none`, `minimal`, `low`, `medium`, `high`, `xhigh` or `max`) or `--approval`; one command can set several roles, and a field after `--only`, `--prefer` or `--by-task` needs its role named again. A field you leave out keeps its value, except that a new agent brings its main family, Opus or Astra, and a new model brings its agent. `--reset` after a role drops what you set for it, and after `--worker` also `--only` or `--prefer`; without a role it drops everything. With `--project` only that project's own settings go, and without it only your defaults for every project.
- **Models.** A family (`opus`, `sonnet`, `haiku`, `astra`, `sol` or `terra`) follows its newest version. An exact ID, such as `claude-opus-X-Y`, pins that version, which then stands for its family across the project. An ID outside these families needs its `--agent` too.
- **Approval.** `default`, `accept-edits`, `auto` and `bypass-permissions` (or `bypass`) are Orchestrator's own modes. `keep` leaves the project's mode alone. A role without a mode of its own takes the project-wide one, and a worker with neither takes its coordinator's, so set `keep` for both to leave both modes as they are. The reviewer's mode is saved only in the project's reviewer setting, for a native review you start yourself; a private review worker uses the worker's mode.
- **Instruction files.** Outside a relay project, the managed instructions say that these settings win over `CLAUDE.md`, `AGENTS.md` and other project files on agent, model, effort and approval. Those files still rule on everything else.

## Model routing

By default, the coordinator picks each worker by task:

| Work | Model family | Effort |
| --- | --- | --- |
| Complex work (`complex`) | Astra or Opus | High, xHigh or Max |
| Straightforward work (`standard`) | Sol or Sonnet | Low, Medium or High |
| Mechanical work (`mechanical`) | Terra or Haiku | The lowest effort the model supports, up to Medium |
| Unclassified work | The configured worker | Its configured effort |
| Specialist (`specialist`) | Fable or another model the user names | Only on an explicit user request |

`--prefer opus` keeps the tiers to Opus, Sonnet and Haiku, and `--prefer astra` to Astra, Sol and Terra. Either also makes that family the configured worker, unless the same command names another. `--only MODEL` sets the configured worker and uses it for every task, while private reviews keep the reviewer setting; a different `--worker --model` beside it is refused. `--by-task` goes back to picking by task, and drops the worker agent and model only if `--only` or `--prefer` was set at the same level, for every project or for this one. The configured worker passes a check at any tier, even at an effort outside it.

Astra, Sol and Terra run in Codex; Opus, Sonnet and Haiku in Claude Code. orchalyst resolves the newest version of each family from the owning host's catalog, never a hardcoded release, unless you pinned one. It skips models marked disabled or hidden, and model IDs with a suffix such as `[1m]` or `[thinking]`. A family missing from the catalog is flagged when your settings can use it, and noted otherwise. Adaptive instructions that pick by task without a preference allow the other verified family in the same tier; otherwise, or with no verified choice, they say to pause and ask. Setup itself needs the configured model and effort of every role it writes. If the catalog does not offer one, setup names the role and changes nothing, rather than fall back to another model. New releases change what the catalog offers: rerun setup to update the saved defaults.

The `opus` alias counts as the newest Opus when the catalog lists it, neither disabled nor hidden, with a label that names that version, and only for the coordinator's saved default and its live chat, while Opus is not pinned. Worker tiers compare exact versioned IDs, so an adaptive worker must use the versioned ID that `check` prints, not the alias. The live coordinator must match its configured agent, model and effort exactly. In an `inherit` project, non-specialist worker checks compare the saved worker default, as `--tier default` does in any profile; the project's own defaults are checked separately. A `specialist` check compares only the explicitly requested model ID, in any profile. Whether the user really asked for that model is for you to verify.

Outside a relay project, the coordinator instructions ask it to split substantial work by deliverable, launch independent workers concurrently without a fixed count, and explain a single-worker choice. In the adaptive profile, they also ask it to verify each new worker with `orchalyst check PROJECT --worker ID --tier TIER`. A relay leaves checks and delegation to its parent.

## Claude Code plugin

The managed instructions ask a coordinator to keep to your [settings](#settings). The plugin holds it to them, in the Claude Code sessions that Orchestrator starts:

- **Starts are checked.** A session that a chat starts, switches or forks has to fit its project's settings in agent, model, effort and approval mode. Otherwise the command is refused, with the values to use instead. A stricter approval mode is fine, a looser one is not. A start on another agent than the saved default has to name its model and effort too. An automation has to name all three, since its runs do not take the project's model and effort. One command cannot both change the settings and start a session.
- **Built-in reviews are refused.** Orchestrator's built-in reviewer can post on the PR, so a chat cannot start it for a project with settings in force. You still can, in the app. The refusal names the worker to start for a [private review](#private-reviews) instead.
- **Coordinators know the settings.** A coordinator is told them when a chat begins, after they change and after its conversation is compacted. It also hears about each running worker that does not fit them, such as one started in the app.
- **You decide.** The coordinator asks you, once, when the project was never set up, when its settings changed or a newer model came out, and when its own chat runs other values:

```text
demo: use these settings?
Orchestrator: Claude Code, Opus X.Y, Extra High, Bypass permissions.
Workers: only Opus X.Y, Max, Bypass permissions.
Reviewer: Claude Code, Opus X.Y, Max.
A newer Opus is out. Yes moves new workers, reviews and this chat to it.
```

Pick an answer or type your own. You can also say "only Astra here" at any time. The coordinator previews the change, applies exactly that and, if needed, switches its own chat from the next turn. In a relay project, it passes the question on to its parent.

The settings in force are those the last setup applied. A changed setting or a newer model counts only once you agree, and work goes on until then. A project that was never set up with orchalyst 1.1 is asked about, never refused.

**Install it** in Claude Code, on the host that has the `orchalyst` command, version 1.1 or newer:

```text
/plugin marketplace add catanet/orchalyst
/plugin install orchalyst@orchalyst
```

Each Claude account has its own list of plugins, so repeat this in every account your projects use. From a shell, `CLAUDE_CONFIG_DIR` names the account's folder; Orchestrator keeps the accounts it manages under `~/.ao/agent-accounts/claude/`:

```sh
CLAUDE_CONFIG_DIR=FOLDER claude plugin marketplace add catanet/orchalyst
CLAUDE_CONFIG_DIR=FOLDER claude plugin install orchalyst@orchalyst
```

New chats load it. Restart a running one.

**One start with another model.** Ask for it in the chat. The coordinator confirms the agent, model and effort with you and records the exception with `orchalyst allow`. It covers one start within the hour, and is used up even if that start fails. It never covers a looser approval mode, a built-in review or a start that can repeat, such as an automation or one in a loop. The coordinator is told about every exception, so one you did not ask for shows up.

**If it gets in the way.** Where settings are in force, a start that cannot be checked is refused with the reason, for example when Orchestrator does not answer. A turn is never refused. To turn the plugin off, run `claude plugin disable orchalyst@orchalyst` in that account, then restart the chat or start a new one. `ao session exit-agent ID`, then `ao session resume-agent ID`, restarts a chat and keeps its conversation. Without the `orchalyst` command, the plugin says so once per chat and does nothing else.

### What the plugin does not cover

It keeps a cooperative coordinator on your settings. It is not a sandbox, and it does not cover:

- **Claude Code's own subagents,** which run inside a chat, and chats in Codex or another agent.
- **The right tier.** When workers are picked by task, it can tell that a model fits no tier, not that the task got the wrong one.
- **Hidden starts,** made by a script file or another program, over SSH, by another `ao` command such as `ao setup --start`, or through a variable, an alias or a function from outside the command. Like a worker started in the app or by an automation, one is reported on the next turn of its project's coordinator. A built-in review is not, but `check` flags it while it runs.
- **Hidden targets.** From a chat of a project without settings in force, a start with its project or session in a variable is not checked, even if it goes to a project that has them.
- **Other hosts.** A command with `--host` is not checked, even if it names this host, since each host has its own settings.
- **Standalone workers and chats without a project.** A worker started with `--standalone` belongs to no project, so no settings apply to it. In a chat that belongs to none, nothing is checked, not even a start in a project with settings in force.
- **The approval mode of a running session,** which Orchestrator does not report, so a fork is not checked for it.
- **A check that crashes or hangs.** If the `orchalyst` command itself crashes, or has not answered within 60 seconds, the start goes through. The coordinator's next turn names a worker that does not fit.
- **Windows.** The hooks are built for Linux and WSL, and untested on Windows. Without Git Bash they cannot run there, so nothing is checked and nothing is blocked.

## Private reviews

Orchestrator's built-in reviewer can post on the PR. Setup turns off both native review triggers in the project settings (`autoReview` and `workersRequestReview`, which Orchestrator's project settings label **Auto review PRs** and **Workers request a built-in review**). Outside a relay project, the managed instructions ask the coordinator to give a review to an independent worker for read-only inspection; a relay coordinator launches no review and passes private verdicts on through its parent. Every worker's instructions ask it to report the reviewed head, the verdict, the findings and the limits privately to its coordinator.

In an `adaptive` project, the instructions ask for your reviewer [setting](#settings) and a worker name that starts with `Review:`, and a worker check passes that pair at any tier except `--tier default`, which compares the saved worker default. In an `inherit` project, the saved worker default is the only worker allowed, for reviews too. Setup also saves the reviewer setting in the project, for a native review you start yourself in the app. Orchestrator runs only the first reviewer a project lists, so `check` flags a longer list and setup leaves it alone.

`check` reads native reviews only for running workers with a PR attached, and by default skips a worker whose PRs are all merged or closed. For each included worker and PR, orchalyst flags a queued, pending, launching, running or canceling status on either the review entry or its latest run. With `--reviews` it also shows nonpending latest runs, such as a completed or failed one; an earlier run behind a pending one is not shown, and the same PR can appear under more than one worker. `inventory` reads reviews only with `--reviews`, and a worker check (`--worker`) never does, so run `check PROJECT --reviews` on its own.

orchalyst reads these runs; it does not cancel them. Workers that were already running keep their own instructions and auto-review setting, and `check` flags each one whose setting is on or unknown. A missing GitHub review ID does not prove that nothing was posted. CodeRabbit and other integrations run independently, and orchalyst does not check them.

> [!WARNING]
> These are operating instructions and configuration checks. orchalyst cannot intercept a publishing command or enforce a worker count, and only its [plugin](#claude-code-plugin) can stop an agent from choosing a different model or starting a built-in review. It reports what it can read.

## Several hosts

A project ID only has meaning on the host whose Orchestrator owns it, so orchalyst always works through that host's `ao`.

- **This host.** `check`, `setup` and `restore` act on the host you run them on. Run them on the server or WSL distribution that owns the project.
- **Settings stay on their host.** `~/.orchalyst/config.json` covers only the projects of the host it is on. A project read over WSL or SSH is compared with the built-in defaults, and what its own settings can explain is a note, not a flag. Changed review or relay rules and native review triggers are flagged there too.
- **WSL from Windows.** On Windows, `inventory` and **Projects** also read each running WSL distribution through `wsl.exe`, with `~/.local/bin/ao` inside it. Docker Desktop's distributions are skipped.
- **SSH.** `inventory --ssh LABEL=ALIAS` reads the host behind an alias from your SSH configuration, and `--ssh ALIAS` uses the alias as its own label. SSH uses batch mode, strict host key checking, `UpdateHostKeys=no`, `ClearAllForwardings=yes` and `ForwardAgent=no`. It clears configured port forwards and disables agent forwarding; other SSH settings, including X11 forwarding, still come from your configuration. It needs a login that works without a prompt, a host key you already trust, a POSIX shell on the server, and `ao` at `~/.local/bin/ao` there. A blank label or an explicitly empty alias is a usage error, an alias outside the host pattern fails that host visit, and `--ssh` and `--local` cannot be combined.
- **Desktop hosts.** Hosts the Orchestrator desktop app knows, other than those you read with `--ssh` or that share a running WSL distribution's name, are listed as not inspected. orchalyst never connects to them on its own.

Inventory reads project IDs from the daemon and sends them as JSON. It can keep a host with a project warning, or continue to other hosts after a handled host failure; with no readable host it exits `3`, and other errors the CLI handles also exit `3`. WSL and SSH connections accept only reads; any other request is refused in code. To enroll a project on another host, install orchalyst there and run setup on that host.

## Commands

From a shell, run `orchalyst <command>`. With no arguments, orchalyst opens the app when stdin and stdout are terminals, `TERM` is not `dumb` and `CI` is unset; otherwise it prints help.

| Command | What it does |
| --- | --- |
| `check [PROJECT]` | Check one project on this host without changing it. Inside a project session, `PROJECT` defaults to `AO_PROJECT_ID`. |
| `check PROJECT --reviews` | Also list the latest native review run per PR. |
| `check PROJECT --worker ID --tier TIER` | Check a running worker against `complex`, `standard`, `mechanical`, or `default` for the project's saved worker default. In an `inherit` project, every tier but `specialist` compares the saved default. |
| `check PROJECT --worker ID --tier specialist --requested-model MODEL` | Check that a worker runs the exact model ID the user asked for. It compares the ID only. |
| `inventory` | Check every project on this host and, on Windows, in running WSL distributions. |
| `inventory --reviews` | Also read native review runs, as `check --reviews` does. |
| `inventory --local` | Check this host only. It cannot be combined with `--ssh`. |
| `inventory --ssh LABEL=ALIAS` | Also read the host behind an SSH alias; `--ssh ALIAS` uses the alias as its label. Repeat it for more hosts. |
| `config` | Show every value, which ones you set and which projects have settings of their own; `--project PROJECT` shows one project's. |
| `config [--project PROJECT] OPTIONS` | Save settings for every project, or for one. It changes no project. See [Settings](#settings). |
| `setup PROJECT` | Preview enrollment. `--apply` backs up, saves and verifies; `--align-idle` also switches an idle coordinator chat to its configured model and effort. It takes the options of `config`, for this project. |
| `restore PROJECT BACKUP` | Preview a return to a backup. `--apply` and `--align-idle` work as in setup. |
| `clear-pending PROJECT` | CLI only. Preview archiving the current chat's pending-switch record; `--apply` moves it to a timestamped archive. It changes neither the chat nor the settings. See [A pending chat switch](#a-pending-chat-switch). |
| `allow PROJECT --agent AGENT --model MODEL --effort EFFORT --reason TEXT` | Let one start through that the [plugin](#claude-code-plugin) would refuse, within the hour. |
| `answer PROJECT later` | Put off the plugin's question. This chat is not asked again until the settings or models change. |
| `answer PROJECT unmanaged` | Leave a project alone that was never set up, until you run setup for it. |
| `hook start`, `hook turn` | Called by the plugin, with its input on standard input. |

Only `check`, `inventory` and `config` accept `--json`, which prints their results as JSON. Usage and handled runtime errors with that flag print an object on standard output with `error` set to `usage_error` or `runtime_error` and a string `message`. `orchalyst --help` lists the commands, each accepts `--help`, and `orchalyst --version` prints the application version. Options must be spelled out in full; abbreviations are refused.

Normal command codes are `0`, `1`, `2` and `3`, and an interruption can return `130`. The app returns `0` when you quit. The Windows launcher itself returns `2` with a text diagnostic if it cannot find Python 3.10 or newer, or the archive.

| Exit code | Meaning |
| --- | --- |
| `0` | A clean check, a completed preview without deferral, or a completed operation, including a no-op. |
| `1` | Flags or incomplete coverage, a deferred chat even during preview, or an incomplete apply, including one that waits on a pending chat switch. Alignment can be deferred for a busy or unavailable chat, a required agent change or an incomplete target. Check the output before retrying: settings may already be saved, withheld or unchanged. |
| `2` | Invalid usage. |
| `3` | A runtime failure, possibly after a backup, a switch or a submitted save. Also a damaged settings file, or another apply for the same project in progress, both refused before anything changes. |
| `130` | Interruption. |

After a `1` or `3` from `setup` or `restore`, read the output and inspect the project with `orchalyst check PROJECT --json` before you retry. If the save command fails, one readback reports the settings as written, unchanged, different from the request or unverifiable; orchalyst never retries the save.

### A pending chat switch

A switch is pending when orchalyst cannot confirm it: the chat reads back its earlier selection, or the switch command failed or timed out and left the outcome unknown. In our tests, the current Orchestrator daemon showed a chat model or effort switch in the session at once, even during a turn, so only an unknown outcome left a switch pending. A run whose readback shows the earlier selection, or a retry while the record waits, exits `1`; a switch command that failed or timed out exits `3`. Either way orchalyst says the switch is pending and never reports the run as complete.

Before it sends a switch, orchalyst writes a record of it to a private file in `~/.orchalyst`, one per project, project folder and chat. It requests mode 0600, the umask or inherited permissions can further restrict access, and new records store only hashes. With a waiting record, setup with `--align-idle`, and restore with `--align-idle` for the recorded chat, return `1` before saving, even if a new switch would be unnecessary. An unreadable or invalid record makes those applies fail with `3`, with a message that names the file. Other applies can save settings and still return `1`. Previews still run with a note, and normal preview validation still applies. A later run that verifies the result removes the record; a record for a chat that has ended is ignored but left in place.

Use `orchalyst check PROJECT --json` to inspect the live selection. A clean policy check does not tell you whether a switch is pending. Preview the same operation again, using the original backup for a restore. The record stops blocking alignment when the live selection differs from the original selection, or once `clear-pending` archives it. orchalyst also accepts a turn the chat completed after the switch command returned, but only when the daemon reports completed-turn IDs; in our tests, the current Orchestrator daemon reports none. Elapsed time alone is insufficient. A switch timeout can leave the outcome unknown and the record in place, without a turn, so only a change of selection or `clear-pending` clears it. A record from an earlier build can hold a turn read before the switch was sent; orchalyst keeps it but never clears protection on it, so such a record waits for a change of selection or `clear-pending`. If the selection stays unchanged, confirm independently that no switch is pending before clearing the record.

The CLI-only command `orchalyst clear-pending PROJECT` previews archiving the current chat's record. Add `--apply` only after confirming that no switch is pending. It prints both paths when it moves the record. It keeps proof needed to resume a landed switch and does nothing if there is no record. It rechecks a parsed record before renaming it; an unreadable or invalid regular file can be archived without that comparison. Symlinks and nonregular paths are refused. This command leaves the chat and settings unchanged.

## Updating and uninstalling

**Update.** Run the install command again. It stages the new program, checks that it runs and reports the expected version, and only then replaces its own copy. If it reports an unmanaged file at `~/.orchalyst/orchalyst.pyz` that is the payload of an earlier installation, remove that file and rerun it. On Windows, replace the two files. When a release changes the managed rules, `check` flags each enrolled project until you run setup for it again; read the [changelog](CHANGELOG.md) and the preview first.

**Update the plugin** after the command, with `claude plugin update orchalyst@orchalyst` in each account. `claude plugin uninstall orchalyst@orchalyst` removes it.

**Undo a project's setup.** Restore the backup that setup printed, as [Restore a backup](#restore-a-backup) describes. Do this before you uninstall: removing the command leaves enrolled projects with instructions that call it.

**Uninstall.** Delete `~/.local/bin/orchalyst` and `~/.orchalyst/orchalyst.pyz`, after checking that the link points at that file; on Windows, delete the two files you downloaded. Keep `~/.orchalyst/backups` for as long as you may need them.

## Safety

- **Read-only unless you apply.** `check` and `inventory` only read, and `config` writes only orchalyst's own settings file. Setup and restore write only with `--apply`, or after the confirmation screen in the app.
- **Settings are never guessed.** A damaged settings file, or one with an unknown key or value, is refused with a message that names the problem, never read as the defaults.
- **Other hosts are read-only.** WSL and SSH connections accept a fixed list of read calls, and setup runs only on the host that owns the project.
- **The plugin only refuses and tells.** It compares a start with what setup last applied, and refuses one it cannot check. It changes no project, starts no session and writes only its own notes.
- **Checked before writing.** Before writing, the app recomputes the plan and compares the project ID, your settings, the configuration and the record of applied settings before and after, the planned chat ID and selections, and whether alignment was deferred. The digest excludes the project path, revision, pending record, preview notes and the details of a deferred chat. From a shell, each run recomputes from a fresh read, so preview again after anything changes. Before taking the backup, setup and restore reread the configuration and stop if its values changed. Immediately before submitting a changed configuration they compare both configuration and revision against the read used for that save, and they require and send `baseRevision` when the schema supports it; without that support, an edit in the moment before the save could still be overwritten. After a switch-first operation they use a new read, accepting only the old configuration or the exact expected agent and model sync. A chat-only operation can skip configuration submission.
- **A backup first, a check after.** Setup and restore take a backup before changing settings or switching a chat, and refuse a backup folder reached through a symbolic link; an apply with neither change can still remove a resolved switch record. After saving, they read the configuration back and stop if it does not match. If the save command fails, one readback reports the settings as written, unchanged, different from the request or unverifiable; orchalyst never retries the save.
- **One apply per project at a time.** Each apply, from a shell or the app, holds a lock for its project from its first read to its last write, in a file under `~/.orchalyst` that requests mode 0600; Windows applies the folder's inherited access controls. The lock is shared by orchalyst processes that use the same `~/.orchalyst`. A second apply for the same project stops before changing anything: the CLI exits `3`, and the app shows an error page. Wait for the first apply to finish, then preview again. The message can quote the process ID the lock file last recorded, which may be stale, so confirm that process is an orchalyst apply before you stop it. The operating system releases the lock when its process ends, even after a crash, so a leftover lock file never blocks a later apply and no lock expires by time. Previews take no lock.
- **Busy chats are left alone.** A coordinator chat is switched only while it is idle, and only with `--align-idle`. A busy chat is deferred, never forced, and a switch orchalyst cannot confirm is reported as pending, not complete.
- **Unrelated settings are kept.** Setup changes the managed instruction blocks, the two role defaults with their approval modes, the reviewer and the two review triggers. When it resubmits a changed configuration, it refuses one with custom environment values or with top-level keys the daemon's schema does not list. These checks run only when a save is needed, so a preview that only aligns a chat skips them.

> [!NOTE]
> orchalyst has no server and no telemetry. It talks to Orchestrator only through `ao` on the host, and opens an SSH connection only when you pass `--ssh`.

[ARCHITECTURE.md](ARCHITECTURE.md#safety-guarantees) states each guarantee in full, and [SECURITY.md](SECURITY.md) covers the trust boundaries and how to report a vulnerability.

## Known limits

- CI runs on Ubuntu and on Windows, and has no dedicated WSL, live SSH or macOS job. On Windows it skips the installer tests, which need Linux, and the tests that need POSIX permissions. Selected tests passed locally on WSL 2 with Python 3.12.3, and tests simulate WSL discovery and SSH arguments. Native Windows runs the same program through `orchalyst.cmd`, without an installer.
- Profile detection looks for specific phrases in a project's instructions and can miss a convention. Check the profile in each preview.
- Automatic routing knows six model families. A family outside them needs a new release; until then, only a role pinned to its exact ID and a `specialist` check accept its models.
- `check` compares the saved approval modes. Orchestrator does not report the mode of a running session.
- The preview and the confirmation show a summary. The summary shows changed role selections, approval modes and reviewer, changed instruction fields without their text, changed review triggers and, for a restore, what changes in the record of applied settings. It omits other nested role settings. Confirmation skips notes before the operation heading and keeps the later ones, so review the preview notes before continuing.
- A worker check needs the tier the worker was given, since a model ID does not describe the assignment.
- The plugin does not see every start: read [what it does not cover](#what-the-plugin-does-not-cover).
- A verified chat switch means the session shows the new selection. In our tests, the current Orchestrator daemon showed it at once, even during a turn, which then finished on its earlier settings. A switch orchalyst cannot confirm stays pending until the selection changes or `clear-pending` archives its record, and a clean `check` does not reveal a pending switch.

## Documentation

| Guide | Read it for |
| --- | --- |
| [Architecture](ARCHITECTURE.md) | How checks, setup, restore and the plugin work, and every safety guarantee. |
| [Security policy](SECURITY.md) | Trust boundaries, backups, release integrity and reporting a vulnerability. |
| [Contributing](CONTRIBUTING.md) | Reporting a bug and getting a change in. |
| [Development](DEV.md) | Running from source, testing, building and releasing. |
| [Coding guidelines](CODING_GUIDELINES.md) | The rules the code follows. |
| [Settings skill](skills/settings/SKILL.md) | How the plugin has a coordinator ask you and apply your answer. |
| [Changelog](CHANGELOG.md) | What changed in each release. |

## License

MIT. Copyright (c) 2026 Catalyst. See [LICENSE](LICENSE).

<p>
  <a href="https://github.com/catanet"><img src="https://img.shields.io/badge/GitHub-catanet-C1121F?style=for-the-badge&labelColor=0B0B0B&logo=github&logoColor=white" height="22" alt="GitHub"/></a>
  <a href="CONTRIBUTING.md"><img src="https://img.shields.io/badge/Guide-Contributing-C1121F?style=for-the-badge&labelColor=0B0B0B&logo=readthedocs&logoColor=white" height="22" alt="Contributing"/></a>
</p>

<p><sub><a href="#readme-top">Back to top</a></sub></p>
