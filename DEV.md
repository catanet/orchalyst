<p>
  <a id="top"></a>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset=".github/assets/dev-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset=".github/assets/dev-light.svg">
    <img src=".github/assets/dev-light.svg" alt="orchalyst development: a terminal running the test suite and the release build" width="100%">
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

<p>
  <a href="#development-setup"><b>Setup</b></a> ·
  <a href="#trying-a-change-safely"><b>Try a change</b></a> ·
  <a href="#try-the-plugin"><b>Try the plugin</b></a> ·
  <a href="#test-a-release-locally"><b>Test a release</b></a> ·
  <a href="#vendored-libraries"><b>Vendored libraries</b></a> ·
  <a href="#readme-images"><b>README images</b></a> ·
  <a href="#releasing"><b>Releasing</b></a>
</p>

How to work on orchalyst. [ARCHITECTURE.md](ARCHITECTURE.md) explains how it works, [CODING_GUIDELINES.md](CODING_GUIDELINES.md) gives the rules the code follows, and [CONTRIBUTING.md](CONTRIBUTING.md) says how a change gets in. Commands are in the [README](README.md).

## Development setup

The application runs from source with Python 3.10 or newer, from the repository root. Nothing needs installing or building: the commands and the policy engine use the standard library, and the terminal app's pinned libraries ship in `orchalyst/vendor/`. On Linux and WSL the release-gate tests also need `/bin/bash` and `jq`, `sh`, `sha256sum` and `touch` on Python's `os.defpath`. The default ACL test skips if `setfacl` is missing there. Pyright needs Node.js.

```bash
git clone "$FORK_URL" orchalyst                              # FORK_URL: your fork's clone URL
cd orchalyst
python3 -m orchalyst --help                                  # the commands
python3 -m unittest discover -s tests -t .                   # the whole suite
python3 -m unittest tests.test_policy.Tests.test_rules -v    # one test
npx --yes pyright@1.1.414                                    # the type check (needs Node.js)
```

- **Python versions.** Run the suite on 3.10, the oldest supported (for example `uv run --no-project --python 3.10 python -m unittest discover -s tests -t .`), and on a current Python. CI runs 3.10 with uv, and 3.11 through 3.15.
- **Pyright** runs in standard mode from `pyrightconfig.json`, pinned at 1.1.414. It must report 0 errors.
- **The suite is sealed.** Always pass `-t .`, so discovery imports the `tests` package; a named test such as the one above imports it too. `tests/__init__.py` then gives the whole run a temporary home and a scrubbed environment with a fake `ao`, and an audit hook stops any subprocess other than that fake and the programs a test allows explicitly. No test needs a live daemon, a GitHub account or an SSH connection. The release tests install into a throwaway home and run on Linux only; the release-gate tests need the programs listed above. On Windows, `tests/test_launcher.py` runs `orchalyst.cmd` under `cmd.exe`, and tests that create symbolic links skip unless Developer Mode or an elevated prompt allows them.
- **CI** runs on pull requests and on pushes to `main`: the suite on Python 3.11 through 3.15, each with an offline release build that checks the installer's syntax and checksums and runs the archive's `--help`; the suite on Python 3.10 with uv; the suite on Windows with Python 3.10 and 3.15, each with a release build that checks `orchalyst.cmd --version` and the archive's `--help`; and Pyright. Its final job, `ci`, passes only when every other job passes; make it the required check. The release workflow needs a successful push run of `ci` on the release commit, so the default branch must be `main`.

## Trying a change safely

A development build reads real Orchestrator projects, changes them with `--apply`, and saves `config` changes to your real settings file. Keep it away from your real work:

1. **Use an isolated Orchestrator.** Try a real setup or restore only on a project registered for testing, on a host whose Orchestrator holds nothing you need, such as a separate machine, VM or WSL distribution.
2. **Keep one scratch home for the whole exercise.** `config` and setup write settings and backups under the home they run with, and restore looks for backups there, so create the home once and keep it until you have restored. Run every command through `env -i`: a different HOME alone can still reach the real daemon through inherited Orchestrator variables.
3. **Preview, apply, then undo.** Preview without `--apply` until it shows only what you expect, then apply, check, and restore the backup that setup printed, all from the same home.

```sh
scratch=$(mktemp -d)                  # once per exercise; keep it until you have restored
dev() { env -i HOME="$scratch" PATH="$PATH" LANG=C.UTF-8 TERM=xterm-256color python3 -m orchalyst "$@"; }
dev setup PROJECT                     # preview
dev setup PROJECT --apply             # prints the backup path
dev check PROJECT
dev restore PROJECT BACKUP --apply    # BACKUP: the path setup printed
```

To exercise code with no daemon at all, use the test doubles rather than trimming `PATH`: `Fixture` in `tests/test_policy.py`, or `temp_env()` from `tests/helpers.py` with the synthetic `ao` in `tests/fixtures/bin`. orchalyst also looks for `ao` in `~/.local/bin` and, on Windows, in Orchestrator's install folder, so a trimmed `PATH` alone does not hide a real one.

With no arguments, `python3 -m orchalyst` opens the terminal app when stdin and stdout are terminals, `TERM` is not `dumb` and `CI` is unset; otherwise it prints help. Home and Help need no daemon. **Projects**, **Model routing**, **PR reviews** and the project lists under **Set up or update** and **Restore a backup** read the host when you open them.

### Try the plugin

`tests/test_plugin.py` runs the hooks as Claude Code does, through `hooks/hooks.json` and `hooks/launch.sh`, with the synthetic `ao`. To try them in a real chat, use an isolated Orchestrator as above, and there:

1. **Install your build into the scratch home,** so that it does not replace your own `orchalyst`: `env -i HOME="$scratch" PATH="/usr/local/bin:/usr/bin:/bin" sh dist/install.sh`. Repeat this after a change to the Python code, because the hooks never run your clone. They run the first `orchalyst` on the chat's `PATH`, or else `~/.local/bin/orchalyst`. To make that your build, set `env.PATH` in `.claude/settings.json` in the chat's folder: `.local/bin` of the scratch home first, then the rest of the chat's `PATH`. Write it all out, since Claude Code expands nothing there. Settings and notes still go to `~/.orchalyst` in the chat's own home.
2. **Add your clone** in the Claude account that Orchestrator uses: `/plugin marketplace add /path/to/your/clone`, then `/plugin install orchalyst@orchalyst`. Claude Code loads it in place, so a change to `hooks/` or `skills/` counts from the next session.

## Test a release locally

```sh
python3 scripts/build_release.py
sh -n dist/install.sh
(cd dist && sha256sum -c *.sha256)
scratch=$(mktemp -d)
env -i HOME="$scratch" PATH="/usr/local/bin:/usr/bin:/bin" sh dist/install.sh
env -i HOME="$scratch" PATH="/usr/local/bin:/usr/bin:/bin" "$scratch/.local/bin/orchalyst" --version
env -i HOME="$scratch" PATH="/usr/local/bin:/usr/bin:/bin" TERM=xterm-256color "$scratch/.local/bin/orchalyst"
```

The checked-in `install.sh` is a template and refuses to run; only the generated `dist/install.sh` carries the program. `--out DIR` builds somewhere else, and `--tag vX.Y.Z` stops unless the tag matches the application version.

The release tests cover a piped install, a repeat install, keeping an earlier `orch-policy` command and its backups, a truncated or corrupted installer, a version mismatch, an existing command that is a regular file or a symbolic link to another program, a redirected install folder, new PATH folders under several umasks, and keyboard navigation of the installed app in a pseudo-terminal. They also run the release workflow's shell steps against a fake `gh`, covering the draft, tag and CI checks before and after upload. `tests/test_ui.py` and `tests/test_screens.py` drive the app's key bindings and screens: page keys and resizing, Enter on an off-screen selection, Esc dismissing a read, quitting during reads and saves, the confirmation's review lock and its reset after a resize, and the `WARNING:` prefix on a change to Bypass permissions and on a review trigger that would be turned back on. To test real configuration changes, use an isolated Orchestrator as described above.

## Vendored libraries

`orchalyst/vendor/` holds the terminal app's pinned libraries (Rich, prompt-toolkit, wcwidth and Pygments) with their licenses and metadata, listed with their SHA-256 digests in `VENDORED.json`. `python3 scripts/vendor.py` downloads the pinned wheels with pip, checks each digest and swaps in the new tree. It needs network access and runs only on a maintainer's machine. To change a pin, update the version and digest in `scripts/vendor.py`, rerun it, and review the vendored diff with its licenses. Building, testing and installing never fetch anything. In the installed program only the terminal app loads these libraries; the capture script and the UI tests also use them.

Only libraries that the program can import belong here. Rich also requires markdown-it-py, but only for `rich.markdown`, which the program never imports, so it is left out. The tests check both.

## README images

The hero and banner images in `.github/assets/` are hand-written SVG, each with a dark and a light variant. `.github/assets/terminal.svg` is rendered from the real app: `scripts/capture_app.py` draws the home screen with the app's own code and a synthetic host name, reads no daemon, and writes that file. Rerun it after a visible change to the home screen, and after a version change, since the header shows the version:

```sh
env -i HOME="$(mktemp -d)" PATH="$PATH" LANG=C.UTF-8 python3 scripts/capture_app.py
```

## Releasing

The install command serves whichever release is marked latest, so a release must carry its assets before it is published.

1. Set the version in `orchalyst/__init__.py` and `.claude-plugin/plugin.json`, which a test keeps equal, in the README's version badge and home screen alt text, and in [CHANGELOG.md](CHANGELOG.md), in the change that ships it, and regenerate `.github/assets/terminal.svg`. Change `POLICY_VERSION` in `core.py` only when the managed rules change; a new value makes every enrolled project report that its managed rules differ. The plugin is served from the default branch, so its new version reaches people as soon as this merges, before the release does.
2. Run `python3 -m unittest discover -s tests -t .` on Python 3.10 and a current Python, with the release-gate prerequisites above, and run Pyright 1.1.414, which must report zero errors in standard mode.
3. Build from a clean checkout with `python3 scripts/build_release.py --tag vX.Y.Z`, which also confirms the tag. The build picks files by pattern, so untracked files matching those patterns can ship. It checks the selected zipapp inputs for redirected paths, and reads the installer template and the Windows launcher separately.
4. List the archive with `python3 -m zipfile -l dist/orchalyst.pyz` and check that it holds only `__main__.py`, `LICENSE`, `VENDORED.json`, the package's `.py` files, and the vendored modules with their metadata and licenses. For stray files, the tests check only that no path contains `backups/` or `__pycache__`.
5. After it merges, create a draft GitHub release (not a prerelease) tagged `v` plus the version, targeting that commit's full SHA. The notes name the major changes only.
6. Dispatch from the default branch after comparing its head with the reviewed commit; if the head moved, review it and retarget the draft to its full SHA first. The publish job builds the dispatch SHA, even if the branch moves later. The non-prerelease draft must target that exact SHA, and an existing tag must resolve to it. The newest `ci.yml` push run on that branch and SHA must be unambiguous and successful, and its current attempt must have exactly one `ci` job with a successful GitHub Actions check on that SHA.
7. Run `.github/workflows/release.yml` from the Actions tab on the default branch, with the draft's tag. It builds the dispatch SHA with `--tag`, checks the installer and the checksums, and runs the archive's `--help` and `--version` and the suite. It checks the draft, tag and CI before and after uploading `install.sh`, `orchalyst.pyz` and `orchalyst.cmd` with their SHA-256 files, then publishes the draft as latest. After publishing it resolves the tag again, and a mismatch fails the run after publication.
8. Install from the published URL in a throwaway home and check `orchalyst --version`. An earlier version stays installable from its tagged URL.

Never publish the draft from the Releases page: nothing would attach the assets, and the install command would serve a release with no installer. Repository visibility, release immutability, branch protection and required checks are GitHub settings that these files do not configure. The unauthenticated install command needs a public repository and a published release.

<p><sub><a href="#top">Back to top</a></sub></p>
