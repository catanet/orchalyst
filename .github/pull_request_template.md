<!--
Thank you for contributing. CONTRIBUTING.md explains how a change is reviewed.
Replace each comment with your answer, and link the issue it fixes (Fixes #123).
-->

<!-- What was wrong or missing, and how this change fixes it. -->

## Boundaries

<!--
Name each one the change touches: settings writes (setup, restore or config), the managed
instruction text, review triggers, chat alignment, a host adapter (local, WSL or SSH),
backups, the plugin's hooks or skill, the installer or release assets, or the vendored
libraries.
Write "None" when it touches none. Reviewers read these changes line by line.
-->

## Testing

<!-- The new tests, and anything you checked by hand with a disposable project and a clean environment (DEV.md, "Trying a change safely"). Use synthetic data. -->

## Platforms

<!-- CI covers Linux. Say where else you ran it: WSL, Windows, over SSH or on macOS. -->

## Checklist

- [ ] `python3 -m unittest discover -s tests -t .` passes on Python 3.10 and on a current Python, with the release-gate prerequisites DEV.md lists.
- [ ] `npx --yes pyright@1.1.414` reports 0 errors.
- [ ] New behavior has tests, and a fix has a test that failed before it.
- [ ] Read-only commands and previews leave settings and chats unchanged. Setup and restore require `--apply` in the CLI or confirmation in the app. `config` changes no project. A pending-record archive leaves settings and chats unchanged.
- [ ] The commands and the policy engine import only the standard library; vendored updates include wheel digests and licenses.
- [ ] Installer or release changes were tested in a throwaway home.
- [ ] No file holds a private path, setting, backup, credential, hostname or session content.
- [ ] Command help, the README and `.github/assets/terminal.svg` reflect user-visible changes.
