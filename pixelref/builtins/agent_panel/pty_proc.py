"""A program running in a pseudo-terminal (Linux PTY or Windows ConPTY), read and written from the
GUI thread.

The program sees a real terminal (``isatty`` is true, colours, cursor keys, window size), so an
interactive command-line app such as Claude Code runs exactly as it does in a terminal window.

* Output arrives through ``output(bytes)``: on Linux a ``QSocketNotifier`` watches the terminal's
  master side; on Windows a reader thread reads the ConPTY output pipe and forwards chunks to the
  GUI thread.
* ``write(bytes)`` types into the program; ``resize(cols, rows)`` tells it the window's new size.
* ``terminate()`` asks politely first (types ``/exit`` and Enter, which ends a Claude Code session
  cleanly), then sends SIGTERM (or terminates on Windows), then SIGKILL.
* ``finished(exit_code)`` comes once, after the program has exited and its last output was read.
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import threading
from collections.abc import Mapping, Sequence
from typing import Any

from PySide6.QtCore import QCoreApplication, QEvent, QObject, QSocketNotifier, Qt, QTimer, Signal

if sys.platform.startswith("linux"):  # imported here, not in the child after fork (import locks)
    import fcntl
    import struct
    import termios
else:  # pragma: no cover - other systems
    fcntl = struct = termios = None  # type: ignore[assignment]

READ_SIZE = 65536


def _win_conpty_available() -> bool:
    if sys.platform != "win32":
        return False
    try:
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        return hasattr(kernel32, "CreatePseudoConsole")
    except OSError:
        return False


def available() -> bool:
    """Whether programs can run in a pseudo-terminal on this system (Linux or Windows 10+)."""
    if sys.platform.startswith("linux"):
        return termios is not None
    if sys.platform == "win32":
        return _win_conpty_available()
    return False


def terminal_env(base: Mapping[str, str] | None = None, *, unset: Sequence[str] = ("CLAUDECODE",),
                 extra: Mapping[str, str] | None = None) -> dict[str, str]:
    """The environment for the program: the app's own, as a colour terminal.

    In the standalone build PyInstaller points ``LD_LIBRARY_PATH`` at the app's bundled libraries,
    which a program started from it must not use: the original value is put back."""
    env = dict(os.environ if base is None else base)
    if getattr(sys, "frozen", False):
        original = env.pop("LD_LIBRARY_PATH_ORIG", None)
        if original is not None:
            env["LD_LIBRARY_PATH"] = original
        else:
            env.pop("LD_LIBRARY_PATH", None)
    env["TERM"] = "xterm-256color"
    env["COLORTERM"] = "truecolor"
    for key in unset:
        env.pop(key, None)
    if extra:
        env.update(extra)
    return env


def _set_controlling_terminal() -> None:  # pragma: no cover - runs in the child process
    # The child is already a session leader (start_new_session) with the terminal as fds 0-2:
    # make it the session's controlling terminal, so Ctrl+C reaches it as SIGINT and the
    # program can open /dev/tty.
    fcntl.ioctl(0, termios.TIOCSCTTY, 0)


def _env_block_win32(env: Mapping[str, str]) -> bytes:
    """UTF-16LE double-null-terminated environment block for ``CreateProcessW``."""
    # Sort case-insensitively as Windows expects, deduplicating keys keeping the last value.
    dedup: dict[str, tuple[str, str]] = {}
    for k, v in env.items():
        if k and "=" not in k and "\0" not in k and "\0" not in str(v):
            dedup[k.upper()] = (str(k), str(v))
    items = [f"{k}={v}" for _, (k, v) in sorted(dedup.items())]
    return ("\0".join(items) + "\0\0").encode("utf-16le")


class _WinConPty:
    """Minimal pure-ctypes wrapper around the Windows ConPTY API (Windows 10 1809+ / 11)."""

    def __init__(self, argv: Sequence[str], cwd: str | os.PathLike[str] | None,
                 env: Mapping[str, str], cols: int, rows: int,
                 on_output: Any) -> None:
        import ctypes
        from ctypes import wintypes

        self._ctypes = ctypes
        self._wintypes = wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._k32 = k32

        class COORD(ctypes.Structure):
            _fields_ = [("X", wintypes.SHORT), ("Y", wintypes.SHORT)]

        class SECURITY_ATTRIBUTES(ctypes.Structure):
            _fields_ = [
                ("nLength", wintypes.DWORD),
                ("lpSecurityDescriptor", ctypes.c_void_p),
                ("bInheritHandle", wintypes.BOOL),
            ]

        class STARTUPINFOW(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("lpReserved", wintypes.LPWSTR),
                ("lpDesktop", wintypes.LPWSTR),
                ("lpTitle", wintypes.LPWSTR),
                ("dwX", wintypes.DWORD),
                ("dwY", wintypes.DWORD),
                ("dwXSize", wintypes.DWORD),
                ("dwYSize", wintypes.DWORD),
                ("dwXCountChars", wintypes.DWORD),
                ("dwYCountChars", wintypes.DWORD),
                ("dwFillAttribute", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD),
                ("wShowWindow", wintypes.WORD),
                ("cbReserved2", wintypes.WORD),
                ("lpReserved2", ctypes.POINTER(wintypes.BYTE)),
                ("hStdInput", wintypes.HANDLE),
                ("hStdOutput", wintypes.HANDLE),
                ("hStdError", wintypes.HANDLE),
            ]

        class STARTUPINFOEXW(ctypes.Structure):
            _fields_ = [
                ("StartupInfo", STARTUPINFOW),
                ("lpAttributeList", ctypes.c_void_p),
            ]

        class PROCESS_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("hProcess", wintypes.HANDLE),
                ("hThread", wintypes.HANDLE),
                ("dwProcessId", wintypes.DWORD),
                ("dwThreadId", wintypes.DWORD),
            ]

        self._COORD = COORD
        k32.CreatePipe.argtypes = [
            ctypes.POINTER(wintypes.HANDLE), ctypes.POINTER(wintypes.HANDLE),
            ctypes.POINTER(SECURITY_ATTRIBUTES), wintypes.DWORD,
        ]
        k32.CreatePipe.restype = wintypes.BOOL
        k32.CreatePseudoConsole.argtypes = [
            COORD, wintypes.HANDLE, wintypes.HANDLE, wintypes.DWORD,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        k32.CreatePseudoConsole.restype = ctypes.c_long  # HRESULT
        k32.ResizePseudoConsole.argtypes = [ctypes.c_void_p, COORD]
        k32.ResizePseudoConsole.restype = ctypes.c_long
        k32.ClosePseudoConsole.argtypes = [ctypes.c_void_p]
        k32.ClosePseudoConsole.restype = None
        k32.InitializeProcThreadAttributeList.argtypes = [
            ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.c_size_t),
        ]
        k32.InitializeProcThreadAttributeList.restype = wintypes.BOOL
        k32.UpdateProcThreadAttribute.argtypes = [
            ctypes.c_void_p, wintypes.DWORD, ctypes.c_size_t, ctypes.c_void_p,
            ctypes.c_size_t, ctypes.c_void_p, ctypes.c_void_p,
        ]
        k32.UpdateProcThreadAttribute.restype = wintypes.BOOL
        k32.DeleteProcThreadAttributeList.argtypes = [ctypes.c_void_p]
        k32.DeleteProcThreadAttributeList.restype = None
        k32.CreateProcessW.argtypes = [
            wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.c_void_p, ctypes.c_void_p,
            wintypes.BOOL, wintypes.DWORD, ctypes.c_void_p, wintypes.LPCWSTR,
            ctypes.POINTER(STARTUPINFOEXW), ctypes.POINTER(PROCESS_INFORMATION),
        ]
        k32.CreateProcessW.restype = wintypes.BOOL
        k32.WriteFile.argtypes = [
            wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p,
        ]
        k32.WriteFile.restype = wintypes.BOOL
        k32.ReadFile.argtypes = [
            wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p,
        ]
        k32.ReadFile.restype = wintypes.BOOL
        k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        k32.WaitForSingleObject.restype = wintypes.DWORD
        k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        k32.GetExitCodeProcess.restype = wintypes.BOOL
        k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
        k32.TerminateProcess.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL

        PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE = 0x00020016
        EXTENDED_STARTUPINFO_PRESENT = 0x00080000
        CREATE_UNICODE_ENVIRONMENT = 0x00000400
        STARTF_USESTDHANDLES = 0x00000100

        self._hpc: ctypes.c_void_p | None = None
        self._in_write: Any = None
        self._out_read: Any = None
        self._hproc: Any = None
        self.pid: int = 0
        self._closed = False
        self._write_lock = threading.Lock()
        self._on_output = on_output
        self._reader: threading.Thread | None = None

        if not argv:
            raise OSError("Empty command")
        cmd = list(argv)
        exe = cmd[0]
        resolved = shutil.which(exe, path=env.get("PATH")) if not os.path.isabs(exe) else exe
        if resolved is None:
            raise FileNotFoundError(f"Program not found: {exe}")
        cmd[0] = resolved
        if resolved.lower().endswith((".cmd", ".bat")):
            cmd = [env.get("COMSPEC", "cmd.exe"), "/c", *cmd]
        cmdline = subprocess.list2cmdline(cmd)

        sa = SECURITY_ATTRIBUTES(ctypes.sizeof(SECURITY_ATTRIBUTES), None, False)
        in_read = wintypes.HANDLE()
        in_write = wintypes.HANDLE()
        out_read = wintypes.HANDLE()
        out_write = wintypes.HANDLE()
        if not k32.CreatePipe(ctypes.byref(in_read), ctypes.byref(in_write), ctypes.byref(sa), 0):
            raise OSError(f"CreatePipe (in) failed (WinError {ctypes.get_last_error()})")
        if not k32.CreatePipe(ctypes.byref(out_read), ctypes.byref(out_write), ctypes.byref(sa), 0):
            k32.CloseHandle(in_read)
            k32.CloseHandle(in_write)
            raise OSError(f"CreatePipe (out) failed (WinError {ctypes.get_last_error()})")

        hpc = ctypes.c_void_p()
        hr = k32.CreatePseudoConsole(COORD(max(1, cols), max(1, rows)), in_read, out_write, 0, ctypes.byref(hpc))
        if hr != 0:
            for h in (in_read, in_write, out_read, out_write):
                k32.CloseHandle(h)
            raise OSError(f"CreatePseudoConsole failed (HRESULT 0x{hr & 0xFFFFFFFF:08x})")

        attr_size = ctypes.c_size_t(0)
        k32.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(attr_size))
        attr_buf = ctypes.create_string_buffer(attr_size.value)
        attr_list = ctypes.cast(attr_buf, ctypes.c_void_p)
        if not k32.InitializeProcThreadAttributeList(attr_list, 1, 0, ctypes.byref(attr_size)):
            k32.ClosePseudoConsole(hpc)
            for h in (in_read, in_write, out_read, out_write):
                k32.CloseHandle(h)
            raise OSError(f"InitializeProcThreadAttributeList failed (WinError {ctypes.get_last_error()})")

        attr_initialized = True
        try:
            if not k32.UpdateProcThreadAttribute(
                attr_list, 0, PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE,
                hpc, ctypes.sizeof(ctypes.c_void_p), None, None,
            ):
                raise OSError(f"UpdateProcThreadAttribute failed (WinError {ctypes.get_last_error()})")

            si = STARTUPINFOEXW()
            si.StartupInfo.cb = ctypes.sizeof(STARTUPINFOEXW)
            si.lpAttributeList = attr_list
            # Explicitly no standard handles, so the program takes the pseudo-console's. Otherwise, when
            # pixelRef itself runs with its output redirected, Windows hands it those and it has no terminal.
            si.StartupInfo.dwFlags = STARTF_USESTDHANDLES
            pi = PROCESS_INFORMATION()
            cmdline_buf = ctypes.create_unicode_buffer(cmdline)
            env_buf = ctypes.create_string_buffer(_env_block_win32(env))
            cwd_str = str(cwd) if cwd is not None else None
            flags = EXTENDED_STARTUPINFO_PRESENT | CREATE_UNICODE_ENVIRONMENT
            if not k32.CreateProcessW(
                None, cmdline_buf, None, None, False, flags,
                env_buf, cwd_str, ctypes.byref(si), ctypes.byref(pi),
            ):
                raise OSError(f"CreateProcessW failed (WinError {ctypes.get_last_error()})")
            k32.CloseHandle(pi.hThread)
        except BaseException:
            if attr_initialized:
                k32.DeleteProcThreadAttributeList(attr_list)
            k32.ClosePseudoConsole(hpc)
            for h in (in_read, in_write, out_read, out_write):
                k32.CloseHandle(h)
            raise
        else:
            k32.DeleteProcThreadAttributeList(attr_list)
            k32.CloseHandle(in_read)
            k32.CloseHandle(out_write)

        self._hpc = hpc
        self._in_write = in_write
        self._out_read = out_read
        self._hproc = pi.hProcess
        self.pid = int(pi.dwProcessId)
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()

    def _read_loop(self) -> None:
        ctypes = self._ctypes
        wintypes = self._wintypes
        k32 = self._k32
        buf = ctypes.create_string_buffer(READ_SIZE)
        read_n = wintypes.DWORD(0)
        while self._out_read is not None:
            handle = self._out_read
            if handle is None:
                break
            ok = k32.ReadFile(handle, buf, READ_SIZE, ctypes.byref(read_n), None)
            if not ok or read_n.value == 0:
                break
            chunk = buf.raw[:read_n.value]
            if chunk:
                self._on_output(chunk)

    def write(self, data: bytes) -> None:
        if not data or self._closed or self._in_write is None:
            return
        ctypes = self._ctypes
        wintypes = self._wintypes
        written = wintypes.DWORD(0)
        with self._write_lock:
            handle = self._in_write
            if handle is None:
                return
            view = memoryview(data)
            while view:
                chunk = bytes(view)
                if not self._k32.WriteFile(handle, chunk, len(chunk), ctypes.byref(written), None):
                    return
                if written.value == 0:
                    return
                view = view[written.value:]

    def resize(self, cols: int, rows: int) -> None:
        if self._closed or self._hpc is None:
            return
        self._k32.ResizePseudoConsole(self._hpc, self._COORD(max(1, cols), max(1, rows)))

    def poll(self) -> int | None:
        if self._hproc is None:
            return 0
        WAIT_OBJECT_0 = 0
        if self._k32.WaitForSingleObject(self._hproc, 0) != WAIT_OBJECT_0:
            return None
        code = self._wintypes.DWORD(0)
        if not self._k32.GetExitCodeProcess(self._hproc, self._ctypes.byref(code)):
            return -1
        return int(code.value)

    def wait(self, timeout: float | None = None) -> int:
        if self._hproc is None:
            return 0
        WAIT_OBJECT_0 = 0
        INFINITE = 0xFFFFFFFF
        ms = INFINITE if timeout is None else max(0, int(timeout * 1000))
        res = self._k32.WaitForSingleObject(self._hproc, ms)
        if res != WAIT_OBJECT_0:
            raise subprocess.TimeoutExpired("conpty", timeout or 0.0)
        code = self._wintypes.DWORD(0)
        if not self._k32.GetExitCodeProcess(self._hproc, self._ctypes.byref(code)):
            return -1
        return int(code.value)

    def terminate(self) -> None:
        if self._hproc is None:
            return
        if self.poll() is None:
            self._k32.TerminateProcess(self._hproc, 1)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        hpc, self._hpc = self._hpc, None
        if hpc is not None:
            self._k32.ClosePseudoConsole(hpc)
        with self._write_lock:
            in_w, self._in_write = self._in_write, None
        if in_w is not None:
            self._k32.CloseHandle(in_w)
        reader, self._reader = self._reader, None
        if reader is not None and reader is not threading.current_thread():
            reader.join(timeout=0.3)
        out_r, self._out_read = self._out_read, None
        if out_r is not None:
            self._k32.CloseHandle(out_r)
        hproc, self._hproc = self._hproc, None
        if hproc is not None:
            self._k32.CloseHandle(hproc)


class PtyProcess(QObject):
    """One program in a pseudo-terminal (see the module docstring)."""

    output = Signal(bytes)
    finished = Signal(int)
    _win_output = Signal(bytes)

    EXIT_TEXT = b"/exit\r"
    GRACE_MS = 3000  # after /exit, before SIGTERM
    KILL_MS = 2000  # after SIGTERM, before SIGKILL
    POLL_MS = 250  # how often to check whether it exited (a grandchild may keep the terminal open)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._fd: int | None = None
        self._proc: subprocess.Popen[bytes] | None = None
        self._win: _WinConPty | None = None
        self._notifier: QSocketNotifier | None = None
        self._size = (80, 24)
        self._done = False
        self._exit_text: bytes = self.EXIT_TEXT
        self._win_output.connect(self.output, Qt.QueuedConnection)
        self._poll = QTimer(self)
        self._poll.setInterval(self.POLL_MS)
        self._poll.timeout.connect(self._check_exit)
        # Persistent single-shot timers bound to methods: a timer made per terminate() and
        # deleted with deleteLater crashed PySide 6.12 (bus error when the deferred delete ran).
        self._term_timer = self._single_shot(self._send_sigterm)
        self._kill_timer = self._single_shot(self._send_sigkill)

    # ---- State ---------------------------------------------------------------------------

    @property
    def running(self) -> bool:
        return (self._proc is not None or self._win is not None) and not self._done

    @property
    def pid(self) -> int | None:
        if self._win is not None:
            return self._win.pid
        return self._proc.pid if self._proc is not None else None

    @property
    def size(self) -> tuple[int, int]:
        return self._size

    # ---- Start ---------------------------------------------------------------------------

    def start(self, argv: Sequence[str], cwd: str | os.PathLike[str] | None = None,
              env: Mapping[str, str] | None = None, cols: int = 80, rows: int = 24,
              exit_text: bytes | None = None) -> None:
        """Run ``argv`` in a new pseudo-terminal of ``cols`` x ``rows``. Raises OSError when the
        program can't be started (not found, not executable, no such folder)."""
        if not available():
            raise OSError("Programs can't run in a terminal on this system yet")
        if self.running:
            raise RuntimeError("A program is already running in this terminal")
        self._cleanup()
        self._exit_text = self.EXIT_TEXT if exit_text is None else exit_text
        self._size = (max(1, int(cols)), max(1, int(rows)))
        run_env = terminal_env() if env is None else dict(env)
        if sys.platform == "win32":
            self._win = _WinConPty(argv, cwd, run_env, self._size[0], self._size[1], self._win_output.emit)
            self._done = False
            self._poll.start()
            return
        master, slave = os.openpty()
        try:
            self._set_winsize(slave, *self._size)
            proc = subprocess.Popen(  # noqa: S603  (argv comes from the app, never from a shell string)
                list(argv), stdin=slave, stdout=slave, stderr=slave, cwd=cwd,
                env=run_env,
                start_new_session=True, preexec_fn=_set_controlling_terminal, close_fds=True)
        except BaseException:
            os.close(master)
            os.close(slave)
            raise
        os.close(slave)  # the child has its own copy: EOF on the master once it (and its children) exit
        os.set_blocking(master, False)
        self._fd, self._proc, self._done = master, proc, False
        self._notifier = QSocketNotifier(master, QSocketNotifier.Read, self)
        self._notifier.activated.connect(self._read)
        self._poll.start()

    # ---- Input ---------------------------------------------------------------------------

    def write(self, data: bytes) -> None:
        """Type ``data`` into the program (ignored once it has exited)."""
        if self._done or not data:
            return
        if self._win is not None:
            self._win.write(data)
            return
        if self._fd is None:
            return
        view = memoryview(data)
        waits = 0
        while view:
            try:
                written = os.write(self._fd, view)
            except BlockingIOError:
                # The program isn't reading yet (a big paste): wait a little for room rather than
                # drop keys, but never hang the app on a program that has stopped reading.
                import select

                waits += 1
                if waits > 20:
                    return
                select.select([], [self._fd], [], 0.1)
                continue
            except OSError:
                return
            view = view[written:]

    def resize(self, cols: int, rows: int) -> None:
        """Tell the program the terminal is now ``cols`` x ``rows`` (it gets SIGWINCH)."""
        size = (max(1, int(cols)), max(1, int(rows)))
        if size == self._size:
            return
        self._size = size
        if self._done:
            return
        if self._win is not None:
            self._win.resize(*size)
        elif self._fd is not None:
            try:
                self._set_winsize(self._fd, *size)
            except OSError:
                pass

    @staticmethod
    def _set_winsize(fd: int, cols: int, rows: int) -> None:
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))

    # ---- Stop ----------------------------------------------------------------------------

    def terminate(self, exit_text: bytes | None = None) -> None:
        """End the program: polite exit command first (when configured), SIGTERM after GRACE_MS,
        SIGKILL KILL_MS after that. Returns at once; ``finished`` tells when it has gone."""
        if not self.running or self._term_timer.isActive() or self._kill_timer.isActive():
            return
        text = self._exit_text if exit_text is None else exit_text
        if text:
            self.write(text)
            self._term_timer.start(self.GRACE_MS)
        else:
            self._send_sigterm()

    def kill_now(self, grace_s: float = 1.0, exit_text: bytes | None = None) -> None:
        """End the program before returning (the app is closing): polite exit command (when
        configured), then SIGTERM after ``grace_s``, then SIGKILL after as long again."""
        if not self.running or (self._proc is None and self._win is None):
            self._cleanup()
            return
        text = self._exit_text if exit_text is None else exit_text
        if text:
            self.write(text)
        else:
            self._signal(signal.SIGTERM)
        if self._win is not None:
            try:
                self._win.wait(timeout=grace_s)
            except subprocess.TimeoutExpired:
                self._win.terminate()
                try:
                    self._win.wait(timeout=grace_s)
                except subprocess.TimeoutExpired:
                    pass
            self._check_exit()
            self._cleanup()
            return
        assert self._proc is not None
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                self._proc.wait(timeout=grace_s)
                break
            except subprocess.TimeoutExpired:
                self._signal(sig)
        try:
            self._proc.wait(timeout=grace_s)
        except subprocess.TimeoutExpired:
            pass
        self._check_exit()
        self._cleanup()

    def _single_shot(self, slot: Any) -> QTimer:
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.timeout.connect(slot)
        return timer

    def _send_sigterm(self) -> None:
        self._signal(signal.SIGTERM)
        if self.running:
            self._kill_timer.start(self.KILL_MS)

    def _send_sigkill(self) -> None:
        self._signal(getattr(signal, "SIGKILL", signal.SIGTERM))  # Windows has only the one way

    def _stop_timers(self) -> None:
        self._poll.stop()
        self._term_timer.stop()
        self._kill_timer.stop()

    def _signal(self, sig: int) -> None:
        if not self.running:
            return
        if self._win is not None:
            self._win.terminate()
            return
        if self._proc is None:
            return
        try:
            os.killpg(self._proc.pid, sig)  # the program's whole group (it is its session leader)
        except ProcessLookupError:
            pass
        except PermissionError:
            try:
                self._proc.send_signal(sig)
            except ProcessLookupError:
                pass

    # ---- Output and exit -----------------------------------------------------------------

    def _read(self, *_args: Any) -> None:
        if self._fd is None:
            return
        chunks = []
        eof = False
        while True:
            try:
                data = os.read(self._fd, READ_SIZE)
            except BlockingIOError:
                break
            except OSError:  # EIO: every copy of the terminal's other side is closed
                eof = True
                break
            if not data:
                eof = True
                break
            chunks.append(data)
            if len(chunks) >= 16:  # don't starve the GUI: the notifier fires again for the rest
                break
        if chunks:
            self.output.emit(b"".join(chunks))
        if eof:
            if self._notifier is not None:
                self._notifier.setEnabled(False)
            self._check_exit(wait=True)

    def _check_exit(self, wait: bool = False) -> None:
        if self._done:
            return
        if self._win is not None:
            if wait:
                try:
                    code = self._win.wait(timeout=0.2)
                except subprocess.TimeoutExpired:
                    return
            else:
                code = self._win.poll()
                if code is None:
                    return
            self._done = True
            self._stop_timers()
            self._win.close()
            self._win = None
            # The reader thread's last output is still queued: it comes before ``finished``.
            QCoreApplication.sendPostedEvents(self, QEvent.MetaCall)
            self.finished.emit(int(code))
            return
        proc = self._proc
        if proc is None:
            return
        if wait:
            try:
                code = proc.wait(timeout=0.2)
            except subprocess.TimeoutExpired:
                return  # a grandchild still holds the terminal open: the poll timer keeps looking
        else:
            code = proc.poll()
            if code is None:
                return
        self._drain()
        self._done = True
        self._stop_timers()
        self._close_fd()
        self.finished.emit(int(code))

    def _drain(self) -> None:
        """What the program wrote just before it exited."""
        if self._fd is None:
            return
        chunks = []
        while True:
            try:
                data = os.read(self._fd, READ_SIZE)
            except OSError:
                break
            if not data:
                break
            chunks.append(data)
        if chunks:
            self.output.emit(b"".join(chunks))

    def _close_fd(self) -> None:
        if self._notifier is not None:
            self._notifier.setEnabled(False)
            self._notifier.deleteLater()
            self._notifier = None
        if self._fd is not None:
            try:
                os.close(self._fd)
            except OSError:
                pass
            self._fd = None

    def _cleanup(self) -> None:
        self._stop_timers()
        self._close_fd()
        if self._win is not None:
            self._win.close()
            self._win = None
