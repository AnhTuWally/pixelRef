"""Files that go *onto* a board (images, movies, sequences, 3D models, Markdown…) from the command
line or another launch's hand-over: ``file.add_files``.

Which types count comes from the ``file.importers`` contributions; the files themselves are added
by the same ingest handlers as a drop, one kind at a time (the first handler that accepts a drop
takes all of it). Frames of image sequences get some care of their own: a pattern names a sequence
directly, and one numbered frame may stand for the sequence it is part of (see ``classify``).
"""

from __future__ import annotations

import logging
import os
import re
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QMimeData, QPointF, QRectF, QTimer, QUrl

from pixelref.builtins.sequence import seqscan
from pixelref.plugin_api import CommandError
from pixelref.plugin_api.contracts import FileImporter

from .panel import open_preference

# Explorer starts pixelRef once per selected file: hand-overs this close together belong together.
BURST_S = 2.0
GAP = 8.0
SEQUENCES = "sequence"  # the kind of what goes straight to the sequences service
TOAST_MS = 12_000
_VERSION = re.compile(r"(?:^|[^A-Za-z0-9])v$", re.IGNORECASE)  # before the number: comp_v003.exr, v12.exr


def covers(pattern: str, path: str | Path) -> bool:
    """Whether ``path`` is named like a frame of ``pattern`` (ignoring case, as ``seqscan.scan`` does)."""
    head, pad, tail = seqscan.split(pattern)
    name, head, tail = str(path).lower(), head.lower(), tail.lower()
    if not (name.startswith(head) and name.endswith(tail)):
        return False
    digits = name[len(head):len(name) - len(tail)]
    return digits.isdigit() and seqscan.fits(digits, pad)


def is_version(path: Path) -> bool:
    """Whether a file's number is a version (``comp_v003.exr``), not a frame (``comp_v003.1001.exr``)."""
    numbered = seqscan.parse(path.name)
    return numbered is not None and _VERSION.search(numbered.prefix) is not None


class Disk:
    """The numbered files of the folders asked about, each folder listed once. Short-lived: one per
    call, so thousands of files don't list their folder thousands of times."""

    def __init__(self) -> None:
        self._folders: dict[str, dict[tuple[str, str], list[str]]] = {}
        self._scans: dict[str, seqscan.SeqInfo] = {}

    def _numbered(self, folder: str) -> dict[tuple[str, str], list[str]]:
        """(prefix, suffix) in lower case -> the numbers found between them."""
        found = self._folders.get(folder)
        if found is None:
            found = self._folders[folder] = {}
            try:
                names = os.listdir(folder or ".")
            except OSError:
                names = []
            for name in names:
                numbered = seqscan.parse(name)
                if numbered is not None:
                    key = (numbered.prefix.lower(), numbered.suffix.lower())
                    found.setdefault(key, []).append(numbered.digits)
        return found

    def scan(self, pattern: str) -> seqscan.SeqInfo:
        """``seqscan.scan``, from the listing."""
        info = self._scans.get(pattern)
        if info is None:
            head, pad, tail = seqscan.split(pattern)
            folder, prefix = os.path.split(head)
            if prefix[-1:].isdigit():  # a hand-written pattern that splits a number: not in the listing
                info = seqscan.scan(pattern)
            else:
                digits = self._numbered(folder).get((prefix.lower(), tail.lower()), [])
                frames = sorted({int(d) for d in digits if seqscan.fits(d, pad)})
                info = seqscan.SeqInfo(seqscan.normalize(pattern), frames)
            self._scans[pattern] = info
        return info

    def sequence_of(self, path: Path) -> seqscan.SeqInfo | None:
        """The sequence a numbered file is a frame of; None unless it has at least one other."""
        numbered = seqscan.parse(path.name)
        if numbered is None:
            return None
        best = self.scan(seqscan.pattern_for(path))
        if not numbered.digits.startswith("0"):
            unpadded = self.scan(seqscan.pattern_for(path, padding=1))  # frame998 … frame1002
            if len(unpadded.frames) > len(best.frames):
                best = unpadded
        return best if len(best.frames) >= 2 else None


@dataclass
class Sorted:
    """What a list of paths comes down to."""

    groups: dict[str, list[Any]] = field(default_factory=dict)  # kind -> files (SEQUENCES: patterns)
    sequences: list[str] = field(default_factory=list)  # patterns of everything that becomes a sequence
    frames: list[tuple[Path, seqscan.SeqInfo]] = field(default_factory=list)  # stills that could be one
    rejected: list[str] = field(default_factory=list)  # names of what can't be opened


@dataclass
class Offer:
    """Stills on the board that could be the sequence they are frames of."""

    info: seqscan.SeqInfo
    ids: list[str]


class FileImports:
    def __init__(self, ui: Any, now: Callable[[], float] = time.monotonic) -> None:
        self.ui = ui
        self.session = ui.session
        self.now = now
        self._notice: str | None = None  # the offer shown in a view's corner, as long as it may be there
        self.forget()
        self._spawned: list[str] = []  # patterns handed to new windows lately
        self._spawned_at = float("-inf")

    def forget(self) -> None:
        """Nothing more belongs to the last hand-over."""
        self._last = float("-inf")  # when the previous files were added
        self._ids: list[str] = []  # what the current burst added (ids: names can change)
        self._offers: list[Offer] = []

    @property
    def in_new_window(self) -> bool:
        """The File Opening preference (read here: it is among the file plugin's own settings)."""
        return open_preference(self.ui.settings) == "new"

    # ---- What can be opened -------------------------------------------------------------------

    def importer_for(self, path: Path) -> FileImporter | None:
        suffix = path.suffix.lower()
        return next((i for i in self.ui.contributions("file.importers") if suffix in i.extensions()), None)

    def _image_exts(self) -> set[str]:
        images = self.session.services.get("images")
        return images.supported_exts() if images is not None else set()

    def _hdr_exts(self) -> set[str]:
        """Render formats: one frame stands for its sequence (cameras don't number files in these)."""
        images = self.session.services.get("images")
        return {".exr", *(images.extra_exts if images is not None else ())}

    def _pattern(self, path: Path) -> str | None:
        """``path`` as a ``#`` pattern when it is one with frames on disk."""
        if (self.session.services.get("sequences") is None or not seqscan.is_pattern(path.name)
                or path.suffix.lower() not in self._image_exts()):
            return None
        pattern = seqscan.normalize(str(path))
        return pattern if seqscan.scan(pattern).frames else None

    def _in_folder(self, folder: Path) -> list[Path]:
        try:
            return sorted(p for p in folder.iterdir() if self.importer_for(p) is not None and p.is_file())
        except OSError:
            return []

    def accepts(self, path: str | Path) -> bool:
        """Whether a file, folder or sequence pattern has something to put on a board."""
        path = Path(path)
        if path.is_dir():
            return bool(self._in_folder(path))
        if path.is_file():
            return self.importer_for(path) is not None
        return self._pattern(path) is not None

    def classify(self, paths: list[Path], known: list[str] | None = None) -> Sorted:
        """Sort ``paths`` by what adds them. Frames of the ``known`` sequences are left out.

        One numbered frame with others beside it on disk is its whole sequence for render formats
        (exr, dpx…); for the others (png, jpg…) it stays a still, listed in ``frames``, because
        cameras number their files too. So does a version (comp_v003.exr), whatever the format.
        With Dropped Frames Become Sequences off, only patterns make sequences."""
        out = Sorted()
        entries: list[Path | str] = []  # files and patterns, in order
        for path in dict.fromkeys(paths):
            if path.is_dir():
                found = self._in_folder(path)
                entries.extend(found)
                if not found:
                    out.rejected.append(path.name)
            elif path.is_file() and self.importer_for(path) is not None:
                entries.append(path)
            elif not path.exists() and (pattern := self._pattern(path)) is not None:
                entries.append(pattern)
            else:
                out.rejected.append(path.name)
        entries = list(dict.fromkeys(entries))
        sequences = self.session.services.get("sequences")
        detect = sequences is not None and sequences.detect_on_drop
        disk = Disk()
        taken = list(known or ())
        for entry in entries:
            if isinstance(entry, str) and not self._is_known(entry, taken, disk):
                taken.append(entry)
                out.sequences.append(entry)
                out.groups.setdefault(SEQUENCES, []).append(entry)
        files = [e for e in entries if isinstance(e, Path) and not (detect and self._is_known(e, taken, disk))]
        singles: set[Path] = set()
        if detect:
            images = self._image_exts()
            groups, rest = seqscan.group([f for f in files if f.suffix.lower() in images])
            out.sequences += [g.pattern for g in groups]  # the drop handler makes these
            singles = set(rest)
        hdr = self._hdr_exts()
        for file in files:
            info = disk.sequence_of(file) if file in singles else None
            if info is not None and file.suffix.lower() in hdr and not is_version(file):
                out.sequences.append(info.pattern)
                out.groups.setdefault(SEQUENCES, []).append(info.pattern)
                continue
            if info is not None:
                out.frames.append((file, info))
            out.groups.setdefault(self.importer_for(file).name, []).append(file)
        return out

    @staticmethod
    def _is_known(entry: Path | str, patterns: list[str], disk: Disk) -> bool:
        if not patterns:
            return False
        if isinstance(entry, str):  # a pattern: is it the same sequence, perhaps written differently?
            entry = seqscan.frame_path(entry, disk.scan(entry).frames[0])
        return any(covers(pattern, entry) for pattern in patterns)

    # ---- Adding -------------------------------------------------------------------------------

    def add(self, paths: list[str]) -> list[str]:
        """``file.add_files``: returns the names of the new top-level nodes."""
        session, canvas = self.session, self.ui.canvas
        canvas.flush_pending()
        if self.now() - self._last > BURST_S:
            self.forget()
        found = self.classify([session.resolve_path(p) for p in paths], self._burst_patterns())
        if not found.groups:
            if found.rejected:
                raise CommandError(f"pixelRef can't open {_listed(found.rejected)}")
            self._last = self.now()  # more frames of what is there already
            return []
        # An untouched Untitled board made only by opening files has nothing to save or undo.
        fresh = (session.scene_path is None and not session.unsaved and not session.scene.nodes
                 and not session.undo.in_chunk and session.undo.override is None)
        view = self.ui.app.active_view()
        center = view.center() if view is not None else QPointF()
        failed: list[str] = []
        added: list[list[str]] = []
        with session.undo.chunk("Open files"):
            for kind, items in found.groups.items():
                before = set(session.scene.nodes)
                try:
                    self._add_group(kind, items, center, view)
                except Exception as exc:  # noqa: BLE001  (the other kinds are still added)
                    logging.getLogger(__name__).debug("Adding %s failed", items, exc_info=True)
                    failed.append(str(exc) or type(exc).__name__)
                new = [n for n in session.scene.nodes if n not in before]
                if new:
                    added.append([n for n in new if session.scene.get_node(n).parent not in new])
            self._place(added, center)
            roots = [name for names in added for name in names]
            if roots:
                self.ui.app.run_command("select", roots)
        session.notify_changed("open files")
        if not roots:
            raise CommandError(failed[0] if failed else "Nothing could be added")
        self._ids += [session.scene.get_node(name).id for name in roots]
        if fresh:
            canvas.flush_pending()
            session.undo.reset()
            session.mark_saved()
        text = f"Added {self._summary(roots)}"
        if found.rejected:
            text += f" · can't open {_listed(found.rejected)}"
        if failed:
            text += f" · {failed[0]}"
        self.ui.status(text)
        if fresh:
            def framed() -> None:
                self.ui.app.run_command("navigation.frame_all")
                self.ui.status(text)  # framing sets its own

            QTimer.singleShot(0, framed)
        self._offer_sequences(found.frames, roots)
        self._last = self.now()
        return roots

    def _add_group(self, kind: str, items: list[Any], center: QPointF, view: Any) -> None:
        if kind == SEQUENCES:
            self.session.services.require("sequences").create_row(items, center.x(), center.y())
            return
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(p)) for p in items])
        self.session.services.require("ingest").ingest("Open", mime, center, view)

    def _bounds(self, names: list[str]) -> QRectF:
        items = [self.ui.canvas.item(n) for n in names]
        return self.ui.canvas.scene_bounds([i for i in items if i is not None])

    def _place(self, groups: list[list[str]], center: QPointF) -> None:
        """Put the groups side by side: around the view's centre, or to the right of what the
        previous hand-over of the same burst added. A single group stays where a drop puts it."""
        beside = self._bounds(self._burst_names())
        if beside.isNull() and len(groups) < 2:
            return
        self.ui.canvas.refresh(force=True)  # the new nodes' bounds come from their items
        placed = [(names, bounds) for names in groups if not (bounds := self._bounds(names)).isNull()]
        if beside.isNull():
            left = center.x() - (sum(b.width() for _n, b in placed) + GAP * (len(placed) - 1)) / 2.0
            middle = center.y()
        else:
            left, middle = beside.right() + GAP, beside.center().y()
        for names, bounds in placed:
            shift = [left - bounds.left(), middle - bounds.center().y()]
            for name in names:
                if "translate" in self.session.scene.get_node(name).attrs:
                    self.session.run("set_transform", name, translate=shift, relative=True, world_space=True)
            left += bounds.width() + GAP

    def _summary(self, names: list[str]) -> str:
        types = self.session.types
        counts = Counter(self.session.scene.get_node(n).node_type for n in names)
        if len(counts) > 4:
            return f"{len(names)} items"
        parts = []
        for node_type, count in counts.items():
            spec = types.get(node_type)
            label = (spec.label if spec is not None else "") or node_type.replace("_", " ").capitalize()
            parts.append(f"{count} {label if label[:1].isdigit() else label.lower()}{'s' if count != 1 else ''}")
        return ", ".join(parts)

    # ---- Hand-overs a moment apart --------------------------------------------------------------

    def _burst_names(self) -> list[str]:
        names = (self.session.scene.name_of_id(i) for i in self._ids)
        return [n for n in names if n is not None]

    def _burst_patterns(self) -> list[str]:
        """The sequences the current burst added that are still on the board."""
        sequences = self.session.services.get("sequences")
        if sequences is None:
            return []
        nodes = [self.session.scene.get_node(n) for n in self._burst_names()]
        return [p for n in nodes if n.node_type == "sequence" and (p := sequences.pattern(n.attrs))]

    def for_new_window(self, paths: list[str]) -> list[str]:
        """``paths`` without frames of a sequence opened a moment ago (a new window
        can't be asked what it holds, and each frame selected in Explorer arrives on its own)."""
        if self.now() - self._spawned_at > BURST_S:
            self._spawned = []
        self._spawned_at = self.now()
        here = self._burst_patterns() if self.now() - self._last <= BURST_S else []
        known, disk = self._spawned + here, Disk()
        kept = [p for p in paths if not self._all_known(Path(p), known, disk)]
        self._spawned += self.classify([Path(p) for p in kept]).sequences
        return kept

    def _all_known(self, path: Path, known: list[str], disk: Disk) -> bool:
        sequences = self.session.services.get("sequences")
        if not known or sequences is None:
            return False
        if path.is_dir():
            return sequences.detect_on_drop and all(self._is_known(p, known, disk) for p in self._in_folder(path))
        if not path.exists() and (pattern := self._pattern(path)) is not None:
            return self._is_known(pattern, known, disk)
        return sequences.detect_on_drop and self._is_known(path, known, disk)

    # ---- A still that could be a sequence ---------------------------------------------------------

    def _offer_sequences(self, frames: list[tuple[Path, seqscan.SeqInfo]], roots: list[str]) -> None:
        """Offer to turn the stills just added into the sequences they are frames of."""
        scene = self.session.scene
        stills = {}
        for name in roots:
            node = scene.get_node(name)
            if node.node_type == "image" and node.attrs.get("path"):  # numbered files are always linked
                stills[os.path.normcase(self.session.resolve_path(str(node.attrs["path"])))] = node.id
        new = False
        for path, info in frames:
            node_id = stills.get(os.path.normcase(path))
            if node_id is None:
                continue  # an editable PNG's scene, say
            new = True
            offer = next((o for o in self._offers if o.info.pattern == info.pattern), None)
            if offer is None:
                self._offers.append(Offer(info, [node_id]))
            else:
                offer.ids.append(node_id)
        if not new:
            return
        offers = list(self._offers)
        if len(offers) == 1:
            count = len(offers[0].info.frames)
            text = f"{Path(offers[0].info.pattern).name} has {count} numbered frames"
            label = f"Open as sequence ({count} frames)"
        else:
            text = f"{len(offers)} of these images are numbered frames"
            label = f"Open as {len(offers)} sequences"
        actions = [(label, lambda: self.open_as_sequences(offers))]
        view = self.ui.app.active_view()
        if view is not None and view.notice_text() not in (None, self._notice):
            self.ui.toast(text, None, TOAST_MS, actions)  # another question waits there (unsaved work): leave it
        elif self.ui.notice(text, actions):
            self._notice = text

    def open_as_sequences(self, offers: list[Offer]) -> list[str]:
        """Replace stills with their sequences where they are, as one undo step."""
        session, scene = self.session, self.session.scene
        self._offers = [o for o in self._offers if not any(o is done for done in offers)]
        self._notice = None
        self.ui.canvas.flush_pending()
        created: list[str] = []
        try:
            with session.undo.chunk("Open as sequence"):
                for offer in offers:
                    stills = [n for i in offer.ids if (n := scene.name_of_id(i)) is not None]
                    if stills:
                        created.append(self._replace(stills, offer.info.pattern))
                if created:
                    session.run("select", created)
        except Exception as exc:  # noqa: BLE001  (a click on a notice: nobody else reports it)
            self.ui.app.report_error("Open as sequence", str(exc) or type(exc).__name__)
            return []
        if not created:
            self.ui.status("The image is no longer on this board")
            return []
        session.notify_changed("open as sequence")
        self._ids += [scene.get_node(n).id for n in created]
        self.ui.status(f"Opened as {self._summary(created)}")
        return created

    def _replace(self, stills: list[str], pattern: str) -> str:
        """The sequence in place of the first still (its placement, look, parent and children)."""
        scene = self.session.scene
        sequences = self.session.services.get("sequences")
        if sequences is None:
            raise CommandError("The Image Sequences plugin is off")
        still = scene.get_node(stills[0])
        name = sequences.create_from_path(pattern, 0.0, 0.0, centered=False)
        shared = set(self.session.types.attrs("sequence")) - {"path"}
        scene.set_attrs(name, {k: v for k, v in still.attrs.items() if k in shared})
        scene.reparent(name, still.parent, scene.children_of(still.parent).index(stills[0]))
        for child in list(still.children):
            scene.reparent(child, name)
        self.session.run("delete", stills)
        return name

    def on_replaced(self, event: Any) -> None:
        """document.replaced: the offer was about the board that was open before."""
        if event.payload.get("reason") == "undo":
            return
        if self._notice is not None:
            for view in self.ui.app.views.values():
                if view.notice_text() == self._notice:
                    view.clear_notice()
            self._notice = None
        self.forget()


def _listed(names: list[str]) -> str:
    return ", ".join(names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "")


def activate_file_imports(ui: Any) -> None:
    ui.declare_extension_point("file.importers", "FileImporter: file types opened onto a board from the command line, "
                                                 "Open with and file.add_files")
    imports = FileImports(ui)
    ui.provide_service("file_imports", imports)
    ui.on("document.replaced", imports.on_replaced)

    def add_files(paths: list[str]) -> list[str]:
        """Add files, folders and sequence patterns to the open board, as one undo step.

        They go to the view's centre, side by side by kind. An empty Untitled board they are
        added to starts with them: framed, with nothing to undo or save. Returns the new node names."""
        return imports.add([paths] if isinstance(paths, (str, Path)) else [str(p) for p in paths])

    ui.command("add_files", add_files, undoable=False)  # its undo step is its own (none on a new board)
