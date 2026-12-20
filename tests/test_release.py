"""Exercise the release workflow and installer under throwaway homes."""

import hashlib
import io
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from tests import allow_program
from orchalyst import __version__
from scripts.build_release import archive, build
from tests.helpers import python_bin


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/release.yml"
ASSETS = ("install.sh", "orchalyst.pyz", "orchalyst.cmd")
ASSET_ARGUMENTS = [arg for name in ASSETS for arg in (name, name + ".sha256")]

# Each invocation reads the scenario for the current phase and applies the real jq filter.
FAKE_GH = """
import json
import os
import subprocess
import sys
from pathlib import Path

args = sys.argv[1:]
repo = "sample/orchalyst"
tag = "v1.0.0"
root = Path(os.environ["HOME"])
assert Path.cwd() == root / "dist", args
uploaded = root / "uploaded"
published = root / "published"
data = json.loads((root / "responses.json").read_text())
state = data["after" if uploaded.exists() else "before"]
tagged = state["tag"]

if args == ["release", "upload", tag, *data["assets"], "--clobber", "--repo", repo]:
    assert all(Path(name).is_file() for name in data["assets"])
    uploaded.touch()
elif args == ["release", "edit", tag, "--draft=false", "--latest", "--repo", repo]:
    assert uploaded.exists()
    published.touch()
else:
    filter_expr = None
    if args[-2:-1] == ["--jq"]:
        args, filter_expr = args[:-2], args[-1]
    if args == ["release", "view", tag, "--repo", repo,
                "--json", "isDraft,isPrerelease,targetCommitish"]:
        payload = state["draft"]
    elif args == ["api", f"repos/{repo}/git/matching-refs/tags/{tag}"]:
        payload = [{"ref": f"refs/tags/{tag}0", "object": {"type": "commit", "sha": "other"}}]
        if tagged == "fail":
            sys.exit(1)
        if tagged:
            kind, object_sha = tagged.split()
            payload.append({"ref": f"refs/tags/{tag}", "object": {"type": kind, "sha": object_sha}})
    elif args == ["api", f"repos/{repo}/commits/refs/tags/{tag}"]:
        payload = {"sha": data["published_sha"] if published.exists() else state["tag_sha"]}
    elif args == ["api", f"repos/{repo}/actions/workflows/ci.yml/runs", "--method", "GET",
                  "--paginate", "--slurp", "-f", "event=push", "-f", "branch=main",
                  "-f", "head_sha=run"]:
        payload = state["runs"]
    elif args == ["api", f"repos/{repo}/actions/runs/" + state["attempt"] + "/jobs",
                  "--paginate", "--slurp"]:
        payload = state["jobs"]
    elif args == ["api", f"repos/{repo}/check-runs/42"]:
        payload = state["check"]
    else:
        sys.exit(f"Unexpected gh arguments: {args!r}")
    if payload is None:
        sys.exit(1)
    if isinstance(payload, list) and None in payload:
        print(json.dumps(payload[:payload.index(None)]))
        sys.exit(1)
    if filter_expr is None:
        print(json.dumps(payload))
    else:
        sys.exit(subprocess.run(["jq", "-r", filter_expr],
                               input=json.dumps(payload), text=True).returncode)
"""

FAKE_PYTHON = """#!/bin/sh
set -eu
case "$*" in
    "scripts/build_release.py --tag v1.0.0") touch "$HOME/built" ;;
    "-I -S dist/orchalyst.pyz --help") test -f "$HOME/built"; touch "$HOME/help" ;;
    "-I -S dist/orchalyst.pyz --version") test -f "$HOME/help"; touch "$HOME/version" ;;
    "-m unittest discover -s tests -t .") test -f "$HOME/version"; touch "$HOME/tested" ;;
    *) exit 2 ;;
esac
"""

DRAFT = {"isDraft": True, "isPrerelease": False, "targetCommitish": "run"}
CI_RUN = {"id": 100, "run_number": 12, "run_attempt": 1, "status": "completed", "conclusion": "success"}
CI_JOB = {"name": "ci", "check_run_url": "https://api.github.com/repos/sample/orchalyst/check-runs/42"}
SUCCESSFUL_CI = {
    "name": "ci", "head_sha": "run", "app": {"slug": "github-actions"},
    "status": "completed", "conclusion": "success",
}


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux and WSL release tests")
class ReleaseGateTests(unittest.TestCase):
    def setUp(self):
        self.workflow = WORKFLOW.read_text(encoding="utf-8")
        self.job, steps = self.workflow.split("jobs:\n  publish:\n", 1)[1].split(
            "    steps:\n", 1
        )
        self.steps = re.split(r"(?m)^      - ", steps)[1:]
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.dist = self.home / "dist"
        self.dist.mkdir()
        self.tools = self.home / "bin"
        self.tools.mkdir()
        # The workflow steps reach only these programs. gh and python are fakes.
        for name in ("jq", "sh", "sha256sum", "touch"):
            program = shutil.which(name, path=os.defpath)
            self.assertIsNotNone(program, f"The release gate tests need {name}")
            (self.tools / name).symlink_to(str(program))
        for name in ASSETS:
            payload = b"#!/bin/sh\n"
            (self.dist / name).write_bytes(payload)
            digest = hashlib.sha256(payload).hexdigest()
            (self.dist / (name + ".sha256")).write_text(f"{digest}  {name}\n", encoding="utf-8")
        # Exercise the launcher with spaces in both paths.
        interpreter = self.home / "python with spaces"
        interpreter.symlink_to(sys.executable)
        fixture = self.home / "fake gh.py"
        fixture.write_text(FAKE_GH, encoding="utf-8")
        gh = self.tools / "gh"
        gh.write_text(
            f'#!/bin/sh\nexec {shlex.quote(str(interpreter))} {shlex.quote(str(fixture))} "$@"\n',
            encoding="utf-8",
        )
        python = self.tools / "python"
        python.write_text(FAKE_PYTHON, encoding="utf-8")
        for executable in (gh, python):
            executable.chmod(0o700)

    def run_gate(self, before=None, after=None, *, published_sha="run"):
        for marker in ("built", "help", "version", "tested", "uploaded", "published"):
            (self.home / marker).unlink(missing_ok=True)
        initial = {
            "draft": DRAFT, "tag": "", "tag_sha": None,
            "runs": [{"workflow_runs": [CI_RUN]}],
            "attempt": "100/attempts/1", "jobs": [{"jobs": [CI_JOB]}], "check": SUCCESSFUL_CI,
        } | (before or {})
        response = {
            "before": initial,
            "after": initial | (after or {}),
            "published_sha": published_sha,
            "assets": ASSET_ARGUMENTS,
        }
        (self.home / "responses.json").write_text(json.dumps(response), encoding="utf-8")
        results = []
        for step in self.steps:
            metadata, run, body = step.partition("        run: |\n")
            if not run:
                continue
            cwd = self.dist if "working-directory: dist\n" in metadata else self.home
            if cwd == self.dist:
                self.assertTrue((self.home / "tested").exists(), "Release build must run first")
            with allow_program("/bin/bash"):
                result = subprocess.run(
                    ["/bin/bash", "-eo", "pipefail", "-c", textwrap.dedent(body)], cwd=cwd,
                    env={
                        "HOME": str(self.home), "PATH": str(self.tools),
                        "GITHUB_REPOSITORY": "sample/orchalyst", "GITHUB_REF_NAME": "main",
                        "GITHUB_SHA": "run", "PYTHONDONTWRITEBYTECODE": "1", "TAG": "v1.0.0",
                    },
                    capture_output=True, text=True, timeout=10,
                )
            results.append(result)
            if result.returncode:
                break
        self.assertTrue(results, "No workflow run blocks executed")
        return results[-1]

    def assert_release(self, result, *, uploaded, published, success=None):
        self.assertEqual(result.returncode == 0, published if success is None else success, result.stderr)
        self.assertEqual((self.home / "uploaded").exists(), uploaded)
        self.assertEqual((self.home / "published").exists(), published)

    def test_only_a_matching_draft_and_tag_can_publish(self):
        cases = (
            (DRAFT, "", None, True),
            (DRAFT, "commit run", "run", True),
            (DRAFT, "tag object", "run", True),
            (DRAFT | {"targetCommitish": "other"}, "", None, False),
            (DRAFT | {"isDraft": False}, "", None, False),
            (DRAFT | {"isPrerelease": True}, "", None, False),
            (DRAFT, "commit other", "other", False),
            (DRAFT, "tag object", "other", False),
            (DRAFT, "fail", None, False),
        )
        for draft, tag, sha, allowed in cases:
            with self.subTest(draft=draft, tag=tag, sha=sha):
                result = self.run_gate(before={"draft": draft, "tag": tag, "tag_sha": sha})
                self.assert_release(result, uploaded=allowed, published=allowed)

    def test_tag_is_resolved_again_before_edit(self):
        for initial, tag, sha in (
            ("", "commit other", "other"), ("tag object", "tag object", "other"),
            ("", "fail", None), ("", "commit other", None), ("", "commit other", ""),
        ):
            with self.subTest(initial=initial, tag=tag, sha=sha):
                result = self.run_gate(
                    before={"tag": initial, "tag_sha": "run"}, after={"tag": tag, "tag_sha": sha}
                )
                self.assert_release(result, uploaded=True, published=False)

    def test_published_tag_is_checked(self):
        self.assert_release(
            self.run_gate(published_sha="other"), uploaded=True, published=True, success=False
        )

    def test_missing_or_unsuccessful_ci_blocks_upload(self):
        cases = (
            {"runs": [{"workflow_runs": []}]},
            {"runs": [{"workflow_runs": [CI_RUN, CI_RUN | {"id": 101}]}]},
            {"runs": [{"workflow_runs": [CI_RUN | {"status": "in_progress"}]}]},
            {"jobs": [{"jobs": []}]},
            {"jobs": [{"jobs": [CI_JOB]}, {"jobs": [CI_JOB]}]},
            {"jobs": [{"jobs": [CI_JOB | {"name": "pyright"}]}]},
            {"check": None},
            {"check": SUCCESSFUL_CI | {"conclusion": "failure"}},
            {"check": SUCCESSFUL_CI | {"status": "in_progress"}},
            {"check": SUCCESSFUL_CI | {"head_sha": "other"}},
            {"check": SUCCESSFUL_CI | {"name": "other"}},
            {"check": SUCCESSFUL_CI | {"app": {"slug": "other"}}},
        )
        for state in cases:
            with self.subTest(state=state):
                self.assert_release(self.run_gate(before=state), uploaded=False, published=False)

    def test_newest_push_run_wins_across_pages(self):
        newer = CI_RUN | {"id": 101, "run_number": 13}
        jobs = [{"jobs": [CI_JOB | {"name": "pyright"}]}, {"jobs": [CI_JOB]}]
        for conclusion in ("success", "failure", "cancelled"):
            pages = [{"workflow_runs": [newer | {"conclusion": conclusion}]}, {"workflow_runs": [CI_RUN]}]
            for ordered in (pages, pages[::-1]):
                with self.subTest(conclusion=conclusion, pages=ordered):
                    allowed = conclusion == "success"
                    result = self.run_gate(
                        before={"runs": ordered, "attempt": "101/attempts/1", "jobs": jobs}
                    )
                    self.assert_release(result, uploaded=allowed, published=allowed)

    def test_current_rerun_can_supersede_a_failed_attempt(self):
        # The runs endpoint reports the current attempt; the fake serves jobs only for attempt 2.
        failed = {"runs": [{"workflow_runs": [CI_RUN | {"conclusion": "failure"}]}]}
        recovered = {"runs": [{"workflow_runs": [CI_RUN | {"run_attempt": 2}]}], "attempt": "100/attempts/2"}
        self.assert_release(self.run_gate(before=failed), uploaded=False, published=False)
        self.assert_release(self.run_gate(before=recovered), uploaded=True, published=True)

    def test_a_later_page_error_cannot_reuse_an_earlier_green_result(self):
        for state in (
            {"runs": [{"workflow_runs": [CI_RUN]}, None]},
            {"jobs": [{"jobs": [CI_JOB]}, None]},
        ):
            with self.subTest(state=state):
                self.assert_release(self.run_gate(before=state), uploaded=False, published=False)
                self.assert_release(self.run_gate(after=state), uploaded=True, published=False)

    def test_draft_and_ci_are_rechecked_after_upload(self):
        for draft in (DRAFT | {"targetCommitish": "other"}, DRAFT | {"isDraft": False},
                      DRAFT | {"isPrerelease": True}, None):
            with self.subTest(draft=draft):
                self.assert_release(self.run_gate(after={"draft": draft}), uploaded=True, published=False)
        cancelled = {"runs": [{"workflow_runs": [CI_RUN | {"conclusion": "cancelled"}]}]}
        self.assert_release(self.run_gate(after=cancelled), uploaded=True, published=False)

    def test_workflow_runs_required_steps_in_order_with_permissions(self):
        expr = "$" + "{{ "
        self.assertIn(
            "    if: " + expr + "github.ref == format('refs/heads/{0}', github.event.repository.default_branch) }}\n",
            self.job,
        )
        self.assertIn(
            "    permissions:\n      contents: write\n      checks: read\n      actions: read\n", self.job
        )
        self.assertIn("    env:\n      TAG: " + expr + "inputs.tag }}\n", self.job)
        self.assertNotRegex(self.job, r"(?m)^\s+continue-on-error:")
        checkout, setup, build_step, publish = self.steps
        self.assertRegex(checkout, r"^uses: actions/checkout@")
        self.assertIn("          ref: " + expr + "github.sha }}\n", checkout)
        self.assertRegex(setup, r"^uses: actions/setup-python@")
        self.assertRegex(build_step, r"^name: Check the version and build from this commit\n")
        self.assertRegex(publish, r"^name: Upload the tested release and publish\n")
        self.assertIn("          GH_TOKEN: " + expr + "github.token }}\n", publish)
        self.assertIn("        shell: bash\n", publish)
        for step in self.steps:
            self.assertNotRegex(step, r"(?m)^        (?:if|continue-on-error):")
        self.assert_release(self.run_gate(), uploaded=True, published=True)

    def test_build_rejects_an_invalid_installer_with_a_matching_checksum(self):
        broken = b'#!/bin/sh\nif true; then\n'
        (self.dist / "install.sh").write_bytes(broken)
        (self.dist / "install.sh.sha256").write_text(
            f"{hashlib.sha256(broken).hexdigest()}  install.sh\n", encoding="utf-8"
        )
        self.assert_release(self.run_gate(), uploaded=False, published=False)
        self.assertFalse((self.home / "help").exists())

    def test_build_rejects_an_asset_with_a_mismatched_checksum(self):
        (self.dist / "orchalyst.pyz").write_bytes(b"unexpected archive")
        self.assert_release(self.run_gate(), uploaded=False, published=False)
        self.assertFalse((self.home / "help").exists())

    def test_runs_for_any_tags_take_turns(self):
        [group] = re.findall(r"(?m)^concurrency:\n  group: (.+)$", self.workflow)
        self.assertNotIn("$" + "{{", group)
        self.assertRegex(self.workflow, r"(?m)^  cancel-in-progress: false$")

    def test_ci_matrix_includes_every_supported_python(self):
        ci = WORKFLOW.with_name("ci.yml").read_text(encoding="utf-8")
        [linux, windows] = re.findall(r"(?m)^        python: (\[.+\])$", ci)
        self.assertEqual(json.loads(linux), ["3.11", "3.12", "3.13", "3.14", "3.15"])
        self.assertIn("uv run --no-project --python 3.10", ci)
        # Windows runs the floor, without UTF-8 mode, and the newest Python.
        self.assertEqual(json.loads(windows), ["3.10", "3.15"])
        # Without pip's launcher stub the fake-interpreter launcher tests would only skip.
        windows_job = ci.split("\n  tests-windows:\n", 1)[1].split("\n\n", 1)[0]
        self.assertLess(
            windows_job.index("assert distlib_launcher()"), windows_job.index("unittest discover")
        )
        self.assertRegex(ci, r"(?m)^  tests-windows:\n(?:    .*\n)*    runs-on: windows-latest\n")
        self.assertRegex(ci, r"(?m)^  ci:\n    name: ci\n")
        aggregate = ci.split("\n  ci:\n", 1)[1]
        [needs] = re.findall(r"(?m)^    needs: \[(.+)\]$", aggregate)
        self.assertCountEqual(needs.split(", "), ["tests", "tests-floor", "tests-windows", "pyright"])

    def test_windows_ci_checks_every_native_exit_code(self):
        ci = WORKFLOW.with_name("ci.yml").read_text(encoding="utf-8")
        step = ci.split("      - name: Check the launcher and archive offline\n", 1)[1]
        lines = [line.strip() for line in step.split("\n\n", 1)[0].splitlines()]
        lines = lines[lines.index("run: |") + 1:]
        # The helper must fail the step; a no-op version would make every check below pass.
        self.assertEqual(lines[:3], [
            "function Assert-Exit([string] $step) {",
            'if ($LASTEXITCODE -ne 0) { throw "$step exited with $LASTEXITCODE" }',
            "}",
        ])
        native = [i for i, line in enumerate(lines) if re.match(r"(?:\$\w+ = )?(?:python|\.\\dist\\)", line)]
        self.assertEqual(len(native), 4)
        for i in native:
            with self.subTest(line=lines[i]):
                self.assertRegex(lines[i + 1], r'^Assert-Exit "[^"]+"$')
        self.assertNotIn("PSNativeCommandUseErrorActionPreference", step.split("\n\n", 1)[0])

    def test_ci_discovers_tests_from_the_repository_root(self):
        ci = WORKFLOW.with_name("ci.yml").read_text(encoding="utf-8")
        commands = re.findall(r"(?m)^        run: (.*python -m unittest discover[^\n]*)$", ci)
        discover = "python -m unittest discover -s tests -t ."
        self.assertCountEqual(
            commands, [discover, "uv run --no-project --python 3.10 " + discover, discover]
        )


class LauncherTests(unittest.TestCase):
    def test_launcher_keeps_exclamation_marks_in_paths(self):
        # A caller's cmd /V:ON would otherwise expand !name! inside %~dp0 and PATH matches.
        data = (ROOT / "orchalyst.cmd").read_bytes()
        lines = data.split(b"\r\n")
        self.assertEqual(lines[:2], [b"@echo off", b"setlocal DisableDelayedExpansion"])
        # An inherited ERRORLEVEL variable would mask the exit code of the last line.
        self.assertEqual(lines[3], b'set "ERRORLEVEL="')
        # Delayed expansion reads PATH and ends before any entry is used, so ! appears only there.
        start = lines.index(b"setlocal EnableDelayedExpansion")
        end = lines.index(b'  if "!!"=="" endlocal')
        self.assertEqual([i for i, line in enumerate(lines) if b"!" in line and not start <= i <= end], [])
        self.assertEqual(data.count(b"\n"), data.count(b"\r\n"))

    def test_launcher_never_expands_path_text_twice(self):
        # CALL expands %NAME% again, so a PATH folder named py%NAME% would select another folder.
        text = (ROOT / "orchalyst.cmd").read_text(encoding="ascii")
        self.assertIsNone(re.search(r"(?im)^\s*(?:.*[\s(&|])?call\b", text))
        # PATH text is read only through delayed expansion and reaches commands only through
        # FOR variables, never through a percent-expanded variable.
        self.assertEqual(re.findall(r"%(\w+)(?::[^%]*)?%", text), ["APP", "USERPROFILE", "APP", "CHECK", "CHECK", "PY", "PY_ARGS", "APP", "errorlevel"])
        self.assertNotIn("%PATH", text.upper())

    def test_launcher_path_parsing_rules(self):
        lines = {line.strip() for line in (ROOT / "orchalyst.cmd").read_text(encoding="ascii").splitlines()}
        rules = {
            "a bar in PATH never splits an entry": 'set "P=!PATH:|=<!"',
            "quotes start the walk": 'if not "!BARE!"=="!P!" (',
            "the loop splits only at marked boundaries": 'for %%D in ("!DIRS:|=" "!") do if not defined PY (',
            "no entry is a wildcard": 'set "DIRS=!DIRS:?=<!"',
            "extended-length and device paths": (
                'for /f "eol=| tokens=1 delims=\\/" %%E in ("%%~C") do if "%%~E"=="<" (set "ABS=") '
                'else if "%%~E"=="." set "ABS="'
            ),
            "each entry starts unchecked": 'set "ABS="',
            "a drive is letters": (
                'for /f "eol=| delims=ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz" %%X in ("%%~A") '
                'do set "ABS="'
            ),
            "quotes are tracked": 'if "!C!"=="!Q!" (',
            "a quote toggles quoting": 'if defined INQ (set "INQ=") else set "INQ=1"',
            "a quoted semicolon stays in its entry": 'if defined INQ (set "DIRS=!DIRS!;") else set "DIRS=!DIRS!|"',
            "an unmatched quote hides no entry": 'if defined INQ set "DIRS=!BARE:;=|!"',
            "a drive needs a slash after it": (
                'for /f "eol=| tokens=1 delims=\\/" %%C in ("x%%~By") do if "%%~C"=="x" set "ABS=1"'
            ),
            "backslash UNC paths": 'if "%%~D"=="\\\\%%~C" set "ABS=1"',
            "slash UNC paths": 'if "%%~D"=="//%%~C" set "ABS=1"',
        }
        for rule, line in rules.items():
            with self.subTest(rule=rule):
                self.assertIn(line, lines)
        # FOR /F skips a line starting with its eol character, ; by default, as in "C:;tools".
        checks = [
            line for line in lines
            if line.startswith("for /f") and any(part in line for part in ("%%~A", "%%~B", "%%~C", "%%~D"))
        ]
        self.assertEqual(len(checks), 5)
        for line in checks:
            with self.subTest(line=line):
                self.assertIn('"eol=| ', line)


class VersionDocsTests(unittest.TestCase):
    def test_changelog_has_a_section_for_the_version(self):
        changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        versions = re.findall(r"(?m)^## (\d+\.\d+\.\d+)(?: \(unreleased\)| - \d{4}-\d{2}-\d{2})?$", changelog)
        self.assertIn(__version__, versions)
        self.assertEqual(versions[0], __version__, "The newest section must be the current version")

    def test_readme_badge_shows_the_version(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        badges = re.findall(r"img\.shields\.io/badge/orchalyst-v([^%\-\"]+)", readme)
        self.assertEqual(badges, [__version__])
        self.assertIn(f'alt="orchalyst v{__version__} ', readme)


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux and WSL release tests")
class ReleaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.assets = Path(temp.name)
        build(cls.assets)
        cls.stream = (cls.assets / "install.sh").read_bytes()
        cls.app = (cls.assets / "orchalyst.pyz").read_bytes()

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="orchalyst test ")
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.command = self.home / ".local/bin/orchalyst"
        self.root = self.home / ".orchalyst"
        self.env = {
            "HOME": str(self.home),
            "PATH": python_bin(self.home),
            "PYTHONDONTWRITEBYTECODE": "1",
            "LANG": "C.UTF-8",
            "TERM": "xterm-256color",
            "PROMPT_TOOLKIT_NO_CPR": "1",
        }

    def install(self, data=None, *, umask=-1):
        with allow_program("/bin/sh"):
            return subprocess.run(
                ["/bin/sh"],
                input=self.stream if data is None else data,
                cwd=self.home,
                env=self.env,
                capture_output=True,
                timeout=20,
                umask=umask,
            )

    def test_build_refuses_to_replace_source(self):
        template = self.home / "install.sh"
        template.write_text("source")
        with patch("scripts.build_release.ROOT", self.home):
            with self.assertRaisesRegex(ValueError, "source files"):
                build(self.home)
        self.assertEqual(template.read_text(), "source")

    def test_integrity(self):
        for file in ("install.sh", "orchalyst.cmd", "orchalyst.pyz"):
            expected = (self.assets / (file + ".sha256")).read_text().split()[0]
            self.assertEqual(
                expected, hashlib.sha256((self.assets / file).read_bytes()).hexdigest()
            )
        self.assertEqual(self.app, archive())
        with zipfile.ZipFile(io.BytesIO(self.app)) as z:
            self.assertIn("LICENSE", z.namelist())
            self.assertIn("LICENSES/rich/LICENSE", z.namelist())
            self.assertFalse(any("backups/" in k or "__pycache__" in k for k in z.namelist()))

    def test_clean_install_and_repeat(self):
        self.install().check_returncode()
        self.assertEqual(self.app, self.command.read_bytes())
        with allow_program(self.command):
            version = subprocess.check_output(
                [self.command, "--version"], env=self.env, text=True
            ).strip()
        self.assertEqual(__version__, version)
        self.install().check_returncode()
        self.assertEqual(self.command.read_bytes(), self.app)

    def test_path_entry_with_trailing_slash_needs_no_hint(self):
        self.env["PATH"] = str(self.command.parent) + "/:" + self.env["PATH"]
        result = self.install()
        result.check_returncode()
        self.assertNotIn(b"export PATH", result.stdout)

    def test_path_hint_appears_when_directory_is_missing_from_path(self):
        result = self.install()
        result.check_returncode()
        self.assertIn(b'export PATH="$HOME/.local/bin:$PATH"', result.stdout)

    def test_new_bin_directories_respect_the_callers_umask_without_shared_write(self):
        for mask, expected in ((0o077, 0o700), (0o027, 0o750), (0o022, 0o755), (0o002, 0o755), (0, 0o755)):
            with self.subTest(mask=oct(mask)), tempfile.TemporaryDirectory(dir=self.home) as home:
                root = Path(home) / ".orchalyst"
                local = Path(home) / ".local"
                bin_dir = local / "bin"
                with patch.dict(self.env, HOME=home):
                    self.install(umask=mask).check_returncode()
                for directory in (local, bin_dir):
                    self.assertEqual(stat.S_IMODE(directory.stat().st_mode), expected)
                self.assertEqual(stat.S_IMODE(root.stat().st_mode), 0o700)
                self.assertEqual(stat.S_IMODE((bin_dir / "orchalyst").stat().st_mode), 0o700)

    def test_private_root_is_created_under_a_private_mask(self):
        self.command.parent.mkdir(parents=True)
        self.install(umask=0o777).check_returncode()
        self.assertEqual(stat.S_IMODE(self.root.stat().st_mode), 0o700)

    def test_restrictive_umask_leaves_no_partial_install_and_retry_succeeds(self):
        for mask in (0o177, 0o277, 0o777):
            for existing_local in (False, True):
                with self.subTest(mask=oct(mask), existing_local=existing_local):
                    with tempfile.TemporaryDirectory(dir=self.home) as home:
                        local = Path(home) / ".local"
                        root = Path(home) / ".orchalyst"
                        if existing_local:
                            local.mkdir()
                            local.chmod(0o750)
                        with patch.dict(self.env, HOME=home):
                            result = self.install(umask=mask)
                            self.assertEqual(result.returncode, 1, result.stderr)
                            self.assertIn(b'umask 022', result.stderr)
                            self.assertFalse(root.exists())
                            self.assertFalse((local / "bin").exists())
                            self.assertEqual(local.exists(), existing_local)
                            if existing_local:
                                self.assertEqual(stat.S_IMODE(local.stat().st_mode), 0o750)
                            self.install(umask=0o022).check_returncode()
                        self.assertEqual((local / "bin/orchalyst").read_bytes(), self.app)
                        self.assertEqual(stat.S_IMODE(local.stat().st_mode), 0o750 if existing_local else 0o755)
                        self.assertEqual(stat.S_IMODE((local / "bin").stat().st_mode), 0o755)

    def test_default_acl_does_not_widen_new_directory_modes(self):
        setfacl = shutil.which("setfacl", path=os.defpath)
        if setfacl is None:
            self.skipTest("setfacl is needed to exercise default ACL inheritance")
        for existing_local in (False, True):
            with self.subTest(existing_local=existing_local):
                with tempfile.TemporaryDirectory(dir=self.home) as home:
                    local = Path(home) / ".local"
                    if existing_local:
                        local.mkdir()
                        local.chmod(0o2750)
                    acl_parent = local if existing_local else Path(home)
                    with allow_program(setfacl):
                        subprocess.run(
                            [setfacl, "-d", "-m", "u::rwx,g::rwx,o::r-x", acl_parent],
                            cwd=home, env=self.env, check=True, capture_output=True, timeout=10,
                        )
                    with patch.dict(self.env, HOME=home):
                        self.install(umask=0o077).check_returncode()
                    self.assertEqual(stat.S_IMODE(local.stat().st_mode), 0o2750 if existing_local else 0o700)
                    self.assertEqual(stat.S_IMODE((local / "bin").stat().st_mode), 0o700)

    def test_existing_directory_modes_are_preserved(self):
        self.command.parent.mkdir(parents=True)
        self.root.mkdir()
        existing = {self.command.parent.parent: 0o750, self.command.parent: 0o710, self.root: 0o750}
        for directory, mode in existing.items():
            directory.chmod(mode)
        self.install(umask=0o077).check_returncode()
        for directory, mode in existing.items():
            self.assertEqual(stat.S_IMODE(directory.stat().st_mode), mode)

    def test_removed_command_leaves_payload_with_recovery_guidance(self):
        self.install().check_returncode()
        self.command.unlink()
        result = self.install()
        self.assertNotEqual(result.returncode, 0)
        target = self.root / "orchalyst.pyz"
        self.assertIn(os.fsencode(target), result.stderr)
        self.assertIn(b"remove it and rerun the installer", result.stderr)
        self.assertFalse(self.command.is_symlink())
        self.assertEqual(target.read_bytes(), self.app)

    def test_final_call_immediately_follows_the_complete_function(self):
        body, invocation, tail = self.stream.rpartition(b'main "$@"\n')
        self.assertTrue(invocation)
        self.assertEqual(tail, b"")
        self.assertTrue(body.endswith(b"PYTHON\n}\n"))
        self.install(body)
        self.assertFalse(self.root.exists())

    def test_version_mismatch_is_refused_before_installation(self):
        bad = self.stream.replace(f'version = "{__version__}"'.encode(), b'version = "0.0.0"')
        result = self.install(bad)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"Version check failed before installation", result.stderr)
        self.assertFalse(self.command.is_symlink())
        self.assertEqual(list(self.root.iterdir()), [])

    def test_previous_install_and_backup_survive(self):
        self.command.parent.mkdir(parents=True)
        previous = self.home / ".orch-policy"
        (previous / "backups").mkdir(parents=True)
        prior = previous / "orch_policy.py"
        prior.write_text("legacy")
        note = previous / "backups/example.json"
        note.write_text("keep")
        original = self.command.with_name("orch-policy")
        original.symlink_to(prior)
        self.install().check_returncode()
        self.assertEqual(self.command.readlink(), self.root / "orchalyst.pyz")
        self.assertEqual(self.command.read_bytes(), self.app)
        self.assertEqual(original.readlink(), prior)
        self.assertEqual(prior.read_text(), "legacy")
        self.assertEqual(note.read_text(), "keep")

    def test_unrelated_symlink_survives(self):
        self.command.parent.mkdir(parents=True)
        prior = self.home / "other-tool"
        prior.write_text("keep")
        self.command.symlink_to(prior)
        self.assertNotEqual(self.install().returncode, 0)
        self.assertEqual(self.command.readlink(), prior)
        self.assertEqual(prior.read_text(), "keep")

    def test_other_command_survives(self):
        self.command.parent.mkdir(parents=True)
        self.command.write_bytes(b"other command")
        self.assertNotEqual(self.install().returncode, 0)
        self.assertEqual(self.command.read_bytes(), b"other command")

    def test_truncation_and_bad_digest(self):
        self.install(self.stream[: len(self.stream) // 2])
        self.assertFalse(self.root.exists())
        bad = self.stream.replace(hashlib.sha256(self.app).hexdigest().encode(), b"0" * 64)
        self.assertNotEqual(self.install(bad).returncode, 0)
        self.assertFalse(self.root.exists())

    def test_redirected_data_is_refused(self):
        tmp = self.home / "other"
        tmp.mkdir()
        self.root.symlink_to(tmp)
        self.assertNotEqual(self.install().returncode, 0)
        self.assertEqual(list(tmp.iterdir()), [])

    def test_installed_keyboard_menu(self):
        import pty
        import re
        import select
        import time

        self.install().check_returncode()
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        with allow_program(self.command):
            proc = subprocess.Popen(
                [self.command], env=self.env, cwd=self.home, stdin=slave, stdout=slave, stderr=slave
            )

        def wait_for(needle):
            data = b""
            deadline = time.monotonic() + 12
            while time.monotonic() < deadline and proc.poll() is None:
                if select.select([master], [], [], 0.1)[0]:
                    data += os.read(master, 65536)
                    text = re.sub(rb"\x1b\[[0-9;?]*[a-zA-Z]", "".encode(), data)
                    if needle in text:
                        return
            self.fail(f"Terminal did not show {needle!r}: {data[-500:]!r}")

        try:
            wait_for(b"Projects")
            os.write(master, b"\x1b[A\x1b[A\r")
            wait_for(b"inventory")
            os.write(master, b"\x1b")
            wait_for(b"Projects")
            os.write(master, b"q")
            self.assertEqual(proc.wait(timeout=8), 0)
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=5)
