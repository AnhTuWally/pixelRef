"""Radiance HDR, PFM, DPX and Cineon files (the exr plugin's formats.py): headers, pixels, damage."""

from __future__ import annotations

import importlib.util

from harness import skip

HAVE_NUMPY = importlib.util.find_spec("numpy") is not None


def _ramp():
    import numpy as np

    rgb = np.zeros((19, 41, 3), np.float32)
    rgb[..., 0] = np.linspace(0.0, 6.0, 41)[None, :]
    rgb[..., 1] = 0.18
    rgb[..., 2] = np.linspace(0.0, 1.0, 19)[:, None]
    rgb[3:7, 10:30] = 0.5  # runs for the RLE
    return rgb


def test_round_trips_and_headers():
    if not HAVE_NUMPY:
        skip("needs numpy")
    import numpy as np

    from pixelref.builtins.exr import formats as f
    from pixelref.core.imagesize import image_size
    from pixelref.core.scene import sniff_mime

    rgb = _ramp()
    for rle in (True, False):
        data = f.write_hdr(rgb, rle)
        out = f.read(data)
        assert out.shape == (19, 41, 4) and float(out[..., 3].min()) == 1.0
        # RGBE keeps 8 bits of mantissa per pixel: within 1/128 of the brightest channel.
        assert np.all(np.abs(out[..., :3] - rgb) <= rgb.max(axis=2, keepdims=True) / 128 + 1e-6), rle
        assert f.info(data).size == (41, 19) and f.mime_of(data) == f.HDR_MIME
    data = f.write_pfm(rgb)
    assert np.array_equal(f.read(data)[..., :3], rgb), "PFM is exact (and bottom row first on disk)"
    code = np.random.default_rng(3).integers(0, 1024, (19, 41, 3))
    for big in (True, False):
        data = f.write_dpx(code, transfer=1, big_endian=big)
        found = f.info(data)
        assert (found.size, found.channels, found.transfer, found.bits) == ((41, 19), "RGB", "log", 10)
        assert np.allclose(f.read(data)[..., :3], f.cineon_to_linear(code), atol=1e-6)
    assert np.allclose(f.read(f.write_dpx(code, transfer=2))[..., :3], code / 1023.0, atol=1e-6), "linear DPX"
    assert np.allclose(f.read(f.write_cineon(code))[..., :3], f.cineon_to_linear(code), atol=1e-6)
    white, black = f.cineon_to_linear([685, 95])
    assert abs(white - 1.0) < 1e-5 and abs(black) < 1e-5, "685 is white, 95 black"
    for data, mime in ((f.write_hdr(rgb), "image/vnd.radiance"), (f.write_pfm(rgb), "image/x-portable-floatmap"),
                       (f.write_dpx(code), "image/x-dpx"), (f.write_cineon(code), "image/x-cineon")):
        assert image_size(data) == (41, 19), mime
        assert sniff_mime(data) == mime


def test_damaged_files():
    if not HAVE_NUMPY:
        skip("needs numpy")
    from pixelref.builtins.exr import formats as f

    rgb = _ramp()
    for data in (f.write_hdr(rgb), f.write_pfm(rgb), f.write_dpx(rgb.astype(int) * 100), f.write_cineon(rgb.astype(int))):
        for cut in (5, 30, len(data) // 2):
            f.info(data[:cut])  # never raises
            try:
                f.read(data[:cut])
            except ValueError:
                pass
    assert f.info(b"not an image") is None
    try:
        f.read(b"not an image")
        raise AssertionError("not an image must not read")
    except ValueError:
        pass
