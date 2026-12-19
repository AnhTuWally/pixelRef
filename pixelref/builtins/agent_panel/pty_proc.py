"""A program running in a pseudo-terminal (Linux), read and written from the GUI thread.

The program sees a real terminal (``isatty`` is true, colours, cursor keys, window size), so an
interactive command-line app such as Claude Code runs exactly as it does in a terminal window.

* Output arrives through ``output(bytes)``: a ``QSocketNotifier`` watches the terminal's master
  side, so reading never blocks and needs no thread.
* ``write(bytes)`` types into the program; ``resize(cols, rows)`` tells it the window's new size.
* ``terminate()`` asks politely first (types ``/exit`` and Enter, which ends a Claude Code session
  cleanly), then sends SIGTERM to the program's process group, then SIGKILL.
* ``finished(exit_code)`` comes once, after the program has exited and its last output was read.

Only Linux for now (``available()``); other systems get a message in the panel instead.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
from collections.abc import Mapping, Sequence
from typing import Any

from PySide6.QtCore import QObject, QSocketNotifier, QTimer, Signal

if sys.platform.startswith("linux"):  # imported here, not in the child after fork (import locks)
    import fcntl
    import struct
    import termios
else:  # pragma: no cover - other systems
    fcntl = struct = termios = None  # type: ignore[assignment]

READ_SIZE = 65536


def available() -> bool:
    """Whether programs can run in a pseudo-terminal on this system (Linux only for now)."""
    return sys.platform.startswith("linux") and termios is not None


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


class PtyProcess(QObject):
    """One program in a pseudo-terminal (see the module docstring)."""

    output = Signal(bytes)
    finished = Signal(int)

    EXIT_TEXT = b"/exit\r"
    GRACE_MS = 3000  # after /exit, before SIGTERM
    KILL_MS = 2000  # after SIGTERM, before SIGKILL
    POLL_MS = 250  # how often to check whether it exited (a grandchild may keep the terminal open)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._fd: int | None = None
        self._proc: subprocess.Popen[bytes] | None = None
        self._notifier: QSocketNotifier | None = None
        self._size = (80, 24)
        self._done = False
        self._exit_text: bytes = self.EXIT_TEXT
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
        return self._proc is not None and not self._done

    @property
    def pid(self) -> int | None:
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
        master, slave = os.openpty()
        try:
            self._size = (max(1, int(cols)), max(1, int(rows)))
            self._set_winsize(slave, *self._size)
            proc = subprocess.Popen(  # noqa: S603  (argv comes from the app, never from a shell string)
                list(argv), stdin=slave, stdout=slave, stderr=slave, cwd=cwd,
                env=terminal_env() if env is None else dict(env),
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
        if self._fd is None or self._done or not data:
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
        if self._fd is not None and not self._done:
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
        if not self.running or self._proc is None:
            self._cleanup()
            return
        text = self._exit_text if exit_text is None else exit_text
        if text:
            self.write(text)
        else:
            self._signal(signal.SIGTERM)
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
        self._signal(signal.SIGKILL)

    def _stop_timers(self) -> None:
        self._poll.stop()
        self._term_timer.stop()
        self._kill_timer.stop()

    def _signal(self, sig: int) -> None:
        if not self.running or self._proc is None:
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
        proc = self._proc
        if proc is None or self._done:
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
