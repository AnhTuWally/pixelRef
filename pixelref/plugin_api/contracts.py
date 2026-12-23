"""Contribution types for the extension points that foundation plugins declare.

Feature plugins contribute these objects instead of importing other plugins:

==========================  =================  =====================================
Extension point             Declared by        Contribution
==========================  =================  =====================================
``inspector.sections``      inspector          :class:`InspectorSection`
``inspector.rows``          inspector          :class:`InspectorRows`
``inspector.empty_panels``  inspector          :class:`EmptyPanel`
``canvas_background.rows``  canvas_background  :class:`CanvasRow`
``quick_edit.sections``     quick_edit         :class:`QuickSection`
``ingest.handlers``         clipboard          :class:`IngestHandler`
``image.decoders``          image              :class:`ImageDecoder`
``image.color``             image              :class:`ImageColor`
``file.openers``            file               :class:`FileOpener`
``file.importers``          file               :class:`FileImporter`
``clipboard.exporters``     clipboard          callable(names, QMimeData) adding formats
``palette.buttons``         tool_palette       :class:`PaletteButton`
``stroke.styles``           brush              :class:`StrokeStyle`
``grouping.ungroup``        grouping           :class:`UngroupHandler`
``gizmo.handles``           gizmo              a handle provider (see the gizmo plugin)
``eraser.policy``           eraser             callable(item) -> bool (False vetoes)
``effects.types``           effects            :class:`EffectType`
``effects.processors``      effects            (effect name, fn(QImage, params, fx) -> QImage)
``color.pickers``           kernel (UI)        :class:`ColorPickerProvider`
``interactions.steps``      interactions       :class:`StepKind`
``interactions.verbs``      interactions       :class:`ClickVerb`
``hood.facets``             hood               :class:`HoodFacet`
``attr.state``              kernel (UI)        :class:`AttrStateProvider`
==========================  =================  =====================================
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from ..core.attributes import Attr


@dataclass
class SelectionInfo:
    """What the inspector shows: the selection, resolved."""

    app: Any
    names: list[str]
    nodes: list[dict[str, Any]]
    types: set[str] = field(default_factory=set)
    item: Any = None  # the canvas item when exactly one node is selected

    @property
    def single(self) -> bool:
        return len(self.names) == 1

    @property
    def node(self) -> dict[str, Any] | None:
        return self.nodes[0] if self.nodes else None

    @property
    def attrs(self) -> dict[str, Any]:
        return self.nodes[0].get("attrs", {}) if self.nodes else {}


@dataclass
class InspectorSection:
    """A collapsible section of the Attribute Editor.

    ``build(parent, inspector)`` returns a widget (usually a
    ``widgets.InspectorSection``) with ``refresh(info)``; it may also have
    ``on_item_changed(item)`` (live update during canvas drags).

    A type-specific section replaces the generated "Attributes" section of
    its type. ``generic`` sections (they apply to any type, e.g. Effects)
    don't: types without a section of their own keep the generated one.

    ``collapsed`` sections (the ones rarely needed) wait, folded, behind the
    "More" row until the user opens them, which is remembered.
    ``has_content(info)`` brings such a section out, open, for an item that has
    something in it.
    """

    key: str
    title: str
    order: float
    applies: Callable[[SelectionInfo], bool]
    build: Callable[[Any, Any], Any]
    generic: bool = False
    collapsed: bool = False
    has_content: Callable[[SelectionInfo], bool] | None = None


@dataclass
class InspectorRows:
    """Extra rows inside another plugin's section (e.g. crop buttons in "Image")."""

    section: str
    order: float
    build: Callable[[Any, Any], Any]  # -> widget with refresh(info)


@dataclass
class QuickSection:
    """Controls in the canvas quick editor bar, in front of the attribute fields.

    ``applies(names)`` says whether the section is for the selected nodes;
    ``build(parent)`` returns a widget with ``refresh(names)``, called whenever
    the bar is updated. The widget keeps itself current between those calls
    (e.g. playback's frame number) and should keep a fixed size, so the bar
    doesn't jump. ``title`` names it in the bar's menu, where the user can hide it.
    """

    key: str
    title: str
    order: float
    applies: Callable[[list[str]], bool]
    build: Callable[[Any], Any]


@dataclass
class EmptyPanel:
    """Shown in the Attribute Editor when nothing is selected (e.g. canvas background)."""

    key: str
    order: float
    build: Callable[[Any, Any], Any]  # -> widget with refresh()


@dataclass
class CanvasRow:
    """A labelled setting in the Attribute Editor's Canvas panel (shown when nothing is selected)."""

    key: str
    label: str
    order: float
    build: Callable[[Any], Any]  # build(parent) -> widget with refresh()


@dataclass
class FileOpener:
    """Lets File > Open, recent files, the command line and drops open a foreign file type.

    ``open(path)`` replaces the board and returns something truthy on success (a falsy
    result means it failed and already told the user). ``opened(path)`` runs after the
    view is framed, for reports and notices. Foreign files open as new, unsaved scenes.
    """

    name: str
    extensions: tuple[str, ...]
    label: str
    open: Callable[[str], Any]
    opened: Callable[[str], None] | None = None


@dataclass
class FileImporter:
    """File types that can be opened *onto* a board: from the command line, Windows' Open with
    and ``file.add_files``.

    ``extensions()`` returns the suffixes (``{".png", ".exr"}``), asked each time because they can
    change while pixelRef runs. The files are added by the ``ingest.handlers``, as when dropped, so
    contribute a handler for them too. Unlike a :class:`FileOpener` it never replaces the board.
    """

    name: str
    extensions: Callable[[], set[str]]


@dataclass
class IngestHandler:
    """Turns dropped/pasted data into nodes.

    ``ingest(view, scene_pos, mime)`` returns ``(images, notes)`` created, or
    ``"handled"`` when it took care of the data some other way (opening a
    file, starting a download), or None when it can't handle it.
    """

    name: str
    order: float
    accepts: Callable[[Any], bool]
    describe: Callable[[Any], str | None]
    ingest: Callable[[Any, Any, Any], Any]


@dataclass
class ImageDecoder:
    """Teaches the image plugin to read a format Qt can't (e.g. OpenEXR).

    ``open_reader(source, attrs)`` gets a file path (str) or the embedded bytes and
    the node's attributes, and returns an object with the parts of ``QImageReader``
    the image plugin uses: ``canRead()``, ``size()``, ``transformation()``,
    ``supportsOption(option)``, ``setAutoTransform(on)``, ``setScaledSize(size)``,
    ``setQuality(q)`` and ``read() -> QImage``. It is called on worker threads.

    ``view_key(attrs)`` names the attributes that change the decoded pixels
    (exposure, layer…): nodes with different keys get separate decoded copies.

    ``snapshot(attrs)``, when given, is called on the main thread as an image is
    opened (right after ``view_key``); its result is passed to ``open_reader`` as
    a third argument. Use it for app-wide state that changes the pixels (the
    colour management display), so worker threads never read live settings.
    """

    id: str
    exts: frozenset[str]
    mimes: frozenset[str]
    open_reader: Callable[..., Any]
    view_key: Callable[[dict[str, Any]], tuple] = lambda attrs: ()
    label: str = ""  # e.g. "EXR", shown in the node description
    snapshot: Callable[[dict[str, Any]], Any] | None = None


@dataclass
class ImageColor:
    """Colour-manages the images Qt reads (PNG, JPEG, TIFF…; an :class:`ImageDecoder`'s
    images manage their own colour).

    ``key(attrs, info)`` names what changes the pixels; ``()`` leaves them as decoded (and
    the image keeps the handle it would have without colour management). ``info`` holds
    header facts read without decoding: ``ext``, ``mime``, ``float`` (a floating-point
    format), ``deep`` (more than 8 bits per channel).

    ``snapshot(attrs, info)`` is called on the main thread as the image opens (only when
    ``key`` is not empty); its result goes to ``apply(image, state) -> QImage``, called on
    worker threads after each full read (smaller levels shrunk from a sharper one keep it).
    """

    id: str
    key: Callable[[dict[str, Any], dict[str, Any]], tuple]
    snapshot: Callable[[dict[str, Any], dict[str, Any]], Any]
    apply: Callable[[Any, Any], Any]


@dataclass
class PaletteButton:
    key: str  # action key
    label: str
    icon: str
    order: float = 50.0


@dataclass
class StrokeStyle:
    """Which stroke controls apply to a node type in the Stroke section."""

    node_type: str
    color_attr: str = "color"
    fill: bool = False
    radius: bool = False
    arrows: bool = False
    smoothing: bool = False
    children_type: str | None = None  # style the children instead (a drawing's strokes)


@dataclass
class UngroupHandler:
    """Lets "Ungroup" (Ctrl+Shift+G) dissolve a node type that isn't a group."""

    node_type: str
    label: str  # menu text when only these are selected, e.g. "Separate Strokes"
    done_message: Callable[[int], str] | None = None


COST_CHEAP = "cheap"  # fast enough to run while drawing, and on every frame of an animation
COST_HEAVY = "heavy"  # runs in the background; results are cached on disk and in the scene


@dataclass
class EffectType:
    """One kind of effect. Parameters are ``Attr`` specs (validation, defaults, UI)."""

    name: str
    label: str = ""
    params: tuple[Attr, ...] = ()
    category: str = "Adjust"
    cost: str = COST_CHEAP
    version: int = 1  # bump when the algorithm changes: cached results are recomputed
    doc: str = ""
    plugin: str | None = None

    @property
    def nice_name(self) -> str:
        return self.label or self.name.replace("_", " ").capitalize()

    def param(self, name: str) -> Attr | None:
        return next((p for p in self.params if p.name == name), None)

    def defaults(self) -> dict[str, Any]:
        return {p.name: p.default_value() for p in self.params}

    def resolved(self, params: dict[str, Any]) -> dict[str, Any]:
        """Defaults overlaid with the stored parameters."""
        return {**self.defaults(), **{k: v for k, v in params.items() if self.param(k) is not None}}

    def describe(self) -> dict[str, Any]:
        return {"name": self.name, "label": self.nice_name, "category": self.category, "cost": self.cost,
                "version": self.version, "doc": self.doc,
                "params": [{"name": p.name, **p.to_dict()} for p in self.params]}


@dataclass
class ColorPickerProvider:
    """A colour picker the app can use for every colour swatch (extension point ``color.pickers``).

    ``create(parent, initial, title, alpha)`` returns a dialog-like object: a ``QWidget`` with
    ``currentColorChanged(QColor)`` (emitted as the user changes the colour: the canvas follows it
    live), ``currentColor()`` and ``exec()`` (blocks; truthy when the user accepted, falsy on cancel).
    ``QColorDialog`` already fits. A provider that raises from ``create`` is skipped.
    """

    id: str
    title: str
    create: Callable[..., Any]
    order: float = 50.0
    description: str = ""


@dataclass
class StepKind:
    """A command a click action may run (extension point ``interactions.steps``).

    A click action is a list of steps, ``{"command": name, "args": [...], "kwargs": {...}}``,
    saved in the scene. Only commands contributed here run from a click, so a board someone
    sends you can't run arbitrary code. ``describe(session, args, kwargs)`` returns the
    sentence the Attribute Editor shows ("Go to frame 5 · walk_cycle"); ``targets(args, kwargs)``
    returns the node references (names or ids) the step acts on: a step whose node is gone is
    skipped, and hovering its sentence highlights them.
    """

    command: str
    describe: Callable[[Any, list, dict], str]
    targets: Callable[[list, dict], list[str]] = lambda args, kwargs: []
    icon: str = "play"


@dataclass
class ClickVerb:
    """Something a click can do to the item it is connected to (extension point ``interactions.verbs``).

    Connecting a button to an item lists the verbs whose ``applies(session, target)`` is true.
    ``build(session, target)`` returns ``(steps, back_steps)``: what the click runs and what
    clicking again runs to put things back (empty: the click can't be undone by clicking again).
    ``prepare(session, target)``, if given, runs once when the verb is chosen, in the same undo
    step (Show hides the item until the click). Steps must use commands contributed to
    ``interactions.steps``.
    """

    id: str
    label: str
    applies: Callable[[Any, str], bool]
    build: Callable[[Any, str], tuple[list, list]]
    prepare: Callable[[Any, str], None] | None = None
    order: float = 50.0


# ---- Node Editor ("under the hood") ------------------------------------------------------------


@dataclass
class PlugSpec:
    """One connectable plug of a node in the Node Editor.

    ``path`` addresses the value: an attribute (``"opacity"``), a component of one
    (``"translate.x"``, ``"color.r"``) or a sub-value a facet resolves (``"effects/fx_1a2b/radius"``).
    ``attr`` describes the value at that path (its type, range and default). ``direction`` is
    ``"in"``, ``"out"`` or ``"both"``.
    """

    path: str
    attr: Attr
    direction: str = "both"
    group: str = ""
    label: str = ""

    @property
    def nice_name(self) -> str:
        return self.label or self.attr.nice_name


@dataclass
class FacetNode:
    """A virtual node the Node Editor shows for part of a real node: one effect of its stack, its
    colour transform. Its plugs read and write the owning node. ``key`` is unique within the owner;
    ``chain_into`` names the owner plug it feeds (drawn as a chain wire); ``order`` sorts siblings."""

    key: str
    title: str
    plugs: list[PlugSpec]
    kind: str = ""
    icon: str = ""
    chain_into: str = ""
    order: float = 0.0


@dataclass
class HoodFacet:
    """Contributed to ``hood.facets``: split nodes into virtual sub-nodes in the Node Editor.

    ``nodes(session, node_name)`` returns the facet nodes for a node (empty: none). When the facet's
    plugs address sub-values of an attribute (``"effects/<id>/radius"``), ``attr_key`` names that
    attribute and ``read(session, node_name, value, sub)`` / ``write(session, node_name, value, sub,
    new)`` get or replace the part ``sub`` (the path after the key, split on ``/``) of the attribute's
    whole ``value``; ``write`` returns the new whole value. ``chain`` (optional) handles a chain wire
    being reordered: ``chain(session, node_name, keys_in_order)``."""

    id: str
    title: str
    nodes: Callable[[Any, str], list[FacetNode]]
    attr_key: str = ""
    read: Callable[[Any, str, Any, tuple[str, ...]], Any] | None = None
    write: Callable[[Any, str, Any, tuple[str, ...], Any], Any] | None = None
    chain: Callable[[Any, str, list[str]], None] | None = None
    order: float = 50.0


@dataclass
class AttrState:
    """Why an attribute shows differently in the Attribute Editor: ``kind`` ``"driven"`` (set by a
    connection: ``source`` names it), ``"locked"``… ``text`` is shown beside the field; ``actions``
    are (label, callable) offered with it; ``read_only`` disables typing (an edit then offers the
    actions instead)."""

    kind: str
    text: str = ""
    source: str = ""
    read_only: bool = True
    actions: list[tuple[str, Callable[[], None]]] = field(default_factory=list)


@dataclass
class AttrStateProvider:
    """Contributed to ``attr.state``: ``state(session, node_name, attr_name)`` -> AttrState or None."""

    id: str
    state: Callable[[Any, str, str], AttrState | None]
