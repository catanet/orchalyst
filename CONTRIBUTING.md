<p>
  <a id="top"></a>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset=".github/assets/contributing-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset=".github/assets/contributing-light.svg">
    <img src=".github/assets/contributing-light.svg" alt="Contributing to orchalyst: a branch with your change merging back after review" width="100%">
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

Thank you for helping. orchalyst reads private project settings and can change how agents in a project pick models and deliver reviews, so a contribution is judged first on whether it keeps those promises, then on what it adds.

## Ways to help

- **Platform checks.** CI runs on Ubuntu and on Windows. Selected tests also passed locally on WSL 2 with Python 3.12.3, and tests simulate WSL discovery and SSH arguments, but CI has no dedicated WSL, live SSH or macOS job. Running the commands on those platforms and reporting with the **Platform check** form helps most right now.
- **Bug reports.** See below.
- **Fixes and features.** For anything beyond a small fix, open an issue first and describe the problem before the solution. A change to project writes, model routing, what the plugin refuses, review delivery or the install path needs agreement on the design before code, including what users will see and how they recover if it fails.
- **Documentation** corrections are welcome, through the **Documentation** form or a pull request.

Report security problems privately, as [SECURITY.md](SECURITY.md) describes.

## Reporting a bug

Use the **Bug report** form. It asks what happened, how to reproduce it with a small example, and your environment: the OS, terminal, Python, Orchestrator and orchalyst versions (`orchalyst --version`). Replace project IDs, session IDs, hostnames and paths with synthetic names such as `demo` and `demo-2`.

> [!CAUTION]
> Never paste backups, project instructions, session data or the raw `--json` output of a real project into an issue. Describe the shape of the data instead, or reproduce the bug with synthetic names.

## Making a change

[DEV.md](DEV.md) has the setup and how to try a change safely, and [CODING_GUIDELINES.md](CODING_GUIDELINES.md) the rules the code follows.

1. **Branch from `main`**, one logical change per branch.
2. **Write the test first** and watch it fail for the reason you expect. Use the fake host and temporary homes; no test may need a live project, a GitHub account or an SSH connection.
3. **Run the whole suite on Python 3.10 and a current Python, and Pyright.** Use `python3 -m unittest discover -s tests -t .`, so the isolation in `tests/__init__.py` loads. The release-gate tests need the programs [DEV.md](DEV.md#development-setup) lists.
4. **Exercise both paths** when behavior is shared: the command and its screen in the app. Confirm that read-only commands and previews still leave settings and chats unchanged.
5. **Update what users see** in the same change: command help, the README, and `.github/assets/terminal.svg` when the home screen changes.

Commit messages follow [Conventional Commits](https://www.conventionalcommits.org/) with a bare `<type>:` prefix and no scope in parentheses. The type is one of `feat`, `fix`, `chore`, `docs`, `refactor`, `test`, `perf`, `ci`, `build` or `style`. The subject is lowercase, imperative and has no trailing period. Leave the second line blank and let the body say why. Keep every line to 70 columns, and use no em dashes and no trailers:

```text
fix: refuse a stale preview after a concurrent edit
```

## Pull requests

Open it against `main` and fill in the [template](.github/pull_request_template.md): what and why, the boundaries the change touches (settings writes, the managed instruction text, review triggers, chat alignment, a host adapter, backups, the plugin's hooks or skill, the installer or release assets, or the vendored libraries, or none), how you tested it, and the platforms you ran it on. Its checklist must be complete before review. Expect questions on any line that changes what is written, where or when. The maintainer merges once the review is resolved.

## Licensing and conduct

Contributions are licensed under the project's MIT terms, and opening a pull request confirms you have the right to contribute it.

Be direct, specific and kind; critique code, not people. Harassment, personal attacks and publishing private information are removed and their authors blocked. Report conduct problems privately through GitHub, with its reporting tools or a private report from the repository's **Security** tab.

<p><sub><a href="#top">Back to top</a></sub></p>
