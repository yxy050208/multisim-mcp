"""Validate a fresh schematic export with the native Windows image decoder."""
from __future__ import annotations

import ctypes
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Callable


def _decode(path: Path) -> None:
    # Multisim runs on Windows. GDI+ is available to both 32- and 64-bit
    # interpreters without adding a binary dependency to the worker.
    from ctypes import byref, c_uint, c_void_p, wintypes

    class Startup(ctypes.Structure):
        _fields_ = [("version", c_uint), ("callback", c_void_p),
                    ("no_thread", wintypes.BOOL), ("no_codecs", wintypes.BOOL)]

    gdip = ctypes.WinDLL("gdiplus")
    token, image, bitmap = c_void_p(), c_void_p(), c_void_p()
    if gdip.GdiplusStartup(byref(token), byref(Startup(1, None, False, True)), None):
        raise RuntimeError("Windows image decoder unavailable")
    try:
        width, height = c_uint(), c_uint()
        if (gdip.GdipLoadImageFromFile(ctypes.c_wchar_p(str(path)), byref(image))
                or gdip.GdipGetImageWidth(image, byref(width))
                or gdip.GdipGetImageHeight(image, byref(height))
                or not width.value or not height.value
                # Force pixel decoding, not just header parsing.
                or gdip.GdipCreateHBITMAPFromBitmap(image, byref(bitmap), 0)):
            raise RuntimeError("Cannot decode exported schematic image")
    finally:
        if bitmap:
            ctypes.WinDLL("gdi32").DeleteObject(bitmap)
        if image:
            gdip.GdipDisposeImage(image)
        gdip.GdiplusShutdown(token)


def export_image(export: Callable[[int, str], object], target: Path, fmt: int) -> str:
    formats = {0: (".png", b"\x89PNG\r\n\x1a\n"), 1: (".jpg", b"\xff\xd8"), 2: (".bmp", b"BM")}
    if fmt not in formats:
        raise ValueError("image_format must be 0 (PNG), 1 (JPEG) or 2 (BMP)")
    extension, magic = formats[fmt]
    with TemporaryDirectory(dir=target.parent, prefix=".ms-img-") as folder:
        staged = Path(folder) / ("image" + extension)
        export(fmt, str(staged))
        if not staged.is_file() or staged.is_symlink():
            raise RuntimeError("Multisim did not produce a new schematic image")
        with staged.open("rb") as source:
            if source.read(len(magic)) != magic:
                raise RuntimeError("Multisim returned the wrong image format")
            if fmt in (0, 1):
                end = b"IEND\xaeB\x60\x82" if fmt == 0 else b"\xff\xd9"
                if staged.stat().st_size < len(magic) + len(end):
                    raise RuntimeError("Truncated schematic image")
                source.seek(-len(end), 2)
                if source.read() != end:
                    raise RuntimeError("Truncated schematic image")
        _decode(staged)
        staged.replace(target)
    return str(target)
