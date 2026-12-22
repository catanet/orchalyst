"""One apply per project at a time, across processes, without ever guessing at staleness."""

import io
import json
import os
import shutil
import stat
import subprocess
import sys
import unittest
from argparse import Namespace
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from tests import allow_program
from orchalyst import cli, core
from tests.helpers import child_env, temp_env, written
from tests.test_policy import Fixture

ROOT = Path(__file__).resolve().parents[1]
HOLDER = """
import os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from orchalyst import core, files
core.ROOT = Path(sys.argv[2])
if sys.argv[4] == "note":
    with core.apply_lock(sys.argv[3]):
        print("locked", flush=True)
        sys.stdin.read()
else:
    # Hold the lock the way an apply does between acquiring it and writing its note.
    fd = os.open(core.lock_path(sys.argv[3]), os.O_RDWR)
    files.take_lock(fd)
    print("locked", flush=True)
    sys.stdin.read()
"""
# A real apply, paused inside the lock at its first project read or its final settings write.
PAUSED = """
import sys
from argparse import Namespace
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import tests
from orchalyst import core
from tests.test_policy import Fixture
core.ROOT = Path(sys.argv[2])
action, stage = sys.argv[3], sys.argv[4]


class Paused(Fixture):
    def pause(self, where):
        if where == stage:
            print("paused", flush=True)
            sys.stdin.readline()

    def project(self, pid):
        self.pause("read")
        return super().project(pid)

    def call(self, name, **kw):
        if name == "project.configure":
            self.pause("write")
        return super().call(name, **kw)


core.Host = Paused
args = Namespace(project="p", action=action, apply=True, align_idle=False, backup="unused.json")
try:
    core.setup(args)
except core.Issue:
    pass
"""
SINCE = "2026-01-02T03:04:05Z"
POSIX = unittest.skipUnless(os.name == "posix", "POSIX modes, umask and symlinks")


class LockTests(unittest.TestCase):
    """Windows runs these too, against the msvcrt byte-range lock."""

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.home = stack.enter_context(temp_env())
        self.h = Fixture()
        self.host = stack.enter_context(patch.object(core, "Host", return_value=self.h))

    def spawn(self, code, *args, ready):
        with allow_program(sys.executable):
            proc = subprocess.Popen(
                [sys.executable, "-I", "-S", "-B", "-c", code, str(ROOT), str(core.ROOT), *args],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                env=child_env(self.home),
            )
        self.addCleanup(self.stop, proc)
        assert proc.stdout is not None
        for line in proc.stdout:
            if line.rstrip(b"\r\n") == ready:  # Windows text output ends lines with CRLF.
                return proc
        self.fail(f"The child process ended before printing {ready!r}")

    def hold(self, project="p", note="note"):
        """Hold the apply lock in a separate process until it is released or killed."""
        return self.spawn(HOLDER, project, note, ready=b"locked")

    def stop(self, proc):
        if proc.poll() is None:
            proc.kill()
        proc.wait(5)
        for pipe in (proc.stdin, proc.stdout):
            if pipe is not None:
                pipe.close()

    def release(self, proc):
        assert proc.stdin is not None
        proc.stdin.close()
        self.assertEqual(proc.wait(5), 0)

    def apply(self, apply=True, action="setup"):
        with redirect_stdout(io.StringIO()):
            return core.setup(
                Namespace(project="p", action=action, align_idle=False, apply=apply, backup="unused.json")
            )

    def contended(self):
        with self.assertRaisesRegex(core.Issue, "Another orchalyst apply for p is in progress") as caught:
            self.apply()
        return str(caught.exception)

    def test_a_second_process_cannot_apply_while_one_holds_the_lock(self):
        holder = self.hold()
        before = self.h.p["config"]
        message = self.contended()
        self.assertIn(f"Its lock file last recorded process {holder.pid}, started ", message)
        self.assertIn("confirm that process is still an orchalyst apply before you stop it", message)
        self.assertIs(self.h.p["config"], before)
        self.assertEqual(written(core.ROOT), [])
        # A preview reads only, so it needs no lock.
        self.assertEqual(self.apply(apply=False), 0)
        self.release(holder)
        self.assertEqual(core.lock_path("p").read_bytes(), b"")
        self.assertEqual(self.apply(), 0)
        self.assertIsNot(self.h.p["config"], before)
        self.assertEqual(len(list(core.ROOT.glob("backups/*.json"))), 1)

    def test_a_paused_apply_keeps_every_other_apply_out(self):
        stages = (("setup", "read"), ("setup", "write"), ("restore", "read"), ("clear-pending", "read"))
        for action, stage in stages:
            with self.subTest(action=action, stage=stage):
                child = self.spawn(PAUSED, action, stage, ready=b"paused")
                self.host.reset_mock()
                self.contended()
                self.host.assert_not_called()
                assert child.stdin is not None
                child.stdin.write(b"\n")
                child.stdin.close()
                self.assertEqual(child.wait(5), 0)

    def test_the_cli_refuses_with_exit_three_and_a_remedy(self):
        holder = self.hold()
        out, err = io.StringIO(), io.StringIO()
        argv = ["orchalyst", "setup", "p", "--apply"]
        with patch.object(sys, "argv", argv), redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(cli.main(), 3)
        self.assertIn(f"last recorded process {holder.pid}", err.getvalue())
        self.assertIn("Wait for it to finish, then preview again. Nothing was changed.", err.getvalue())
        self.assertEqual(out.getvalue(), "")

    def test_a_stale_note_is_never_reported_as_the_holder(self):
        core.ROOT.mkdir(mode=0o700)
        core.lock_path("p").write_text(json.dumps({"pid": 4242, "since": SINCE}), encoding="utf-8")
        holder = self.hold(note="bare")
        message = self.contended()
        self.assertNotIn(str(holder.pid), message)
        self.assertIn(f"Its lock file last recorded process 4242, started {SINCE}; confirm", message)

    def test_malformed_notes_name_no_process(self):
        notes = (
            b"",
            b"{",
            b"\xff",
            b"[" * 3000,
            json.dumps({"pid": 1e400, "since": SINCE}).encode(),
            json.dumps({"pid": True, "since": SINCE}).encode(),
            json.dumps({"pid": -4, "since": SINCE}).encode(),
            json.dumps({"pid": "4242", "since": SINCE}).encode(),
            json.dumps({"pid": 1 << 40, "since": SINCE}).encode(),
            json.dumps([4242]).encode(),
            json.dumps({"pid": 4242, "since": "yesterday"}).encode(),
            json.dumps({"pid": 4242}).encode(),
            *(
                json.dumps({"pid": 123, "since": impossible}).encode()
                for impossible in (
                    "2026-02-29T03:04:05Z",
                    "2026-01-02T25:04:05Z",
                    "2026-01-02T03:60:05Z",
                    "2026-01-02T03:04:60Z",
                    "0000-00-00T00:00:00Z",
                )
            ),
        )
        core.ROOT.mkdir(mode=0o700)
        core.lock_path("p").touch()
        self.hold(note="bare")
        for note in notes:
            with self.subTest(note=note[:20]):
                core.lock_path("p").write_bytes(note)
                message = self.contended()
                self.assertNotIn("last recorded", message)
                self.assertTrue(message.endswith("preview again. Nothing was changed."))
        # A real leap day is a valid time.
        core.lock_path("p").write_text(json.dumps({"pid": 123, "since": "2024-02-29T03:04:05Z"}))
        self.assertIn("last recorded process 123, started 2024-02-29T03:04:05Z", self.contended())

    def test_a_crashed_holder_leaves_no_lock(self):
        holder = self.hold()
        holder.kill()  # SIGKILL or TerminateProcess: no cleanup code runs in the holder.
        self.assertNotEqual(holder.wait(5), 0)
        self.assertTrue(core.lock_path("p").exists())
        self.assertEqual(self.apply(), 0)

    def test_projects_do_not_share_a_lock(self):
        self.hold("other")
        self.assertEqual(self.apply(), 0)

    def test_a_failed_apply_releases_the_lock(self):
        with patch.object(core, "write_config", side_effect=core.Issue("Synthetic write refused.")):
            with self.assertRaisesRegex(core.Issue, "Synthetic"):
                self.apply()
        self.hold()

    @POSIX
    def test_lock_file_is_private_under_any_umask_and_reusable(self):
        lock = core.lock_path("p")
        for mask in (0o077, 0o277, 0o022):
            with self.subTest(umask=oct(mask)):
                lock.unlink(missing_ok=True)
                previous = os.umask(mask)
                try:
                    with core.apply_lock("p"):
                        self.assertEqual(stat.S_IMODE(lock.stat().st_mode), 0o600)
                finally:
                    os.umask(previous)
                inode = lock.stat().st_ino
                self.assertEqual(self.apply(), 0)
                self.assertEqual(lock.stat().st_ino, inode)
                self.assertEqual(stat.S_IMODE(lock.stat().st_mode), 0o600)
                self.assertEqual(stat.S_IMODE(core.ROOT.stat().st_mode), 0o700)

    @POSIX
    def test_existing_lock_files_are_tightened_or_repaired_in_place(self):
        core.ROOT.mkdir(mode=0o700)
        lock = core.lock_path("p")
        for mode in (0o644, 0o400, 0o200, 0o000):
            with self.subTest(mode=oct(mode)):
                lock.touch()
                lock.chmod(mode)
                inode = lock.stat().st_ino
                self.assertEqual(self.apply(), 0)
                self.assertEqual(stat.S_IMODE(lock.stat().st_mode), 0o600)
                self.assertEqual(lock.stat().st_ino, inode)

    @POSIX
    def test_an_unopenable_lock_shared_with_others_is_refused_unchanged(self):
        core.ROOT.mkdir(mode=0o700)
        lock = core.lock_path("p")
        lock.touch()
        for mode in (0o444, 0o440, 0o404):
            with self.subTest(mode=oct(mode)):
                lock.chmod(mode)
                with self.assertRaisesRegex(core.Issue, r"readable and writable by your user only \(chmod 600\)"):
                    self.apply()
                self.assertEqual(stat.S_IMODE(lock.stat().st_mode), mode)
                self.host.assert_not_called()

    @POSIX
    def test_a_new_state_folder_is_private_under_any_umask(self):
        for mask in (0o077, 0o277, 0o022):
            with self.subTest(umask=oct(mask)):
                shutil.rmtree(core.ROOT, ignore_errors=True)
                self.host.return_value = Fixture()
                previous = os.umask(mask)
                try:
                    self.assertEqual(self.apply(), 0)
                finally:
                    os.umask(previous)
                for folder in (core.ROOT, core.ROOT / "backups"):
                    self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o700)
                self.assertEqual(len(list(core.ROOT.glob("backups/*.json"))), 1)
                # A retry under the usual umask still takes the lock and completes.
                self.assertEqual(self.apply(), 0)

    @POSIX
    def test_an_existing_state_folder_keeps_its_mode(self):
        core.ROOT.mkdir()
        core.ROOT.chmod(0o750)
        self.assertEqual(self.apply(), 0)
        self.assertEqual(stat.S_IMODE(core.ROOT.stat().st_mode), 0o750)

    @POSIX
    def test_symlinks_in_the_lock_path_are_refused(self):
        target = self.home / "target"
        target.write_text("keep")
        core.ROOT.mkdir(mode=0o700)
        core.lock_path("p").symlink_to(target)
        with self.assertRaisesRegex(core.Issue, "Refusing a symlink in the apply lock path"):
            self.apply()
        self.assertEqual(target.read_text(), "keep")
        core.lock_path("p").unlink()
        core.ROOT.rmdir()
        elsewhere = self.home / "elsewhere"
        elsewhere.mkdir()
        core.ROOT.symlink_to(elsewhere)
        with self.assertRaisesRegex(core.Issue, "Refusing a symlink in the apply lock path"):
            self.apply()
        self.assertEqual(list(elsewhere.iterdir()), [])
