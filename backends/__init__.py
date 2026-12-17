"""Cross-platform backend selector and shared screenshot utilities."""

from __future__ import annotations

import io
import sys
from typing import TYPE_CHECKING

from .base import DesktopBackend, MonitorInfo, WindowInfo, in_rect, is_skydive_window

if TYPE_CHECKING:
    pass

_BACKEND: DesktopBackend | None = None


def capture_region_jpeg_mss(
    gx: int,
    gy: int,
    gw: int,
    gh: int,
    max_width: int = 1280,
    quality: int = 75,
) -> tuple[bytes, tuple[int, int]]:
    """Fast cross-platform region screenshot using mss + Pillow (with ImageGrab fallback)."""
    from PIL import Image

    img: Image.Image | None = None
    try:
        import mss

        with mss.mss() as sct:
            raw = sct.grab({"left": gx, "top": gy, "width": gw, "height": gh})
            img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
    except Exception:
        from PIL import ImageGrab

        img = ImageGrab.grab(bbox=(gx, gy, gx + gw, gy + gh), all_screens=True).convert("RGB")

    w, h = img.size
    if w > max_width:
        scale = max_width / float(w)
        w2 = max_width
        h2 = max(1, int(round(h * scale)))
        img = img.resize((w2, h2), Image.Resampling.BILINEAR)
    else:
        w2, h2 = w, h

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality, optimize=False)
    return buf.getvalue(), (w2, h2)


def get_backend() -> DesktopBackend:
    """Return the singleton DesktopBackend for the current operating system."""
    global _BACKEND
    if _BACKEND is not None:
        return _BACKEND

    if sys.platform == "win32":
        from .windows import WindowsBackend

        _BACKEND = WindowsBackend()
    elif sys.platform == "darwin":
        from .macos import MacOSBackend

        _BACKEND = MacOSBackend()
    else:
        from .linux import LinuxBackend

        _BACKEND = LinuxBackend()
    return _BACKEND


__all__ = [
    "DesktopBackend",
    "MonitorInfo",
    "WindowInfo",
    "capture_region_jpeg_mss",
    "get_backend",
    "in_rect",
    "is_skydive_window",
]
