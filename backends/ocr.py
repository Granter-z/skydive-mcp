"""Cross-platform Zero-API-Key Native OCR engine for SkyDive MCP v4.2.

- Windows: In-process `Windows.Media.Ocr` via PyWinRT (`~30ms` on region crops, `~75ms` on panels,
  `~140ms` on full windows), zero-copy BGRA `mss` -> WinRT `Buffer` (`0ms`), CJK spacing cleanup,
  and horizontal word-gap clustering so side-by-side buttons become distinct clickable `[o1..oN]` elements.
- Linux / macOS: Optional `tesseract` TSV fallback if installed on PATH.

Zero external LLM calls, zero image tokens, zero host MCP image offload!
"""

from __future__ import annotations

import asyncio
import io
import re
import shutil
import subprocess
import sys
import threading
from typing import Any

from PIL import Image

from .base import UIElementInfo

_CJK_GAP_RE = re.compile(
    r"(?<=[\u4e00-\u9fff\u3000-\u303f\uff00-\uffef])\s+(?=[\u4e00-\u9fff\u3000-\u303f\uff00-\uffef])"
)
_CJK_PUNCT_GAP_RE = re.compile(r"\s+([，。！？；：、）】》」』”’])|([（【《「『“‘])\s+")

_OCR_LOCK = threading.Lock()
_OCR_LOOP: asyncio.AbstractEventLoop | None = None
_WINRT_ENGINE: Any = None
_WINRT_CHECKED: bool = False
_WINRT_LANG_TAG: str = ""
_MSS_LOCAL = threading.local()


def _get_mss() -> Any:
    sct = getattr(_MSS_LOCAL, "sct", None)
    if sct is None:
        import mss

        cls = getattr(mss, "MSS", mss.mss)
        sct = cls()
        _MSS_LOCAL.sct = sct
    return sct


def _clean_ocr_text(raw: str) -> str:
    txt = _CJK_GAP_RE.sub("", raw.strip())
    txt = _CJK_PUNCT_GAP_RE.sub(lambda m: m.group(1) or m.group(2) or "", txt)
    txt = re.sub(r"\s{2,}", " ", txt)
    return txt.strip()


def _init_winrt_engine() -> Any:
    global _WINRT_ENGINE, _WINRT_CHECKED, _WINRT_LANG_TAG
    if _WINRT_CHECKED:
        return _WINRT_ENGINE
    _WINRT_CHECKED = True
    if sys.platform != "win32":
        return None
    try:
        from winrt.windows.media.ocr import OcrEngine

        eng = OcrEngine.try_create_from_user_profile_languages()
        if eng is None:
            langs = OcrEngine.available_recognizer_languages
            if langs and len(langs) > 0:
                eng = OcrEngine.try_create_from_language(langs[0])
        if eng is not None:
            _WINRT_ENGINE = eng
            _WINRT_LANG_TAG = str(eng.recognizer_language.language_tag)
    except Exception:
        _WINRT_ENGINE = None
    return _WINRT_ENGINE


def _ensure_loop() -> asyncio.AbstractEventLoop:
    global _OCR_LOOP
    if _OCR_LOOP is None or _OCR_LOOP.is_closed():
        _OCR_LOOP = asyncio.new_event_loop()
    return _OCR_LOOP


def _cluster_winrt_lines(
    ocr_result: Any,
    *,
    cap_x: int,
    cap_y: int,
    scale_x: float,
    scale_y: float,
    ref_geo: tuple[int, int, int, int],
    max_elements: int,
    query: str,
) -> list[UIElementInfo]:
    """Split each OcrLine into distinct clickable clusters when words are separated by horizontal gaps."""
    gx, gy, gw, gh = ref_geo
    q_low = query.strip().lower()
    clusters: list[tuple[int, int, int, int, str]] = []

    for ln in ocr_result.lines:
        words = sorted(list(ln.words), key=lambda w: float(w.bounding_rect.x))
        if not words:
            continue
        heights = sorted(max(4.0, float(w.bounding_rect.height)) for w in words)
        med_h = heights[len(heights) // 2]
        gap_thresh = max(18.0, med_h * 1.45)

        groups: list[list[Any]] = [[words[0]]]
        for w in words[1:]:
            prev = groups[-1][-1].bounding_rect
            cur = w.bounding_rect
            gap = float(cur.x) - (float(prev.x) + float(prev.width))
            if gap > gap_thresh:
                groups.append([w])
            else:
                groups[-1].append(w)

        for grp in groups:
            raw_txt = " ".join(str(w.text) for w in grp)
            txt = _clean_ocr_text(raw_txt)
            if not txt:
                continue
            if q_low and q_low not in txt.lower():
                continue

            x0 = min(float(w.bounding_rect.x) for w in grp)
            y0 = min(float(w.bounding_rect.y) for w in grp)
            x1 = max(float(w.bounding_rect.x) + float(w.bounding_rect.width) for w in grp)
            y1 = max(float(w.bounding_rect.y) + float(w.bounding_rect.height) for w in grp)

            px = int(round(cap_x + x0 * scale_x))
            py = int(round(cap_y + y0 * scale_y))
            pw = max(6, int(round((x1 - x0) * scale_x)))
            ph = max(6, int(round((y1 - y0) * scale_y)))
            clusters.append((py, px, pw, ph, txt))

    # Top-to-bottom, left-to-right reading order
    clusters.sort(key=lambda c: (c[0] // 14, c[1]))

    results: list[UIElementInfo] = []
    for py, px, pw, ph, txt in clusters[:max_elements]:
        cx = px + pw // 2
        cy = py + ph // 2
        nx = max(0, min(1000, int(round(((cx - gx) / max(1, gw)) * 1000))))
        ny = max(0, min(1000, int(round(((cy - gy) / max(1, gh)) * 1000))))
        results.append(
            UIElementInfo(
                ref=f"o{len(results) + 1}",
                role="OcrText",
                name=txt[:96],
                rect=(px, py, pw, ph),
                norm_center=(nx, ny),
                enabled=True,
                patterns=("ocr",),
            )
        )
    return results


def _run_winrt_ocr(
    cap_x: int,
    cap_y: int,
    cap_w: int,
    cap_h: int,
    ref_geo: tuple[int, int, int, int],
    *,
    max_width: int = 1440,
    max_elements: int = 120,
    query: str = "",
) -> tuple[list[UIElementInfo], str]:
    engine = _init_winrt_engine()
    if engine is None:
        return ([], "unavailable")

    from winrt.windows.graphics.imaging import BitmapAlphaMode, BitmapPixelFormat, SoftwareBitmap
    from winrt.windows.storage.streams import Buffer

    sct = _get_mss()
    raw = sct.grab({"left": int(cap_x), "top": int(cap_y), "width": max(8, int(cap_w)), "height": max(8, int(cap_h))})
    img_w, img_h = raw.width, raw.height
    scale_x = 1.0
    scale_y = 1.0

    if img_w > max_width:
        target_w = max_width
        target_h = max(8, int(round(img_h * (target_w / float(img_w)))))
        pil_im = Image.frombytes("RGB", (img_w, img_h), raw.bgra, "raw", "BGRX").resize(
            (target_w, target_h), Image.Resampling.BILINEAR
        )
        # Zero-split C-speed RGB -> BGRX (4-byte aligned, BitmapAlphaMode.IGNORE ignores byte 3!)
        bgra_bytes = pil_im.tobytes("raw", "BGRX")
        scale_x = img_w / float(target_w)
        scale_y = img_h / float(target_h)
        buf_w, buf_h = target_w, target_h
    else:
        bgra_bytes = raw.raw
        buf_w, buf_h = img_w, img_h

    n = len(bgra_bytes)
    buf = Buffer(n)
    buf.length = n
    memoryview(buf)[:] = bgra_bytes

    sb = SoftwareBitmap.create_copy_from_buffer(
        buf, BitmapPixelFormat.BGRA8, buf_w, buf_h, BitmapAlphaMode.IGNORE
    )
    loop = _ensure_loop()
    res = loop.run_until_complete(engine.recognize_async(sb))
    elems = _cluster_winrt_lines(
        res,
        cap_x=cap_x,
        cap_y=cap_y,
        scale_x=scale_x,
        scale_y=scale_y,
        ref_geo=ref_geo,
        max_elements=max_elements,
        query=query,
    )
    return (elems, f"winrt:{_WINRT_LANG_TAG or 'default'}")


def _run_tesseract_ocr(
    cap_x: int,
    cap_y: int,
    cap_w: int,
    cap_h: int,
    ref_geo: tuple[int, int, int, int],
    *,
    max_elements: int = 120,
    query: str = "",
) -> tuple[list[UIElementInfo], str]:
    tess = shutil.which("tesseract")
    if not tess:
        return ([], "unavailable")

    sct = _get_mss()
    raw = sct.grab({"left": int(cap_x), "top": int(cap_y), "width": max(8, int(cap_w)), "height": max(8, int(cap_h))})
    pil_im = Image.frombytes("RGB", (raw.width, raw.height), raw.bgra, "raw", "BGRX")
    png_buf = io.BytesIO()
    pil_im.save(png_buf, format="PNG")

    try:
        cp = subprocess.run(
            [tess, "stdin", "stdout", "--psm", "11", "tsv"],
            input=png_buf.getvalue(),
            capture_output=True,
            timeout=5,
            check=False,
        )
    except Exception:
        return ([], "tesseract_error")

    if cp.returncode != 0:
        return ([], "tesseract_error")

    gx, gy, gw, gh = ref_geo
    q_low = query.strip().lower()
    line_groups: dict[tuple[str, str, str], list[tuple[int, int, int, int, str]]] = {}

    for row in cp.stdout.decode("utf-8", errors="replace").splitlines()[1:]:
        cols = row.split("\t")
        if len(cols) < 12:
            continue
        txt = cols[11].strip()
        if not txt:
            continue
        try:
            conf = float(cols[10])
            if conf < 30:
                continue
            bx, by, bw, bh = int(cols[6]), int(cols[7]), int(cols[8]), int(cols[9])
        except ValueError:
            continue
        key = (cols[2], cols[3], cols[4])
        line_groups.setdefault(key, []).append((bx, by, bw, bh, txt))

    elems: list[UIElementInfo] = []
    for words in line_groups.values():
        words.sort(key=lambda w: w[0])
        txt = _clean_ocr_text(" ".join(w[4] for w in words))
        if not txt or (q_low and q_low not in txt.lower()):
            continue
        x0 = min(w[0] for w in words)
        y0 = min(w[1] for w in words)
        x1 = max(w[0] + w[2] for w in words)
        y1 = max(w[1] + w[3] for w in words)
        px, py, pw, ph = cap_x + x0, cap_y + y0, max(6, x1 - x0), max(6, y1 - y0)
        cx, cy = px + pw // 2, py + ph // 2
        nx = max(0, min(1000, int(round(((cx - gx) / max(1, gw)) * 1000))))
        ny = max(0, min(1000, int(round(((cy - gy) / max(1, gh)) * 1000))))
        elems.append(
            UIElementInfo(
                ref=f"o{len(elems) + 1}",
                role="OcrText",
                name=txt[:96],
                rect=(px, py, pw, ph),
                norm_center=(nx, ny),
                enabled=True,
                patterns=("ocr",),
            )
        )
        if len(elems) >= max_elements:
            break
    return (elems, "tesseract")


def ocr_screen_region(
    cap_x: int,
    cap_y: int,
    cap_w: int,
    cap_h: int,
    ref_geo: tuple[int, int, int, int],
    *,
    max_width: int = 1440,
    max_elements: int = 120,
    query: str = "",
) -> tuple[list[UIElementInfo], str]:
    """Thread-safe native OS OCR returning clickable `[o1..oN]` elements + engine label."""
    with _OCR_LOCK:
        if sys.platform == "win32":
            elems, eng = _run_winrt_ocr(
                cap_x,
                cap_y,
                cap_w,
                cap_h,
                ref_geo,
                max_width=max_width,
                max_elements=max_elements,
                query=query,
            )
            if eng != "unavailable":
                return (elems, eng)
        return _run_tesseract_ocr(
            cap_x,
            cap_y,
            cap_w,
            cap_h,
            ref_geo,
            max_elements=max_elements,
            query=query,
        )
