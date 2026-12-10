""".cube LUT files (the ocio plugin's cube.py): parsing, errors, and applying them with numpy."""

from __future__ import annotations

import importlib.util

from harness import TMP, skip

HAVE_NUMPY = importlib.util.find_spec("numpy") is not None


def _identity(size: int) -> str:
    rows = [f"{r / (size - 1)} {g / (size - 1)} {b / (size - 1)}"
            for b in range(size) for g in range(size) for r in range(size)]
    return f"TITLE \"identity\"\n# a comment\nLUT_3D_SIZE {size}\n" + "\n".join(rows) + "\n"


def test_parse_3d_1d_and_domain():
    if not HAVE_NUMPY:
        skip("needs numpy")
    import numpy as np

    from pixelref.builtins.ocio import cube

    lut = cube.parse(_identity(3))
    assert lut.dimensions == 3 and lut.size == 3 and lut.title == "identity"
    assert lut.table.shape == (3, 3, 3, 3)
    assert tuple(lut.table[0, 0, 2]) == (1.0, 0.0, 0.0), "red changes fastest"
    pixels = np.random.default_rng(3).random((8, 8, 3)).astype(np.float32)
    assert np.allclose(lut.apply(pixels), pixels, atol=1e-6), "the identity LUT leaves pixels as they are"

    one = cube.parse("LUT_1D_SIZE 2\nDOMAIN_MIN 0 0 0\nDOMAIN_MAX 2 2 2\n0 0 0\n1 0.5 0.25\n")
    assert one.dimensions == 1
    out = one.apply(np.array([[1.0, 1.0, 1.0]], np.float32))[0]
    assert np.allclose(out, [0.5, 0.25, 0.125]), "the domain maps 0…2 onto the table"
    ranged = cube.parse("LUT_3D_INPUT_RANGE 0 4\n" + _identity(2))
    assert ranged.domain_max == (4.0, 4.0, 4.0)


def test_malformed_files_say_what_is_wrong():
    from pixelref.builtins.ocio import cube

    if not HAVE_NUMPY:
        skip("needs numpy")
    cases = {
        "0 0 0\n": "no LUT_1D_SIZE or LUT_3D_SIZE",
        "LUT_3D_SIZE 2\n0 0 0\n": "1 table rows, expected 8",
        "LUT_3D_SIZE 2\n0 0\n": "line 2: expected 3 numbers",
        "LUT_3D_SIZE 2\n0 0 x\n": "line 2: not a number",
        "LUT_3D_SIZE 1\n0 0 0\n": "at least 2",
        "LUT_1D_SIZE 2\nLUT_3D_SIZE 2\n": "the 2-row 1D shaper, then the 3D table",
        "LUT_1D_SIZE 2\nDOMAIN_MIN 1 1 1\nDOMAIN_MAX 0 0 0\n0 0 0\n1 1 1\n": "DOMAIN_MAX must be above",
    }
    for text, words in cases.items():
        try:
            cube.parse(text, "bad.cube")
            raise AssertionError(f"{text!r} should be refused")
        except ValueError as exc:
            assert words in str(exc) and "bad.cube" in str(exc), exc


def test_load_caches_by_file_and_rereads_edits():
    if not HAVE_NUMPY:
        skip("needs numpy")
    import os
    import time

    from pixelref.builtins.ocio import cube

    path = TMP / "cube_tests" / "id.cube"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_identity(2), encoding="utf-8")
    first = cube.load(str(path))
    assert cube.load(str(path)) is first, "parsed once"
    time.sleep(0.05)
    path.write_text(_identity(4), encoding="utf-8")
    os.utime(path)
    assert cube.load(str(path)).size == 4, "an edited file is read again"
    try:
        cube.load(str(path.parent / "missing.cube"))
        raise AssertionError("a missing file should raise")
    except ValueError as exc:
        assert "not found" in str(exc)


def _squares(size: int) -> str:
    """A 3D table squaring each channel."""
    return "\n".join(f"{(r / (size - 1)) ** 2} {(g / (size - 1)) ** 2} {(b / (size - 1)) ** 2}"
                     for b in range(size) for g in range(size) for r in range(size))


def test_resolve_shaper_and_video_range():
    """Resolve's 1D shaper + 3D files (the 1D rows first, each part with its input range) and
    LUT_IN_VIDEO_RANGE / LUT_OUT_VIDEO_RANGE (legal range, 64…940 of 1023)."""
    from pixelref.builtins.ocio import cube

    if not HAVE_NUMPY:
        skip("needs numpy")
    import numpy as np

    # A square-root shaper over 0…4, then a squaring table: out = x / 4.
    shaper = "\n".join(f"{(i / 255) ** 0.5} " * 3 for i in range(256))
    text = f"LUT_1D_SIZE 256\nLUT_3D_SIZE 17\nLUT_1D_INPUT_RANGE 0 4\n{shaper}\n{_squares(17)}\n"
    lut = cube.parse(text, "shaped.cube")
    assert lut.shaper is not None and lut.shaper.shape == (256, 3) and lut.table.shape == (17, 17, 17, 3)
    assert lut.shaper_max == (4.0, 4.0, 4.0) and lut.domain_max == (1.0, 1.0, 1.0), "each part its own range"
    out = lut.apply(np.array([[0.4, 1.0, 3.2]], np.float32))[0]
    assert np.allclose(out, [0.1, 0.25, 0.8], atol=4e-3), out
    # Video range: legal in, legal out, around a squaring table.
    video = cube.parse(f"LUT_3D_SIZE 17\nLUT_IN_VIDEO_RANGE\nLUT_OUT_VIDEO_RANGE\n{_squares(17)}\n", "video.cube")
    assert video.video_in and video.video_out
    low, high = cube.VIDEO_LOW, cube.VIDEO_HIGH
    mid = low + 0.5 * (high - low)
    out = video.apply(np.array([[low, high, mid]], np.float32))[0]
    assert np.allclose(out, [low, high, low + 0.25 * (high - low)], atol=2e-3), out
    full = cube.parse(f"LUT_3D_SIZE 17\n{_squares(17)}\n", "full.cube")
    assert not full.video_in and abs(full.apply(np.array([[mid] * 3], np.float32))[0, 0] - mid ** 2) < 2e-3
