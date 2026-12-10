"""High-dynamic-range and film formats other than OpenEXR, read into linear float pixels.

The EXR plugin shows these through the same float pipeline as EXRs (exposure,
channel, the OCIO view; see ``decode.py``):

* **Radiance HDR** (``.hdr``, ``.pic``): RGBE, run-length encoded or flat;
* **PFM** (``.pfm``): portable float map, colour or grey;
* **DPX** (``.dpx``): 8, 10, 12 or 16-bit RGB / RGBA / grey, either byte order;
* **Cineon** (``.cin``): 10-bit RGB.

DPX and Cineon frames are usually *log* (printing density): they are turned
into linear light with the standard Cineon curve (reference black 95, white 685,
0.002 density per code value, negative gamma 0.6), so 685 is 1.0 and 95 is 0.
Linear DPX stays as it is; video and sRGB-coded DPX have their curve undone.
Under colour management, a frame whose input colour space is itself an encoding
(``ARRI LogC3``, ``ACEScct``, ``ADX10``…) is read as code values instead
(``read(…, encoded=True)``) and OCIO undoes the curve: no Cineon curve first.
Radiance HDR and PFM are linear already. Pure Python and numpy, any thread.
"""

from __future__ import annotations

import io
import re
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Any

HDR_MIME = "image/vnd.radiance"
PFM_MIME = "image/x-portable-floatmap"
DPX_MIME = "image/x-dpx"
CINEON_MIME = "image/x-cineon"
EXTS = {".hdr": HDR_MIME, ".pic": HDR_MIME, ".pfm": PFM_MIME, ".dpx": DPX_MIME, ".cin": CINEON_MIME}
MIMES = frozenset(EXTS.values())
LABELS = {HDR_MIME: "Radiance HDR", PFM_MIME: "PFM", DPX_MIME: "DPX", CINEON_MIME: "Cineon"}
HEAD = 64 * 1024

# The Cineon log curve (Kodak): code values 0..1023, 685 white, 95 black.
CINEON_WHITE = 685.0
CINEON_BLACK = 95.0
CINEON_GAMMA = 0.6
CINEON_DENSITY = 0.002


@dataclass(frozen=True)
class FormatInfo:
    """What a header says: the format's MIME type, size, channels and how values are coded."""

    mime: str
    width: int
    height: int
    channels: str = "RGB"  # "RGB", "RGBA" or "Y"
    transfer: str = "linear"  # "linear", "log" (Cineon printing density) or "video"
    bits: int = 32
    levels: tuple = ()  # video / sRGB DPX: (black, white) as 0…1 of the code range; () = full range

    @property
    def size(self) -> tuple[int, int]:
        return self.width, self.height

    @property
    def label(self) -> str:
        return LABELS.get(self.mime, "")


def mime_of(data: bytes) -> str:
    """The MIME type of one of these formats from its first bytes, or ""."""
    if data.startswith((b"#?RADIANCE", b"#?RGBE")):
        return HDR_MIME
    if data[:3] in (b"PF\n", b"Pf\n", b"PF\r", b"Pf\r") or data[:3] in (b"PF ", b"Pf "):
        return PFM_MIME
    if data[:4] in (b"SDPX", b"XPDS"):
        return DPX_MIME
    if data[:4] in (b"\x80\x2a\x5f\xd7", b"\xd7\x5f\x2a\x80"):
        return CINEON_MIME
    return ""


def _bytes(source: Any, limit: int | None = None) -> bytes:
    if isinstance(source, (bytes, bytearray, memoryview)):
        return bytes(source if limit is None else source[:limit])
    with open(Path(source), "rb") as file:
        return file.read() if limit is None else file.read(limit)


def info(source: Any) -> FormatInfo | None:
    """Header info of a file path or bytes, or None (not one of these formats, or damaged)."""
    try:
        head = _bytes(source, HEAD)
        mime = mime_of(head)
        if mime == HDR_MIME:
            return _hdr_header(head)[0]
        if mime == PFM_MIME:
            return _pfm_header(head)[0]
        if mime == DPX_MIME:
            return _dpx_header(head)[0]
        if mime == CINEON_MIME:
            return _cineon_header(head)[0]
    except (OSError, ValueError, struct.error, IndexError):
        return None
    return None


def read(source: Any, encoded: bool = False) -> Any:
    """The pixels as H×W×4 float32 linear RGBA (premultiplied, alpha 1 when absent).
    ``encoded``: DPX and Cineon as their code values (0…1) instead, the log, video or sRGB curve
    left for OCIO to undo (the image's input colour space names it), alpha *not* premultiplied
    (premultiply once linear). Raises ``ValueError`` for a
    file it can't read."""
    data = _bytes(source)
    mime = mime_of(data)
    try:
        if mime == HDR_MIME:
            return _rgba(_read_hdr(data))
        if mime == PFM_MIME:
            return _rgba(_read_pfm(data))
        if mime == DPX_MIME:
            return _rgba(_read_dpx(data, encoded), not encoded)
        if mime == CINEON_MIME:
            return _rgba(_read_cineon(data, encoded), not encoded)
    except (struct.error, IndexError) as exc:
        raise ValueError(f"damaged {LABELS.get(mime, 'image')} file: {exc}") from exc
    raise ValueError("not a Radiance HDR, PFM, DPX or Cineon file")


def _rgba(array: Any, premultiply: bool = True) -> Any:
    """H×W×(1|3|4) float to H×W×4 float32, alpha premultiplied (as an EXR's) unless not
    ``premultiply`` (code values: whoever linearises them premultiplies)."""
    import numpy as np

    height, width, channels = array.shape
    out = np.empty((height, width, 4), dtype=np.float32)
    if channels == 1:
        out[..., :3] = array
        out[..., 3] = 1.0
    else:
        out[..., :3] = array[..., :3]
        out[..., 3] = array[..., 3] if channels == 4 else 1.0
        if channels == 4 and premultiply:
            out[..., :3] *= out[..., 3:4]
    return out


# ---- Radiance HDR --------------------------------------------------------------------------------

_HDR_SIZE = re.compile(rb"([-+])([XY]) +(\d+) +([-+])([XY]) +(\d+)")


def _hdr_header(data: bytes) -> tuple[FormatInfo, int, tuple[bytes, bytes, bytes, bytes]]:
    end = data.find(b"\n\n")
    if end < 0:
        raise ValueError("Radiance HDR header has no end")
    header = data[:end].decode("latin-1")
    if "FORMAT=" in header and "32-bit_rle_rgbe" not in header:
        raise ValueError("only RGBE Radiance files are read (not XYZE)")
    line_end = data.index(b"\n", end + 2)
    match = _HDR_SIZE.match(data[end + 2:line_end].strip())
    if match is None:
        raise ValueError("Radiance HDR resolution line not understood")
    sign1, axis1, n1, sign2, axis2, n2 = match.groups()
    if axis1 != b"Y" or axis2 != b"X":
        raise ValueError("only row-major Radiance HDR files are read")
    height, width = int(n1), int(n2)
    return FormatInfo(HDR_MIME, width, height), line_end + 1, (sign1, axis1, sign2, axis2)


def _read_hdr(data: bytes) -> Any:
    import numpy as np

    found, pos, (sign_y, _ay, sign_x, _ax) = _hdr_header(data)
    width, height = found.width, found.height
    rgbe = np.empty((height, width, 4), dtype=np.uint8)
    view = memoryview(data)
    for y in range(height):
        if 8 <= width < 32768 and data[pos] == 2 and data[pos + 1] == 2 and not data[pos + 2] & 0x80:
            if (data[pos + 2] << 8 | data[pos + 3]) != width:
                raise ValueError("Radiance HDR scanline has the wrong width")
            pos += 4
            row = rgbe[y]
            for channel in range(4):
                x = 0
                target = row[:, channel]
                while x < width:
                    count = data[pos]
                    if count > 128:  # a run of one value
                        count -= 128
                        target[x:x + count] = data[pos + 1]
                        pos += 2
                    else:
                        if count == 0 or x + count > width:
                            raise ValueError("bad Radiance HDR run")
                        target[x:x + count] = np.frombuffer(view[pos + 1:pos + 1 + count], dtype=np.uint8)
                        pos += 1 + count
                    x += count
        else:  # flat (uncompressed) pixels, 4 bytes each
            row = np.frombuffer(view[pos:pos + width * 4], dtype=np.uint8)
            if row.size != width * 4:
                raise ValueError("Radiance HDR data ends early")
            rgbe[y] = row.reshape(width, 4)
            pos += width * 4
    exponent = rgbe[..., 3].astype(np.int32)
    scale = np.where(exponent > 0, np.ldexp(np.float32(1.0), exponent - 136), 0.0).astype(np.float32)
    rgb = (rgbe[..., :3].astype(np.float32) + 0.5) * scale[..., None]
    rgb[exponent == 0] = 0.0
    if sign_y == b"+":
        rgb = rgb[::-1]
    if sign_x == b"-":
        rgb = rgb[:, ::-1]
    return np.ascontiguousarray(rgb)


# ---- PFM -----------------------------------------------------------------------------------------


def _pfm_header(data: bytes) -> tuple[FormatInfo, int, float]:
    tokens = []
    pos = 0
    while len(tokens) < 4:
        while data[pos:pos + 1].isspace():
            pos += 1
        start = pos
        while pos < len(data) and not data[pos:pos + 1].isspace():
            pos += 1
        if start == pos:
            raise ValueError("PFM header ends early")
        tokens.append(data[start:pos])
    pos += 1  # the single whitespace after the scale
    kind, width, height, scale = tokens[0], int(tokens[1]), int(tokens[2]), float(tokens[3])
    if width <= 0 or height <= 0:
        raise ValueError("PFM has no pixels")
    return FormatInfo(PFM_MIME, width, height, "RGB" if kind == b"PF" else "Y"), pos, scale


def _read_pfm(data: bytes) -> Any:
    import numpy as np

    found, pos, scale = _pfm_header(data)
    channels = 3 if found.channels == "RGB" else 1
    dtype = np.dtype("<f4" if scale < 0 else ">f4")
    count = found.width * found.height * channels
    pixels = np.frombuffer(data, dtype=dtype, count=count, offset=pos).astype(np.float32)
    return np.ascontiguousarray(pixels.reshape(found.height, found.width, channels)[::-1])  # bottom row first


# ---- DPX -----------------------------------------------------------------------------------------

DPX_TRANSFERS = {1: "log", 2: "linear", 3: "log", 5: "video", 6: "video", 7: "video", 13: "srgb"}


def _dpx_header(data: bytes) -> tuple[FormatInfo, dict[str, Any]]:
    order = ">" if data[:4] == b"SDPX" else "<"
    offset = struct.unpack(order + "I", data[4:8])[0]
    width, height = struct.unpack(order + "II", data[772:780])
    descriptor, transfer, _colorimetric, bits = data[800], data[801], data[802], data[803]
    packing, encoding, element_offset = struct.unpack(order + "HHI", data[804:812])
    channels = {50: "RGB", 51: "RGBA", 6: "Y", 1: "R", 2: "G", 3: "B", 4: "A"}.get(descriptor)
    if channels is None or channels in ("R", "G", "B", "A"):
        channels = "Y" if channels else None
    if channels is None:
        raise ValueError(f"DPX descriptor {descriptor} isn't read (RGB, RGBA and luma are)")
    if encoding != 0:
        raise ValueError("run-length encoded DPX isn't read")
    if bits not in (8, 10, 12, 16):
        raise ValueError(f"{bits}-bit DPX isn't read")
    if width <= 0 or height <= 0:
        raise ValueError("DPX has no pixels")
    kind = DPX_TRANSFERS.get(transfer, "linear" if bits >= 16 else "log")
    levels = _dpx_levels(kind, bits, *struct.unpack(order + "I", data[784:788]),
                         *struct.unpack(order + "I", data[792:796]))
    return (FormatInfo(DPX_MIME, width, height, channels, kind, bits, levels),
            {"order": order, "offset": element_offset or offset, "packing": packing})


def _dpx_levels(kind: str, bits: int, low: int, high: int) -> tuple:
    """(black, white) of a video or sRGB DPX as 0…1 of its code range, () for full range: the
    header's reference low / high data codes when set and plausible (they span at least half the
    range), else legal range for video (64…940 at 10 bits) and full range for sRGB. Log frames
    have their own black and white (the Cineon curve); linear ones are full range."""
    if kind not in ("video", "srgb"):
        return ()
    top = float(2 ** bits - 1)
    if 0 <= low < high <= top and high - low >= top / 2:
        return () if (low, high) == (0, top) else (low / top, high / top)
    if kind == "video":
        scale = 2 ** (bits - 8)
        return (16 * scale / top, 235 * scale / top)
    return ()


def _read_dpx(data: bytes, encoded: bool = False) -> Any:
    import numpy as np

    found, extra = _dpx_header(data)
    order, offset, packing = extra["order"], extra["offset"], extra["packing"]
    channels = len(found.channels)
    samples = found.width * channels
    bits = found.bits
    if bits == 8:
        rows = np.frombuffer(data, np.uint8, count=found.height * ((samples + 3) // 4 * 4), offset=offset)
        values = rows.reshape(found.height, -1)[:, :samples].astype(np.float32) / 255.0
        code = values * 1023.0
    elif bits == 16:
        rows = np.frombuffer(data, np.dtype(order + "u2"), count=found.height * samples, offset=offset)
        values = rows.reshape(found.height, samples).astype(np.float32) / 65535.0
        code = values * 1023.0
    elif bits == 10 and packing in (1, 2):
        words_per_row = (samples + 2) // 3
        words = np.frombuffer(data, np.dtype(order + "u4"), count=found.height * words_per_row, offset=offset)
        words = words.reshape(found.height, words_per_row)
        shifts = (22, 12, 2) if packing == 1 else (20, 10, 0)
        unpacked = np.stack([(words >> s) & 0x3FF for s in shifts], axis=-1).reshape(found.height, -1)
        code = unpacked[:, :samples].astype(np.float32)
        values = code / 1023.0
    elif bits == 12 and packing in (1, 2):
        rows = np.frombuffer(data, np.dtype(order + "u2"), count=found.height * samples, offset=offset)
        raw = rows.reshape(found.height, samples)
        raw = raw >> 4 if packing == 1 else raw & 0x0FFF
        values = raw.astype(np.float32) / 4095.0
        code = values * 1023.0
    else:
        raise ValueError(f"{bits}-bit DPX with packing {packing} isn't read")
    pixels = values.reshape(found.height, found.width, channels)
    code = code.reshape(found.height, found.width, channels)
    if found.levels:  # legal (video) range to full: black 0, white 1 (alpha stays full range)
        black, white = found.levels
        color = slice(0, 3) if channels >= 3 else slice(0, 1)
        pixels = pixels.astype(np.float32, copy=True)
        pixels[..., color] = (pixels[..., color] - black) / (white - black)
    if encoded:
        return pixels.astype(np.float32, copy=False)
    return _linearize(pixels, code, found.transfer, channels)


def _linearize(values: Any, code: Any, transfer: str, channels: int) -> Any:
    """Code values to linear light (alpha kept as it is)."""
    import numpy as np

    color = slice(0, 3) if channels >= 3 else slice(0, 1)
    out = values.astype(np.float32, copy=True)
    if transfer == "log":
        out[..., color] = cineon_to_linear(code[..., color])
    elif transfer == "video":  # Rec.709 / BT.1886: undo the camera curve
        v = out[..., color]
        out[..., color] = np.where(v < 0.081, v / 4.5, np.power((v + 0.099) / 1.099, 1.0 / 0.45))
    elif transfer == "srgb":
        v = out[..., color]
        out[..., color] = np.where(v <= 0.04045, v / 12.92, np.power((v + 0.055) / 1.055, 2.4))
    return out


def cineon_to_linear(code: Any) -> Any:
    """Cineon code values (0..1023) to linear light: 685 is 1.0, 95 is 0."""
    import numpy as np

    black = 10.0 ** ((CINEON_BLACK - CINEON_WHITE) * CINEON_DENSITY / CINEON_GAMMA)
    gain = 1.0 / (1.0 - black)
    linear = (np.power(10.0, (np.asarray(code, dtype=np.float32) - CINEON_WHITE) * CINEON_DENSITY / CINEON_GAMMA)
              - black) * gain
    return linear.astype(np.float32)


# ---- Cineon --------------------------------------------------------------------------------------


def _cineon_header(data: bytes) -> tuple[FormatInfo, dict[str, Any]]:
    order = ">" if data[:4] == b"\x80\x2a\x5f\xd7" else "<"
    offset = struct.unpack(order + "I", data[4:8])[0]
    channels = data[193]
    bits = data[198]  # the first channel's bit depth (channel specs start at 196)
    width, height = struct.unpack(order + "II", data[200:208])
    if channels not in (1, 3) or bits != 10:
        raise ValueError("only 10-bit RGB or grey Cineon files are read")
    return (FormatInfo(CINEON_MIME, width, height, "RGB" if channels == 3 else "Y", "log", 10),
            {"order": order, "offset": offset})


def _read_cineon(data: bytes, encoded: bool = False) -> Any:
    import numpy as np

    found, extra = _cineon_header(data)
    channels = len(found.channels)
    samples = found.width * channels
    words_per_row = (samples + 2) // 3
    words = np.frombuffer(data, np.dtype(extra["order"] + "u4"), count=found.height * words_per_row,
                          offset=extra["offset"]).reshape(found.height, words_per_row)
    unpacked = np.stack([(words >> s) & 0x3FF for s in (22, 12, 2)], axis=-1).reshape(found.height, -1)
    code = unpacked[:, :samples].astype(np.float32).reshape(found.height, found.width, channels)
    if encoded:
        return code / 1023.0
    return _linearize(code / 1023.0, code, "log", channels)


# ---- Writing (tests and samples) -----------------------------------------------------------------


def write_pfm(rgb: Any) -> bytes:
    """H×W×3 float as a little-endian PFM."""
    import numpy as np

    rgb = np.asarray(rgb, dtype="<f4")
    height, width = rgb.shape[:2]
    return f"PF\n{width} {height}\n-1.0\n".encode() + np.ascontiguousarray(rgb[::-1]).tobytes()


def write_hdr(rgb: Any, rle: bool = True) -> bytes:
    """H×W×3 float as a Radiance HDR (new run-length encoding, or flat)."""
    import numpy as np

    rgb = np.maximum(np.asarray(rgb, dtype=np.float32), 0.0)
    height, width = rgb.shape[:2]
    peak = rgb.max(axis=2)
    mantissa, exponent = np.frexp(peak)
    rgbe = np.zeros((height, width, 4), dtype=np.uint8)
    nonzero = peak > 1e-32
    scale = np.where(nonzero, mantissa * 256.0 / np.where(nonzero, peak, 1.0), 0.0)
    rgbe[..., :3] = np.clip(rgb * scale[..., None], 0, 255).astype(np.uint8)
    rgbe[..., 3] = np.where(nonzero, exponent + 128, 0).astype(np.uint8)
    out = io.BytesIO()
    out.write(b"#?RADIANCE\nFORMAT=32-bit_rle_rgbe\n\n" + f"-Y {height} +X {width}\n".encode())
    for row in rgbe:
        if not rle:
            out.write(row.tobytes())
            continue
        out.write(bytes([2, 2, width >> 8, width & 0xFF]))
        for channel in range(4):
            values = row[:, channel].tobytes()
            x = 0
            while x < width:  # runs of 3+ as runs, the rest literal (at most 128 each)
                run = 1
                while x + run < width and run < 127 and values[x + run] == values[x]:
                    run += 1
                if run >= 3:
                    out.write(bytes([128 + run, values[x]]))
                    x += run
                    continue
                start = x
                while x < width and x - start < 128:
                    if x + 2 < width and values[x] == values[x + 1] == values[x + 2]:
                        break
                    x += 1
                out.write(bytes([x - start]) + values[start:x])
    return out.getvalue()


def write_dpx(code: Any, transfer: int = 1, big_endian: bool = True, reference: tuple = ()) -> bytes:
    """H×W×3 10-bit code values (0..1023) as a DPX (method A packing); ``reference``: the
    header's (low, high) reference data codes (unset: 0, 0)."""
    import numpy as np

    code = np.asarray(code, dtype=np.uint32)
    height, width = code.shape[:2]
    order = ">" if big_endian else "<"
    header = bytearray(2048)
    header[0:4] = b"SDPX" if big_endian else b"XPDS"
    struct.pack_into(order + "I", header, 4, 2048)
    struct.pack_into(order + "HH", header, 768, 0, 1)
    struct.pack_into(order + "II", header, 772, width, height)
    header[800], header[801], header[802], header[803] = 50, transfer, transfer, 10
    if reference:
        struct.pack_into(order + "I", header, 784, int(reference[0]))
        struct.pack_into(order + "I", header, 792, int(reference[1]))
    struct.pack_into(order + "HHI", header, 804, 1, 0, 2048)
    flat = code.reshape(height, width * 3)
    words = (flat[:, 0::3] << 22) | (flat[:, 1::3] << 12) | (flat[:, 2::3] << 2)
    return bytes(header) + words.astype(order + "u4").tobytes()


def write_cineon(code: Any) -> bytes:
    """H×W×3 10-bit code values as a Cineon file."""
    import numpy as np

    code = np.asarray(code, dtype=np.uint32)
    height, width = code.shape[:2]
    header = bytearray(1024)
    header[0:4] = b"\x80\x2a\x5f\xd7"
    struct.pack_into(">I", header, 4, 1024)
    header[193] = 3
    header[198] = 10
    struct.pack_into(">II", header, 200, width, height)
    flat = code.reshape(height, width * 3)
    words = (flat[:, 0::3] << 22) | (flat[:, 1::3] << 12) | (flat[:, 2::3] << 2)
    return bytes(header) + words.astype(">u4").tobytes()
