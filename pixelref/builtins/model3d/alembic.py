"""Zero-dependency reader for Alembic (.abc) caches in the Ogawa container.

Alembic is the interchange format for baked geometry from Maya, Houdini, Blender and
most DCCs. This reader walks the object tree, composes every ``Xform`` and returns the
polygon meshes (``PolyMesh`` and ``SubD``, taken as their cage) at one moment of the
cache (by default its first sample), in world space, as one triangle soup for
:func:`loader.build_mesh`. Each property is sampled on its own time sampling, so meshes
and transforms written at different rates still line up.

Only the Ogawa container is read (every Alembic written since 2013). The older HDF5
container is recognised and refused with a message that says to re-export.

The file is untrusted: every offset and size is bounds-checked against the file,
object nesting and the number of objects are capped, and any malformed structure
raises :class:`AlembicError` (a :class:`ValueError`) instead of reading out of range.

Layout references: ``lib/Alembic/Ogawa`` (groups and data blocks) and
``lib/Alembic/AbcCoreOgawa/ReadUtil.cpp`` (object and property headers) in the
Alembic source.
"""

from __future__ import annotations

import array
import bisect
import math
import struct
import sys
from dataclasses import dataclass, field
from typing import Callable

HDF5_MAGIC = b"\x89HDF\r\n\x1a\n"
OGAWA_MAGIC = b"Ogawa"

_DATA_FLAG = 0x8000000000000000
_MAX_DEPTH = 200
_MAX_OBJECTS = 100_000
# Instancing can multiply a small file into more geometry than memory holds: each triangle and
# point costs ~100 bytes here, so these keep a load around 1-2 GB at most.
_MAX_TRIANGLES = 10_000_000
_MAX_POINTS = 10_000_000

# Alembic POD type codes -> (array typecode, bytes per item)
_POD_BOOL, _POD_U8, _POD_I8, _POD_U16, _POD_I16, _POD_U32, _POD_I32 = 0, 1, 2, 3, 4, 5, 6
_POD_U64, _POD_I64, _POD_F16, _POD_F32, _POD_F64, _POD_STRING, _POD_WSTRING = 7, 8, 9, 10, 11, 12, 13
_POD_CODES: dict[int, tuple[str, int]] = {
    _POD_BOOL: ("B", 1), _POD_U8: ("B", 1), _POD_I8: ("b", 1),
    _POD_U16: ("H", 2), _POD_I16: ("h", 2), _POD_U32: ("I", 4), _POD_I32: ("i", 4),
    _POD_U64: ("Q", 8), _POD_I64: ("q", 8), _POD_F16: ("e", 2),
    _POD_F32: ("f", 4), _POD_F64: ("d", 8),
}

# Property kinds in a property header
_COMPOUND, _SCALAR, _ARRAY = 0, 1, 2

# Xform op types (high nibble of each .ops byte) -> number of values they take
_OP_SCALE, _OP_TRANSLATE, _OP_ROTATE, _OP_MATRIX, _OP_ROTATE_X, _OP_ROTATE_Y, _OP_ROTATE_Z = range(7)
_OP_VALUE_COUNT = {_OP_SCALE: 3, _OP_TRANSLATE: 3, _OP_ROTATE: 4, _OP_MATRIX: 16,
                   _OP_ROTATE_X: 1, _OP_ROTATE_Y: 1, _OP_ROTATE_Z: 1}


class AlembicError(ValueError):
    """The file is not an Alembic cache this reader can open, or it is malformed."""


# ---- Ogawa container ------------------------------------------------------------------------------


class _Ogawa:
    """Groups and data blocks of an Ogawa file held in memory.

    A group at offset ``p`` is ``uint64 count`` then ``count`` uint64 child entries; an
    entry with the top bit set is a data block (``uint64 size`` then the bytes), otherwise
    a group. Offset 0 is an empty group or empty data."""

    def __init__(self, data: bytes) -> None:
        if data[:8] == HDF5_MAGIC:
            raise AlembicError("This Alembic file uses the old HDF5 format; re-export it as Ogawa "
                               "(the default in every current Maya, Houdini and Blender)")
        if len(data) < 16 or data[:5] != OGAWA_MAGIC:
            raise AlembicError("Not an Alembic (Ogawa) file")
        self.buf = memoryview(data)
        self.size = len(data)
        self.root = self._u64(8)

    def _u64(self, pos: int) -> int:
        if pos < 0 or pos + 8 > self.size:
            raise AlembicError("Alembic file is truncated or corrupt")
        return struct.unpack_from("<Q", self.buf, pos)[0]

    def group(self, entry: int) -> tuple[int, ...]:
        """The child entries of the group at ``entry`` (empty for the empty group)."""
        if entry & _DATA_FLAG:
            raise AlembicError("Alembic file is corrupt (expected a group, found data)")
        if entry == 0:
            return ()
        count = self._u64(entry)
        if count > (self.size - entry - 8) // 8:
            raise AlembicError("Alembic file is corrupt (group runs past the end of the file)")
        return struct.unpack_from(f"<{count}Q", self.buf, entry + 8) if count else ()

    def data(self, entry: int) -> memoryview:
        """The bytes of the data block at ``entry`` (empty for empty data)."""
        if not entry & _DATA_FLAG:
            raise AlembicError("Alembic file is corrupt (expected data, found a group)")
        pos = entry & ~_DATA_FLAG
        if pos == 0:
            return self.buf[0:0]
        size = self._u64(pos)
        if size > self.size - pos - 8:
            raise AlembicError("Alembic file is corrupt (data runs past the end of the file)")
        return self.buf[pos + 8:pos + 8 + size]


# ---- Alembic object & property headers ------------------------------------------------------------


_ACYCLIC_TIME_PER_CYCLE = 1e300  # Alembic marks acyclic sampling with max(double) / 32


def _read_time_samplings(raw: memoryview) -> list[tuple[float, list[float]]]:
    """The archive's time samplings: ``(time per cycle, sample times in one cycle)`` each."""
    out: list[tuple[float, list[float]]] = []
    pos, end = 0, len(raw)
    while pos < end:
        if pos + 16 > end:
            raise AlembicError("Alembic file is corrupt (time sampling)")
        per_cycle, count = struct.unpack_from("<dI", raw, pos + 4)  # after the uint32 max sample
        pos += 16
        if count < 1 or pos + count * 8 > end:
            raise AlembicError("Alembic file is corrupt (time sampling)")
        times = list(struct.unpack_from(f"<{count}d", raw, pos))
        pos += count * 8
        if not math.isfinite(per_cycle) or per_cycle <= 0 or not all(math.isfinite(t) for t in times):
            raise AlembicError("Alembic file is corrupt (time sampling)")
        out.append((per_cycle, times))
    return out


def _parse_metadata(raw: bytes | memoryview) -> dict[str, str]:
    """``key=value;key=value`` (Alembic's serialized MetaData) as a dict."""
    out: dict[str, str] = {}
    for item in bytes(raw).decode("utf-8", errors="replace").split(";"):
        key, sep, value = item.partition("=")
        if sep and key:
            out[key] = value
    return out


def _read_indexed_metadata(raw: memoryview) -> list[dict[str, str]]:
    """The archive's shared metadata table: index 0 is empty, then ``uint8 size`` + string each."""
    table: list[dict[str, str]] = [{}]
    pos, end = 0, len(raw)
    while pos < end:
        size = raw[pos]
        pos += 1
        if pos + size > end:
            raise AlembicError("Alembic file is corrupt (metadata table)")
        table.append(_parse_metadata(raw[pos:pos + size]))
        pos += size
    return table


@dataclass
class _Prop:
    name: str
    kind: int  # _COMPOUND, _SCALAR or _ARRAY
    entry: int  # Ogawa group entry holding the property's samples (or sub-properties)
    pod: int = 0
    extent: int = 1
    num_samples: int = 0
    time_sampling: int = 0  # index into the archive's time samplings
    first_changed: int = 0
    last_changed: int = 0
    meta: dict[str, str] = field(default_factory=dict)

    def sample_slot(self, index: int) -> int:
        """Alembic stores only changed samples: map ``index`` to the one that was written."""
        if index > self.last_changed:
            return self.last_changed
        if index < self.first_changed:
            return 0
        return index


class _Reader:
    def __init__(self, data: bytes) -> None:
        self.ogawa = _Ogawa(data)
        root = self.ogawa.group(self.ogawa.root)
        if len(root) < 6 or any(not root[i] & _DATA_FLAG for i in (0, 1, 3, 4, 5)) or root[2] & _DATA_FLAG:
            raise AlembicError("Not a valid Alembic archive")
        self.metadata_table = _read_indexed_metadata(self.ogawa.data(root[5]))
        self.time_samplings = _read_time_samplings(self.ogawa.data(root[4]))
        self.time: float | None = None  # None: every property's first sample
        self.anim_range: tuple[float, float] | None = None  # seconds spanned by animated properties
        self.top_entry = root[2]
        self.objects_seen = 0

    # -- headers --

    def read_object(self, entry: int) -> tuple[dict[str, _Prop], list[tuple[str, dict[str, str], int]]]:
        """``(top-level properties, [(child name, child metadata, child entry), ...])``."""
        self.objects_seen += 1
        if self.objects_seen > _MAX_OBJECTS:
            raise AlembicError("Alembic file has too many objects")
        children = self.ogawa.group(entry)
        props: dict[str, _Prop] = {}
        if children and not children[0] & _DATA_FLAG:
            props = self.read_compound(children[0])
        kids: list[tuple[str, dict[str, str], int]] = []
        if children and children[-1] & _DATA_FLAG:
            raw = self.ogawa.data(children[-1])
            raw = raw[:max(0, len(raw) - 32)]  # the last 32 bytes are hashes
            pos, end = 0, len(raw)
            while pos < end:
                if pos + 4 > end:
                    raise AlembicError("Alembic file is corrupt (object header)")
                (name_size,) = struct.unpack_from("<I", raw, pos)
                pos += 4
                if name_size == 0 or pos + name_size + 1 > end:
                    raise AlembicError("Alembic file is corrupt (object name)")
                name = bytes(raw[pos:pos + name_size]).decode("utf-8", errors="replace")
                pos += name_size
                md_index = raw[pos]
                pos += 1
                if md_index == 0xFF:
                    if pos + 4 > end:
                        raise AlembicError("Alembic file is corrupt (object metadata)")
                    (md_size,) = struct.unpack_from("<I", raw, pos)
                    pos += 4
                    if pos + md_size > end:
                        raise AlembicError("Alembic file is corrupt (object metadata)")
                    meta = _parse_metadata(raw[pos:pos + md_size])
                    pos += md_size
                elif md_index < len(self.metadata_table):
                    meta = self.metadata_table[md_index]
                else:
                    raise AlembicError("Alembic file is corrupt (object metadata index)")
                child_slot = len(kids) + 1  # child objects follow the properties group
                if child_slot >= len(children) - 1 or children[child_slot] & _DATA_FLAG:
                    raise AlembicError("Alembic file is corrupt (missing child object)")
                kids.append((name, meta, children[child_slot]))
        return props, kids

    def read_compound(self, entry: int) -> dict[str, _Prop]:
        """The sub-properties of the compound property at ``entry``, by name."""
        children = self.ogawa.group(entry)
        if not children or not children[-1] & _DATA_FLAG:
            return {}
        raw = self.ogawa.data(children[-1])
        pos, end = 0, len(raw)
        props: dict[str, _Prop] = {}

        def uint(hint: int) -> int:
            nonlocal pos
            size = (1, 2, 4)[hint] if hint < 3 else 0
            if not size or pos + size > end:
                raise AlembicError("Alembic file is corrupt (property header)")
            value = int.from_bytes(raw[pos:pos + size], "little")
            pos += size
            return value

        while pos < end:
            if pos + 4 > end:
                raise AlembicError("Alembic file is corrupt (property header)")
            (info,) = struct.unpack_from("<I", raw, pos)
            pos += 4
            index = len(props)
            if index >= len(children) - 1:
                raise AlembicError("Alembic file is corrupt (missing property)")
            kind = min(info & 0x3, _ARRAY)
            hint = (info & 0xC) >> 2
            prop = _Prop(name="", kind=kind, entry=children[index])
            if kind != _COMPOUND:
                prop.pod = (info & 0xF0) >> 4
                prop.extent = (info & 0xFF000) >> 12
                prop.num_samples = uint(hint)
                if info & 0x200:
                    prop.first_changed = uint(hint)
                    prop.last_changed = uint(hint)
                elif info & 0x800:
                    prop.first_changed = prop.last_changed = 0
                else:
                    prop.first_changed, prop.last_changed = 1, max(0, prop.num_samples - 1)
                if info & 0x100:
                    prop.time_sampling = uint(hint)
            name_size = uint(hint)
            if name_size == 0 or pos + name_size > end:
                raise AlembicError("Alembic file is corrupt (property name)")
            prop.name = bytes(raw[pos:pos + name_size]).decode("utf-8", errors="replace")
            pos += name_size
            md_index = (info & 0xFF00000) >> 20
            if md_index == 0xFF:
                md_size = uint(hint)
                if pos + md_size > end:
                    raise AlembicError("Alembic file is corrupt (property metadata)")
                prop.meta = _parse_metadata(raw[pos:pos + md_size])
                pos += md_size
            elif md_index < len(self.metadata_table):
                prop.meta = self.metadata_table[md_index]
            else:
                raise AlembicError("Alembic file is corrupt (property metadata index)")
            props[prop.name] = prop
        return props

    # -- samples --

    def _decode(self, prop: _Prop, raw: memoryview) -> array.array | list[float]:
        spec = _POD_CODES.get(prop.pod)
        if spec is None:
            raise AlembicError(f"Unsupported Alembic data type for '{prop.name}'")
        code, width = spec
        raw = raw[16:]  # every sample starts with a 16-byte content key
        usable = len(raw) - len(raw) % width
        if code == "e":
            return [v[0] for v in struct.iter_unpack("<e", raw[:usable])]
        values = array.array(code)
        values.frombytes(raw[:usable])
        if sys.byteorder == "big" and width > 1:
            values.byteswap()
        return values

    def _time_of(self, prop: _Prop, index: int) -> float:
        if prop.time_sampling >= len(self.time_samplings):
            return float(index)
        per_cycle, times = self.time_samplings[prop.time_sampling]
        if per_cycle >= _ACYCLIC_TIME_PER_CYCLE:  # acyclic: the times are listed one by one
            return times[min(index, len(times) - 1)]
        return times[index % len(times)] + (index // len(times)) * per_cycle

    def index_at(self, prop: _Prop) -> int:
        """The sample of ``prop`` to show at :attr:`time`: the last one at or before it."""
        count = prop.num_samples
        if count <= 1 or prop.first_changed == 0:  # one sample, or every sample the same
            return 0
        first, last = self._time_of(prop, 0), self._time_of(prop, count - 1)
        lo, hi = self.anim_range or (first, last)
        self.anim_range = (min(lo, first), max(hi, last))
        if self.time is None:
            return 0
        target = self.time + 1e-6  # a frame written as 41.7083333 still finds itself
        index = bisect.bisect_right(range(count), target, key=lambda i: self._time_of(prop, i)) - 1
        return max(0, min(count - 1, index))

    def strings(self, prop: _Prop, index: int | None = None) -> list[str]:
        """The strings of sample ``index`` of a scalar string property (empty if none)."""
        if prop.kind != _SCALAR or prop.pod != _POD_STRING or prop.num_samples == 0:
            return []
        if index is None:
            index = self.index_at(prop)
        slot = prop.sample_slot(min(index, prop.num_samples - 1))
        children = self.ogawa.group(prop.entry)
        if slot >= len(children):
            return []
        raw = bytes(self.ogawa.data(children[slot])[16:])
        return [part.decode("utf-8", errors="replace") for part in raw.split(b"\0")[:max(1, prop.extent)]]

    def find(self, path: str) -> tuple[int, dict[str, str]] | None:
        """The ``(entry, metadata)`` of the object at the absolute ``path`` (``/a/b``)."""
        entry, meta = self.top_entry, {}
        for name in (part for part in path.split("/") if part):
            _props, kids = self.read_object(entry)
            for kid_name, kid_meta, kid_entry in kids:
                if kid_name == name:
                    entry, meta = kid_entry, kid_meta
                    break
            else:
                return None
        return entry, meta

    def sample(self, prop: _Prop, index: int | None = None) -> array.array | list[float]:
        """The flat values of sample ``index`` (default: the one at :attr:`time`) of a scalar or
        array property (empty if none)."""
        if prop.kind == _COMPOUND or prop.num_samples == 0:
            return []
        if index is None:
            index = self.index_at(prop)
        slot = prop.sample_slot(min(index, prop.num_samples - 1))
        children = self.ogawa.group(prop.entry)
        position = slot * 2 if prop.kind == _ARRAY else slot  # arrays store (data, dimensions) pairs
        if position >= len(children):
            return []
        raw = self.ogawa.data(children[position])
        return self._decode(prop, raw) if len(raw) > 16 else []


# ---- Transforms (Imath row-vector convention: p' = p * M) -----------------------------------------

_Mat = list[float]  # 16 values, row-major, translation in [12:15]


def _identity() -> _Mat:
    return [1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0]


def _mul(a: _Mat, b: _Mat) -> _Mat:
    """``a * b``: apply ``a`` then ``b`` to a row vector."""
    return [sum(a[r * 4 + k] * b[k * 4 + c] for k in range(4)) for r in range(4) for c in range(4)]


def _rotation(ax: float, ay: float, az: float, degrees: float) -> _Mat:
    length = math.sqrt(ax * ax + ay * ay + az * az)
    if length < 1e-12:
        return _identity()
    x, y, z = ax / length, ay / length, az / length
    theta = math.radians(degrees)
    c, s, t = math.cos(theta), math.sin(theta), 1.0 - math.cos(theta)
    # The transpose of the column-vector (right-handed) rotation, for row vectors
    return [t * x * x + c, t * x * y + s * z, t * x * z - s * y, 0.0,
            t * x * y - s * z, t * y * y + c, t * y * z + s * x, 0.0,
            t * x * z + s * y, t * y * z - s * x, t * z * z + c, 0.0,
            0.0, 0.0, 0.0, 1.0]


def _op_matrix(op_type: int, values: list[float]) -> _Mat:
    m = _identity()
    if op_type == _OP_SCALE:
        m[0], m[5], m[10] = values[0], values[1], values[2]
    elif op_type == _OP_TRANSLATE:
        m[12], m[13], m[14] = values[0], values[1], values[2]
    elif op_type == _OP_ROTATE:
        m = _rotation(values[0], values[1], values[2], values[3])
    elif op_type == _OP_ROTATE_X:
        m = _rotation(1.0, 0.0, 0.0, values[0])
    elif op_type == _OP_ROTATE_Y:
        m = _rotation(0.0, 1.0, 0.0, values[0])
    elif op_type == _OP_ROTATE_Z:
        m = _rotation(0.0, 0.0, 1.0, values[0])
    elif op_type == _OP_MATRIX:
        m = [float(v) for v in values[:16]]
    return m


def xform_matrix(ops: list[int], values: list[float]) -> _Mat:
    """The local matrix of an Alembic ``Xform`` from its op codes and flat channel values.

    Ops are listed outermost first (as Maya's translate, rotate, scale): the last op
    touches the point first, so each op's matrix is multiplied on the left."""
    result = _identity()
    cursor = 0
    for code in ops:
        op_type = code >> 4
        count = _OP_VALUE_COUNT.get(op_type)
        if count is None:
            raise AlembicError("Alembic transform has an unknown operation")
        chunk = [float(v) for v in values[cursor:cursor + count]]
        cursor += count
        if len(chunk) < count:  # a channel left at its default
            default = _identity() if op_type == _OP_MATRIX else ([1.0] * 3 if op_type == _OP_SCALE else [0.0] * count)
            chunk += default[len(chunk):count]
        if any(not math.isfinite(v) for v in chunk):
            raise AlembicError("Alembic transform has a non-finite value")
        result = _mul(_op_matrix(op_type, chunk), result)
    return result


# ---- Geometry -------------------------------------------------------------------------------------


@dataclass
class AlembicMeshes:
    """Every polygon mesh of the cache at its first sample, in world space."""

    vertices: list[tuple[float, float, float]] = field(default_factory=list)
    faces: list[tuple[int, int, int]] = field(default_factory=list)
    face_uvs: list[tuple[tuple[float, float], tuple[float, float], tuple[float, float]]] = field(default_factory=list)
    has_uvs: bool = False
    mesh_count: int = 0
    # (first, last) time in seconds spanned by the animated meshes and transforms; None if static
    time_range: tuple[float, float] | None = None


_MESH_SCHEMAS = ("AbcGeom_PolyMesh", "AbcGeom_SubD")
_XFORM_SCHEMA = "AbcGeom_Xform"
_NO_UV = ((0.0, 0.0), (0.0, 0.0), (0.0, 0.0))


def _schema_props(reader: _Reader, props: dict[str, _Prop], meta: dict[str, str], default: str) -> dict[str, _Prop]:
    title = meta.get("schemaObjTitle", "")
    name = title.rpartition(":")[2] or default
    prop = props.get(name) or props.get(default)
    return reader.read_compound(prop.entry) if prop is not None and prop.kind == _COMPOUND else {}


def _is_hidden(reader: _Reader, props: dict[str, _Prop]) -> bool:
    visible = props.get("visible")
    if visible is None or visible.kind != _SCALAR:
        return False
    values = reader.sample(visible)
    return bool(values) and int(values[0]) == 0  # -1 deferred, 0 hidden, 1 visible


def _read_uvs(reader: _Reader, geom: dict[str, _Prop], face_indices: array.array) -> tuple[list[tuple[float, float]], Callable[[int], int]] | None:
    """The UV values and a corner -> value-index mapping, or None if the mesh has no usable UVs."""
    prop = geom.get("uv")
    if prop is None:
        return None
    meta = prop.meta
    indices = None
    if prop.kind == _COMPOUND:  # indexed: .vals + .indices
        sub = reader.read_compound(prop.entry)
        vals_prop, idx_prop = sub.get(".vals"), sub.get(".indices")
        if vals_prop is None or vals_prop.kind != _ARRAY:
            return None
        meta = meta or vals_prop.meta
        if idx_prop is not None and idx_prop.kind == _ARRAY:
            indices = reader.sample(idx_prop)
    elif prop.kind == _ARRAY:
        vals_prop = prop
    else:
        return None
    flat = reader.sample(vals_prop)
    if vals_prop.extent != 2 or not flat:
        return None
    uvs = [(float(flat[i]), 1.0 - float(flat[i + 1])) for i in range(0, len(flat) - 1, 2)]
    scope = meta.get("geoScope", "fvr")
    count = len(uvs)

    if scope == "fvr":  # one per face corner
        if indices is not None:
            def corner(k: int) -> int:
                return int(indices[k]) if k < len(indices) else -1
        else:
            def corner(k: int) -> int:
                return k
    elif scope in ("vtx", "var"):  # one per point
        if indices is not None:
            def corner(k: int) -> int:
                p = face_indices[k]
                return int(indices[p]) if p < len(indices) else -1
        else:
            def corner(k: int) -> int:
                return int(face_indices[k])
    else:
        return None

    def safe(k: int) -> int:
        i = corner(k)
        return i if 0 <= i < count else -1

    return uvs, safe


def _add_mesh(reader: _Reader, out: AlembicMeshes, geom: dict[str, _Prop], world: _Mat) -> None:
    p_prop, idx_prop, cnt_prop = geom.get("P"), geom.get(".faceIndices"), geom.get(".faceCounts")
    if p_prop is None or idx_prop is None or cnt_prop is None:
        return
    if p_prop.kind != _ARRAY or p_prop.extent != 3 or p_prop.pod not in (_POD_F32, _POD_F64, _POD_F16):
        return
    if idx_prop.pod not in (_POD_I32, _POD_U32, _POD_I64, _POD_U64) or cnt_prop.pod not in (_POD_I32, _POD_U32, _POD_I64, _POD_U64):
        return
    flat = reader.sample(p_prop)
    face_indices = reader.sample(idx_prop)
    face_counts = reader.sample(cnt_prop)
    n_points = len(flat) // 3
    if not n_points or not face_indices or not face_counts:
        return
    if min(face_indices) < 0 or max(face_indices) >= n_points:
        raise AlembicError("Alembic mesh refers to a point it does not have")
    if min(face_counts) < 0 or sum(face_counts) > len(face_indices):
        raise AlembicError("Alembic mesh face counts do not match its indices")

    triangles = sum(count - 2 for count in face_counts if count >= 3)
    if len(out.vertices) + n_points > _MAX_POINTS or len(out.faces) + triangles > _MAX_TRIANGLES:
        raise AlembicError("Alembic file has too many polygons to show")
    base = len(out.vertices)
    m = world
    if m == _identity():
        it = iter(flat)
        out.vertices.extend(zip(it, it, it))
    else:
        for i in range(0, n_points * 3, 3):
            x, y, z = flat[i], flat[i + 1], flat[i + 2]
            out.vertices.append((x * m[0] + y * m[4] + z * m[8] + m[12],
                                 x * m[1] + y * m[5] + z * m[9] + m[13],
                                 x * m[2] + y * m[6] + z * m[10] + m[14]))
    # A mirrored transform flips the winding back
    det = (m[0] * (m[5] * m[10] - m[6] * m[9]) - m[1] * (m[4] * m[10] - m[6] * m[8])
           + m[2] * (m[4] * m[9] - m[5] * m[8]))
    flip = det < 0

    uv_info = _read_uvs(reader, geom, face_indices)
    if uv_info is not None:
        out.has_uvs = True
    faces, face_uvs = out.faces, out.face_uvs
    if face_uvs or uv_info is not None:  # keep face_uvs aligned with faces once any mesh has UVs
        face_uvs.extend([_NO_UV] * (len(faces) - len(face_uvs)))

    # Alembic polygons wind clockwise: reverse each into the counter-clockwise order used here.
    corner = 0
    for count in face_counts:
        if count >= 3:
            ring = range(corner + count - 1, corner - 1, -1)  # corners, reversed
            first = ring[0]
            for j in range(1, count - 1):
                a, b = ring[j], ring[j + 1]
                if flip:
                    a, b = b, a
                faces.append((base + face_indices[first], base + face_indices[a], base + face_indices[b]))
                if uv_info is not None:
                    uvs, lookup = uv_info
                    i0, i1, i2 = lookup(first), lookup(a), lookup(b)
                    face_uvs.append((uvs[i0] if i0 >= 0 else (0.0, 0.0),
                                     uvs[i1] if i1 >= 0 else (0.0, 0.0),
                                     uvs[i2] if i2 >= 0 else (0.0, 0.0)))
                elif face_uvs:
                    face_uvs.append(_NO_UV)
        corner += count
    out.mesh_count += 1


def read_alembic(data: bytes, time: float | None = None,
                 progress: Callable[[float], None] | None = None) -> AlembicMeshes:
    """Every visible polygon mesh in the Alembic cache ``data`` at ``time`` seconds.

    ``None`` takes each property's first sample. Before the cache starts or after it ends,
    the first or last sample is shown. If every mesh is hidden, the hidden ones are
    returned rather than nothing."""
    if time is not None and not math.isfinite(time):
        raise AlembicError("Alembic time must be a finite number")
    out = _read_alembic(data, time, progress, respect_visibility=True)
    if not out.faces:
        out = _read_alembic(data, time, progress, respect_visibility=False)
    return out


def _read_alembic(data: bytes, time: float | None, progress: Callable[[float], None] | None,
                  respect_visibility: bool) -> AlembicMeshes:
    reader = _Reader(data)
    reader.time = time
    out = AlembicMeshes()

    def walk(entry: int, meta: dict[str, str], parent: _Mat, depth: int) -> None:
        if depth > _MAX_DEPTH:
            raise AlembicError("Alembic object hierarchy is too deep")
        props, kids = reader.read_object(entry)
        if meta.get("isInstance") == "1":  # stands in for another object: walk that one here
            source = props.get(".instanceSource")
            paths = reader.strings(source) if source is not None else []
            found = reader.find(paths[0]) if paths else None
            if found is not None:
                walk(found[0], found[1], parent, depth + 1)
            return
        if respect_visibility and _is_hidden(reader, props):
            return
        schema = meta.get("schema", "")
        world = parent
        if schema.startswith(_XFORM_SCHEMA):
            xform = _schema_props(reader, props, meta, ".xform")
            ops_prop, vals_prop, inherits_prop = xform.get(".ops"), xform.get(".vals"), xform.get(".inherits")
            ops = [int(v) for v in reader.sample(ops_prop)] if ops_prop is not None else []
            vals = list(reader.sample(vals_prop)) if vals_prop is not None else []
            inherits = True
            if inherits_prop is not None:
                flags = reader.sample(inherits_prop)
                inherits = not flags or bool(flags[0])
            local = xform_matrix(ops, vals)
            world = _mul(local, parent) if inherits else local
        elif schema.startswith(_MESH_SCHEMAS):
            _add_mesh(reader, out, _schema_props(reader, props, meta, ".geom"), world)
            if progress is not None:
                progress(min(0.95, reader.objects_seen / max(1, reader.objects_seen + len(kids))))
        for _name, child_meta, child_entry in kids:
            walk(child_entry, child_meta, world, depth + 1)

    try:
        walk(reader.top_entry, {}, _identity(), 0)
    except RecursionError as exc:
        raise AlembicError("Alembic object hierarchy is too deep") from exc
    except (struct.error, IndexError, OverflowError, MemoryError) as exc:
        raise AlembicError(f"Alembic file is corrupt ({exc})") from exc
    if out.face_uvs and len(out.face_uvs) < len(out.faces):
        out.face_uvs.extend([_NO_UV] * (len(out.faces) - len(out.face_uvs)))
    out.time_range = reader.anim_range
    return out
