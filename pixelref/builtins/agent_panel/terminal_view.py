"""The terminal on screen: xterm.js in a Qt WebEngine view, joined to Python through QWebChannel.

``TerminalWidget`` is what the Agent panel holds. It doesn't know about processes: it shows the
bytes given to ``feed`` and reports what the user types (``input``) and the terminal's size in
characters (``resized``). The web view is created the first time the widget is shown, so a panel
that is never opened costs nothing; when Qt WebEngine can't start, a plain message takes its place.

``TerminalBridge`` is the object the page talks to (no WebEngine needed, so it is easy to test):
output is base64 in chunks coalesced for up to ``FLUSH_MS`` (one JavaScript call per frame rather
than per read), held back until the page says it is ready.
"""

from __future__ import annotations

import base64
import json
import logging
import re
import sys
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from PySide6.QtCore import QDir, QEvent, QMimeData, QObject, Qt, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QColor, QGuiApplication, QKeySequence
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

log = logging.getLogger(__name__)

PAGE = Path(__file__).resolve().parent / "terminal" / "index.html"
FONT_FAMILY = '"JetBrains Mono", "Cascadia Mono", "DejaVu Sans Mono", "Noto Sans Mono", "Liberation Mono", monospace'
FONT_SIZE = 13
SCROLLBACK = 10000
MAX_PENDING = 4 * 1024 * 1024  # output kept for a page that isn't ready yet (the newest part)
# What Claude Code and Gemini CLI listen for to attach the clipboard's picture: Alt+V on Windows
# (where terminals keep Ctrl+V for text), Ctrl+V elsewhere.
PASTE_IMAGE_KEY = b"\x1bv" if sys.platform == "win32" else b"\x16"
TYPED_PASTE = sys.platform == "win32"  # see typed_paste

DARK_ANSI = {
    "black": "#1b1d22", "red": "#e06c75", "green": "#98c379", "yellow": "#e5c07b", "blue": "#61afef",
    "magenta": "#c678dd", "cyan": "#56b6c2", "white": "#d5d8df",
    "brightBlack": "#5c6370", "brightRed": "#ef7f88", "brightGreen": "#b5e08f", "brightYellow": "#f0d197",
    "brightBlue": "#7cc0ff", "brightMagenta": "#d79bea", "brightCyan": "#72d0dc", "brightWhite": "#ffffff",
}


def terminal_theme() -> dict[str, Any]:
    """The terminal's colours and font: pixelRef's dark look (its stylesheet; there is no light one)."""
    from pixelref.ui.theme import ACCENT

    theme = {
        "background": "#14161a", "foreground": "#d5d8df", "cursor": ACCENT.name(), "cursorAccent": "#14161a",
        "selectionBackground": f"rgba({ACCENT.red()}, {ACCENT.green()}, {ACCENT.blue()}, 0.45)",
        # xterm's default slider (the text colour at 20%) is hard to see on this background.
        "scrollbarSliderBackground": "rgba(213, 216, 223, 0.35)",
        "scrollbarSliderHoverBackground": "rgba(213, 216, 223, 0.55)",
        "scrollbarSliderActiveBackground": f"rgba({ACCENT.red()}, {ACCENT.green()}, {ACCENT.blue()}, 0.8)",
        **DARK_ANSI,
    }
    return {"theme": theme, "fontFamily": FONT_FAMILY, "fontSize": FONT_SIZE, "scrollback": SCROLLBACK}


_LINE_SUFFIX_RE = re.compile(r":\d+(?::\d+)?$")
_FRAGMENT_RE = re.compile(r"#[^\s]+$")


def normalize_extensions(extensions: Iterable[str] | None) -> list[str]:
    """Sorted unique lowercase file extensions with a leading dot (e.g. ``['.md', '.png']``)."""
    out: set[str] = set()
    for ext in extensions or ():
        text = str(ext or "").strip().lower()
        if not text:
            continue
        out.add(text if text.startswith(".") else f".{text}")
    return sorted(out)


def _strip_location_suffixes(text: str) -> list[str]:
    """Candidate path strings from ``text``, trying the literal string first, then without
    ``#fragment`` or ``:line[:col]`` suffixes."""
    candidates = [text]
    no_frag = _FRAGMENT_RE.sub("", text)
    if no_frag and no_frag != text:
        candidates.append(no_frag)
    for item in list(candidates):
        no_line = _LINE_SUFFIX_RE.sub("", item)
        if no_line and no_line not in candidates:
            candidates.append(no_line)
    return candidates


def resolve_file_target(target: str, base_dirs: Sequence[str | Path] = ()) -> Path | None:
    """Resolve a clicked ``file://`` URL or file path (absolute or relative to ``base_dirs``)
    to an existing local file, or ``None`` if it cannot be found."""
    raw = str(target or "").strip().strip("\"'`<>")
    if not raw:
        return None
    if raw.lower().startswith("file:"):
        # Handle Windows URLs written without a slash before the drive letter (e.g. file://localhostC:/...)
        win_match = re.match(r"^file://(?:localhost)?([A-Za-z]:[\\/].*)$", raw, re.IGNORECASE)
        if win_match:
            local = unquote(win_match.group(1))
            for candidate_str in _strip_location_suffixes(local):
                candidate = Path(candidate_str)
                if candidate.is_file():
                    return candidate.resolve()
            return None
        parsed = urlparse(raw)
        if parsed.scheme.lower() != "file":
            return None
        if parsed.netloc and parsed.netloc.lower() != "localhost":
            return None
        local = QUrl(raw).toLocalFile() if not parsed.netloc else unquote(parsed.path)
        if not local:
            local = unquote(parsed.path)
        if not local:
            return None
        for candidate_str in _strip_location_suffixes(local):
            candidate = Path(candidate_str)
            if candidate.is_file():
                return candidate.resolve()
        return None

    for candidate_str in _strip_location_suffixes(raw):
        path = Path(candidate_str).expanduser()
        if path.is_absolute():
            if path.is_file():
                return path.resolve()
            continue
        for base in base_dirs:
            if not base:
                continue
            try:
                candidate = Path(base).expanduser() / path
                if candidate.is_file():
                    return candidate.resolve()
            except OSError:
                continue
    return None


def paste_text(mime: QMimeData | None) -> str:
    """What pasting ``mime`` types: its text, or the paths of copied files (quoted when they have
    spaces) rather than the ``file://`` addresses Qt gives as their text."""
    if mime is None:
        return ""
    if not mime.hasFormat("text/plain"):
        paths = [QDir.toNativeSeparators(url.toLocalFile()) for url in mime.urls() if url.isLocalFile()]
        if paths:
            return " ".join(f'"{path}"' if " " in path else path for path in paths)
    return mime.text()


_CONTROL_RE = re.compile(r"[\x00-\x09\x0b-\x1f\x7f-\x9f]")


def typed_paste(text: str) -> bytes:
    """``text`` as keys, for Windows. A paste is normally wrapped in markers that tell the program
    its line breaks aren't Enter, but Windows 10's console drops the markers, so each pasted line was
    sent as a message of its own. Ctrl+J (a bare line feed) starts a new line without sending. Tabs
    become spaces (the Tab key isn't text), and other control characters are left out."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\t", "    ")
    return _CONTROL_RE.sub("", text).encode("utf-8", "replace")


class TerminalBridge(QObject):
    """The Python side of the page (registered as ``bridge`` on the web channel)."""

    # Python -> page
    output = Signal(str)  # base64 of raw terminal bytes
    configure = Signal(str)  # JSON: theme, font, scrollback, fileExtensions
    pasteText = Signal(str)  # noqa: N815  (JavaScript-facing names)
    focusTerminal = Signal()  # noqa: N815
    # -> the widget
    typed = Signal(bytes)
    resized = Signal(int, int)
    file_clicked = Signal(str)

    FLUSH_MS = 16

    def __init__(self, parent: QObject | None = None,
                 open_url: Callable[[str], None] | None = None,
                 open_file: Callable[[str], None] | None = None) -> None:
        super().__init__(parent)
        self.is_ready = False
        self.config: dict[str, Any] = terminal_theme()
        self._buffer = bytearray()
        self._open_url = open_url
        self._open_file = open_file
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(self.FLUSH_MS)
        self._timer.timeout.connect(self.flush)

    # ---- Python -> page --------------------------------------------------------------------

    def feed(self, data: bytes) -> None:
        """Show ``data`` (sent within FLUSH_MS together with whatever else arrives meanwhile)."""
        if not data:
            return
        self._buffer += data
        if not self.is_ready:
            if len(self._buffer) > MAX_PENDING:
                del self._buffer[:len(self._buffer) - MAX_PENDING]
            return
        if len(self._buffer) >= 256 * 1024:
            self.flush()
        elif not self._timer.isActive():
            self._timer.start()

    def flush(self) -> None:
        self._timer.stop()
        if not self.is_ready or not self._buffer:
            return
        data, self._buffer = bytes(self._buffer), bytearray()
        self.output.emit(base64.b64encode(data).decode("ascii"))

    def set_config(self, config: dict[str, Any]) -> None:
        self.config = config
        if self.is_ready:
            self.configure.emit(json.dumps(config))

    def set_file_extensions(self, extensions: Iterable[str] | None) -> None:
        """Tell the terminal page which file extensions should be clickable for import."""
        normalized = normalize_extensions(extensions)
        if self.config.get("fileExtensions") == normalized:
            return
        self.config = {**self.config, "fileExtensions": normalized}
        if self.is_ready:
            self.configure.emit(json.dumps(self.config))

    # ---- Page -> Python --------------------------------------------------------------------

    @Slot()
    def ready(self) -> None:
        """The page has loaded and joined the channel: create the terminal, send what waited."""
        self.is_ready = True
        self.configure.emit(json.dumps(self.config))
        self.flush()

    @Slot(str)
    def input(self, text: str) -> None:  # noqa: A003
        self.typed.emit(text.encode("utf-8", "replace"))

    @Slot(str)
    def inputBinary(self, text: str) -> None:  # noqa: N802
        self.typed.emit(text.encode("latin-1", "replace"))

    @Slot(int, int)
    def resize(self, cols: int, rows: int) -> None:
        if cols > 0 and rows > 0:
            self.resized.emit(int(cols), int(rows))

    @Slot(str)
    def copy(self, text: str) -> None:
        if text:
            QGuiApplication.clipboard().setText(text)

    @Slot()
    def requestPaste(self) -> None:  # noqa: N802
        """Paste text (or copied files, as paths). A picture has no text to paste: the program is sent
        its own "paste image" key instead, and reads the clipboard itself."""
        mime = QGuiApplication.clipboard().mimeData()
        text = paste_text(mime)
        if text and TYPED_PASTE:
            self.typed.emit(typed_paste(text))
        elif text:
            self.pasteText.emit(text)
        elif mime is not None and mime.hasImage():
            self.typed.emit(PASTE_IMAGE_KEY)

    @Slot(str)
    def openUrl(self, url: str) -> None:  # noqa: N802
        """Web links open in the browser; ``file://`` links are forwarded to the file handler."""
        qurl = QUrl(url)
        scheme = qurl.scheme().lower()
        if scheme == "file":
            self.openFile(url)
            return
        if scheme not in ("http", "https"):
            return
        if self._open_url is not None:
            self._open_url(qurl.toString())
            return
        from PySide6.QtGui import QDesktopServices

        QDesktopServices.openUrl(qurl)

    @Slot(str)
    def openFile(self, target: str) -> None:  # noqa: N802
        """A clicked local file path or ``file://`` URL from the terminal."""
        cleaned = str(target or "").strip()
        if not cleaned:
            return
        self.file_clicked.emit(cleaned)
        if self._open_file is not None:
            self._open_file(cleaned)


class KeyGuard(QObject):
    """Keeps pixelRef's shortcuts from taking keys while the terminal has focus: Ctrl+C, Esc,
    Tab, letters… all go to the terminal page. ``passthrough(event)`` names the keys that still act
    as shortcuts (the one that hides the panel)."""

    def __init__(self, passthrough: Callable[[Any], bool] | None = None, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.passthrough = passthrough

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        if event.type() == QEvent.ShortcutOverride:
            if self.passthrough is not None and self.passthrough(event):
                return False
            event.accept()
            return True
        return False


def key_matches(event: Any, sequences: list[QKeySequence]) -> bool:
    """Whether a key event is one of ``sequences`` (single-chord sequences only)."""
    try:
        pressed = QKeySequence(event.keyCombination())
    except (AttributeError, TypeError):
        return False
    return any(seq.count() == 1 and seq.matches(pressed) == QKeySequence.ExactMatch for seq in sequences)


def make_web_view(parent: QWidget, bridge: TerminalBridge) -> QWidget:
    """A ``QWebEngineView`` showing the terminal page, with ``bridge`` on its web channel.
    Qt WebEngine is imported here, only when the panel is first shown."""
    # QtQuick first (see webvideo/player.py make_web_view): the web view's insides are Qt Quick
    # objects the app's event filters see, which PySide can't wrap without QtQuick's types loaded.
    import PySide6.QtQuick  # noqa: F401
    from PySide6.QtWebChannel import QWebChannel
    from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineSettings
    from PySide6.QtWebEngineWidgets import QWebEngineView

    from pixelref.ui.canvas import gpu

    gpu.gl_available()  # decided before Qt Quick first draws: with the GL canvas, Quick uses OpenGL too
    page_url = QUrl.fromLocalFile(str(PAGE))

    class TerminalPage(QWebEnginePage):
        def acceptNavigationRequest(self, url: Any, kind: Any, main_frame: bool) -> bool:  # noqa: N802
            # Only the terminal page itself: a link or a script never takes the panel elsewhere.
            return url.isLocalFile() and url.toLocalFile() == page_url.toLocalFile()

        def createWindow(self, kind: Any) -> Any:  # noqa: N802
            return None

        def javaScriptConsoleMessage(self, level: Any, message: str, line: int, source: str) -> None:  # noqa: N802
            log.debug("terminal page: %s (%s:%s)", message, source, line)

    class TerminalView(QWebEngineView):
        def __init__(self, parent_widget: QWidget) -> None:
            super().__init__(parent_widget)
            # No WA_NativeWindow (unlike webvideo's player): the player sits *over* the canvas's
            # OpenGL viewport, where Qt composites it only when the canvas repaints. This view sits
            # beside the canvas in a panel that moves between docked, floating and pop-up windows;
            # a native window there would make its ancestors native and flicker on every move.
            page = TerminalPage(self)
            self.setPage(page)
            settings = page.settings()
            settings.setAttribute(QWebEngineSettings.PluginsEnabled, False)
            settings.setAttribute(QWebEngineSettings.LocalContentCanAccessRemoteUrls, False)
            settings.setAttribute(QWebEngineSettings.JavascriptCanOpenWindows, False)
            self.setContextMenuPolicy(Qt.NoContextMenu)  # the page's own: right-click copies or pastes
            self.setFocusPolicy(Qt.StrongFocus)
            page.setBackgroundColor(QColor(bridge.config["theme"]["background"]))
            _inject_web_channel_script(page)
            self.channel = QWebChannel(page)
            self.channel.registerObject("bridge", bridge)
            page.setWebChannel(self.channel)
            self.load(page_url)

    return TerminalView(parent)


def _inject_web_channel_script(page: Any) -> None:
    """Give the page Qt's ``qwebchannel.js`` as a script that runs before the page's own.

    The page must not load it from ``qrc:``: a ``qrc:`` request makes WebEngine create a
    ``QWebEngineUrlRequestJob``, whose ChildAdded event reaches the application-wide Python event
    filters while the job is still being constructed, and PySide crashes wrapping it (SIGSEGV in
    ``getWrapperForQObject``). Reading the resource here goes through QFile, not WebEngine."""
    from PySide6.QtCore import QFile, QIODevice
    from PySide6.QtWebEngineCore import QWebEngineScript

    resource = QFile(":/qtwebchannel/qwebchannel.js")
    if not resource.open(QIODevice.ReadOnly):
        log.warning("terminal page: Qt's qwebchannel.js resource is missing")
        return
    try:
        source = bytes(resource.readAll()).decode("utf-8")
    finally:
        resource.close()
    script = QWebEngineScript()
    script.setName("qwebchannel.js")
    script.setSourceCode(source)
    script.setInjectionPoint(QWebEngineScript.DocumentCreation)
    script.setWorldId(QWebEngineScript.MainWorld)
    script.setRunsOnSubFrames(False)
    page.scripts().insert(script)


class TerminalWidget(QWidget):
    """The terminal (see the module docstring). ``make_view(parent, bridge)`` builds the web view;
    tests pass their own, or one that raises to see the fallback message."""

    input = Signal(bytes)  # noqa: A003
    resized = Signal(int, int)
    file_clicked = Signal(str)

    def __init__(self, parent: QWidget | None = None,
                 make_view: Callable[[QWidget, TerminalBridge], QWidget] | None = None,
                 passthrough: Callable[[Any], bool] | None = None,
                 open_file: Callable[[str], None] | None = None) -> None:
        super().__init__(parent)
        self.bridge = TerminalBridge(self, open_file=open_file)
        self.bridge.typed.connect(self.input)
        self.bridge.resized.connect(self.resized)
        self.bridge.file_clicked.connect(self.file_clicked)
        self.view: QWidget | None = None
        self.error: str = ""
        self._make_view = make_view  # None: make_web_view, looked up when the view is first needed
        self._creating = False  # while the view is being made (WebEngine's first start runs the event loop)
        self._guard = KeyGuard(passthrough, self)
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self.setFocusPolicy(Qt.StrongFocus)

    # ---- The view ----------------------------------------------------------------------------

    def ensure_view(self) -> QWidget | None:
        """Create the web view (once); None, with a message shown, when it can't start.

        Starting Qt WebEngine for the first time can run the event loop, and a show event arriving
        meanwhile used to make a second view: two terminals, each half the height, fed the same
        output. A call while the view is being made does nothing."""
        if self.view is not None or self.error or self._creating:
            return self.view
        self._creating = True
        try:
            view = (self._make_view or make_web_view)(self, self.bridge)
        except Exception as exc:  # noqa: BLE001  (no WebEngine in this build, or it failed to start)
            log.exception("could not start the terminal view")
            self.show_message(
                "The terminal needs Qt WebEngine, which couldn't start here.\n\n"
                f"({type(exc).__name__}: {exc})")
            self.error = str(exc) or type(exc).__name__
            return None
        finally:
            self._creating = False
        self.view = view
        self._layout.addWidget(view)
        self.setFocusProxy(view)
        self._guard_widget(view)
        load_finished = getattr(view, "loadFinished", None)
        if load_finished is not None:  # the view's focus proxy (where keys go) exists once loaded
            load_finished.connect(lambda _ok=True: self._guard_widget(view))
        return view

    def _guard_widget(self, view: QWidget) -> None:
        targets = [view, *view.findChildren(QWidget)]
        proxy = view.focusProxy()
        if proxy is not None:
            targets.append(proxy)
        for widget in targets:
            widget.removeEventFilter(self._guard)  # never twice
            widget.installEventFilter(self._guard)

    def show_message(self, text: str) -> None:
        label = QLabel(text, self)
        label.setObjectName("agentTerminalMessage")
        label.setWordWrap(True)
        label.setAlignment(Qt.AlignCenter)
        label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        label.setStyleSheet("color: #8a8f99; padding: 18px;")
        self._layout.addWidget(label)

    def showEvent(self, event: Any) -> None:  # noqa: N802
        super().showEvent(event)
        self.ensure_view()

    # ---- Output ------------------------------------------------------------------------------

    def feed(self, data: bytes) -> None:
        self.bridge.feed(data)

    def set_config(self, config: dict[str, Any]) -> None:
        self.bridge.set_config(config)

    def set_file_extensions(self, extensions: Iterable[str] | None) -> None:
        self.bridge.set_file_extensions(extensions)

    def focus_terminal(self) -> None:
        if self.view is not None:
            self.view.setFocus(Qt.OtherFocusReason)
        self.bridge.focusTerminal.emit()
