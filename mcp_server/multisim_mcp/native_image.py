"""Validate a fresh schematic export with the native Windows image decoder."""
from __future__ import annotations

import ctypes
import time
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


def _complete(staged: Path, magic: bytes, fmt: int) -> bool:
    if staged.is_symlink():
        raise RuntimeError("Unexpected link in image staging directory")
    if not staged.is_file() or staged.stat().st_size < len(magic):
        return False
    with staged.open("rb") as source:
        if source.read(len(magic)) != magic:
            raise RuntimeError("Multisim returned the wrong image format")
        if fmt == 2:
            size = int.from_bytes(source.read(4), "little")
            return size >= 14 and size == staged.stat().st_size
        end = b"IEND\xaeB\x60\x82" if fmt == 0 else b"\xff\xd9"
        if staged.stat().st_size < len(magic) + len(end):
            return False
        source.seek(-len(end), 2)
        return source.read() == end


def export_image(export: Callable[[int, str], object], target: Path, fmt: int, *,
                 check_binding: Callable[[], None] | None = None) -> str:
    formats = {0: (".png", b"\x89PNG\r\n\x1a\n"), 1: (".jpg", b"\xff\xd8"), 2: (".bmp", b"BM")}
    if fmt not in formats:
        raise ValueError("image_format must be 0 (PNG), 1 (JPEG) or 2 (BMP)")
    extension, magic = formats[fmt]
    with TemporaryDirectory(dir=target.parent, prefix=".ms-img-") as folder:
        staged = Path(folder) / ("image" + extension)
        export(fmt, str(staged))
        # The COM export can return before its file writer flushes. Inspect
        # only this private file. Do not redispatch a successful COM call.
        for delay in (0.025, 0.075, 0.0):
            try:
                if _complete(staged, magic, fmt):
                    break
            except PermissionError as exc:
                if getattr(exc, "winerror", None) != 32:  # sharing violation
                    raise
            if delay:
                time.sleep(delay)
        else:
            raise RuntimeError("Multisim did not produce a complete new schematic image")
        _decode(staged)
        if check_binding:
            check_binding()
        staged.replace(target)
    return str(target)
