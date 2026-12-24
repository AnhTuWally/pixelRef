"""Which programs are running from pixelRef's own folder, and so stop an update from replacing it.

Windows refuses to rename a folder while a program has a file in it open, and every program of the
standalone copy keeps ``_internal/base_library.zip`` open for as long as it runs. That includes programs
pixelRef did not start and that outlive it: an AI app's ``pixelref-cli.exe mcp``, a ``--batch`` script, or
another pixelRef window. Only Windows needs this; elsewhere nothing is ever reported.

Detection only informs. The one thing that may be ended from here, and only when the user says so, is an AI
app's MCP server (``closable``): it holds no work. Windows and scripts may, so they are left to the user.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

GUI_NAME = "pixelref.exe"
CLI_NAME = "pixelref-cli.exe"
UPDATE_DIR = ".pixelref-update"  # the helper runs from here; it is not in the way


@dataclass(frozen=True)
class RunningProcess:
    pid: int
    name: str
    path: str
    started: int                 # creation time; with the pid it identifies one process for good
    parent_pid: int = 0
    parent_name: str = ""        # empty when the parent has gone
    arguments: tuple[str, ...] = ()

    @property
    def is_window(self) -> bool:
        return self.name.casefold() == GUI_NAME

    @property
    def closable(self) -> bool:
        return self.name.casefold() == CLI_NAME and self.arguments[:1] == ("mcp",)

    def describe(self) -> str:
        if self.is_window:
            what = "another pixelRef window"
        elif self.closable:
            what = "AI assistant connection"
        else:
            what = "pixelRef command" if self.name.casefold() == CLI_NAME else "part of pixelRef"
        by = f", started by {self.parent_name} (PID {self.parent_pid})" if self.parent_name else ""
        return f"{self.name} (PID {self.pid}): {what}{by}"


def describe_all(found: Iterable[RunningProcess]) -> str:
    return "; ".join(p.describe() for p in found)


def _inside(path: str, folders: Iterable[str]) -> bool:
    """Is ``path`` in the installation, outside the updater's own folder?"""
    path = os.path.normcase(path)
    for folder in folders:
        prefix = os.path.normcase(folder).rstrip("\\/") + os.sep
        if path.startswith(prefix):
            return path[len(prefix):].split(os.sep, 1)[0] != UPDATE_DIR
    return False


def select_blocking(running: dict[int, RunningProcess], root: Path, own_pid: int) -> list[RunningProcess]:
    """The processes of ``running`` that will still use ``root`` after process ``own_pid`` has closed.

    What ``own_pid`` started (the Agent panel's programs, web views) closes with it, and what another window
    started closes with that window, so neither is listed. Another window never closes with this one."""
    folders = {str(root), os.path.realpath(root)}
    found = []
    for process in running.values():
        if process.pid == own_pid or not _inside(process.path, folders):
            continue
        covered, current, seen = False, process, {process.pid}
        while not process.is_window:
            parent = running.get(current.parent_pid)
            # a parent started later than its child is another program that got the old one's pid
            if parent is None or parent.pid in seen or parent.started > current.started:
                break
            if parent.pid == own_pid or (parent.is_window and _inside(parent.path, folders)):
                covered = True
                break
            seen.add(parent.pid)
            current = parent
        if not covered:
            found.append(process)
    return sorted(found, key=lambda p: (not p.is_window, p.pid))


def blocking(root: Path, own_pid: int | None = None) -> list[RunningProcess]:
    """Programs that stop the installation at ``root`` from being replaced. Never raises: when Windows can't
    be asked the update goes on, and a file in use still makes it undo itself."""
    if sys.platform != "win32":
        return []
    try:
        return select_blocking(_snapshot(), Path(root), os.getpid() if own_pid is None else own_pid)
    except Exception:  # noqa: BLE001
        return []


def close(process: RunningProcess, timeout: float = 3.0) -> bool:
    """End an AI app's MCP server, on the user's word. True once it has gone. Anything else is refused, and so
    is a pid that belongs to a different program by now."""
    if sys.platform != "win32" or not process.closable:
        return False
    k32 = _kernel32()
    handle = k32.OpenProcess(0x0001 | 0x1000 | 0x00100000, False, process.pid)  # TERMINATE, QUERY_LIMITED, SYNCHRONIZE
    if not handle:
        return not any(p.started == process.started for p in _snapshot().values() if p.pid == process.pid)
    try:
        if (_image_path(k32, handle), _started(k32, handle)) != (process.path, process.started):
            return True  # the one we meant has already gone
        k32.TerminateProcess(handle, 0)
        return k32.WaitForSingleObject(handle, int(timeout * 1000)) == 0
    finally:
        k32.CloseHandle(handle)


# ---- Windows -------------------------------------------------------------------------------------

def _kernel32():
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)  # our own copy: these signatures affect nobody else
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k32.WaitForSingleObject.restype = wintypes.DWORD
    k32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                               ctypes.POINTER(wintypes.DWORD)]
    k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k32.Process32FirstW.argtypes = k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    k32.LocalFree.argtypes = [ctypes.c_void_p]
    return k32


def _image_path(k32, handle) -> str:
    import ctypes
    from ctypes import wintypes

    buffer, size = ctypes.create_unicode_buffer(32768), wintypes.DWORD(32768)
    return buffer.value if k32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)) else ""


def _started(k32, handle) -> int:
    import ctypes
    from ctypes import wintypes

    times = [wintypes.FILETIME() for _ in range(4)]
    if not k32.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
        return 0
    return (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime


def _arguments(k32, handle) -> tuple[str, ...]:
    """The process's command line without the program itself; empty when Windows won't tell."""
    import ctypes
    from ctypes import wintypes

    class UnicodeString(ctypes.Structure):
        _fields_ = [("Length", wintypes.USHORT), ("MaximumLength", wintypes.USHORT), ("Buffer", ctypes.c_void_p)]

    query = ctypes.WinDLL("ntdll").NtQueryInformationProcess
    query.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.ULONG, ctypes.POINTER(wintypes.ULONG)]
    query.restype = ctypes.c_long
    needed = wintypes.ULONG()
    query(handle, 60, None, 0, ctypes.byref(needed))  # ProcessCommandLineInformation (Windows 8.1 and later)
    if not 0 < needed.value < 1 << 20:
        return ()
    buffer = ctypes.create_string_buffer(needed.value)
    if query(handle, 60, buffer, needed.value, ctypes.byref(needed)) != 0:
        return ()
    text = UnicodeString.from_buffer(buffer)
    if not text.Buffer or not text.Length:
        return ()
    line = ctypes.wstring_at(text.Buffer, text.Length // 2)
    split = ctypes.WinDLL("shell32").CommandLineToArgvW
    split.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int)]
    split.restype = ctypes.POINTER(wintypes.LPWSTR)
    count = ctypes.c_int()
    parts = split(line, ctypes.byref(count))
    if not parts:
        return ()
    try:
        return tuple(parts[i] for i in range(1, count.value))
    finally:
        k32.LocalFree(parts)


def _snapshot() -> dict[int, RunningProcess]:
    """Every process this user may look at, by pid. The command line is read for pixelref-cli only."""
    import ctypes
    from ctypes import wintypes

    class Entry(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
                    ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                    ("pcPriClassBase", wintypes.LONG), ("dwFlags", wintypes.DWORD),
                    ("szExeFile", wintypes.WCHAR * 260)]

    k32 = _kernel32()
    snapshot = k32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if snapshot in (None, ctypes.c_void_p(-1).value):
        raise ctypes.WinError(ctypes.get_last_error())
    entries: list[tuple[int, int, str]] = []
    try:
        entry = Entry()
        entry.dwSize = ctypes.sizeof(Entry)
        more = k32.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            entries.append((entry.th32ProcessID, entry.th32ParentProcessID, entry.szExeFile))
            more = k32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        k32.CloseHandle(snapshot)
    names = {pid: name for pid, _, name in entries}
    running: dict[int, RunningProcess] = {}
    for pid, parent, name in entries:
        handle = k32.OpenProcess(0x1000, False, pid) if pid else None  # QUERY_LIMITED_INFORMATION
        if not handle:
            continue
        try:
            path = _image_path(k32, handle)
            arguments = _arguments(k32, handle) if name.casefold() == CLI_NAME else ()
            running[pid] = RunningProcess(pid, name, path, _started(k32, handle), parent, names.get(parent, ""), arguments)
        finally:
            k32.CloseHandle(handle)
    for pid, process in list(running.items()):  # a parent younger than its child only reuses the pid
        parent = running.get(process.parent_pid)
        if parent is not None and parent.started > process.started:
            running[pid] = RunningProcess(pid, process.name, process.path, process.started, 0, "", process.arguments)
    return running
