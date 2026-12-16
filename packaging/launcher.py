"""Entry point of the standalone executables (pixelRef.exe and pixelref-cli.exe)."""

import multiprocessing
import sys

from pixelref.__main__ import main


def load_video_libraries() -> None:
    """Linux: Qt's video library can't load without libva. Most desktops have it, and theirs fits their
    graphics driver, so it comes first; the copy in _internal/fallback/ is for systems with none. Once
    loaded, a library is found by its name by whatever needs it later."""
    import ctypes
    from pathlib import Path

    for name in ("libva.so.2", "libva-drm.so.2"):
        for candidate in (name, str(Path(sys._MEIPASS) / "fallback" / name)):
            try:
                ctypes.CDLL(candidate, mode=ctypes.RTLD_GLOBAL)
                break
            except OSError:
                continue


if __name__ == "__main__":
    multiprocessing.freeze_support()
    if sys.platform == "linux" and getattr(sys, "frozen", False):
        load_video_libraries()
    main()
