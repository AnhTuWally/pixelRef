"""Reading the ICC profile embedded in an image file's header (the image plugin's iccread.py)."""

from __future__ import annotations

import struct
import zlib

from harness import TMP


def _encoded(fmt: str, space: str | None = None) -> bytes:
    """A small picture Qt saves as ``fmt``, tagged with a named QColorSpace (or untagged)."""
    from PySide6.QtCore import QBuffer, QIODevice
    from PySide6.QtGui import QColor, QColorSpace, QImage

    image = QImage(32, 16, QImage.Format_RGB32)
    image.fill(QColor(200, 80, 40))
    if space:
        image.setColorSpace(QColorSpace(getattr(QColorSpace.NamedColorSpace, space)))
    buffer = QBuffer()
    buffer.open(QIODevice.WriteOnly)
    assert image.save(buffer, fmt, 90), fmt
    return bytes(buffer.data())


def _name(profile: bytes) -> str:
    from PySide6.QtCore import QByteArray
    from PySide6.QtGui import QColorSpace

    return QColorSpace.fromIccProfile(QByteArray(profile)).description()


def png_with_chunk(data: bytes, kind: bytes, body: bytes) -> bytes:
    """``data`` (a PNG) with one more chunk after IHDR."""
    chunk = struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)
    at = 8 + 25  # signature + IHDR
    return data[:at] + chunk + data[at:]


def test_profiles_from_every_format():
    from pixelref.builtins.image.iccread import read_icc

    for fmt in ("PNG", "JPG", "WEBP", "TIFF"):
        assert read_icc(_encoded(fmt)) is None, fmt
        for space, name in (("DisplayP3", "Display P3"), ("AdobeRgb", "Adobe RGB"), ("SRgb", "sRGB")):
            profile = read_icc(_encoded(fmt, space))
            assert profile is not None and _name(profile) == name, (fmt, space)


def test_files_and_the_png_srgb_chunk():
    from pixelref.builtins.image.iccread import SRGB, read_icc

    path = TMP / "icc" / "p3.jpg"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_encoded("JPG", "DisplayP3"))
    assert _name(read_icc(path)) == "Display P3"
    tiff = TMP / "icc" / "adobe.tif"  # libtiff writes the tags after the pixels
    tiff.write_bytes(_encoded("TIFF", "AdobeRgb"))
    assert _name(read_icc(str(tiff))) == "Adobe RGB"
    assert read_icc(png_with_chunk(_encoded("PNG"), b"sRGB", b"\x00")) == SRGB
    assert read_icc(TMP / "icc" / "missing.png") is None


def test_damaged_headers_give_none():
    from pixelref.builtins.image.iccread import read_icc

    for fmt in ("PNG", "JPG", "WEBP", "TIFF"):
        data = _encoded(fmt, "DisplayP3")
        for cut in (2, 9, 40, len(data) // 3):
            read_icc(data[:cut])  # never raises
    assert read_icc(b"") is None
    assert read_icc(b"garbage, not an image") is None
    png = _encoded("PNG")
    assert read_icc(png_with_chunk(png, b"iCCP", b"name\x00\x00" + b"not zlib")) is None
    assert read_icc(png_with_chunk(png, b"iCCP", b"name\x00\x00" + zlib.compress(b"too short"))) is None
