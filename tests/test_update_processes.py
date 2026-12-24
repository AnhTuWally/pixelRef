"""Programs running from pixelRef's folder while it updates: found, named, waited for, closed when allowed."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
from contextlib import contextmanager
from pathlib import Path

import test_update_install as ti
import test_update_recovery as tr
from harness import needs
from pixelref.core.updates import flow
from pixelref.core.updates import install as ins
from pixelref.core.updates import journal as jr
from pixelref.core.updates import processes as ps
from pixelref.core.updates import recovery as rc
from pixelref.core.updates import staging as st

WINDOWS = sys.platform == "win32"
ROOT = Path(os.path.abspath("install"))


def proc(pid, name, parent=0, started=None, args=(), folder=ROOT, parent_name=""):
    return ps.RunningProcess(pid, name, str(folder / name), started or pid, parent, parent_name, tuple(args))


def pids(*processes, own=10):
    return [p.pid for p in ps.select_blocking({p.pid: p for p in processes}, ROOT, own)]


def test_only_what_outlives_the_app_is_in_the_way():
    elsewhere = ROOT.parent / "claude"
    app = proc(10, "pixelRef.exe")
    outside = [proc(5, "claude.exe", folder=elsewhere), proc(20, "pixelref-cli.exe", 5, args=["mcp"])]
    panel = [proc(30, "claude.exe", 10, folder=elsewhere), proc(31, "pixelref-cli.exe", 30, args=["mcp"])]
    web = proc(32, "QtWebEngineProcess.exe", 10, folder=ROOT / "_internal" / "PySide6")
    assert pids(app, *outside, *panel, web) == [20]  # the panel's and the web view close with the app
    # a window opened from this one stays; what that window started closes with it
    window = [proc(40, "pixelRef.exe", 10), proc(41, "claude.exe", 40, folder=elsewhere), proc(42, "pixelref-cli.exe", 41)]
    assert pids(app, *window, *outside) == [40, 20]  # windows first
    # the updater's own copy, a neighbour folder with a similar name and other installs are not in the way
    assert pids(app, proc(50, "pixelref-updater.exe", folder=ROOT / ".pixelref-update" / "helper" / "x"),
                proc(51, "pixelref-cli.exe", folder=ROOT.parent / "install2")) == []
    # a "parent" younger than its child only reuses the pid; a parent loop ends
    assert pids(proc(10, "pixelRef.exe", started=99), proc(20, "pixelref-cli.exe", 10)) == [20]
    assert pids(proc(20, "a.exe", 21, started=1), proc(21, "b.exe", 20, started=1)) == [20, 21]


def test_only_ai_connections_may_be_closed():
    assert proc(1, "pixelref-cli.exe", args=["mcp"]).closable
    for other in (proc(1, "pixelRef.exe", args=["mcp"]), proc(1, "pixelref-cli.exe", args=["--batch", "mcp"]),
                  proc(1, "pixelref-cli.exe")):  # unsaved boards, a running script, unknown: never ended
        assert not other.closable and ps.close(other) is False
    text = proc(7, "pixelref-cli.exe", 5, args=["mcp"], parent_name="claude.exe").describe()
    assert text == "pixelref-cli.exe (PID 7): AI assistant connection, started by claude.exe (PID 5)"


def fails(call):
    try:
        call()
    except ins.InstallError as exc:
        return str(exc)
    raise AssertionError("expected an InstallError")


@contextmanager
def server(root, *args):
    """A real program running from ``root`` as pixelref-cli.exe: cmd.exe waits on its stdin like the MCP server."""
    exe = root / "pixelref-cli.exe"
    child = subprocess.Popen([str(exe), *args], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        yield child
    finally:
        child.stdin.close()
        child.wait(10)


def install_with_cli():
    shell = Path(os.environ["SystemRoot"]) / "System32" / "cmd.exe"
    return ti.make_install(old={**ti.OLD, "pixelref-cli.exe": shell.read_bytes()})


@needs(WINDOWS, "Windows only")
def test_windows_update_names_an_outside_server_and_works_once_it_is_closed():
    root = install_with_cli()
    tx, before = ti.stage(root), ti.tree(root)
    with server(root, "mcp") as child:
        found = ps.blocking(root, own_pid=0)
        assert [p.pid for p in found] == [child.pid] and found[0].closable and found[0].parent_pid == os.getpid()
        assert ps.blocking(root) == []  # our own child closes with us
        launcher, saved = ti.Launcher(), ins.blocking
        ins.blocking = lambda r: ps.blocking(r, own_pid=0)  # the helper is not the server's parent, this test is
        try:
            message = fails(lambda: ti.run(root, tx, launcher=launcher, blocker_wait=0.3))
        finally:
            ins.blocking = saved
        assert f"PID {child.pid}" in message
        assert ti.tree(root) == before and jr.read_journal(st.update_directory(root)) is None
        assert launcher.calls == [(root, "")]  # the version they had is running again
        outcome = flow.last_update_result(root)
        assert outcome["state"] == "NOT_INSTALLED" and f"PID {child.pid}" in outcome["text"]
        stale = ps.RunningProcess(**{**found[0].__dict__, "started": 1})
        assert ps.close(stale) and child.poll() is None  # a reused pid is never ended
        assert ps.close(found[0]) and child.wait(5) == 0 and ps.blocking(root, own_pid=0) == []
    assert ti.run(root, tx).state == "PENDING_HEALTH_CHECK"
    assert flow.last_update_result(root) is None  # the old failure is forgotten


@needs(WINDOWS, "Windows only")
def test_windows_scripts_are_found_but_never_ended():
    root = install_with_cli()
    with server(root, "--batch", "my script.py") as child:
        found = ps.blocking(root, own_pid=0)
        assert [p.arguments for p in found] == [("--batch", "my script.py")]
        assert not ps.close(found[0]) and child.poll() is None


@needs(WINDOWS, "Windows only")
def test_windows_a_file_in_use_is_waited_for_then_explained():
    root = ti.make_install()
    tx = ti.stage(root)
    handle = open(root / "_internal" / "base.dll", "rb")
    threading.Timer(0.5, handle.close).start()  # a program that is just closing
    assert ti.run(root, tx).state == "PENDING_HEALTH_CHECK"

    root = ti.make_install()
    tx, before = ti.stage(root), ti.tree(root)
    saved, ins.RENAME_RETRY_SECONDS = ins.RENAME_RETRY_SECONDS, 0.3
    try:
        with open(root / "_internal" / "base.dll", "rb"):
            message = fails(lambda: ti.run(root, tx))
    finally:
        ins.RENAME_RETRY_SECONDS = saved
    assert "undone" in message and ti.tree(root) == before
    journal = jr.read_journal(st.update_directory(root))
    assert journal.state == "ROLLED_BACK" and journal.failure_reason.startswith("_internal: ")
    assert "_internal: " in flow.last_update_result(root)["text"]


def test_a_blocked_rollback_says_why_and_leaves_the_app_running():
    root, _ = tr.committed_install()
    before, launcher = ti.tree(root), ti.Launcher()
    shutil.rmtree(next((st.update_directory(root) / "backup").iterdir()))
    message = fails(lambda: rc.rollback_previous(root, platform=ti.WIN, enabled=True, alive=lambda p: False, launcher=launcher))
    assert "backup is missing" in message and launcher.calls == [(root, "")] and ti.tree(root) == before
    assert "backup is missing" in flow.last_update_result(root)["text"]
