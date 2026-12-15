"""Searching the board library: the query engine behind the search box, smart bins and ``library.find``.

Pure Python (no Qt). The syntax is Find's (:mod:`pixelref.builtins.find.search`: words, "phrases",
``#tag``, ``tag:``, ``name:``, ``note:``, ``key:value``, ``-`` to leave out), and its ``parse_query``,
``fold`` and ``snippet`` do the parsing. Every term must match; case never matters.

**Where a term looks.** A plain term looks in the library's own fields *and* in the board's contents:

* ``lib:term`` only the library's fields: the board's name, path, note and library tags. A ``#tag``
  matches tags on the board **or on any bin it is placed in, or any parent of those bins** (inherited
  tags), so ``#character`` finds every board filed under a bin tagged ``character``.
* ``in:term`` only the board's contents (the content index: what Find searches inside the board:
  element names, tags, types, notes, text and metadata). ``type:`` and metadata ``key:value`` terms
  look only there.

**Library-only keys** (always ``lib:``):

* ``path:refs/chars`` the board's file path contains it;
* ``bin:art`` filed in a bin (or under a bin) whose name contains it; ``bin:`` alone: filed anywhere;
* ``missing:`` the file isn't where the library last saw it (``missing:no``: it is);
* ``unsorted:`` in no bin (``unsorted:no``: in a bin);
* ``opened:7d`` opened or saved in the last 7 days (``h``, ``d``, ``w``, ``m`` = 30 days, ``y``);
  ``-opened:60d`` not for 60 days;
* ``color:red`` the board's colour (a palette name or a ``#rrggbb``; ``color:`` alone: has one);
* ``id:3f2b`` the board's id starts with it.

**Speed.** :class:`LibraryIndex` is a snapshot of the library's fields, built in a few queries and
reused until the store changes (``change_count``). Content terms are pre-filtered in SQL (``LIKE``
over the content index, FTS5-accelerated) and only the candidates' documents are parsed and matched
in Python, so a 5k-board library answers in a few milliseconds.
"""

from __future__ import annotations

import fnmatch
import re
import time
from dataclasses import dataclass, field as dataclass_field
from typing import Any, Iterable, Protocol

from pixelref.builtins.find.search import Term, fold, parse_query, snippet

SCOPES = ("in", "lib")
LIB_KEYS = ("path", "bin", "missing", "unsorted", "opened", "color", "id")
# A board's colour (``boards.color`` / ``bins.color`` hold the swatch): name -> swatch, like Resolve's
# clip colours. The panel's Colour menu offers these.
COLORS: dict[str, str] = {
    "red": "#e0605e", "orange": "#ee9a4d", "yellow": "#e3c04a", "green": "#5fb878",
    "teal": "#46b5b0", "blue": "#5b9bf0", "purple": "#a07be0", "pink": "#e879a8",
    "brown": "#a8805a", "grey": "#8a93a3",
}
_COLOR_NAMES = {swatch.lower(): name for name, swatch in COLORS.items()}
# Content documents: one field per line, "<code>\t<text>" (metadata: "m\t<key>\t<value>").
DOC_CODES = {"n": "name", "t": "tags", "y": "type", "o": "note", "x": "text", "m": "metadata"}
DOC_LIMIT = 200_000  # characters of a board's content kept in the index
# How much a matching field counts: the library's own fields first, then the board's contents.
WEIGHTS = {"name": 100, "tags": 80, "inherited": 60, "bin": 30, "path": 15, "note": 20, "field": 10,
           "contents": 12}
_RAW_TOKEN = re.compile(r'(?:[^\s"]*"[^"]*"?)+[^\s"]*|\S+')
_SCOPED = re.compile(r"^(-?)(in|lib):(.*)$", re.IGNORECASE | re.DOTALL)
_SPAN = re.compile(r"^(\d+(?:\.\d+)?)\s*([hdwmy]?)$")
_SPAN_SECONDS = {"h": 3600.0, "d": 86400.0, "": 86400.0, "w": 7 * 86400.0, "m": 30 * 86400.0, "y": 365 * 86400.0}
_NO = ("no", "false", "0", "off", "n")


@dataclass(frozen=True)
class LibTerm:
    """A Find term with where it looks: ``scope`` None (library and contents), "lib" or "in"."""

    term: Term
    scope: str | None = None

    @property
    def negate(self) -> bool:
        return self.term.negate

    @property
    def lib_only(self) -> bool:
        return self.scope == "lib" or (self.term.field == "meta" and self.term.key in LIB_KEYS)

    @property
    def content_only(self) -> bool:
        if self.scope == "in":
            return True
        if self.lib_only:
            return False
        return self.term.field == "type" or (self.term.field == "meta" and self.scope is None)

    @property
    def looks_inside(self) -> bool:
        return not self.lib_only


def parse(text: str) -> list[LibTerm]:
    """The terms of a library query: Find's terms, each with its ``in:`` / ``lib:`` scope."""
    terms: list[LibTerm] = []
    for match in _RAW_TOKEN.finditer(text or ""):
        token = match.group(0)
        scoped = _SCOPED.match(token)
        scope, negate = None, False
        if scoped is not None:
            negate, scope, token = bool(scoped.group(1)), scoped.group(2).lower(), scoped.group(3)
        for term in parse_query(token):
            if negate:
                term = Term(term.value, term.field, term.key, not term.negate)
            if term.field == "meta" and term.key in LIB_KEYS and scope == "in":
                continue  # a library key inside a board means nothing
            terms.append(LibTerm(term, scope))
    return terms


# ---- The library's own fields ------------------------------------------------------------------------


@dataclass
class BoardFields:
    """One board's searchable library fields (folded copies made once per snapshot)."""

    id: str
    name: str
    path: str
    note: str
    color: str
    opened: float
    missing: bool
    placed: bool
    tags: tuple[str, ...]  # folded, the board's own
    inherited: tuple[str, ...]  # folded, from its bins and their parents
    bins: tuple[str, ...]  # folded names of its bins and their parents
    folded_name: str = ""
    folded_path: str = ""
    folded_note: str = ""

    def __post_init__(self) -> None:
        self.folded_name = fold(self.name)
        self.folded_path = fold(self.path)
        self.folded_note = fold(self.note)


class LibraryIndex:
    """A snapshot of every board's library fields (see :meth:`from_store`)."""

    def __init__(self, boards: Iterable[BoardFields], change_count: int = -1) -> None:
        self.boards: dict[str, BoardFields] = {b.id: b for b in boards}
        self.change_count = change_count

    @classmethod
    def from_store(cls, store: Any) -> "LibraryIndex":
        """Read the store in four queries: boards, bins, placements and tags."""
        conn = store.conn
        tags: dict[str, list[str]] = {}
        for owner, tag in conn.execute("SELECT owner_id, tag FROM tags"):
            tags.setdefault(owner, []).append(fold(tag))
        bins = {row[0]: (row[1], row[2]) for row in conn.execute("SELECT id, parent, name FROM bins")}
        chains: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {}

        def chain(bin_id: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
            """(folded names, folded tags) of a bin and its parents."""
            found = chains.get(bin_id)
            if found is not None:
                return found
            names, inherited, seen = [], [], set()
            current: str | None = bin_id
            while current is not None and current in bins and current not in seen:
                seen.add(current)
                parent, name = bins[current]
                names.append(fold(name))
                inherited += tags.get(current, [])
                current = parent
            found = chains[bin_id] = (tuple(names), tuple(dict.fromkeys(inherited)))
            return found

        placed: dict[str, list[str]] = {}
        for bin_id, board_id in conn.execute("SELECT bin_id, board_id FROM placements"):
            placed.setdefault(board_id, []).append(bin_id)
        boards = []
        for row in conn.execute("SELECT id, name, path, note, color, opened, missing FROM boards"):
            board_id = row[0]
            names: list[str] = []
            inherited: list[str] = []
            for bin_id in placed.get(board_id, ()):
                bin_names, bin_tags = chain(bin_id)
                names += bin_names
                inherited += bin_tags
            boards.append(BoardFields(
                id=board_id, name=row[1] or "", path=row[2] or "", note=row[3] or "", color=(row[4] or "").lower(),
                opened=float(row[5] or 0.0), missing=bool(row[6]), placed=board_id in placed,
                tags=tuple(tags.get(board_id, ())), inherited=tuple(dict.fromkeys(inherited)),
                bins=tuple(dict.fromkeys(names))))
        return cls(boards, int(getattr(store, "change_count", -1)))


def _flag(value: str) -> bool:
    return fold(value).strip() not in _NO


def _span(value: str) -> float | None:
    match = _SPAN.match(value.strip())
    if match is None:
        return None
    return float(match.group(1)) * _SPAN_SECONDS[match.group(2)]


def _tag_hit(term: Term, tags: tuple[str, ...]) -> bool:
    if term.field == "tag":
        if term.glob:
            return any(fnmatch.fnmatchcase(t, option) for option in term.options for t in tags)
        return any(option in tags for option in term.options)
    return any(term.value in t for t in tags)


def lib_hits(board: BoardFields, term: Term, now: float | None = None) -> list[tuple[str, int, str]]:
    """(field, score, text for a snippet) for each library field of ``board`` the term matches."""
    value, kind = term.value, term.field
    hits: list[tuple[str, int, str]] = []
    if kind == "meta":
        key = term.key
        if key == "path":
            if value in board.folded_path:
                hits.append(("path", WEIGHTS["path"], ""))
        elif key == "bin":
            if (not value and board.placed) or (value and any(value in name for name in board.bins)):
                hits.append(("bin", WEIGHTS["bin"], ""))
        elif key == "missing":
            if board.missing == _flag(value):
                hits.append(("missing", WEIGHTS["field"], ""))
        elif key == "unsorted":
            if (not board.placed) == _flag(value):
                hits.append(("unsorted", WEIGHTS["field"], ""))
        elif key == "opened":
            span = _span(value) if value else None
            if not value or (span is not None and board.opened >= (now or time.time()) - span):
                hits.append(("opened", WEIGHTS["field"], ""))
        elif key == "color":
            color = board.color
            if color and (not value or value in color or value == _COLOR_NAMES.get(color, "")):
                hits.append(("color", WEIGHTS["field"], ""))
        elif key == "id":
            if value and board.id.startswith(value):
                hits.append(("id", WEIGHTS["field"], ""))
        return hits
    if kind in (None, "name"):
        name = board.folded_name
        if fnmatch.fnmatchcase(name, value) if term.glob else value in name:
            bonus = 200 if name == value else 50 if name.startswith(value) else 0
            hits.append(("name", WEIGHTS["name"] + bonus, ""))
    if kind in (None, "tag"):
        if _tag_hit(term, board.tags):
            exact = any(option in board.tags for option in term.options)
            hits.append(("tags", WEIGHTS["tags"] + (40 if exact else 0), ""))
        elif _tag_hit(term, board.inherited):
            hits.append(("inherited", WEIGHTS["inherited"], ""))
    if kind in (None, "note") and value in board.folded_note:
        hits.append(("note", WEIGHTS["note"], board.note))
    if kind is None and value in board.folded_path:
        hits.append(("path", WEIGHTS["path"], ""))
    return hits


# ---- The board's contents ------------------------------------------------------------------------------


class ContentSource(Protocol):
    """Where content documents come from (the cache's content index)."""

    generation: int

    def like(self, needle: str) -> set[str]: ...  # boards whose document contains ``needle`` (any case)

    def documents(self, board_ids: Iterable[str] | None = None) -> dict[str, str]: ...

    def indexed(self) -> set[str]: ...


def make_document(entries: Iterable[Any]) -> str:
    """A board's content document from Find's index entries (:class:`~pixelref.builtins.find.search.Entry`)."""
    lines: dict[str, None] = {}

    def add(code: str, *parts: str) -> None:
        text = "\t".join(" ".join(str(p).split()) for p in parts)
        if text.strip():
            lines[f"{code}\t{text}"] = None

    for entry in entries:
        add("n", entry.name)
        for word in entry.types:
            add("y", word)
        for tag in entry.tags:
            add("t", tag)
        add("o", entry.note)
        for key, (_original, value) in entry.metadata.items():
            add("m", key, value)
        for _attr, text in entry.texts:
            add("x", text)
    return "\n".join(lines)[:DOC_LIMIT]


@dataclass
class Document:
    """A parsed content document: original and folded text per field."""

    names: list[str] = dataclass_field(default_factory=list)
    tags: list[str] = dataclass_field(default_factory=list)
    types: list[str] = dataclass_field(default_factory=list)
    notes: list[str] = dataclass_field(default_factory=list)
    texts: list[str] = dataclass_field(default_factory=list)
    metadata: dict[str, list[str]] = dataclass_field(default_factory=dict)  # folded key: folded values
    folded: dict[str, list[str]] = dataclass_field(default_factory=dict)

    @classmethod
    def parse(cls, text: str) -> "Document":
        doc = cls()
        for line in (text or "").split("\n"):
            code, _tab, rest = line.partition("\t")
            if code == "n":
                doc.names.append(rest)
            elif code == "t":
                doc.tags.append(rest)
            elif code == "y":
                doc.types.append(rest)
            elif code == "o":
                doc.notes.append(rest)
            elif code == "x":
                doc.texts.append(rest)
            elif code == "m":
                key, _tab, value = rest.partition("\t")
                doc.metadata.setdefault(fold(key), []).append(fold(value))
        doc.folded = {"names": [fold(t) for t in doc.names], "tags": [fold(t) for t in doc.tags],
                      "types": [fold(t) for t in doc.types], "notes": [fold(t) for t in doc.notes],
                      "texts": [fold(t) for t in doc.texts]}
        return doc


def content_hits(doc: Document, term: Term) -> list[tuple[str, str]]:
    """(field, text for a snippet) for each part of a board's contents the term matches."""
    value, kind = term.value, term.field
    folded = doc.folded
    hits: list[tuple[str, str]] = []
    if kind in (None, "name"):
        if any(fnmatch.fnmatchcase(n, value) if term.glob else value in n for n in folded["names"]):
            hits.append(("name", ""))
    if kind in (None, "tag") and _tag_hit(term, tuple(folded["tags"])):
        hits.append(("tags", ""))
    if kind == "type":
        if any(fnmatch.fnmatchcase(t, value) for t in folded["types"]):
            hits.append(("type", ""))
    elif kind is None and any(value in t for t in folded["types"]):
        hits.append(("type", ""))
    if kind in (None, "note"):
        for original, text in zip(doc.notes, folded["notes"]):
            if value in text:
                hits.append(("note", original))
                break
    if kind is None:
        if any(value in k or any(value in v for v in values) for k, values in doc.metadata.items()):
            hits.append(("metadata", ""))
        for original, text in zip(doc.texts, folded["texts"]):
            if value in text:
                hits.append(("text", original))
                break
    elif kind == "meta":
        values = doc.metadata.get(term.key)
        if values is not None and (not value or any(value in v for v in values)):
            hits.append(("metadata", ""))
    return hits


def _needles(term: Term) -> list[str] | None:
    """What a content term's text must contain (for the SQL pre-filter); None: can't narrow it."""
    if term.glob:
        parts = [p for p in re.split(r"[*?\[\]]+", term.value) if len(p) >= 2]
        return [max(parts, key=len)] if parts and term.field != "tag" else None
    if term.field == "tag":
        return list(term.options)
    if term.field == "meta":
        return [term.value or term.key]
    return [term.value] if term.value else None


# ---- Searching -----------------------------------------------------------------------------------------


@dataclass
class Hit:
    """A board that matched: its score, the fields that matched and a line around the match."""

    id: str
    name: str
    score: int
    fields: tuple[str, ...]
    snippet: str = ""
    snippet_source: tuple[str, str] | None = dataclass_field(default=None, repr=False, compare=False)

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "name": self.name, "score": self.score, "fields": list(self.fields),
                "snippet": self.snippet}


class _Docs:
    """Content documents fetched on demand, parsed once."""

    def __init__(self, content: ContentSource | None, cache: dict[str, Document] | None) -> None:
        self.content = content
        self.cache = cache if cache is not None else {}
        self.likes: dict[str, set[str]] = {}

    def like(self, needle: str) -> set[str]:
        found = self.likes.get(needle)
        if found is None:
            found = self.likes[needle] = self.content.like(needle) if self.content is not None else set()
        return found

    def candidates(self, term: Term) -> set[str] | None:
        """Boards whose contents may match ``term`` (None: any indexed board may)."""
        needles = _needles(term)
        if needles is None:
            return None
        out: set[str] = set()
        for needle in needles:
            out |= self.like(needle)
        return out

    def fetch(self, ids: Iterable[str]) -> None:
        wanted = [i for i in ids if i not in self.cache]
        if wanted and self.content is not None:
            for board_id, text in self.content.documents(wanted).items():
                self.cache[board_id] = Document.parse(text)
            for board_id in wanted:
                self.cache.setdefault(board_id, Document())

    def get(self, board_id: str) -> Document | None:
        return self.cache.get(board_id)


def search(index: LibraryIndex, query: str | list[LibTerm], content: ContentSource | None = None,
           limit: int | None = None, now: float | None = None,
           doc_cache: dict[str, Document] | None = None) -> list[Hit]:
    """Boards matching every term of ``query``, best first (then by name). An empty query finds nothing."""
    terms = parse(query) if isinstance(query, str) else list(query)
    if not terms:
        return []
    now = time.time() if now is None else now
    docs = _Docs(content, doc_cache)
    # For each term that looks inside boards: the boards whose contents may match (SQL pre-filter).
    candidates: list[set[str] | None] = []
    for item in terms:
        if item.looks_inside and content is not None:
            candidates.append(docs.candidates(item.term))
        else:
            candidates.append(set())
    # Fetch only the documents some term may need (all indexed ones when a term can't be narrowed).
    wanted: set[str] = set()
    for item, found in zip(terms, candidates):
        if item.looks_inside and content is not None:
            if found is None:
                wanted = set(content.indexed())
                break
            wanted |= found
    docs.fetch(wanted & set(index.boards))
    only_exclusions = all(t.negate for t in terms)
    hits: list[Hit] = []
    for board in index.boards.values():
        hit = _match(board, terms, candidates, docs, now)
        if hit is not None:
            if only_exclusions:
                hit.score = 1
            hits.append(hit)
    hits.sort(key=lambda h: (-h.score, h.name.casefold(), h.id))
    if limit:
        hits = hits[:limit]
    for hit in hits:
        if hit.snippet_source is not None:
            hit.snippet = snippet(*hit.snippet_source)
    return hits


def _match(board: BoardFields, terms: list[LibTerm], candidates: list[set[str] | None], docs: _Docs,
           now: float) -> Hit | None:
    score, fields, source = 0, [], None
    for item, found in zip(terms, candidates):
        term = item.term
        hits: list[tuple[str, int, str]] = []
        if not item.content_only:
            hits = lib_hits(board, term, now)
        if item.looks_inside and (found is None or board.id in found):
            doc = docs.get(board.id)
            if doc is not None:
                inside = content_hits(doc, term)
                if inside:
                    hits.append(("contents", WEIGHTS["contents"], ""))
                    for field_name, text in inside:
                        hits.append((f"contents:{field_name}", 0, text))
        if term.negate:
            if hits:
                return None
            continue
        if not hits:
            return None
        score += max(h[1] for h in hits)
        for field_name, _weight, text in hits:
            if field_name not in fields:
                fields.append(field_name)
            if text and source is None:
                source = (text, term.value)
    return Hit(board.id, board.name, score, tuple(fields), "", source)


def describe(hit: Hit) -> str:
    """One line saying what matched (the detail strip): "Contents · text: …the dragon…"."""
    inside = [f.split(":", 1)[1] for f in hit.fields if f.startswith("contents:")]
    own = [f for f in hit.fields if f != "contents" and not f.startswith("contents:")]
    parts = []
    if own:
        parts.append("Library: " + ", ".join({"inherited": "tags from its bins"}.get(f, f) for f in own))
    if inside:
        parts.append("Contents: " + ", ".join(inside))
    text = " · ".join(parts)
    return f"{text}\n{hit.snippet}" if hit.snippet else text
