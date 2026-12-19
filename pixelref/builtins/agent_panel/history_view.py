"""The Sessions window: a project folder's earlier agent sessions, to read back and resume.

The list on the left holds the folder's sessions, newest first (see :mod:`.history`); the right side
shows the selected one: its recap and the conversation, read from Claude Code's transcript. Resume
continues it in the Agent panel; Show on board frames its section, when the project board is open;
Forget takes it off the list (its transcript stays where Claude Code keeps it).
"""

from __future__ import annotations

import html
import re
from collections.abc import Callable, Sequence
from datetime import datetime
from typing import Any
from urllib.parse import quote, unquote

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QCheckBox, QDialog, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QPushButton,
                               QSplitter, QTextBrowser, QVBoxLayout, QWidget)

from .backends import get_backend
from .history import SessionHistory, read_session_transcript
from .terminal_view import normalize_extensions

ROLE_LABELS = {"user": "You", "assistant": "Agent", "tool": "Tool"}
ROLE_COLORS = {"user": "#88c0d0", "assistant": "#a3be8c", "tool": "#8a8f99"}
_LINK_STYLE = "color:#61afef;text-decoration:underline"
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")
_URL_SCHEME_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://[^\s\"'<>`()\[\]{}]+)")


def when(seconds: Any) -> str:
    try:
        value = float(seconds or 0.0)
    except (TypeError, ValueError):
        return ""
    return datetime.fromtimestamp(value).strftime("%d %b %Y %H:%M") if value > 0 else ""


def describe(entry: dict[str, Any], running: str | None = None) -> str:
    """The second line of a session in the list."""
    parts = [when(entry.get("last_used") or entry.get("started"))]
    if entry.get("agent"):
        parts.append(get_backend(entry.get("agent")).name)
    if entry.get("session_id") == running:
        parts.append("running")
    source = entry.get("source")
    if source and source != "pixelref":
        parts.append("started outside pixelRef")
    elif int(entry.get("runs") or 0) > 1:
        parts.append(f"{entry['runs']} runs")
    if entry.get("recap"):
        parts.append("recap")
    return " · ".join(p for p in parts if p)


def session_html(entry: dict[str, Any], transcript: dict[str, Any] | None,
                 file_extensions: Sequence[str] | None = None) -> str:
    """The right-hand side: the session's details, its recap and its conversation."""
    backend = get_backend(entry.get("agent"))
    out = [f"<h3>{html.escape(entry.get('title') or entry['session_id'])}</h3>"]
    facts = [f"Session <code>{html.escape(entry['session_id'])}</code>"]
    if entry.get("agent"):
        facts.append(html.escape(backend.name))
    if entry.get("name") and entry.get("name") != entry.get("title"):
        facts.append(html.escape(str(entry["name"])))
    if entry.get("started"):
        facts.append(f"started {when(entry['started'])}")
    if entry.get("ended"):
        facts.append(f"ended {when(entry['ended'])}")
    if entry.get("forked_from"):
        facts.append(f"forked from <code>{html.escape(str(entry['forked_from'])[:8])}</code>")
    out.append(f"<p style='color:#8a8f99'>{' · '.join(facts)}</p>")
    if entry.get("recap"):
        out.append("<h4>Recap</h4>")
        out.append(f"<div style='background:#2b2f36;padding:6px'>"
                   f"{text_html(str(entry['recap']), file_extensions=file_extensions)}</div>")
    if transcript is None:
        out.append("<p style='color:#8a8f99'>The transcript of this session wasn't found, so the "
                   "conversation can't be shown (it may have been deleted, kept on another computer, "
                   "or this agent doesn't save readable transcripts locally).</p>")
        return "".join(out)
    messages = transcript.get("messages") or []
    out.append(f"<h4>Conversation ({transcript.get('count', len(messages))} messages)</h4>")
    if transcript.get("more"):
        out.append(f"<p style='color:#8a8f99'>The first {transcript['more']} messages are left out.</p>")
    labels = {**ROLE_LABELS, "assistant": backend.assistant_label}
    for message in messages:
        role = message.get("role", "user")
        color = ROLE_COLORS.get(role, "#cccccc")
        stamp = when(message.get("time"))
        if role == "tool":
            out.append(f"<p style='color:{color};margin:2px 0 2px 12px'>→ "
                       f"{text_html(message['text'], file_extensions=file_extensions)}</p>")
            continue
        out.append(f"<p style='margin:10px 0 2px 0'><b style='color:{color}'>{html.escape(labels.get(role, role))}</b>"
                   f" <span style='color:#6b7079'>{stamp}</span></p>")
        out.append(f"<div>{text_html(message['text'], file_extensions=file_extensions)}</div>")
    return "".join(out)


def _file_link_regex(file_extensions: Sequence[str] | None) -> re.Pattern[str]:
    cleaned = [ext.lstrip(".") for ext in normalize_extensions(file_extensions)]
    cleaned.sort(key=len, reverse=True)
    if not cleaned:
        return _URL_SCHEME_RE
    ext_alt = "|".join(re.escape(ext) for ext in cleaned)
    loc = r"(?::\d+(?::\d+)?|#L\d+(?:-L?\d+)?)?"
    path_part = (rf"((?:~/|/|\.\.?/|(?:[A-Za-z0-9_.+-]+/)*)[A-Za-z0-9_.+-]+\.(?:{ext_alt}){loc})"
                 r"(?![A-Za-z0-9_])")
    return re.compile(rf"([a-zA-Z][a-zA-Z0-9+.-]*://[^\s\"'<>`()\[\]{{}}]+)|{path_part}", re.IGNORECASE)


def _anchor(href: str, label: str) -> str:
    return f"<a href='{html.escape(href, quote=True)}' style='{_LINK_STYLE}'>{html.escape(label)}</a>"


def _href_for_target(target: str, exts: set[str]) -> str | None:
    lower = target.lower()
    if lower.startswith(("http://", "https://", "file://")):
        return target
    base = re.sub(r"#[^\s]+$", "", target)
    base = re.sub(r":\d+(?::\d+)?$", "", base)
    dot = base.rfind(".")
    if dot != -1 and base[dot:].lower() in exts:
        return f"pxref-file:{quote(target)}"
    return None


def _linkify_plain(text: str, regex: re.Pattern[str]) -> str:
    out: list[str] = []
    pos = 0
    for match in regex.finditer(text):
        start, end = match.span()
        scheme_url = match.group(1)
        path_match = match.group(2) if match.lastindex and match.lastindex >= 2 else None
        if scheme_url:
            trimmed = scheme_url.rstrip(".,;:!?")
            if trimmed.lower().startswith(("http://", "https://", "file://")):
                out.append(html.escape(text[pos:start]))
                out.append(_anchor(trimmed, trimmed))
                pos = start + len(trimmed)
        elif path_match:
            prev = text[start - 1] if start > 0 else ""
            if prev and (prev.isalnum() or prev in "_@:"):
                continue
            out.append(html.escape(text[pos:start]))
            out.append(_anchor(f"pxref-file:{quote(path_match)}", path_match))
            pos = end
    out.append(html.escape(text[pos:]))
    return "".join(out)


def text_html(text: str, file_extensions: Sequence[str] | None = None) -> str:
    exts = set(normalize_extensions(file_extensions))
    regex = _file_link_regex(file_extensions)
    out: list[str] = []
    pos = 0
    for match in _MD_LINK_RE.finditer(text):
        label, target = match.group(1), match.group(2)
        href = _href_for_target(target, exts)
        if href is None:
            continue
        out.append(_linkify_plain(text[pos:match.start()], regex))
        out.append(_anchor(href, label))
        pos = match.end()
    out.append(_linkify_plain(text[pos:], regex))
    return "".join(out).replace("\n", "<br>")


class SessionsDialog(QDialog):
    """``resume(session_id, project_dir) -> bool``, ``show(session_id) -> bool`` (frame its section),
    ``can_show(session_id) -> bool`` and ``running() -> session id or None`` come from the panel."""

    def __init__(self, history: SessionHistory, project: str, *, resume: Callable[[str, str], bool],
                 show: Callable[[str], bool] | None = None, can_show: Callable[[str], bool] | None = None,
                 running: Callable[[], str | None] | None = None,
                 open_file: Callable[[str], Any] | None = None,
                 file_extensions: Sequence[str] | None = None,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.history = history
        self.project = project
        self._resume = resume
        self._show = show
        self._can_show = can_show or (lambda _sid: False)
        self._running = running or (lambda: None)
        self._open_file = open_file
        self._file_extensions = normalize_extensions(file_extensions)
        self.entries: list[dict[str, Any]] = []
        self.setWindowTitle("Agent sessions")
        self.resize(980, 640)

        layout = QVBoxLayout(self)
        self.folder_label = QLabel(f"Sessions in <b>{html.escape(project)}</b>", self)
        layout.addWidget(self.folder_label)
        splitter = QSplitter(Qt.Horizontal, self)
        self.list = QListWidget(splitter)
        self.list.setObjectName("agentSessionList")
        self.list.setWordWrap(True)
        self.list.currentRowChanged.connect(self._selected)
        self.list.itemDoubleClicked.connect(lambda _item: self.resume())
        self.view = QTextBrowser(splitter)
        self.view.setObjectName("agentSessionView")
        self.view.setOpenLinks(False)
        self.view.anchorClicked.connect(self._on_anchor_clicked)
        splitter.addWidget(self.list)
        splitter.addWidget(self.view)
        splitter.setSizes([320, 660])
        layout.addWidget(splitter, 1)

        buttons = QHBoxLayout()
        self.outside_box = QCheckBox("Include sessions started outside pixelRef", self)
        self.outside_box.setChecked(True)
        self.outside_box.toggled.connect(lambda _on: self.reload())
        self.resume_button = QPushButton("Resume", self)
        self.resume_button.setToolTip("Continue this conversation in the Agent panel")
        self.resume_button.clicked.connect(self.resume)
        self.show_button = QPushButton("Open board", self)
        self.show_button.setToolTip("Open this conversation's board")
        self.show_button.clicked.connect(self.show_section)
        self.forget_button = QPushButton("Forget", self)
        self.forget_button.setToolTip("Take it off this list (the agent's own transcript stays on disk)")
        self.forget_button.clicked.connect(self.forget)
        close = QPushButton("Close", self)
        close.clicked.connect(self.reject)
        buttons.addWidget(self.outside_box)
        buttons.addStretch(1)
        for button in (self.resume_button, self.show_button, self.forget_button, close):
            buttons.addWidget(button)
        layout.addLayout(buttons)
        self.reload()

    # ---- Contents --------------------------------------------------------------------------------

    def reload(self, keep: str | None = None) -> None:
        keep = keep or (self.current() or {}).get("session_id")
        self.entries = self.history.sessions(self.project, outside=self.outside_box.isChecked())
        running = self._running()
        self.list.blockSignals(True)
        self.list.clear()
        for entry in self.entries:
            item = QListWidgetItem(f"{entry['title']}\n{describe(entry, running)}")
            item.setData(Qt.UserRole, entry["session_id"])
            item.setToolTip(entry["session_id"])
            self.list.addItem(item)
        self.list.blockSignals(False)
        row = next((i for i, e in enumerate(self.entries) if e["session_id"] == keep), 0)
        if self.entries:
            self.list.setCurrentRow(row)
            self._selected(row)
        else:
            self.view.setHtml("<p style='color:#8a8f99'>No earlier sessions in this folder yet. Sessions you "
                              "start from the Agent panel are kept here.</p>")
            self._buttons(None)

    def current(self) -> dict[str, Any] | None:
        row = self.list.currentRow()
        return self.entries[row] if 0 <= row < len(self.entries) else None

    def _selected(self, row: int) -> None:
        entry = self.entries[row] if 0 <= row < len(self.entries) else None
        self._buttons(entry)
        if entry is None:
            self.view.clear()
            return
        transcript = read_session_transcript(entry) if entry.get("transcript") else None
        self.view.setHtml(session_html(entry, transcript, file_extensions=self._file_extensions))
        bar = self.view.verticalScrollBar()
        bar.setValue(bar.maximum())  # the latest messages first

    def _on_anchor_clicked(self, url: QUrl) -> None:
        scheme = url.scheme().lower()
        if scheme in ("http", "https"):
            QDesktopServices.openUrl(url)
        elif scheme == "file" and self._open_file is not None:
            self._open_file(url.toString())
        elif scheme == "pxref-file" and self._open_file is not None:
            raw = url.toString()[len("pxref-file:"):]
            self._open_file(unquote(raw))

    def _buttons(self, entry: dict[str, Any] | None) -> None:
        session_id = (entry or {}).get("session_id")
        backend = get_backend((entry or {}).get("agent")) if entry else None
        can_resume = bool(entry and backend and backend.supports_resume and session_id != self._running()
                          and (bool(entry.get("transcript")) or not backend.supports_transcripts))
        self.resume_button.setEnabled(can_resume)
        self.show_button.setEnabled(bool(entry) and self._show is not None and self._can_show(session_id or ""))
        self.forget_button.setEnabled(bool(entry) and session_id != self._running())

    # ---- Actions ---------------------------------------------------------------------------------

    def resume(self) -> bool:
        entry = self.current()
        if entry is None or not self.resume_button.isEnabled():
            return False
        if self._resume(entry["session_id"], entry.get("project_dir") or self.project):
            self.accept()
            return True
        return False

    def show_section(self) -> bool:
        entry = self.current()
        if entry is None or self._show is None:
            return False
        return bool(self._show(entry["session_id"]))

    def forget(self) -> bool:
        entry = self.current()
        if entry is None or not self.forget_button.isEnabled():
            return False
        done = self.history.forget(self.project, entry["session_id"])
        self.reload()
        return done
