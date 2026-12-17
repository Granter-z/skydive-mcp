"""Cross-platform backend selector and high-speed screenshot + Set-of-Mark utilities."""

from __future__ import annotations

import io
import sys
import threading
from typing import TYPE_CHECKING

from .base import (
    DesktopBackend,
    MonitorInfo,
    UIElementInfo,
    WindowInfo,
    in_rect,
    is_skydive_window,
    normalize_key_combo,
)
from .ocr import ocr_screen_region

if TYPE_CHECKING:
    from PIL import Image

_BACKEND: DesktopBackend | None = None
_MSS_LOCAL = threading.local()


def _get_mss():
    """Return a thread-local persistent mss instance to avoid GDI DC create/destroy overhead (~2-3x faster)."""
    sct = getattr(_MSS_LOCAL, "sct", None)
    if sct is None:
        import mss

        cls = getattr(mss, "MSS", mss.mss)
        sct = cls()
        _MSS_LOCAL.sct = sct
    return sct


def grab_region_pil(gx: int, gy: int, gw: int, gh: int) -> "Image.Image":
    """Ultra-fast region capture returning a Pillow RGB Image (~10-20ms on Windows)."""
    from PIL import Image

    try:
        sct = _get_mss()
        raw = sct.grab({"left": gx, "top": gy, "width": gw, "height": gh})
        return Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
    except Exception:
        # Reset potentially stale mss handle (e.g. display topology changed) and fall back to ImageGrab
        try:
            sct = getattr(_MSS_LOCAL, "sct", None)
            if sct is not None:
                sct.close()
        except Exception:
            pass
        _MSS_LOCAL.sct = None
        from PIL import ImageGrab

        return ImageGrab.grab(bbox=(gx, gy, gx + gw, gy + gh), all_screens=True).convert("RGB")


def region_visual_signature(gx: int, gy: int, gw: int, gh: int) -> bytes:
    """Compute a tiny 32x18 grayscale visual fingerprint (~10ms) for instant screen-change/stability detection."""
    img = grab_region_pil(gx, gy, gw, gh)
    tiny = img.resize((32, 18)).convert("L")
    return tiny.tobytes()


def signature_diff_ratio(sig_a: bytes, sig_b: bytes) -> float:
    """Mean normalized pixel difference [0.0 .. 1.0] between two visual signatures."""
    if not sig_a or len(sig_a) != len(sig_b):
        return 1.0
    total = 0
    for a, b in zip(sig_a, sig_b):
        d = a - b
        total += -d if d < 0 else d
    return total / (len(sig_a) * 255.0)


def capture_region_jpeg_mss(
    gx: int,
    gy: int,
    gw: int,
    gh: int,
    max_width: int = 1024,
    quality: int = 72,
    *,
    cursor_pos: tuple[int, int] | None = None,
    annotations: list[UIElementInfo] | None = None,
) -> tuple[bytes, tuple[int, int]]:
    """High-speed cross-platform region screenshot with optional cursor crosshair & Set-of-Mark tags."""
    from PIL import Image, ImageDraw

    img = grab_region_pil(gx, gy, gw, gh)
    w, h = img.size
    scale = 1.0
    if w > max_width:
        scale = max_width / float(w)
        w2 = max_width
        h2 = max(1, int(round(h * scale)))
        img = img.resize((w2, h2), Image.Resampling.BILINEAR)
    else:
        w2, h2 = w, h

    draw = ImageDraw.Draw(img) if (cursor_pos is not None or annotations) else None

    # Set-of-Mark (SoM) numbered bounding boxes so Agents identify & click controls in 1 single turn
    if annotations and draw is not None:
        for elem in annotations:
            ex, ey, ew, eh = elem.rect
            x0 = int(round((ex - gx) * scale))
            y0 = int(round((ey - gy) * scale))
            x1 = int(round((ex + ew - gx) * scale))
            y1 = int(round((ey + eh - gy) * scale))
            if x1 < 0 or y1 < 0 or x0 >= w2 or y0 >= h2:
                continue
            x0c, y0c = max(0, x0), max(0, y0)
            x1c, y1c = min(w2 - 1, x1), min(h2 - 1, y1)
            if x1c - x0c < 4 or y1c - y0c < 4:
                continue
            draw.rectangle((x0c, y0c, x1c, y1c), outline=(255, 64, 32), width=1)
            label = elem.ref
            tw = len(label) * 6 + 6
            th = 13
            lx = x0c
            ly = max(0, y0c - th) if y0c >= th else y0c
            draw.rectangle((lx, ly, min(w2 - 1, lx + tw), min(h2 - 1, ly + th)), fill=(220, 38, 38))
            draw.text((lx + 3, ly + 1), label, fill=(255, 255, 255))

    if cursor_pos is not None and draw is not None:
        cx_rel = cursor_pos[0] - gx
        cy_rel = cursor_pos[1] - gy
        if 0 <= cx_rel < gw and 0 <= cy_rel < gh:
            px = int(round(cx_rel * scale))
            py = int(round(cy_rel * scale))
            r = 9
            draw.ellipse((px - r, py - r, px + r, py + r), outline=(255, 40, 40), width=2)
            draw.line((px - r - 4, py, px + r + 4, py), fill=(255, 40, 40), width=2)
            draw.line((px, py - r - 4, px, py + r + 4), fill=(255, 40, 40), width=2)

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
    "UIElementInfo",
    "WindowInfo",
    "capture_region_jpeg_mss",
    "get_backend",
    "grab_region_pil",
    "in_rect",
    "is_skydive_window",
    "normalize_key_combo",
    "ocr_screen_region",
    "region_visual_signature",
    "signature_diff_ratio",
]
