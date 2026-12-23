"""Qt side of templates: Make Template, picking words in a text, the Fill Template form, the
Template section of the Attribute Editor, the template library, and the LOW RES badge.

Everything an artist does here runs the plugin's commands (``templates.make``, ``templates.fill``…),
so a form edit is the same undoable change a JSON file or a script makes.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import (QActionGroup, QColor, QFont, QIcon, QPainter, QPalette, QPen, QPixmap, QPolygonF,
                           QTextCharFormat)
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFrame, QGridLayout,
                               QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem,
                               QMenu, QMessageBox, QPlainTextEdit, QPushButton, QScrollArea, QTextEdit, QToolButton,
                               QVBoxLayout, QWidget)

from pixelref.plugin_api import CommandError
from pixelref.plugin_api.contracts import InspectorSection
from pixelref.plugin_api.ui import widgets as w

from . import (ANCHOR_LABELS, ANCHORS, BUILTIN, FIT_LABELS, FITS, IMAGE, RENDER_AREA, TEXT, TOKEN, UPSCALE_LABELS,
               UPSCALES, tokens)
from .batch import BatchDialog, export_batch
from .sheets import PNG_CHUNK, inputs_chunk, relative

LIBRARY_KEY = "library_dir"
INPUTS_DIR_KEY = "inputs_dir"
FIELD_COLOR = QColor(70, 150, 110)
WELL_SIZE = QSize(96, 64)
TEXT_REFRESH_MS = 350  # typing in the form fills the field after this pause
FORM_REFRESH_MS = 500  # the form follows undo / other edits this often
IMAGE_FILTER = "Images (*.png *.jpg *.jpeg *.webp *.gif *.bmp *.tif *.tiff *.exr);;All files (*)"


SIMILAR_TOLERANCE = 0.12  # images this close in width and height are offered as one grid


def similar_groups(boxes: dict[str, QRectF], tolerance: float = SIMILAR_TOLERANCE) -> list[list[str]]:
    """Images of about the same size (two or more): offered as grids."""
    groups: list[list[str]] = []
    for name, box in boxes.items():
        for group in groups:
            ref = boxes[group[0]]
            if (abs(box.width() - ref.width()) <= tolerance * ref.width()
                    and abs(box.height() - ref.height()) <= tolerance * ref.height()):
                group.append(name)
                break
        else:
            groups.append([name])
    return [g for g in groups if len(g) >= 2]


def caption_under(box: QRectF, texts: dict[str, QRectF], taken: set[str]) -> str | None:
    """The text right under an image (its caption), if there is one."""
    best: tuple[float, str] | None = None
    for name, rect in texts.items():
        if name in taken:
            continue
        gap = rect.top() - box.bottom()
        overlap = min(rect.right(), box.right()) - max(rect.left(), box.left())
        if -0.05 * box.height() <= gap <= 0.6 * box.height() and overlap > 0.3 * min(rect.width(), box.width()):
            if best is None or gap < best[0]:
                best = (gap, name)
    return best[1] if best else None


def pretty(name: str) -> str:
    """A node name as a field name: "rifle_beauty" → "Rifle beauty"."""
    text = re.sub(r"[_\-.]+", " ", name).strip()
    text = re.sub(r"\s+\d+$", "", text) or text
    return text[:1].upper() + text[1:] if text else "Field"


# ---- Picking words in a text ---------------------------------------------------------------------


class Segments:
    """A text as literal pieces and fields: [("text", "Shot "), ("field", "Shot", "010"), ...]."""

    def __init__(self, parts: list[tuple[str, ...]]) -> None:
        self.parts = parts

    @classmethod
    def from_node(cls, attrs: dict[str, Any]) -> "Segments":
        template = str(attrs.get("tpl_text", "") or "")
        if not template:
            return cls([("text", str(attrs.get("text", "")))])
        samples = attrs.get("tpl_samples") or {}
        parts: list[tuple[str, ...]] = []
        last = 0
        for match in TOKEN.finditer(template):
            if match.start() > last:
                parts.append(("text", template[last:match.start()]))
            parts.append(("field", match.group(1), str(samples.get(match.group(1), ""))))
            last = match.end()
        if last < len(template):
            parts.append(("text", template[last:]))
        return cls(parts)

    def display(self) -> str:
        return "".join(p[1] if p[0] == "text" else p[2] for p in self.parts)

    def spans(self) -> list[tuple[int, int, tuple[str, ...]]]:
        out, pos = [], 0
        for part in self.parts:
            length = len(part[1] if part[0] == "text" else part[2])
            out.append((pos, pos + length, part))
            pos += length
        return out

    def field_at(self, position: int) -> str | None:
        for start, end, part in self.spans():
            if part[0] == "field" and start <= position <= end and end > start:
                return part[1]
        return None

    def make_field(self, start: int, end: int, name: str) -> None:
        """Turn the characters start..end (inside literal text only) into a field."""
        out: list[tuple[str, ...]] = []
        for s, e, part in self.spans():
            if part[0] == "field" or e <= start or s >= end:
                if part[0] == "field" and s < end and e > start:
                    raise ValueError("The selection overlaps a field: remove that field first")
                out.append(part)
                continue
            text = part[1]
            a, b = max(start, s) - s, min(end, e) - s
            if a > 0:
                out.append(("text", text[:a]))
            out.append(("field", name, text[a:b]))
            if b < len(text):
                out.append(("text", text[b:]))
        self.parts = out

    def remove_field(self, name: str) -> None:
        merged: list[tuple[str, ...]] = []
        for part in self.parts:
            part = ("text", part[2]) if part[0] == "field" and part[1] == name else part
            if merged and merged[-1][0] == "text" and part[0] == "text":
                merged[-1] = ("text", merged[-1][1] + part[1])
            else:
                merged.append(part)
        self.parts = merged

    def template(self) -> str:
        return "".join(p[1] if p[0] == "text" else "{{" + p[1] + "}}" for p in self.parts)

    def samples(self) -> dict[str, str]:
        return {p[1]: p[2] for p in self.parts if p[0] == "field"}

    def fields(self) -> list[str]:
        return list(dict.fromkeys(p[1] for p in self.parts if p[0] == "field"))

    def template_runs(self, runs: list[dict[str, Any]] | None) -> list[dict[str, Any]] | None:
        """The text's formatting runs with each field's words replaced by its token (styled like
        the field's first character)."""
        display = self.display()
        if not runs or "".join(str(r.get("text", "")) for r in runs) != display:
            return None
        styles = [{k: v for k, v in run.items() if k != "text"} for run in runs for _ in str(run["text"])]
        out: list[dict[str, Any]] = []

        def add(text: str, style: dict[str, Any]) -> None:
            if out and {k: v for k, v in out[-1].items() if k != "text"} == style:
                out[-1]["text"] += text
            else:
                out.append({"text": text, **style})

        for start, end, part in self.spans():
            if part[0] == "text":
                for i in range(start, end):
                    add(display[i], styles[i])
            else:
                add("{{" + part[1] + "}}", styles[start] if end > start else (styles[start - 1] if start else {}))
        return out


class WordPicker(QDialog):
    """Select words in a text and make them a field; the rest of the text stays as designed."""

    def __init__(self, parent: QWidget | None, segments: Segments, title: str = "Text fields") -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.segments = segments
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Select the words that change for every sheet, then click <b>Make Field</b>.", self))
        self.edit = QTextEdit(self)
        self.edit.setReadOnly(True)
        self.edit.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
        self.edit.setMinimumSize(420, 120)
        layout.addWidget(self.edit)
        row = QHBoxLayout()
        self.make_button = QPushButton("Make Field", self)
        self.make_button.clicked.connect(self._make)
        self.whole = QPushButton("Whole Text Is One Field", self)
        self.whole.clicked.connect(self._whole)
        self.remove = QPushButton("Remove Field", self)
        self.remove.clicked.connect(self._remove)
        for button in (self.make_button, self.whole, self.remove):
            row.addWidget(button)
        row.addStretch(1)
        layout.addLayout(row)
        self.summary = QLabel(self)
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel, self)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.edit.cursorPositionChanged.connect(self._update_buttons)
        self.edit.selectionChanged.connect(self._update_buttons)
        self.render()

    def render(self) -> None:
        self.edit.clear()
        cursor = self.edit.textCursor()
        plain = QTextCharFormat()
        field = QTextCharFormat()
        field.setBackground(FIELD_COLOR)
        field.setForeground(QColor(255, 255, 255))
        for part in self.segments.parts:
            if part[0] == "text":
                cursor.insertText(part[1], plain)
            else:
                fmt = QTextCharFormat(field)
                fmt.setToolTip(f"Field: {part[1]}")
                cursor.insertText(part[2] or " ", fmt)
        names = [f"<b>{n}</b> ({self.segments.samples()[n]})" for n in self.segments.fields()]
        self.summary.setText("Fields: " + ", ".join(names) if names else "No fields yet: this text stays the same.")
        self._update_buttons()

    def _selection(self) -> tuple[int, int]:
        cursor = self.edit.textCursor()
        return cursor.selectionStart(), cursor.selectionEnd()

    def _update_buttons(self) -> None:
        start, end = self._selection()
        self.make_button.setEnabled(end > start)
        self.remove.setEnabled(self.segments.field_at(self.edit.textCursor().position()) is not None)

    def _ask_name(self, default: str) -> str | None:
        name, ok = QInputDialog.getText(self, "Field name", "Name of this field (what you'll fill in):",
                                        text=default)
        name = name.strip()
        if not ok or not name:
            return None
        if "{" in name or "}" in name or name == "defaults":
            QMessageBox.warning(self, "Field name", f"'{name}' can't be a field name.")
            return None
        return name

    def _make(self) -> None:
        start, end = self._selection()
        selected = self.segments.display()[start:end]
        # Leave spaces around the selection outside the field.
        start += len(selected) - len(selected.lstrip())
        end -= len(selected) - len(selected.rstrip())
        if end <= start:
            return
        name = self._ask_name(pretty(selected.strip())[:30])
        if name is None:
            return
        try:
            self.segments.make_field(start, end, name)
        except ValueError as exc:
            QMessageBox.warning(self, "Make Field", str(exc))
            return
        self.render()

    def _whole(self) -> None:
        name = self._ask_name(self.segments.fields()[0] if self.segments.fields() else "Text")
        if name is not None:
            self.segments = Segments([("field", name, self.segments.display())])
            self.render()

    def _remove(self) -> None:
        name = self.segments.field_at(self.edit.textCursor().position())
        if name is not None:
            self.segments.remove_field(name)
            self.render()


# ---- Make Template ---------------------------------------------------------------------------------


class SlotControls(QWidget):
    """A slot's settings in one line: Fit, Keep, and ⚙ for Small images and the lock."""

    def __init__(self, attrs: dict[str, Any], parent: Any = None) -> None:
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        self.fit = QComboBox(self)
        for key in FITS:
            self.fit.addItem(FIT_LABELS[key], key)
        guessed = "cover" if attrs.get("crop") is not None and not attrs.get("tpl_field") else "contain"
        self.fit.setCurrentIndex(self.fit.findData(attrs.get("tpl_fit") or guessed))
        self.fit.setToolTip("How an image of another shape fits this slot")
        self.anchor = QComboBox(self)
        for key in ANCHORS:
            self.anchor.addItem(ANCHOR_LABELS[key], key)
        self.anchor.setCurrentIndex(self.anchor.findData(attrs.get("tpl_anchor", "center")))
        self.anchor.setToolTip("Keep: which part stays in frame when cropping, or where the image sits")
        self.more = QToolButton(self)
        self.more.setText("⚙")
        self.more.setPopupMode(QToolButton.InstantPopup)
        menu = QMenu(self.more)
        menu.addSection("Images smaller than the slot needs")
        self.upscale_actions = {}
        group = QActionGroup(menu)
        for key in UPSCALES:
            action = menu.addAction(UPSCALE_LABELS[key])
            action.setCheckable(True)
            action.setChecked(attrs.get("tpl_upscale", "warn") == key)
            group.addAction(action)
            self.upscale_actions[key] = action
        menu.addSeparator()
        self.lock = menu.addAction("Inputs can't change the fit")
        self.lock.setCheckable(True)
        self.lock.setChecked(bool(attrs.get("tpl_lock", False)))
        self.more.setMenu(menu)
        menu.triggered.connect(lambda _a: self._tip())
        row.addWidget(self.fit, 1)
        row.addWidget(self.anchor, 1)
        row.addWidget(self.more)
        self._tip()

    def _tip(self) -> None:
        upscale = next(k for k, a in self.upscale_actions.items() if a.isChecked())
        self.more.setToolTip(f"Small images: {UPSCALE_LABELS[upscale]}"
                             + (" · locked: inputs can't change the fit" if self.lock.isChecked() else ""))

    def settings(self) -> dict[str, Any]:
        upscale = next(k for k, a in self.upscale_actions.items() if a.isChecked())
        return {"fit": self.fit.currentData(), "anchor": self.anchor.currentData(), "upscale": upscale,
                "lock": self.lock.isChecked()}


def scene_rect(item: Any) -> Any:
    """What an item shows, in scene space (a cropped image: its visible part, not the whole picture)."""
    polygon = getattr(item, "scene_polygon", None)
    return polygon().boundingRect() if polygon is not None else item.sceneBoundingRect()


def sheet_order(ui: Any, names: list[str], areas: list[str] | None = None) -> list[str]:
    """Nodes in the order they sit on the sheet: by render area (``areas`` order), then row by row
    (things whose tops are above the row's first item's middle share its row), left to right in a
    row. Nodes not on the canvas keep their order, last. Pass leaf items (images, texts), not the
    groups holding them: a tall group would pull a whole column into one row."""
    scene = ui.session.scene
    areas = areas or []
    placed: dict[int, list[tuple[Any, int, str]]] = {}
    loose = []
    for index, name in enumerate(names):
        item = ui.canvas.item(name) if name and scene.has(name) else None
        if item is None:
            loose.append(name)
            continue
        area = next((a for a in scene.ancestors(name) if a in areas), None)
        placed.setdefault(areas.index(area) if area in areas else len(areas), []).append(
            (scene_rect(item), index, name))
    ordered = []
    for _area, members in sorted(placed.items()):
        members.sort(key=lambda m: (m[0].top(), m[0].left(), m[1]))
        while members:
            middle = members[0][0].center().y()
            row = [m for m in members if m[0].top() < middle]
            members = [m for m in members if m[0].top() >= middle]
            ordered.extend(n for _r, _i, n in sorted(row, key=lambda m: (m[0].left(), m[1])))
    return ordered + loose


def place_words(ui: Any, area: str, name: str) -> str:
    """Where a node sits in its render area, in words: "top left", "middle", "bottom right"…"""
    area_item, item = ui.canvas.item(area), ui.canvas.item(name)
    if area_item is None or item is None:
        return ""
    frame, centre = scene_rect(area_item), scene_rect(item).center()
    if frame.width() <= 0 or frame.height() <= 0:
        return ""
    fx = (centre.x() - frame.left()) / frame.width()
    fy = (centre.y() - frame.top()) / frame.height()
    vertical = "top" if fy < 1 / 3 else "bottom" if fy > 2 / 3 else "middle"
    horizontal = "left" if fx < 1 / 3 else "right" if fx > 2 / 3 else ""
    if vertical == "middle" and not horizontal:
        return "centre"
    return f"{vertical} {horizontal}".strip()


def name_from_file(path: str) -> str:
    """A field name from an image's file name (front.png → front), "" when it can't be one."""
    stem = Path(path).stem.strip() if path else ""
    stem = re.sub(r"[{}.]+", "_", stem).strip("_ ")
    return "" if stem.lower() in ("", "defaults", "templates", "file") else stem


class MakeTemplateDialog(QDialog):
    """A checklist of what a render area holds: tick what changes for every sheet and name it."""

    def __init__(self, ui: Any, area: str) -> None:
        super().__init__(ui.app.main_window())
        self.ui = ui
        self.area = area
        scene = ui.session.scene
        title = str(scene.get_node(area).attrs.get("title", "")) or area
        self.editing = any(scene.get_node(n).attrs.get("tpl_field") or scene.get_node(n).attrs.get("tpl_text")
                           or scene.get_node(n).attrs.get("tpl_grid") for n in scene.descendants(area))
        self.setWindowTitle(f"{'Edit' if self.editing else 'Make'} Template: {title}")
        self.rows: list[dict[str, Any]] = []
        self.remaking = any(scene.get_node(n).attrs.get("tpl_field") or scene.get_node(n).attrs.get("tpl_text")
                            for n in scene.descendants(area))
        layout = QVBoxLayout(self)
        intro = QLabel(("<b>This render is a template.</b> Change what's a field, what it's called and how "
                        "images fit their slot. What the fields show now stays." if self.editing else
                        "Tick what <b>changes for every sheet</b> and give it a name: that's what you'll fill in "
                        "later. Unticked things stay exactly as they are (a logo, a frame, a heading)."), self)
        intro.setWordWrap(True)
        layout.addWidget(intro)
        body = QWidget()
        column = QVBoxLayout(body)
        # What's on the sheet first: that's what the artist came to choose. Grid offers below, folded.
        self.list_section = QLabel("<b>What's on the sheet</b> · top to bottom", body)
        column.addWidget(self.list_section)
        self.grid = QGridLayout()
        self.grid.setColumnStretch(2, 1)
        self.grid.setColumnMinimumWidth(3, 220)
        column.addLayout(self.grid)
        self.grid_hint = QLabel(
            "<span style='color:#8a93a3'>To fill a place with any number of images (a <b>grid</b>), give "
            "two or more images the same size first: select them, pick the one to copy last, and use "
            "<i>Arrange › Match Size to Last Picked</i>.</span>", body)
        self.grid_hint.setWordWrap(True)
        column.addWidget(self.grid_hint)
        self.grid_section = QWidget(body)
        section = QVBoxLayout(self.grid_section)
        section.setContentsMargins(0, 8, 0, 0)
        self.grid_toggle = QToolButton(self.grid_section)
        self.grid_toggle.setCheckable(True)
        self.grid_toggle.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.grid_toggle.setArrowType(Qt.RightArrow)
        self.grid_toggle.setAutoRaise(True)
        self.grid_toggle.setStyleSheet("font-weight: bold;")
        section.addWidget(self.grid_toggle)
        self.grid_body = QWidget(self.grid_section)
        inside = QVBoxLayout(self.grid_body)
        inside.setContentsMargins(0, 0, 0, 0)
        explain = QLabel(
            "<span style='color:#8a93a3'>Images of the same size (within "
            f"{round(SIMILAR_TOLERANCE * 100)}% in width and height) can become a <b>grid</b>: one field that "
            "takes any number of images, laid out where these are. Left unticked, each image stays its own "
            "field above.</span>", self.grid_body)
        explain.setWordWrap(True)
        inside.addWidget(explain)
        self.grid_box = QVBoxLayout()
        self.grid_box.setSpacing(8)
        inside.addLayout(self.grid_box)
        section.addWidget(self.grid_body)
        self.grid_toggle.toggled.connect(self._fold_grids)
        column.addWidget(self.grid_section)
        column.addStretch(1)
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidget(body)
        scroll.setMinimumHeight(220)
        layout.addWidget(scroll, 1)
        self.setMinimumSize(760, 460)
        self.resize(900, 640)
        counts = {"image": 0, "text": 0}
        grid_names = {f["name"] for f in query(ui, "templates.fields") if f["kind"] == "grid"}
        listed = [n for n in scene.descendants(area) if scene.get_node(n).node_type in (IMAGE, TEXT)]
        for name in sheet_order(ui, listed, [area]):  # only what's listed: a tall group would swallow rows
            node = scene.get_node(name)
            if node.attrs.get("tpl_cell") in grid_names:
                continue  # a grid's cell: shown with its grid
            if node.node_type == IMAGE:
                counts["image"] += 1
                self._image_row(name, node.attrs, counts["image"])
            elif node.node_type == TEXT:
                counts["text"] += 1
                self._text_row(name, node.attrs, counts["text"])
        if not self.rows:
            self.grid.addWidget(QLabel("This render area holds no images or texts yet: put some on it first."),
                                0, 0, 1, 4)
        self.grids: list[dict[str, Any]] = []
        self.problem = QLabel(self)
        self.problem.setStyleSheet("color: #e0603c;")
        self.problem.setWordWrap(True)
        buttons = QDialogButtonBox(QDialogButtonBox.Cancel, self)
        self.ok = buttons.addButton("Save Changes" if self.editing else "Make Template", QDialogButtonBox.AcceptRole)
        if self.editing:
            stop = buttons.addButton("Stop Being a Template", QDialogButtonBox.ResetRole)
            stop.setToolTip("Every field goes back to a plain image or text, showing what it shows now")
            stop.clicked.connect(self._stop)
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        self.grid.setColumnMinimumWidth(4, 250)
        self._existing_grids()
        self._suggest_grids()
        self.grid_section.setVisible(bool(self.grids))
        self.grid_hint.setVisible(not self.grids and counts["image"] >= 2)
        # Open when there already is a grid; offers alone stay folded (one click away).
        self.grid_toggle.setChecked(any(g["first"] for g in self.grids))
        self._fold_grids(self.grid_toggle.isChecked())
        for row in self.rows:
            row["check"].toggled.connect(lambda _on: self.validate())
            row["field"].textChanged.connect(lambda _t: self.validate())
        layout.addWidget(self.problem)
        layout.addWidget(buttons)
        self.validate()

    def _fold_grids(self, open_: bool) -> None:
        self.grid_toggle.setArrowType(Qt.DownArrow if open_ else Qt.RightArrow)
        self.grid_body.setVisible(open_)
        grids = getattr(self, "grids", [])
        made = sum(1 for g in grids if g["check"].isChecked())
        offered = len(grids)
        self.grid_toggle.setText(f"Repeating images · {offered} set{'s' if offered != 1 else ''} of same-size "
                                 "images" + (f", {made} made a grid" if made else ""))

    def _thumb(self, name: str, width: int = 64, height: int = 48) -> QLabel:
        label = QLabel()
        item = self.ui.canvas.item(name)
        # final: wait for the decoded picture (a thumbnail of a not-yet-loaded image would be blank)
        image = self.ui.canvas.render_items([item], max_side=96, final=True) if item is not None else None
        if image is not None:
            label.setPixmap(QPixmap.fromImage(image.scaled(width, height, Qt.KeepAspectRatio,
                                                           Qt.SmoothTransformation)))
        label.setFixedSize(width + 4, height + 2)
        label.setAlignment(Qt.AlignCenter)
        return label

    def _image_row(self, name: str, attrs: dict[str, Any], number: int) -> None:
        row = len(self.rows)
        check = QCheckBox()
        # Remaking a template: keep what was a field. First time: every image is ticked.
        remaking = self.remaking
        check.setChecked(bool(attrs.get("tpl_field")) or not remaking)
        linked = str(attrs.get("path") or "")
        field = QLineEdit(str(attrs.get("tpl_field") or name_from_file(linked) or f"Image {number}"))
        where = place_words(self.ui, self.area, name)
        source = Path(linked).name if linked else ""
        check.toggled.connect(field.setEnabled)
        label = QLabel("Image · " + (" · ".join(p for p in (where, source) if p) or name))
        label.setToolTip(name + (f" · {linked}" if linked else ""))
        slot = SlotControls(attrs)
        slot.setEnabled(check.isChecked())
        check.toggled.connect(slot.setEnabled)
        self.grid.addWidget(check, row, 0)
        self.grid.addWidget(self._thumb(name), row, 1)
        self.grid.addWidget(label, row, 2)
        self.grid.addWidget(field, row, 3)
        self.grid.addWidget(slot, row, 4)
        self.rows.append({"kind": "image", "node": name, "check": check, "field": field, "label": label,
                          "text": label.text(), "slot": slot})

    def _text_row(self, name: str, attrs: dict[str, Any], number: int) -> None:
        row = len(self.rows)
        segments = Segments.from_node(attrs)
        check = QCheckBox()
        check.setChecked(bool(attrs.get("tpl_text")) or not self.remaking)
        shown = segments.display().replace("\n", " ")
        label = QLabel(f"Text · “{shown[:40]}{'…' if len(shown) > 40 else ''}”")
        field = QLineEdit(segments.fields()[0] if len(segments.fields()) == 1 and len(segments.parts) == 1
                          else f"Text {number}")
        pick = QPushButton("Pick Words…")
        pick.setToolTip("Only some words change (an artist name in a caption)? Pick them.")
        state = {"segments": segments if attrs.get("tpl_text") and len(segments.parts) > 1 else None}
        summary = QLabel()

        def show() -> None:
            picked = state["segments"]
            field.setVisible(picked is None)
            summary.setVisible(picked is not None)
            if picked is not None:
                summary.setText("Fields: " + (", ".join(picked.fields()) or "none"))

        def choose() -> None:
            start = state["segments"] or Segments([("text", segments.display())])
            dialog = WordPicker(self, Segments(list(start.parts)))
            if dialog.exec():
                state["segments"] = dialog.segments
                check.setChecked(bool(dialog.segments.fields()))
                show()

        pick.clicked.connect(choose)
        check.toggled.connect(field.setEnabled)
        check.toggled.connect(pick.setEnabled)
        box = QWidget()
        inner = QHBoxLayout(box)
        inner.setContentsMargins(0, 0, 0, 0)
        inner.addWidget(field, 1)
        inner.addWidget(summary, 1)
        inner.addWidget(pick)
        self.grid.addWidget(check, row, 0)
        glyph = QLabel("T")
        glyph.setStyleSheet("font-size: 22px; font-weight: bold;")
        self.grid.addWidget(glyph, row, 1, Qt.AlignCenter)
        self.grid.addWidget(label, row, 2)
        self.grid.addWidget(box, row, 3)
        self.rows.append({"kind": "text", "node": name, "check": check, "field": field, "state": state,
                          "attrs": attrs, "label": label, "text": label.text(), "pick": pick})
        show()

    def _box(self, name: str) -> QRectF | None:
        item = self.ui.canvas.item(name)
        return item.mapRectToParent(item.content_rect()) if item is not None else None

    def _card(self, title_nodes: list[str], name_text: str, note: str, attrs: dict[str, Any],
              checked: bool) -> dict[str, Any]:
        """A grid as a card: tick, name, thumbnails of its images, its slot settings."""
        card = QFrame()
        card.setObjectName("gridCard")
        card.setStyleSheet("#gridCard { border: 1px solid #3a3f4b; border-radius: 6px; background: #20232a; }"
                           "#gridCard QLabel, #gridCard QCheckBox { background: transparent; }")
        inner = QVBoxLayout(card)
        top = QHBoxLayout()
        check = QCheckBox("Repeat as a grid")
        check.setStyleSheet("font-weight: bold;")
        check.setToolTip("Fill it with any number of images: the cells are laid out in the same region, "
                         "smaller when more than fit")
        name = QLineEdit(name_text)
        name.setMinimumWidth(160)
        top.addWidget(check)
        top.addStretch(1)
        top.addWidget(QLabel("Field"))
        top.addWidget(name)
        inner.addLayout(top)
        strip = QHBoxLayout()
        strip.setSpacing(4)
        for node in title_nodes[:8]:
            strip.addWidget(self._thumb(node, 48, 36))
        if len(title_nodes) > 8:
            strip.addWidget(QLabel(f"+{len(title_nodes) - 8}"))
        strip.addStretch(1)
        slot = SlotControls(attrs)
        strip.addWidget(slot)
        inner.addLayout(strip)
        text = QLabel(note)
        text.setWordWrap(True)
        text.setStyleSheet("color: #8a93a3;")
        inner.addWidget(text)
        self.grid_box.addWidget(card)

        def toggled(on: bool) -> None:
            name.setEnabled(on)
            slot.setEnabled(on)
            self.validate()

        check.toggled.connect(toggled)
        name.textChanged.connect(lambda _t: (self._mark_members(), self.validate()))
        check.setChecked(checked)
        toggled(checked)
        return {"check": check, "name": name, "slot": slot, "toggled": toggled}

    def _existing_grids(self) -> None:
        """The area's grids as they are (untick: they stop being grids, their cells stay)."""
        scene = self.ui.session.scene
        for field, entry in [(f, g) for f in query(self.ui, "templates.fields") if f["kind"] == "grid"
                             for g in f["grids"]]:
            name = entry["first"]
            if self.area not in scene.ancestors(name):
                continue
            grid = scene.get_node(name).attrs["tpl_grid"]
            cells = entry["cells"]
            value = grid.get("value")
            shown = (f"Filled with {len(cells)} image{'s' if len(cells) != 1 else ''}" if value is not None
                     else f"Showing its {len(cells)} sample image{'s' if len(cells) != 1 else ''}")
            note = (f"{shown}" + (" with captions" if grid.get("caption") else "")
                    + ". Untick to make its cells plain images again.")
            card = self._card(cells, grid["name"], note, scene.get_node(name).attrs, True)
            card.update({"first": name, "nodes": cells, "captions": []})
            self.grids.append(card)

    def _suggest_grids(self) -> None:
        """Offer each set of same-sized images as a grid (with the captions under them)."""
        boxes = {r["node"]: b for r in self.rows if r["kind"] == "image" and (b := self._box(r["node"])) is not None}
        texts = {r["node"]: b for r in self.rows if r["kind"] == "text" and (b := self._box(r["node"])) is not None}
        by_row = {r["node"]: r for r in self.rows}
        taken: set[str] = set()
        used = {g["name"].text() for g in self.grids}
        number = 0
        for group in similar_groups(boxes):
            group.sort(key=lambda n: (round(boxes[n].top() / max(1.0, boxes[n].height() / 2)), boxes[n].left()))
            captions = [caption_under(boxes[n], texts, taken) for n in group]
            taken.update(c for c in captions if c)
            number += 1
            name = "Images" if number == 1 else f"Images {number}"
            while name in used:
                number += 1
                name = f"Images {number}"
            used.add(name)
            with_captions = sum(1 for c in captions if c)
            note = (f"These {len(group)} images"
                    + (f" and the {with_captions} caption{'s' if with_captions != 1 else ''} under them"
                       if with_captions else "")
                    + " are the same size. Ticked, the first one"
                    + (" and its caption" if with_captions else "")
                    + " becomes one cell, repeated for every image you give the grid; the others only show"
                    + " where the cells go.")
            members = [by_row[n] for n in group] + [by_row[c] for c in captions if c]
            # Only offered: a grid is made when the artist ticks it.
            card = self._card(group, name, note, self.ui.session.scene.get_node(group[0]).attrs, False)
            card.update({"first": None, "nodes": group, "captions": captions})

            def toggled(on: bool, members: list[dict[str, Any]] = members, box: QLineEdit = card["name"]) -> None:
                for member in members:
                    if on:
                        member["check"].setChecked(False)
                    member["check"].setEnabled(not on)
                    member["field"].setEnabled(not on and member["check"].isChecked())
                    for key in ("pick", "slot"):
                        if member.get(key) is not None:
                            member[key].setEnabled(not on and member["check"].isChecked())
                    member["grid"] = box if on else None
                self._mark_members()
                self.validate()

            card["check"].toggled.connect(toggled)
            toggled(card["check"].isChecked())
            self.grids.append(card)

    def _mark_members(self) -> None:
        """Rows inside a ticked grid say so (they're filled through the grid)."""
        for row in self.rows:
            grid = row.get("grid")
            if grid is not None:
                row["label"].setText(f"{row['text']}  <span style='color:#8a93a3'>▦ in grid "
                                     f"‘{grid.text().strip()}’</span>")
            else:
                row["label"].setText(row["text"])

    def names(self) -> list[tuple[str, QLineEdit]]:
        """Every field name about to be made, with the box it's typed in."""
        out = [(g["name"].text().strip(), g["name"]) for g in self.grids if g["check"].isChecked()]
        for row in self.rows:
            if not row["check"].isChecked() or row.get("grid") is not None:
                continue
            picked = row.get("state", {}).get("segments") if row["kind"] == "text" else None
            if picked is not None:
                out.extend((f, row["field"]) for f in picked.fields())
            else:
                out.append((row["field"].text().strip(), row["field"]))
        return out

    def validate(self) -> bool:
        """Every name given and different: else say which, mark it red and wait."""
        if not hasattr(self, "ok"):
            return True
        problem = ""
        seen: dict[str, QLineEdit] = {}
        bad: set[int] = set()
        for name, box in self.names():
            if not name:
                problem = problem or "Every ticked field needs a name"
                bad.add(id(box))
            elif name.lower() in seen:
                problem = problem or f"Two fields are called ‘{name}’: give each its own name"
                bad.update({id(box), id(seen[name.lower()])})
            else:
                seen[name.lower()] = box
        boxes = [g["name"] for g in self.grids] + [r["field"] for r in self.rows]
        for box in boxes:
            box.setStyleSheet("border: 1px solid #e0603c;" if id(box) in bad else "")
        self.problem.setText(problem)
        self.problem.setVisible(bool(problem))
        self.ok.setEnabled(bool(self.rows) and not problem)
        return not problem

    def spec(self) -> tuple[dict[str, str], dict[str, Any]]:
        images: dict[str, str] = {}
        texts: dict[str, Any] = {}
        for row in self.rows:
            on = row["check"].isChecked()
            if row["kind"] == "image":
                images[row["node"]] = {"field": row["field"].text().strip(), **row["slot"].settings()} if on else ""
            elif on:
                picked = row["state"]["segments"]
                if picked is None:
                    texts[row["node"]] = row["field"].text().strip()
                else:
                    texts[row["node"]] = {"text": picked.template(), "samples": picked.samples(),
                                          "runs": picked.template_runs(row["attrs"].get("runs"))}
        return images, texts

    def grid_spec(self) -> dict[str, Any]:
        out = {}
        for g in self.grids:
            if not g["check"].isChecked():
                continue
            spec = {"first": g["first"]} if g["first"] else {"nodes": g["nodes"], "captions": g["captions"]}
            out[g["name"].text().strip()] = {**spec, **g["slot"].settings()}
        return out

    def _stop(self) -> None:
        if QMessageBox.question(self, "Stop Being a Template",
                                "Make every field a plain image or text again? (Undo brings it back.)") \
                != QMessageBox.Yes:
            return
        try:
            self.ui.run("templates.clear", [self.area])
        except CommandError as exc:
            QMessageBox.warning(self, "Stop Being a Template", str(exc))
            return
        self.ui.status("No longer a template")
        self.reject()

    def _accept(self) -> None:
        if not self.validate():
            return
        images, texts = self.spec()
        try:
            fields = self.ui.run("templates.make", self.area, images, texts, self.grid_spec())
        except CommandError as exc:
            QMessageBox.warning(self, "Make Template", str(exc))
            return
        self.ui.status(f"Template made: {len(fields)} field{'s' if len(fields) != 1 else ''} "
                       f"({', '.join(fields)})" if fields else "No fields: nothing will change from sheet to sheet")
        self.accept()


# ---- The Fill Template form --------------------------------------------------------------------------


class DropWell(QLabel):
    """An image field in the form: shows what fills it; drop or click to choose a file. With *Fill
    (crop)*, dragging inside it moves which part stays in frame."""

    def __init__(self, on_file: Callable[[str], None], on_focus: Callable[[float, float], None]) -> None:
        super().__init__()
        self.on_file = on_file
        self.on_focus = on_focus
        self.focusable = False
        self._press: QPointF | None = None
        self._dragged = False
        self.setAcceptDrops(True)
        self.setFixedSize(WELL_SIZE)
        self.setAlignment(Qt.AlignCenter)
        self.setFrameShape(QFrame.StyledPanel)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip("Drop an image here, or click to choose one")

    def dragEnterEvent(self, event: Any) -> None:  # noqa: N802
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event: Any) -> None:  # noqa: N802
        files = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
        if files:
            event.acceptProposedAction()
            self.on_file(files[0])

    def mousePressEvent(self, event: Any) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            self._press = event.position()
            self._dragged = False

    def mouseMoveEvent(self, event: Any) -> None:  # noqa: N802
        if self._press is not None and self.focusable:
            if (event.position() - self._press).manhattanLength() > 4:
                self._dragged = True
                self.setCursor(Qt.CrossCursor)

    def mouseReleaseEvent(self, event: Any) -> None:  # noqa: N802
        if self._press is None:
            return
        self._press = None
        self.setCursor(Qt.PointingHandCursor)
        if self._dragged:
            pos = event.position()
            self.on_focus(min(1.0, max(0.0, pos.x() / self.width())), min(1.0, max(0.0, pos.y() / self.height())))
            return
        path, _ = QFileDialog.getOpenFileName(self, "Choose an image", "", IMAGE_FILTER)
        if path:
            self.on_file(path)


IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff", ".exr"}


def image_files(paths: list[str]) -> list[str]:
    """Files and folders dropped or chosen → the image files, folders expanded and sorted by name."""
    out: list[str] = []
    for path in paths:
        entry = Path(path)
        if entry.is_dir():
            out.extend(str(f) for f in sorted(entry.iterdir(), key=lambda f: f.name.lower())
                       if f.is_file() and f.suffix.lower() in IMAGE_EXTS)
        elif entry.is_file():
            out.append(str(entry))
    return out


class GridWell(QListWidget):
    """A grid field in the form: its images in order. Drop files or folders to add, drag to reorder,
    double-click to rename a caption, Delete to remove."""

    def __init__(self, on_change: Callable[[], None]) -> None:
        super().__init__()
        self.on_change = on_change
        self.setViewMode(QListWidget.IconMode)
        self.setIconSize(QSize(72, 54))
        self.setGridSize(QSize(92, 84))
        self.setResizeMode(QListWidget.Adjust)
        self.setWrapping(True)
        self.setMinimumHeight(110)
        self.setSelectionMode(QListWidget.ExtendedSelection)
        self.setDragDropMode(QListWidget.InternalMove)
        self.setDefaultDropAction(Qt.MoveAction)
        self.setAcceptDrops(True)
        self.setToolTip("Drop images or folders here · drag to reorder · double-click to rename · Delete removes")
        self.itemDoubleClicked.connect(self._rename)
        self.model().rowsMoved.connect(lambda *_a: self.on_change())

    def items(self) -> list[dict[str, Any]]:
        return [dict(self.item(i).data(Qt.UserRole)) for i in range(self.count())]

    def set_items(self, items: list[dict[str, Any]], icons: list[QPixmap | None]) -> None:
        self.blockSignals(True)
        self.model().blockSignals(True)
        self.clear()
        for item, icon in zip(items, icons + [None] * (len(items) - len(icons))):
            entry = QListWidgetItem(str(item.get("name") or Path(item["image"]).stem))
            entry.setData(Qt.UserRole, item)
            entry.setToolTip(item["image"])
            if icon is not None:
                entry.setIcon(QIcon(icon))
            entry.setFlags(entry.flags() & ~Qt.ItemIsDropEnabled)
            self.addItem(entry)
        self.model().blockSignals(False)
        self.blockSignals(False)

    def add_files(self, paths: list[str]) -> None:
        for path in image_files(paths):
            entry = QListWidgetItem(Path(path).stem)
            entry.setData(Qt.UserRole, {"image": path})
            entry.setFlags(entry.flags() & ~Qt.ItemIsDropEnabled)
            self.addItem(entry)
        self.on_change()

    def remove_selected(self) -> None:
        for entry in self.selectedItems():
            self.takeItem(self.row(entry))
        self.on_change()

    def sort_by_name(self) -> None:
        items = sorted(self.items(), key=lambda i: Path(i["image"]).name.lower())
        self.set_items(items, [])
        self.on_change()

    def _rename(self, entry: QListWidgetItem) -> None:
        data = dict(entry.data(Qt.UserRole))
        current = str(data.get("name") or Path(data["image"]).stem)
        text, ok = QInputDialog.getText(self, "Caption", "Name shown under this image:", text=current)
        if ok:
            if text.strip() and text.strip() != Path(data["image"]).stem:
                data["name"] = text.strip()
            else:
                data.pop("name", None)
            entry.setData(Qt.UserRole, data)
            entry.setText(text.strip() or Path(data["image"]).stem)
            self.on_change()

    def keyPressEvent(self, event: Any) -> None:  # noqa: N802
        if event.key() in (Qt.Key_Delete, Qt.Key_Backspace):
            self.remove_selected()
            return
        super().keyPressEvent(event)

    def dragEnterEvent(self, event: Any) -> None:  # noqa: N802
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event: Any) -> None:  # noqa: N802
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            return
        super().dragMoveEvent(event)

    def dropEvent(self, event: Any) -> None:  # noqa: N802
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            self.add_files([u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()])
            return
        super().dropEvent(event)


def quiet(label: QLabel) -> None:
    """Secondary text: the theme's own text colour, softened (readable in light and dark themes)."""
    palette = label.palette()
    colour = palette.color(QPalette.WindowText)
    colour.setAlphaF(0.68)
    palette.setColor(QPalette.WindowText, colour)
    label.setPalette(palette)


class FillForm(QDialog):
    """One row per field: type texts, drop images. Every change fills the board at once (undoable)."""

    def __init__(self, ui: Any) -> None:
        super().__init__(ui.app.main_window())
        self.ui = ui
        self.app = ui.app
        self.session = ui.session
        self.setWindowTitle("Fill Template")
        self.setWindowFlag(Qt.Window, True)
        self.rows: dict[str, dict[str, Any]] = {}
        self._shape: list[tuple[str, str]] = []
        self._seen: int | None = None
        self._pending: dict[str, Any] = {}
        layout = QVBoxLayout(self)
        self.title = QLabel(self)
        layout.addWidget(self.title)
        self.body = QWidget()
        self.grid = QGridLayout(self.body)
        self.grid.setColumnStretch(2, 1)
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setWidget(self.body)
        scroll.setMinimumSize(560, 360)
        layout.addWidget(scroll, 1)
        bar = QHBoxLayout()
        # Less used: behind one menu, so the bar holds only the next steps.
        self.more = QToolButton(self)
        self.more.setText("⋯ More")
        self.more.setPopupMode(QToolButton.InstantPopup)
        self.more.setToolButtonStyle(Qt.ToolButtonTextOnly)
        menu = QMenu(self.more)
        menu.setToolTipsVisible(True)
        for text, tip, slot in (
                ("Load Inputs…", "Fill every field from a saved inputs file (JSON), or from a render (PNG) of this "
                 "template", self._load),
                ("Save Inputs…", "Save what the fields hold now, to reuse or to hand to a pipeline", self._save),
                ("Reset to Samples", "Show the template's own images and words again", self._reset),
                (None, None, None),
                ("Bake into Board", "Keep what the fields show now as plain images and texts: the render area stops "
                 "being a template (undo brings it back). To keep the template and get a baked copy, use Export… "
                 "and save as a PixelRef board (.pxref)", self._bake)):
            if text is None:
                menu.addSeparator()
                continue
            action = menu.addAction(text)
            action.setToolTip(tip)
            action.triggered.connect(lambda _c=False, s=slot: s())
        self.more.setMenu(menu)
        bar.addWidget(self.more)
        bar.addStretch(1)
        batch = QPushButton("Batch…", self)
        batch.setToolTip("Make many sheets at once: a table of sheets, from a spreadsheet or a folder per sheet")
        batch.clicked.connect(lambda: self.ui.app.run_command("templates.batch_dialog"))
        bar.addWidget(batch)
        preview = QPushButton("Preview…", self)
        preview.setToolTip("See the render at 100%")
        preview.clicked.connect(lambda: self._area_command("render_area.preview"))
        export = QPushButton("Export…", self)
        export.setToolTip("Save the render as an image, or as a baked PixelRef board (.pxref)")
        export.setDefault(True)
        export.clicked.connect(self._export)
        bar.addWidget(preview)
        bar.addWidget(export)
        layout.addLayout(bar)
        self.text_timer = QTimer(self)
        self.text_timer.setSingleShot(True)
        self.text_timer.setInterval(TEXT_REFRESH_MS)
        self.text_timer.timeout.connect(self._flush_texts)
        self.poll = QTimer(self)
        self.poll.setInterval(FORM_REFRESH_MS)
        self.poll.timeout.connect(self.sync)
        self.poll.start()
        self.resize(760, 640)
        self.sync(force=True)

    # ---- Building and following the board ------------------------------------------------------

    def fields(self) -> list[dict[str, Any]]:
        return query(self.ui, "templates.fields")

    def sync(self, force: bool = False) -> None:
        """Follow the board: rebuild when its fields changed, refresh values otherwise."""
        if not force and not self.isVisible():
            return
        revision = self.session.scene.revision
        if not force and revision == self._seen:
            return
        self._seen = revision
        try:
            fields = self.fields()
        except CommandError:  # the plugin was turned off under the form
            self.poll.stop()
            self.close()
            return
        shape = [(f["name"], f["kind"]) for f in fields]
        if shape != self._shape:
            self._build(fields)
        for field in fields:
            self._show(field)
        areas = self.areas()
        title = ", ".join(str(self.session.scene.get_node(a).attrs.get("title", a)) for a in areas)
        self.title.setText(f"<b>{title or 'This board'}</b> · {len(fields)} field{'s' if len(fields) != 1 else ''}"
                           if fields else "This board has no fields yet: use <b>Make Template…</b> on a render area.")

    def areas(self) -> list[str]:
        scene = self.session.scene
        found = []
        for field in self.fields():
            for name in field["nodes"]:
                area = next((a for a in scene.ancestors(name) if scene.get_node(a).node_type == RENDER_AREA), None)
                if area is not None and area not in found:
                    found.append(area)
        return found

    def _build(self, fields: list[dict[str, Any]]) -> None:
        while self.grid.count():
            item = self.grid.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        self.rows = {}
        self._shape = [(f["name"], f["kind"]) for f in fields]
        words = self.in_sheet_order([f for f in fields if f["kind"] == "text"])
        images = self.in_sheet_order([f for f in fields if f["kind"] != "text"])
        row = 0
        for heading, section in (("Words", words), ("Images", images)):
            if not section:
                continue
            header = QLabel(heading.upper())
            font = header.font()
            font.setBold(True)
            font.setPointSizeF(font.pointSizeF() * 0.85)
            font.setLetterSpacing(QFont.PercentageSpacing, 108)
            header.setFont(font)
            quiet(header)
            header.setContentsMargins(0, 6, 0, 2)
            self.grid.addWidget(header, row, 0, 1, 4)
            row += 1
            for field in section:
                self._field_row(row, field)
                row += 1
        self.grid.setRowStretch(row, 1)

    def in_sheet_order(self, fields: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Fields in the order their first nodes sit on the sheet (see ``sheet_order``)."""
        by_node: dict[str, list[dict[str, Any]]] = {}  # one caption can hold several fields
        for index, field in enumerate(fields):
            by_node.setdefault(field["nodes"][0] if field["nodes"] else f"?{index}", []).append(field)
        return [f for n in sheet_order(self.ui, list(by_node), self.areas()) for f in by_node[n]]

    def _field_row(self, row: int, field: dict[str, Any]) -> None:
        name = field["name"]
        self.grid.addWidget(QLabel(f"<b>{name}</b>"), row, 0, Qt.AlignTop)
        if field["kind"] == "image":
            self._image_row(row, name)
        elif field["kind"] == "grid":
            self._grid_row(row, name)
        else:
            self._text_row(row, name, field)
        undo = QToolButton()
        undo.setText("↺")
        undo.setToolTip("Back to the template's sample")
        undo.clicked.connect(lambda _c=False, n=name: self._fill({n: None}))
        self.grid.addWidget(undo, row, 3, Qt.AlignTop)

    def _settings(self, name: str, on_change: Callable[[str, Any], None]) -> dict[str, Any]:
        """Fit and Keep for an image or grid row: a one-line summary, and the dropdowns, hidden until
        ⋯ is clicked (or the artist has chosen something other than the template's choice)."""
        fit = QComboBox()
        fit.addItem("Template's choice", None)
        for key in FITS:
            fit.addItem(FIT_LABELS[key], key)
        fit.setToolTip("How an image of another shape fits this slot")
        anchor = QComboBox()
        anchor.addItem("Template's choice", None)
        for key in ANCHORS:
            anchor.addItem(ANCHOR_LABELS[key], key)
        anchor.setToolTip("Keep: which part stays in frame when cropping, or where the image sits")
        fit.activated.connect(lambda _i: on_change("fit", fit.currentData()))
        anchor.activated.connect(lambda _i: on_change("anchor", anchor.currentData()))
        details = QWidget()
        line = QHBoxLayout(details)
        line.setContentsMargins(0, 0, 0, 0)
        line.addWidget(QLabel("Fit"))
        line.addWidget(fit, 1)
        line.addWidget(QLabel("Keep"))
        line.addWidget(anchor, 1)
        details.setVisible(False)
        summary = QLabel()
        quiet(summary)
        low = QLabel()
        low.setStyleSheet("color: #e0603c; font-weight: bold;")
        more = QToolButton()
        more.setText("⋯")
        more.setCheckable(True)
        more.setToolTip("Change how this image fits its slot")
        more.toggled.connect(lambda _on, n=name: self._show_details(n))
        heading = QHBoxLayout()
        heading.setContentsMargins(0, 0, 0, 0)
        heading.addWidget(summary)
        heading.addWidget(low)
        heading.addStretch(1)
        heading.addWidget(more)
        return {"fit": fit, "anchor": anchor, "details": details, "summary": summary, "low": low, "more": more,
                "heading": heading, "chosen": False}

    def _show_details(self, name: str) -> None:
        row = self.rows.get(name)
        if row is not None:
            row["details"].setVisible(row["more"].isChecked() or row["chosen"])

    def _image_row(self, row: int, name: str) -> None:
        well = DropWell(lambda path, n=name: self._set_image(n, path),
                        lambda fx, fy, n=name: self._set_focus(n, fx, fy))
        info = QLabel()
        info.setWordWrap(True)
        parts = self._settings(name, lambda key, value, n=name: self._set_setting(n, key, value))
        side = QWidget()
        column = QVBoxLayout(side)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(2)
        column.addWidget(info)
        column.addLayout(parts.pop("heading"))
        column.addWidget(parts["details"])
        column.addStretch(1)
        self.grid.addWidget(well, row, 1, Qt.AlignTop)
        self.grid.addWidget(side, row, 2)
        self.rows[name] = {"kind": "image", "well": well, "info": info, **parts}

    def _grid_row(self, row: int, name: str) -> None:
        well = GridWell(lambda n=name: self._grid_changed(n))
        info = QLabel()
        parts = self._settings(name, lambda _key, _value, n=name: self._grid_changed(n))
        buttons = QHBoxLayout()
        for text, slot in (("Add Images…", lambda _c=False, n=name: self._grid_add(n, folder=False)),
                           ("Add Folder…", lambda _c=False, n=name: self._grid_add(n, folder=True)),
                           ("Remove", lambda _c=False, n=name: self.rows[n]["well"].remove_selected()),
                           ("Sort by Name", lambda _c=False, n=name: self.rows[n]["well"].sort_by_name())):
            button = QPushButton(text)
            button.clicked.connect(slot)
            buttons.addWidget(button)
        buttons.addStretch(1)
        side = QWidget()
        column = QVBoxLayout(side)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(2)
        column.addWidget(well)
        column.addLayout(buttons)
        column.addWidget(info)
        column.addLayout(parts.pop("heading"))
        column.addWidget(parts["details"])
        self.grid.addWidget(side, row, 1, 1, 2)
        self.rows[name] = {"kind": "grid", "well": well, "info": info, **parts}

    def _grid_add(self, name: str, folder: bool) -> None:
        if folder:
            chosen = QFileDialog.getExistingDirectory(self, "Add a Folder of Images", "")
            paths = [chosen] if chosen else []
        else:
            paths, _ = QFileDialog.getOpenFileNames(self, "Add Images", "", IMAGE_FILTER)
        if paths:
            self.rows[name]["well"].add_files(paths)

    def _grid_changed(self, name: str) -> None:
        row = self.rows[name]
        items = row["well"].items()
        defaults = {k: row[k].currentData() for k in ("fit", "anchor") if row[k].currentData() is not None}
        value: Any = {"defaults": defaults, "items": items} if defaults else items
        self._fill({name: value if items or defaults else []})

    def _text_row(self, row: int, name: str, field: dict[str, Any]) -> None:
        multi = "\n" in str(field.get("sample") or "")
        edit: Any = QPlainTextEdit() if multi else QLineEdit()
        edit.setPlaceholderText(str(field.get("sample") or ""))
        if multi:
            edit.setFixedHeight(64)
            edit.textChanged.connect(lambda n=name: self._typed(n))
        else:
            edit.textEdited.connect(lambda _t, n=name: self._typed(n))
        self.grid.addWidget(edit, row, 1, 1, 2)
        self.rows[name] = {"kind": "text", "edit": edit, "multi": multi}

    def _show(self, field: dict[str, Any]) -> None:
        row = self.rows.get(field["name"])
        if row is None:
            return
        if row["kind"] == "text":
            edit = row["edit"]
            if edit.hasFocus() or field["name"] in self._pending:
                return  # don't fight the artist's typing
            text = "" if field["value"] is None else str(field["value"])
            current = edit.toPlainText() if row["multi"] else edit.text()
            if current != text:
                edit.blockSignals(True)
                edit.setPlainText(text) if row["multi"] else edit.setText(text)
                edit.blockSignals(False)
            return
        if row["kind"] == "grid":
            self._show_grid(row, field)
            return
        value = field["value"]
        resolved = field.get("resolved") or {}
        node = field["nodes"][0]
        item = self.ui.canvas.item(node)
        image = self.ui.canvas.render_items([item], max_side=256, final=True) if item is not None else None
        if image is not None:
            row["well"].setPixmap(QPixmap.fromImage(image.scaled(WELL_SIZE - QSize(6, 6), Qt.KeepAspectRatio,
                                                                 Qt.SmoothTransformation)))
        if value is None:
            row["info"].setText("<i>Sample</i> · drop an image")
        else:
            size = resolved.get("size")
            row["info"].setText(f"{Path(value['image']).name}" + (f"  ({size[0]} × {size[1]})" if size else ""))
        # What is used now: the last fill's settings, or (showing the sample) the slot's own.
        settings = {**(field.get("settings") or {}), **(resolved.get("settings") or {})} if value is not None \
            else dict(field.get("settings") or {})
        sources = (resolved.get("sources") or {}) if value is not None else {}
        self._show_settings(row, value or {}, settings, sources, enabled=value is not None)
        row["well"].focusable = value is not None and settings.get("fit") == "cover"
        low = resolved.get("low_res") if value is not None else None
        row["low"].setText(f"LOW RES: {low[0]} px shown as {low[1]} px" if low and settings.get("upscale") == "warn"
                           else "")

    def _show_settings(self, row: dict[str, Any], chosen: dict[str, Any], settings: dict[str, Any],
                       sources: dict[str, Any], enabled: bool = True) -> None:
        """Fit / Keep: the dropdowns (first entry: what the template or the inputs' defaults give),
        the summary line, and the dropdowns shown while something else than that is chosen."""
        words = []
        for key in ("fit", "anchor"):
            combo = row[key]
            labels = FIT_LABELS if key == "fit" else ANCHOR_LABELS
            combo.blockSignals(True)
            combo.setEnabled(enabled)
            current = settings.get(key, BUILTIN[key])
            label = labels.get(current, str(current))
            combo.setItemText(0, f"Inputs default ({label})" if sources.get(key) == "inputs defaults"
                              else f"Template's choice ({label})")
            combo.setCurrentIndex(max(0, combo.findData(chosen[key])) if chosen.get(key) else 0)
            combo.blockSignals(False)
            words.append(label)
        if chosen.get("focus") is not None and settings.get("fit") == "cover":
            words[1] = "framed by hand"
        row["summary"].setText(" · ".join(words))
        row["chosen"] = any(chosen.get(k) for k in ("fit", "anchor"))
        row["details"].setVisible(row["more"].isChecked() or row["chosen"])

    def _show_grid(self, row: dict[str, Any], field: dict[str, Any]) -> None:
        value = field["value"]
        if isinstance(value, dict):
            items, defaults = value.get("items", []), value.get("defaults", {})
        else:
            items, defaults = (value or []), {}
        icons: list[QPixmap | None] = []
        for cell in field.get("cells", [])[:len(items)]:
            item = self.ui.canvas.item(cell)
            image = self.ui.canvas.render_items([item], max_side=144, final=True) if item is not None else None
            icons.append(QPixmap.fromImage(image) if image is not None else None)
        row["well"].set_items([{"image": i} if isinstance(i, str) else dict(i) for i in items], icons)
        self._show_settings(row, defaults, dict(field.get("settings") or {}), {})
        if value is None:
            row["info"].setText(f"<i>Showing the template's {field['sample']} sample images</i> · "
                                "drop images or a folder above")
        else:
            row["info"].setText(f"{len(items)} image{'s' if len(items) != 1 else ''}"
                                + (" · captions from the names" if field.get("caption") else ""))
        low = 0
        for cell in field.get("cells", []):
            resolved = self.session.scene.get_node(cell).attrs.get("tpl_resolved") or {}
            if resolved.get("low_res") and (resolved.get("settings") or {}).get("upscale") == "warn":
                low += 1
        row["low"].setText(f"LOW RES: {low} image{'s are' if low != 1 else ' is'} enlarged beyond its pixels"
                           if low else "")

    # ---- Changing fields -----------------------------------------------------------------------------

    def _fill(self, data: dict[str, Any]) -> bool:
        try:
            self.ui.run("templates.fill", data)
            self.ui.canvas.flush_pending(handlers=False)
        except CommandError as exc:
            QMessageBox.warning(self, "Fill Template", str(exc))
            return False
        self.sync(force=True)
        return True

    def _value(self, name: str) -> dict[str, Any] | None:
        field = next((f for f in self.fields() if f["name"] == name), None)
        return dict(field["value"]) if field and field["value"] else None

    def _set_image(self, name: str, path: str) -> None:
        value = self._value(name) or {}
        value["image"] = path
        self._fill({name: value})

    def _set_setting(self, name: str, key: str, setting: Any) -> None:
        value = self._value(name)
        if value is None:
            return
        if setting is None:
            value.pop(key, None)
        else:
            value[key] = setting
        if key == "anchor":
            value.pop("focus", None)  # choosing a side replaces a dragged framing
        self._fill({name: value})

    def _set_focus(self, name: str, fx: float, fy: float) -> None:
        value = self._value(name)
        if value is not None:
            value["focus"] = [round(fx, 3), round(fy, 3)]
            self._fill({name: value})

    def _typed(self, name: str) -> None:
        row = self.rows[name]
        self._pending[name] = row["edit"].toPlainText() if row["multi"] else row["edit"].text()
        self.text_timer.start()

    def _flush_texts(self) -> None:
        pending, self._pending = self._pending, {}
        if pending:
            self._fill(pending)

    def done(self, result: int) -> None:  # noqa: D102  (typing in progress is kept on close)
        self.text_timer.stop()
        self._flush_texts()
        super().done(result)

    # ---- Inputs files, preview, export ---------------------------------------------------------------

    def _start_dir(self) -> str:
        saved = str(self.ui.settings.value(INPUTS_DIR_KEY, "", type=str) or "")
        return saved if saved and Path(saved).is_dir() else str(self.session.base_dir())

    def _load(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Load Inputs", self._start_dir(),
                                              "Inputs (*.json *.png);;Inputs files (*.json);;Template renders (*.png)")
        if not path:
            return
        self.ui.settings.setValue(INPUTS_DIR_KEY, str(Path(path).parent))
        try:
            filled = self.ui.run("templates.fill_file", path)
            self.ui.canvas.flush_pending(handlers=False)
        except CommandError as exc:
            QMessageBox.warning(self, "Load Inputs", str(exc))
            return
        self.sync(force=True)
        self.ui.status(f"Filled {len(filled)} field{'s' if len(filled) != 1 else ''} from {Path(path).name}")

    def _save(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Save Inputs", str(Path(self._start_dir()) / "inputs.json"),
                                              "Inputs (*.json)")
        if not path:
            return
        self.ui.settings.setValue(INPUTS_DIR_KEY, str(Path(path).parent))
        self.app.run_command("templates.save_inputs", path)
        self.ui.status(f"Saved the inputs to {Path(path).name}")

    def _reset(self) -> None:
        self.app.run_command("templates.reset")
        self.sync(force=True)

    def _area_command(self, command: str) -> None:
        areas = self.areas()
        if not areas:
            self.ui.status("No render area holds these fields")
            return
        self.session.selection.set(areas)
        self.app.run_command(command, areas[0]) if command == "render_area.preview" else self.app.run_command(command)

    def _export(self) -> None:
        self._flush_texts()
        self._area_command("render_area.export_dialog")

    def _bake(self) -> None:
        self._flush_texts()
        areas = self.areas()
        if not areas:
            self.ui.status("No render area holds these fields")
            return
        if self.app.run_command("templates.clear", areas):
            titles = ", ".join(str(self.session.scene.get_node(a).attrs.get("title", "") or a) for a in areas)
            self.ui.status(f"Baked {titles}: no longer a template (undo brings it back)")
            self.close()


# ---- Template library -----------------------------------------------------------------------------------


def library_dir(ui: Any) -> Path:
    saved = str(ui.settings.value(LIBRARY_KEY, "", type=str) or "")
    return Path(saved) if saved else Path.home() / "pixelRef Templates"


class LibraryDialog(QDialog):
    """Pick a template from the library folder (or anywhere) to start a new board from."""

    def __init__(self, ui: Any) -> None:
        super().__init__(ui.app.main_window())
        self.ui = ui
        self.chosen: str | None = None
        self.setWindowTitle("New from Template")
        layout = QVBoxLayout(self)
        self.where = QLabel(self)
        layout.addWidget(self.where)
        self.list = QListWidget(self)
        self.list.setViewMode(QListWidget.IconMode)
        self.list.setIconSize(QSize(200, 130))
        self.list.setGridSize(QSize(220, 170))
        self.list.setResizeMode(QListWidget.Adjust)
        self.list.setMovement(QListWidget.Static)
        self.list.setMinimumSize(700, 420)
        self.list.itemDoubleClicked.connect(lambda item: self._choose(item.data(Qt.UserRole)))
        layout.addWidget(self.list, 1)
        bar = QHBoxLayout()
        folder = QPushButton("Choose Library Folder…", self)
        folder.clicked.connect(self._pick_folder)
        browse = QPushButton("Open Other Template…", self)
        browse.clicked.connect(self._browse)
        bar.addWidget(folder)
        bar.addWidget(browse)
        bar.addStretch(1)
        buttons = QDialogButtonBox(QDialogButtonBox.Cancel, self)
        start = buttons.addButton("Start from Template", QDialogButtonBox.AcceptRole)
        start.clicked.connect(lambda: self._choose(self.list.currentItem().data(Qt.UserRole))
                              if self.list.currentItem() else None)
        buttons.rejected.connect(self.reject)
        bar.addWidget(buttons)
        layout.addLayout(bar)
        self.populate()

    def populate(self) -> None:
        folder = library_dir(self.ui)
        self.where.setText(f"Templates in <b>{folder}</b>")
        self.list.clear()
        files = sorted(folder.glob("*.pxref")) if folder.is_dir() else []
        for file in files:
            item = QListWidgetItem(file.stem)
            thumb = file.with_suffix(".png")
            if thumb.is_file():
                item.setIcon(QIcon(QPixmap(str(thumb))))
            item.setData(Qt.UserRole, str(file))
            item.setToolTip(str(file))
            self.list.addItem(item)
        if not files:
            self.list.addItem(QListWidgetItem("No templates here yet: make one with Save as Template…"))

    def _pick_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Template Library Folder", str(library_dir(self.ui)))
        if folder:
            self.ui.settings.setValue(LIBRARY_KEY, folder)
            self.populate()

    def _browse(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Open Template", str(library_dir(self.ui)), "Templates (*.pxref)")
        if path:
            self._choose(path)

    def _choose(self, path: Any) -> None:
        if path:
            self.chosen = str(path)
            self.accept()


# ---- On the board: LOW RES badges ------------------------------------------------------------------------


def paint_low_res(ui: Any, view: Any, painter: QPainter) -> None:
    """A badge on image fields enlarged beyond their pixels (never in exports: overlays are screen-only)."""
    if not view.display.show_overlays:
        return
    canvas, scene = ui.canvas, ui.session.scene

    def flagged() -> list[tuple[str, list[int]]]:
        out = []
        for node in scene.nodes.values():
            resolved = node.attrs.get("tpl_resolved") if node.node_type == IMAGE else None
            if resolved and resolved.get("low_res") and (resolved.get("settings") or {}).get("upscale") == "warn":
                out.append((node.name, resolved["low_res"]))
        return out

    font = QFont()
    font.setPixelSize(11)
    font.setBold(True)
    painter.setFont(font)
    for name, (shown, out) in canvas.cached_scene("templates.low_res", flagged):
        item = canvas.items.get(name)
        if item is None or not item.isVisible() or not view.display.shows(name):
            continue
        try:
            corner = view.to_viewport(item.scene_content_rect().topLeft())
        except RuntimeError:
            continue
        text = f"LOW RES {shown} → {out} px"
        box = QRectF(corner.x() + 4, corner.y() + 4, painter.fontMetrics().horizontalAdvance(text) + 12, 18)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(224, 96, 60, 230))
        painter.drawRoundedRect(box, 4, 4)
        painter.setPen(QColor(255, 255, 255))
        painter.drawText(box, Qt.AlignCenter, text)


FIELD_COLOR = QColor(176, 124, 240)  # template fields: a purple of their own (not selection blue, not area orange)
SHOW_FIELDS_KEY = "show_fields"


def query(ui: Any, name: str) -> Any:
    """Ask a read-only template query without running it as a command: painting, menus and the
    inspector ask often, and a command would end text editing and split undo steps (every
    top-level command flushes pending edits first)."""
    return ui.session.commands.resolve(name).fn()


def field_markers(scene: Any, fields: list[dict[str, Any]]) -> dict[str, Any]:
    """What to draw for the template's fields (``fields``: templates.fields): image slots, texts
    with the fields in each, grids with their region and cells, and each template area's count."""
    images, texts, grids, areas = [], [], [], {}

    def area_of(name: str) -> str | None:
        return next((a for a in scene.ancestors(name) if scene.get_node(a).node_type == RENDER_AREA), None)

    def count(name: str, n: int = 1) -> None:
        area = area_of(name)
        if area is not None:
            areas[area] = areas.get(area, 0) + n

    seen_texts: set[str] = set()
    for field in fields:
        if field["kind"] == "image":
            for name in field["nodes"]:
                images.append((name, field["name"]))
                count(name)
        elif field["kind"] == "grid":
            for grid in field["grids"]:
                first = grid["first"]
                grids.append((first, field["name"], scene.get_node(first).attrs["tpl_grid"]["region"], grid["cells"]))
                count(first)
        else:
            for name in field["nodes"]:
                if name not in seen_texts:
                    seen_texts.add(name)
                    texts.append((name, tokens(str(scene.get_node(name).attrs.get("tpl_text", "")))))
                count(name)
    return {"images": images, "texts": texts, "grids": grids, "areas": areas}


def paint_fields(ui: Any, view: Any, painter: QPainter) -> None:
    """Mark the template's fields on screen (never in exports): a dashed purple outline and a tag
    with the field's name on image slots and texts, the region of a grid, and a TEMPLATE pill under
    each template render area. Off with View > Show Template Fields."""
    if not view.display.show_overlays or not ui.settings.value(SHOW_FIELDS_KEY, True, type=bool):
        return
    canvas, scene = ui.canvas, ui.session.scene
    marks = canvas.cached_scene("templates.markers", lambda: field_markers(scene, query(ui, "templates.fields")))
    if not any(marks.values()):
        return
    font = QFont()
    font.setPixelSize(11)
    font.setBold(True)
    painter.save()
    painter.setFont(font)
    metrics = painter.fontMetrics()

    def screen_rect(item: Any, rect: QRectF | None = None) -> QRectF | None:
        try:
            polygon = item.mapToScene(rect) if rect is not None else item.mapToScene(item.content_rect())
            return view.viewportTransform().map(polygon).boundingRect()
        except RuntimeError:
            return None

    def visible(name: str) -> Any:
        item = canvas.items.get(name)
        if item is None or not item.isVisible() or not view.display.shows(name):
            return None
        return item

    def outline(rect: QRectF, alpha: int = 230, dash: bool = True) -> None:
        pen = QPen(QColor(FIELD_COLOR.red(), FIELD_COLOR.green(), FIELD_COLOR.blue(), alpha), 1.5)
        if dash:
            pen.setStyle(Qt.DashLine)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawRect(rect.adjusted(-1, -1, 1, 1))

    def tag(point: QPointF, text: str, above: bool = False) -> None:
        box = QRectF(point.x(), point.y() - (19 if above else 0), metrics.horizontalAdvance(text) + 12, 17)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(FIELD_COLOR.red(), FIELD_COLOR.green(), FIELD_COLOR.blue(), 235))
        painter.drawRoundedRect(box, 4, 4)
        painter.setPen(QColor(255, 255, 255))
        painter.drawText(box, Qt.AlignCenter, text)

    for name, field in marks["images"]:
        item = visible(name)
        rect = screen_rect(item) if item is not None else None
        if rect is None or rect.width() < 12:
            continue
        outline(rect)
        if rect.width() > 40:
            tag(QPointF(rect.left() + 4, rect.bottom() - 21), f"▣ {field}")
    for name, fields in marks["texts"]:
        item = visible(name)
        rect = screen_rect(item) if item is not None else None
        if rect is None or rect.height() < 4:
            continue
        outline(rect)
        tag(QPointF(rect.left(), rect.top() - 2), "T " + " · ".join(fields), above=True)
    for first, grid, region, cells in marks["grids"]:
        for cell in cells:
            item = visible(cell)
            rect = screen_rect(item) if item is not None else None
            if rect is not None:
                outline(rect, alpha=110)
        item = canvas.items.get(first)
        if item is None:
            continue
        parent = item.parentItem()
        box = QRectF(*[float(v) for v in region])
        try:
            polygon = parent.mapToScene(box) if parent is not None else QPolygonF(box)
            rect = view.viewportTransform().map(polygon).boundingRect().adjusted(-4, -4, 4, 4)
        except RuntimeError:
            continue
        outline(rect)
        count = len(cells)
        tag(QPointF(rect.left(), rect.top() - 2), f"▦ {grid} · {count} image{'s' if count != 1 else ''}",
            above=True)
    for area, count in marks["areas"].items():
        item = visible(area)
        rect = screen_rect(item) if item is not None else None
        if rect is None:
            continue
        tag(QPointF(rect.left(), rect.bottom() + 6), f"TEMPLATE · {count} field{'s' if count != 1 else ''}")
    painter.restore()


# ---- Wiring ----------------------------------------------------------------------------------------------------


def activate_templates_ui(ui: Any) -> None:
    app, session = ui.app, ui.session
    scene = session.scene
    form: dict[str, FillForm | None] = {"window": None}

    def selected_area() -> str | None:
        """The selected render area, or the one a selected item sits in."""
        for name in session.selection.names:
            if not scene.has(name):
                continue
            for candidate in [name, *scene.ancestors(name)]:
                if scene.get_node(candidate).node_type == RENDER_AREA:
                    return candidate
        return None

    def has_fields() -> bool:
        return bool(ui.canvas.cached_scene("templates.has_fields", lambda: any(
            n.attrs.get("tpl_field") or n.attrs.get("tpl_text") for n in scene.nodes.values())))

    def make_dialog(area: str | None = None) -> None:
        area = area or selected_area()
        if area is None:
            ui.status("Select a render area to make a template of it")
            return
        dialog = MakeTemplateDialog(ui, area)
        if dialog.exec() and not dialog.editing:
            open_form()  # a new template: fill it in next

    def is_template(area: str) -> bool:
        return any(area in scene.ancestors(n) for f in query(ui, "templates.fields") for n in f["nodes"]
                   if scene.has(n))

    def open_form() -> FillForm:
        window = form["window"]
        if window is None:
            window = form["window"] = FillForm(ui)
        window.show()
        window.raise_()
        window.activateWindow()
        window.sync(force=True)
        return window

    def save_as_template(name: str | None = None, area: str | None = None) -> str | None:
        """Save a render area (default: the selected one) with what it holds as a template in the
        library, with a thumbnail next to it. Returns the file written."""
        area = area or selected_area()
        if area is None:
            ui.status("Select a render area to save it as a template")
            return None
        title = str(scene.get_node(area).attrs.get("title", "")) or area
        asked = name is None
        if name is None:
            name, ok = QInputDialog.getText(app.main_window(), "Save as Template", "Template name:", text=title)
            if not ok or not name.strip():
                return None
        folder = library_dir(ui)
        folder.mkdir(parents=True, exist_ok=True)
        stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", name.strip()).strip(" .") or "Template"
        path = folder / f"{stem}.pxref"
        if path.exists() and asked and QMessageBox.question(
                app.main_window(), "Save as Template", f"Replace the template '{stem}'?") != QMessageBox.Yes:
            return None
        app.run_command("templates.write_template", area, str(path))
        try:
            thumb = app.run_command("render_area.render_image", area, 400)
            thumb.save(str(path.with_suffix(".png")))
        except CommandError:
            pass
        ui.status(f"Saved the template '{stem}' to {folder}")
        return str(path)

    def write_template(area: str, path: str) -> str:
        """Write a render area and its contents as a template file (linked images embedded, so the
        template works on any machine)."""
        from pixelref.core.scene_merge import extract_subset

        subset, warnings = extract_subset(scene, [scene.resolve(area)], session.resolve_path)
        Path(path).write_text(session.format.dumps(subset, include_assets=True), encoding="utf-8")
        if warnings:
            ui.status(f"Template saved; {len(warnings)} image(s) could not be included ({warnings[0]})")
        return path

    def new_from_template(path: str | None = None) -> bool:
        """Start a new board from a template (asks which one when ``path`` is left out)."""
        if path is None:
            dialog = LibraryDialog(ui)
            if not dialog.exec() or not dialog.chosen:
                return False
            path = dialog.chosen
        app.run_command("file.new")
        if scene.nodes:
            return False  # kept the current board (unsaved changes)
        app.run_command("templates.instantiate", path)
        session.undo.reset()
        app.run_command("navigation.frame_all")
        open_form()
        return True

    ui.command("make_dialog", make_dialog, undoable=False, echo=False)
    ui.command("fill_form", lambda: (open_form(), None)[1], undoable=False, echo=False)
    ui.command("save_as_template", save_as_template, undoable=False)
    ui.command("write_template", write_template, undoable=False, echo=False)
    ui.command("new_from_template", new_from_template, undoable=False)

    ui.context_key("templates.has_fields", has_fields)
    ui.context_key("templates.area_selected", lambda: selected_area() is not None)
    def make_text() -> str:
        area = selected_area()
        return "Edit Template…" if area is not None and is_template(area) else "Make Template…"

    ui.action("templates.make", "templates.make_dialog", "Make Template…", icon="checklist", category="Create",
              keywords="template contact sheet fields placeholders slots reuse layout edit configure",
              dynamic_text=make_text)
    ui.action("templates.fill", "templates.fill_form", "Fill Template…", icon="checklist", category="Edit",
              keywords="template fill inputs json fields images captions contact sheet")
    ui.action("templates.save", "templates.save_as_template", "Save as Template…", icon="save", category="File",
              keywords="template library save layout contact sheet")
    ui.action("templates.new", "templates.new_from_template", "New from Template…", icon="files", category="File",
              keywords="template library new board contact sheet start")
    ui.menu("canvas", "templates.new", path="File", group="file", order=0.5)
    ui.menu("canvas", "templates.save", path="File/Export", group="file.export.doc", order=2,
            when="templates.area_selected")
    ui.menu("canvas", "templates.make", path="Render Area", group="template", order=0, when="render_area.selected")
    ui.menu("canvas", "templates.fill", path="Render Area", group="template", order=1, when="templates.has_fields")
    ui.menu("canvas", "templates.save", path="Render Area", group="template", order=2, when="render_area.selected")

    def clear_selected() -> None:
        area = selected_area()
        if area is None:
            ui.status("Select a render area")
            return
        title = scene.get_node(area).attrs.get("title") or area
        if ui.run("templates.clear", [area]):
            ui.status(f"{title} is no longer a template (undo brings it back)")

    ui.command("clear_selected", clear_selected, undoable=False, echo=False)
    ui.action("templates.clear", "templates.clear_selected", "Clear Template", icon="checklist", category="Edit",
              keywords="template remove stop unmake plain render area fields grid delete clear bake lock "
                       "flatten permanent",
              tip="Make the render area a plain one again: its images and texts stay as they are now")
    ui.menu("canvas", "templates.clear", path="Render Area", group="template", order=3,
            when=lambda: (area := selected_area()) is not None and is_template(area))
    ui.menu("canvas", "templates.fill", group="item", order=5.8,
            when=lambda: has_fields() and not session.selection.names)
    ui.overlay(lambda view, painter: paint_fields(ui, view, painter), order=40)
    ui.overlay(lambda view, painter: paint_low_res(ui, view, painter), order=41)

    def toggle_fields() -> bool:
        shown = not ui.settings.value(SHOW_FIELDS_KEY, True, type=bool)
        ui.settings.setValue(SHOW_FIELDS_KEY, shown)
        app.actions.refresh_states()
        for view in app.views.values():
            view.viewport().update()
        return shown

    ui.command("toggle_show_fields", toggle_fields, undoable=False, echo=False)
    ui.action("templates.show_fields", "templates.toggle_show_fields", "Show Template Fields", category="View",
              keywords="template fields slots placeholders outline tags markers",
              checked=lambda: ui.settings.value(SHOW_FIELDS_KEY, True, type=bool), icon="checklist")
    ui.menu("canvas", "templates.show_fields", path="View/Overlays", group="view.overlays", order=5)

    # ---- Attribute Editor: a field's settings ------------------------------------------------------------

    class FieldSection(w.InspectorSection):
        def __init__(self, parent: Any) -> None:
            super().__init__("template_field", "Template Field", parent)
            self.names: list[str] = []
            self.name = QLineEdit(self.body)
            self.name.setToolTip("What this field is called in the Fill Template form and in inputs files")
            self.name.editingFinished.connect(self._rename)
            self.form.addRow("Field", self.name)
            self.fit = w.make_combo(tuple((k, FIT_LABELS[k]) for k in FITS), self.body)
            self.fit.setToolTip("How an image of another shape fits this slot")
            self.fit.activated.connect(lambda _i: self._slot(fit=self.fit.currentData()))
            self.form.addRow("Fit", self.fit)
            self.anchor = w.make_combo(tuple((k, ANCHOR_LABELS[k]) for k in ANCHORS), self.body)
            self.anchor.setToolTip("Which part stays in frame (cropping) or where the image sits (fitting)")
            self.anchor.activated.connect(lambda _i: self._slot(anchor=self.anchor.currentData()))
            self.form.addRow("Keep", self.anchor)
            self.upscale = w.make_combo(tuple((k, UPSCALE_LABELS[k]) for k in UPSCALES), self.body)
            self.upscale.setToolTip("Images smaller than the slot needs: enlarge with a LOW RES warning, "
                                    "enlarge quietly, or never enlarge")
            self.upscale.activated.connect(lambda _i: self._slot(upscale=self.upscale.currentData()))
            self.form.addRow("Small images", self.upscale)
            self.lock = QCheckBox("Inputs can't change the fit", self.body)
            self.lock.toggled.connect(lambda on: self._slot(lock=on))
            self.form.addRow(self.lock)
            self.texts = QLabel(self.body)
            self.texts.setWordWrap(True)
            self.form.addRow(self.texts)
            self.edit_words = QPushButton("Pick Words…", self.body)
            self.edit_words.clicked.connect(self._pick)
            self.form.addRow(self.edit_words)
            self.stop = QPushButton("Stop Being a Field", self.body)
            self.stop.clicked.connect(lambda: app.run_command("templates.clear_fields", self.names))
            self.form.addRow(self.stop)
            self._image_widgets = (self.name, self.fit, self.anchor, self.upscale, self.lock)

        def refresh(self, info: Any) -> None:
            self.names = [n for n in info.names if scene.has(n)]
            attrs = scene.get_node(self.names[0]).attrs if self.names else {}
            node_type = scene.get_node(self.names[0]).node_type if self.names else ""
            cell = node_type == IMAGE and bool(attrs.get("tpl_cell"))
            image = bool(attrs.get("tpl_field")) or cell
            if cell:  # a grid's settings live on its first cell
                node_name = self.names[0]
                first = next((g["first"] for f in query(ui, "templates.fields") if f["kind"] == "grid"
                              for g in f["grids"] if node_name in g["cells"] or node_name == g["first"]), None)
                attrs = scene.get_node(first).attrs if first else attrs
            for widget in self._image_widgets:
                widget.setVisible(image)
                label = self.form.labelForField(widget)
                if label is not None:
                    label.setVisible(image)
            self.texts.setVisible(not image)
            self.edit_words.setVisible(not image and len(self.names) == 1 and not attrs.get("tpl_cell"))
            if image:
                field_name = attrs.get("tpl_field") or (attrs.get("tpl_grid") or {}).get("name", "")
                for widget, value in ((self.name, field_name),):
                    widget.blockSignals(True)
                    widget.setText(str(value))
                    widget.blockSignals(False)
                for combo, key, default in ((self.fit, "tpl_fit", "contain"), (self.anchor, "tpl_anchor", "center"),
                                            (self.upscale, "tpl_upscale", "warn")):
                    combo.blockSignals(True)
                    w.set_combo(combo, attrs.get(key, default))
                    combo.blockSignals(False)
                self.lock.blockSignals(True)
                self.lock.setChecked(bool(attrs.get("tpl_lock", False)))
                self.lock.blockSignals(False)
            else:
                found = tokens(str(attrs.get("tpl_text", "")))
                self.texts.setText("Fields in this text: " + (", ".join(found) or "none"))

        def _rename(self) -> None:
            attrs = scene.get_node(self.names[0]).attrs if self.names else {}
            old = str(attrs.get("tpl_field") or attrs.get("tpl_cell") or "")
            new = self.name.text().strip()
            if old and new and new != old:
                try:
                    ui.run("templates.rename_field", old, new)
                except CommandError as exc:
                    ui.status(str(exc))
                    self.name.setText(old)

        def _slot(self, **values: Any) -> None:
            if self.names:
                app.run_command("templates.set_slot", self.names, **values)

        def _pick(self) -> None:
            if len(self.names) != 1:
                return
            name = self.names[0]
            attrs = scene.get_node(name).attrs
            dialog = WordPicker(app.main_window(), Segments.from_node(attrs))
            if dialog.exec():
                segments = dialog.segments
                try:
                    ui.run("templates.set_text_fields", name, segments.template(), segments.samples(),
                           segments.template_runs(attrs.get("runs")))
                except CommandError as exc:
                    ui.status(str(exc))

    def close_form() -> None:
        window, form["window"] = form["window"], None
        if window is not None:
            window.poll.stop()
            window.close()
            window.deleteLater()

    ui.track(close_form)  # the plugin turned off (or the app closing): the form goes too

    batch_window: dict[str, Any] = {"window": None}

    def batch_dialog() -> None:
        if not query(ui, "templates.fields"):
            ui.status("This board has no template fields: Make Template… first")
            return
        window = batch_window["window"]
        if window is None or {(f["name"], f["kind"]) for f in window.fields} != {
                (f["name"], f["kind"]) for f in query(ui, "templates.fields")}:
            if window is not None:
                window.close()
                window.deleteLater()
            window = batch_window["window"] = BatchDialog(ui)
        window.show()
        window.raise_()
        window.activateWindow()

    def close_batch() -> None:
        window, batch_window["window"] = batch_window["window"], None
        if window is not None:
            window.close()
            window.deleteLater()

    ui.track(close_batch)
    ui.command("batch_dialog", batch_dialog, undoable=False, echo=False)
    def render_inputs(area: str, path: str) -> list[tuple[bytes, bytes]]:
        """A template render's PNG carries the inputs it was made with (read back by Load Inputs,
        Batch and ``python -m pixelref render --inputs render.png``); image paths are relative to
        the PNG, so renders and their images can move together."""
        if not is_template(area):
            return []
        node = session.scene.get_node(area)
        title = str(node.attrs.get("title", "") or area)
        board = Path(session.scene_path).name if session.scene_path else ""
        kinds = [{"name": f["name"], "kind": f["kind"]} for f in query(ui, "templates.fields")]
        inputs = relative(query(ui, "templates.inputs"), kinds, Path(path).resolve().parent)
        return [(PNG_CHUNK, inputs_chunk(title, board, inputs))]

    ui.contribute("render_area.png_chunks", render_inputs)
    # A filled template saved as a board of its own: plain images and texts, images embedded.
    ui.contribute("render_area.export_formats",
                  (".pxref", "PixelRef board, baked", lambda area, path: ui.run("templates.save_baked", area, path)))

    ui.command("export_batch", lambda sheets, folder, suffix=".png", pattern="", base_dir=None, progress=None,
               templates=None: export_batch(ui, sheets, folder, suffix, pattern, base_dir, progress, templates),
               undoable=False, echo=False)
    ui.action("templates.batch", "templates.batch_dialog", "Batch Export…", icon="files", category="File",
              keywords="template batch many sheets spreadsheet csv folder export all contact sheets")
    ui.menu("canvas", "templates.batch", path="Render Area", group="template", order=1.5,
            when="templates.has_fields")
    ui.menu("canvas", "templates.batch", path="File/Export", group="file.export.doc", order=3,
            when="templates.has_fields")
    class AreaTemplateSection(w.InspectorSection):
        """On a render area: is it a template, its fields, and the ways in."""

        def __init__(self, parent: Any) -> None:
            super().__init__("template_area", "Template", parent)
            self.area: str | None = None
            self.summary = QLabel(self.body)
            self.summary.setWordWrap(True)
            self.form.addRow(self.summary)
            self.edit = QPushButton("Make Template…", self.body)
            self.edit.clicked.connect(lambda: app.run_command("templates.make_dialog", self.area))
            self.fill = QPushButton("Fill…", self.body)
            self.fill.clicked.connect(lambda: app.run_command("templates.fill_form"))
            self.batch = QPushButton("Batch…", self.body)
            self.batch.clicked.connect(lambda: app.run_command("templates.batch_dialog"))
            row = QHBoxLayout()
            for button in (self.edit, self.fill, self.batch):
                row.addWidget(button)
            self.form.addRow(row)

        def refresh(self, info: Any) -> None:
            names = [n for n in info.names if scene.has(n)]
            self.area = names[0] if len(names) == 1 else None
            fields = [f for f in query(ui, "templates.fields")
                      if self.area is not None and any(self.area in scene.ancestors(n) for n in f["nodes"])]
            icons = {"image": "▣", "grid": "▦", "text": "T"}
            if fields:
                self.summary.setText("<b>A template</b> with " + ", ".join(
                    f"{icons[f['kind']]} {f['name']}" for f in fields))
            else:
                self.summary.setText("Not a template. Make it one to fill it with other images and words, "
                                     "one sheet or many.")
            self.edit.setText("Edit Template…" if fields else "Make Template…")
            self.edit.setEnabled(self.area is not None)
            self.fill.setVisible(bool(fields))
            self.batch.setVisible(bool(fields))

    ui.contribute("inspector.sections", InspectorSection(
        key="template_area", title="Template", order=21, generic=True,
        applies=lambda info: len(info.nodes) == 1 and info.nodes[0].get("type") == RENDER_AREA,
        build=lambda parent, _inspector: AreaTemplateSection(parent)))
    ui.contribute("inspector.sections", InspectorSection(
        key="template_field", title="Template Field", order=19, generic=True,
        applies=lambda info: bool(info.nodes) and all(
            (n.get("attrs") or {}).get("tpl_field") or (n.get("attrs") or {}).get("tpl_text")
            or (n.get("attrs") or {}).get("tpl_cell") for n in info.nodes),
        build=lambda parent, _inspector: FieldSection(parent)))
