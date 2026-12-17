"""Windows 32-bit Per-Pixel Alpha HUD Engine (UpdateLayeredWindow + Pillow AA/Glow + WDA_EXCLUDEFROMCAPTURE).

Provides three independent, click-through, non-activating, capture-excluded visual layers:
1. Execution Indicator (`indicator`):
   - Animated neon rainbow glow border around the active monitor edge (Apple Intelligence / Skydive style)
   - Top-center frosted-glass SkyDive pill badge with vector emblem + live status text
2. Screen Brush Canvas (`draw`):
   - Persistent multi-stroke artistic & explanatory drawing layer: smooth spline `path`/`curve`, `star`,
     `heart`, `sparkle`, `callout` speech bubble, `spotlight` cutout, `circle`, `rect`, `rounded_rect`,
     `arrow`, `line`, `check`, `cross`, `label`/`toast`, with optional neon `glow` + `append`/`undo`/`clear`
3. Cinema Live Subtitles (`subtitle`):
   - Frosted-glass bottom/top/center subtitle bar with bold Microsoft YaHei CJK+English word wrapping,
     speaker badge, optional secondary line (`subtext`), and auto-TTL

All windows use WS_EX_TOPMOST | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
and SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE): visible on physical monitors, 100% invisible to AI captures!
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import math
import threading
import time
from pathlib import Path
from typing import Any

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

# ---- Win32 constants ----

WS_POPUP = 0x80000000
WS_EX_TOPMOST = 0x00000008
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000

SW_SHOWNOACTIVATE = 4
SW_HIDE = 0
ULW_ALPHA = 0x00000002
AC_SRC_OVER = 0x00
AC_SRC_ALPHA = 0x01
DIB_RGB_COLORS = 0
WDA_EXCLUDEFROMCAPTURE = 0x00000011

MONITORINFOF_PRIMARY = 0x00000001

WM_DESTROY = 0x0002
WM_TIMER = 0x0113
WM_APP_SYNC = 0x8002

TIMER_BORDER_ANIM = 101
TIMER_IND_HIDE = 102
TIMER_SUB_HIDE = 103
TIMER_DRAW_HIDE = 104

_FONT_CACHE: dict[tuple[bool, int], ImageFont.FreeTypeFont | ImageFont.ImageFont] = {}

_NAMED_COLORS: dict[str, tuple[int, int, int]] = {
    "red": (255, 69, 88),
    "coral": (255, 107, 107),
    "orange": (255, 159, 67),
    "amber": (251, 191, 36),
    "yellow": (255, 220, 64),
    "green": (52, 211, 153),
    "mint": (45, 212, 191),
    "cyan": (0, 229, 255),
    "blue": (59, 130, 246),
    "indigo": (129, 140, 248),
    "purple": (168, 85, 247),
    "violet": (139, 92, 246),
    "pink": (236, 72, 153),
    "magenta": (244, 63, 168),
    "white": (255, 255, 255),
    "black": (15, 20, 30),
    "gold": (255, 205, 56),
}


def _parse_rgba(color: Any, alpha: int = 255) -> tuple[int, int, int, int]:
    a = max(0, min(255, int(alpha)))
    if isinstance(color, (list, tuple)) and len(color) >= 3:
        r, g, b = int(color[0]), int(color[1]), int(color[2])
        if len(color) >= 4:
            a = max(0, min(255, int(color[3])))
        return (max(0, min(255, r)), max(0, min(255, g)), max(0, min(255, b)), a)
    c = str(color or "cyan").strip().lower()
    if c in _NAMED_COLORS:
        r, g, b = _NAMED_COLORS[c]
        return (r, g, b, a)
    if c.startswith("#"):
        hx = c[1:]
        if len(hx) == 3:
            hx = "".join(ch * 2 for ch in hx)
        if len(hx) in (6, 8):
            try:
                r = int(hx[0:2], 16)
                g = int(hx[2:4], 16)
                b = int(hx[4:6], 16)
                if len(hx) == 8:
                    a = int(hx[6:8], 16)
                return (r, g, b, a)
            except ValueError:
                pass
    return (0, 229, 255, a)


def _get_font(size: int, *, bold: bool = True) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    key = (bold, max(10, int(size)))
    cached = _FONT_CACHE.get(key)
    if cached is not None:
        return cached
    candidates = (
        [r"C:\Windows\Fonts\msyhbd.ttc", r"C:\Windows\Fonts\Dengb.ttf", r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\segoeui.ttf"]
        if bold
        else [r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\Deng.ttf", r"C:\Windows\Fonts\segoeui.ttf"]
    )
    for fp in candidates:
        if Path(fp).exists():
            try:
                f = ImageFont.truetype(fp, key[1])
                _FONT_CACHE[key] = f
                return f
            except Exception:
                continue
    f = ImageFont.load_default()
    _FONT_CACHE[key] = f
    return f


def _pil_to_premul_bgra(img: Image.Image) -> bytes:
    """Convert PIL RGBA image to C-speed premultiplied BGRA bytes for Win32 UpdateLayeredWindow."""
    pm = img.convert("RGBa")
    r, g, b, a = pm.split()
    return Image.merge("RGBA", (b, g, r, a)).tobytes()


_NO_LINE_START = set("、，。！？；：）】》」』”’,.!?;:)]}")


def _wrap_text(draw: ImageDraw.ImageDraw, text: str, font: Any, max_width: int) -> list[str]:
    """CJK + English character-aware text wrapper with kin-soku punctuation protection."""
    out: list[str] = []
    for raw_para in text.replace("\r\n", "\n").split("\n"):
        if not raw_para:
            out.append("")
            continue
        cur = ""
        for ch in raw_para:
            cand = cur + ch
            bbox = draw.textbbox((0, 0), cand, font=font)
            if (bbox[2] - bbox[0]) <= max_width or not cur:
                cur = cand
            elif ch in _NO_LINE_START:
                # Keep trailing punctuation on the current line instead of starting the next line with it
                out.append(cur + ch)
                cur = ""
            else:
                out.append(cur)
                cur = ch
        if cur:
            out.append(cur)
    return out or [""]


def _catmull_rom_points(pts: list[tuple[float, float]], samples_per_seg: int = 8) -> list[tuple[float, float]]:
    """Interpolate smooth curve points through control points using centripetal Catmull-Rom splines."""
    if len(pts) < 3:
        return pts
    ext = [pts[0], *pts, pts[-1]]
    out: list[tuple[float, float]] = []
    for i in range(1, len(ext) - 2):
        p0, p1, p2, p3 = ext[i - 1], ext[i], ext[i + 1], ext[i + 2]
        for s in range(samples_per_seg):
            t = s / float(samples_per_seg)
            t2 = t * t
            t3 = t2 * t
            x = 0.5 * (
                (2.0 * p1[0])
                + (-p0[0] + p2[0]) * t
                + (2.0 * p0[0] - 5.0 * p1[0] + 4.0 * p2[0] - p3[0]) * t2
                + (-p0[0] + 3.0 * p1[0] - 3.0 * p2[0] + p3[0]) * t3
            )
            y = 0.5 * (
                (2.0 * p1[1])
                + (-p0[1] + p2[1]) * t
                + (2.0 * p0[1] - 5.0 * p1[1] + 4.0 * p2[1] - p3[1]) * t2
                + (-p0[1] + 3.0 * p1[1] - 3.0 * p2[1] + p3[1]) * t3
            )
            out.append((x, y))
    out.append(pts[-1])
    return out


# ---- High-Beauty Pillow Renderers ----


BORDER_STRIP_PX = 24
BORDER_ANIM_FRAMES = 24
BORDER_ANIM_INTERVAL_MS = 220


def _render_glow_border_half(sw: int, sh: int, phase: float = 0.0) -> Image.Image:
    """Render a slim, calm Skydive/Apple-Intelligence ambient aura along the screen edge at 1/2 res."""
    small = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
    draw = ImageDraw.Draw(small)

    # Multi-stop Skydive neon spectrum
    stops = [
        (0, 229, 255),   # Cyan
        (59, 130, 246),  # Electric Blue
        (168, 85, 247),  # Violet
        (236, 72, 153),  # Magenta
        (255, 115, 92),  # Warm Coral
        (0, 229, 255),   # Wrap to Cyan
    ]

    def sample_color(t: float) -> tuple[int, int, int]:
        u = ((t + phase) % 1.0) * (len(stops) - 1)
        idx = int(u)
        frac = u - idx
        c0 = stops[idx]
        c1 = stops[min(idx + 1, len(stops) - 1)]
        return (
            int(c0[0] + (c1[0] - c0[0]) * frac),
            int(c0[1] + (c1[1] - c0[1]) * frac),
            int(c0[2] + (c1[2] - c0[2]) * frac),
        )

    # Whisper-thin 2px full-res outer edge (1px at half-res) + smooth segmented gradient
    segs_x = 48
    segs_y = 28
    perim = 2 * (sw + sh)
    rim_a = 205

    # Top edge (y = 0)
    for i in range(segs_x):
        x0 = int(i * sw / segs_x)
        x1 = int((i + 1) * sw / segs_x)
        draw.line((x0, 0, x1, 0), fill=(*sample_color(x0 / perim), rim_a), width=2)
    # Right edge (x = sw - 1)
    for i in range(segs_y):
        y0 = int(i * sh / segs_y)
        y1 = int((i + 1) * sh / segs_y)
        draw.line((sw - 1, y0, sw - 1, y1), fill=(*sample_color((sw + y0) / perim), rim_a), width=2)
    # Bottom edge (y = sh - 1)
    for i in range(segs_x):
        x0 = int(i * sw / segs_x)
        x1 = int((i + 1) * sw / segs_x)
        draw.line((x0, sh - 1, x1, sh - 1), fill=(*sample_color((sw + sh + (sw - x0)) / perim), rim_a), width=2)
    # Left edge (x = 0)
    for i in range(segs_y):
        y0 = int(i * sh / segs_y)
        y1 = int((i + 1) * sh / segs_y)
        draw.line((0, y0, 0, y1), fill=(*sample_color((2 * sw + sh + (sh - y0)) / perim), rim_a), width=2)

    # Subtle inward bloom (~14-18px total visible width at full res; smoothly fades to 0 before 24px)
    glow = small.filter(ImageFilter.GaussianBlur(radius=2.6))
    # Soften bloom alpha slightly so the aura feels refined and non-intrusive
    r_ch, g_ch, b_ch, a_ch = glow.split()
    a_ch = a_ch.point(lambda v: int(v * 0.78))
    glow = Image.merge("RGBA", (r_ch, g_ch, b_ch, a_ch))
    return Image.alpha_composite(glow, small)


def render_glow_border_frame(width: int, height: int, phase: float = 0.0) -> Image.Image:
    """Render full-screen slim glow border image (used for visual previews)."""
    sw = max(320, width // 2)
    sh = max(180, height // 2)
    return _render_glow_border_half(sw, sh, phase).resize((width, height), Image.Resampling.BILINEAR)


def render_glow_border_strips(
    width: int, height: int, phase: float = 0.0, strip_px: int = BORDER_STRIP_PX
) -> list[tuple[int, int, int, int, bytes]]:
    """Render 4 non-overlapping slim edge strips (Top, Bottom, Left, Right) as premultiplied BGRA.

    Uses ~19x less RAM and blits in <1ms so 24 silky-smooth frames flow gently without any strobe effect.
    Returns list of (rel_x, rel_y, w, h, bgra_bytes).
    """
    sw = max(320, width // 2)
    sh = max(180, height // 2)
    th = max(6, strip_px // 2)
    half = _render_glow_border_half(sw, sh, phase)

    inner_h = max(1, height - 2 * strip_px)
    top_img = half.crop((0, 0, sw, th)).resize((width, strip_px), Image.Resampling.BILINEAR)
    bot_img = half.crop((0, sh - th, sw, sh)).resize((width, strip_px), Image.Resampling.BILINEAR)
    left_img = half.crop((0, th, th, sh - th)).resize((strip_px, inner_h), Image.Resampling.BILINEAR)
    right_img = half.crop((sw - th, th, sw, sh - th)).resize((strip_px, inner_h), Image.Resampling.BILINEAR)

    return [
        (0, 0, width, strip_px, _pil_to_premul_bgra(top_img)),
        (0, height - strip_px, width, strip_px, _pil_to_premul_bgra(bot_img)),
        (0, strip_px, strip_px, inner_h, _pil_to_premul_bgra(left_img)),
        (width - strip_px, strip_px, strip_px, inner_h, _pil_to_premul_bgra(right_img)),
    ]


def render_skydive_badge(status_text: str, accent: str = "cyan", pulse_phase: float = 0.0) -> Image.Image:
    """Render top-center frosted-glass SkyDive status pill with vector wing/diamond emblem."""
    font_brand = _get_font(18, bold=True)
    font_status = _get_font(15, bold=False)
    ar, ag, ab, _ = _parse_rgba(accent)

    dummy = Image.new("RGBA", (10, 10))
    dd = ImageDraw.Draw(dummy)
    brand_txt = "SkyDive"
    status_clean = (status_text or "运行中").strip()[:42]
    b_box = dd.textbbox((0, 0), brand_txt, font=font_brand)
    s_box = dd.textbbox((0, 0), f"·  {status_clean}", font=font_status)
    bw = b_box[2] - b_box[0]
    sw = s_box[2] - s_box[0]

    pad_outer = 14
    pill_h = 48
    icon_w = 32
    pill_w = max(220, min(760, 22 + icon_w + 10 + bw + 10 + sw + 28))
    img_w = pill_w + pad_outer * 2
    img_h = pill_h + pad_outer * 2

    # Soft shadow layer
    shadow = Image.new("RGBA", (img_w, img_h), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow)
    sd.rounded_rectangle(
        (pad_outer, pad_outer + 3, pad_outer + pill_w, pad_outer + pill_h + 3),
        radius=pill_h // 2,
        fill=(0, 0, 0, 145),
    )
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=6))

    # Colored subtle outer halo
    halo = Image.new("RGBA", (img_w, img_h), (0, 0, 0, 0))
    hd = ImageDraw.Draw(halo)
    hd.rounded_rectangle(
        (pad_outer - 1, pad_outer - 1, pad_outer + pill_w + 1, pad_outer + pill_h + 1),
        radius=pill_h // 2 + 1,
        outline=(ar, ag, ab, 150),
        width=3,
    )
    halo = halo.filter(ImageFilter.GaussianBlur(radius=4))

    base = Image.alpha_composite(shadow, halo)
    draw = ImageDraw.Draw(base)

    # Frosted dark-obsidian pill body + crisp rim
    px0, py0, px1, py1 = pad_outer, pad_outer, pad_outer + pill_w, pad_outer + pill_h
    draw.rounded_rectangle((px0, py0, px1, py1), radius=pill_h // 2, fill=(14, 18, 30, 232))
    draw.rounded_rectangle((px0, py0, px1, py1), radius=pill_h // 2, outline=(ar, ag, ab, 210), width=2)

    # Custom SkyDive geometric wing-diamond emblem
    icx = px0 + 28
    icy = py0 + pill_h // 2
    # Outer diamond
    diamond = [(icx, icy - 11), (icx + 11, icy), (icx, icy + 11), (icx - 11, icy)]
    draw.polygon(diamond, fill=(ar, ag, ab, 235))
    # Inner wing cutout / highlight
    inner = [(icx, icy - 5), (icx + 5, icy), (icx, icy + 5), (icx - 5, icy)]
    draw.polygon(inner, fill=(14, 18, 30, 240))
    # Subtle animated center spark
    spark_r = 2 + int(abs(math.sin(pulse_phase * math.pi * 2)) * 1.5)
    draw.ellipse((icx - spark_r, icy - spark_r, icx + spark_r, icy + spark_r), fill=(255, 255, 255, 250))

    # Brand + live status text
    tx = px0 + 48
    ty_brand = py0 + (pill_h - (b_box[3] - b_box[1])) // 2 - b_box[1]
    draw.text((tx, ty_brand), brand_txt, font=font_brand, fill=(255, 255, 255, 255))

    ty_status = py0 + (pill_h - (s_box[3] - s_box[1])) // 2 - s_box[1]
    draw.text((tx + bw + 10, ty_status), f"·  {status_clean}", font=font_status, fill=(206, 224, 248, 245))

    # Live pulsing dot on right edge
    dot_a = int(160 + 95 * abs(math.sin(pulse_phase * math.pi * 2)))
    dx = px1 - 18
    draw.ellipse((dx - 4, icy - 4, dx + 4, icy + 4), fill=(52, 211, 153, dot_a))

    return base


def render_subtitle_bar(
    text: str,
    *,
    subtext: str = "",
    speaker: str = "SkyDive",
    font_size: int = 26,
    accent: str = "cyan",
    max_width: int = 1280,
) -> Image.Image:
    """Render cinema-grade translucent floating subtitle card with bold Microsoft YaHei typography."""
    fs = max(16, min(56, int(font_size)))
    font_main = _get_font(fs, bold=True)
    font_sub = _get_font(max(13, int(fs * 0.65)), bold=False)
    font_spk = _get_font(max(12, int(fs * 0.54)), bold=True)
    ar, ag, ab, _ = _parse_rgba(accent)

    dummy = Image.new("RGBA", (10, 10))
    dd = ImageDraw.Draw(dummy)
    inner_max_w = max(360, max_width - 80)

    main_lines = _wrap_text(dd, text.strip(), font_main, inner_max_w)[:4]
    sub_lines = _wrap_text(dd, subtext.strip(), font_sub, inner_max_w)[:2] if subtext.strip() else []

    line_h = int(fs * 1.38)
    sub_h = int(max(13, int(fs * 0.65)) * 1.35)

    max_line_w = 0
    for ln in main_lines:
        bb = dd.textbbox((0, 0), ln, font=font_main)
        max_line_w = max(max_line_w, bb[2] - bb[0])
    for ln in sub_lines:
        bb = dd.textbbox((0, 0), ln, font=font_sub)
        max_line_w = max(max_line_w, bb[2] - bb[0])

    spk_clean = speaker.strip()
    spk_w = 0
    spk_h = 0
    if spk_clean:
        sbb = dd.textbbox((0, 0), spk_clean, font=font_spk)
        spk_w = (sbb[2] - sbb[0]) + 34
        spk_h = max(24, (sbb[3] - sbb[1]) + 10)
        max_line_w = max(max_line_w, spk_w + 40)

    pad_x = 30
    pad_y = 18
    box_w = min(max_width, max(280, max_line_w + pad_x * 2))
    content_h = len(main_lines) * line_h + (len(sub_lines) * sub_h + 6 if sub_lines else 0) + (spk_h + 8 if spk_clean else 0)
    box_h = content_h + pad_y * 2

    pad_outer = 18
    img_w = box_w + pad_outer * 2
    img_h = box_h + pad_outer * 2

    # Soft drop shadow
    shadow = Image.new("RGBA", (img_w, img_h), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow)
    sd.rounded_rectangle(
        (pad_outer, pad_outer + 5, pad_outer + box_w, pad_outer + box_h + 5),
        radius=20,
        fill=(0, 0, 0, 165),
    )
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=9))

    draw = ImageDraw.Draw(shadow)
    bx0, by0, bx1, by1 = pad_outer, pad_outer, pad_outer + box_w, pad_outer + box_h
    draw.rounded_rectangle((bx0, by0, bx1, by1), radius=20, fill=(12, 16, 26, 224))
    draw.rounded_rectangle((bx0, by0, bx1, by1), radius=20, outline=(ar, ag, ab, 175), width=2)

    cy = by0 + pad_y
    if spk_clean:
        # Centered speaker chip with crisp vector diamond emblem (no missing Unicode glyphs)
        sx0 = bx0 + (box_w - spk_w) // 2
        draw.rounded_rectangle((sx0, cy, sx0 + spk_w, cy + spk_h), radius=spk_h // 2, fill=(ar, ag, ab, 48))
        draw.rounded_rectangle((sx0, cy, sx0 + spk_w, cy + spk_h), radius=spk_h // 2, outline=(ar, ag, ab, 195), width=1)
        dcx = sx0 + 14
        dcy = cy + spk_h // 2
        draw.polygon([(dcx, dcy - 5), (dcx + 5, dcy), (dcx, dcy + 5), (dcx - 5, dcy)], fill=(ar, ag, ab, 255))
        draw.polygon([(dcx, dcy - 2), (dcx + 2, dcy), (dcx, dcy + 2), (dcx - 2, dcy)], fill=(255, 255, 255, 240))
        sbb = draw.textbbox((0, 0), spk_clean, font=font_spk)
        draw.text(
            (sx0 + 24, cy + (spk_h - (sbb[3] - sbb[1])) // 2 - sbb[1]),
            spk_clean,
            font=font_spk,
            fill=(ar, ag, ab, 255),
        )
        cy += spk_h + 10

    for ln in main_lines:
        bb = draw.textbbox((0, 0), ln, font=font_main)
        lw = bb[2] - bb[0]
        lx = bx0 + (box_w - lw) // 2
        # Subtle text shadow for crisp legibility
        draw.text((lx + 1, cy + 2), ln, font=font_main, fill=(0, 0, 0, 180))
        draw.text((lx, cy), ln, font=font_main, fill=(255, 255, 255, 255))
        cy += line_h

    if sub_lines:
        cy += 6
        for ln in sub_lines:
            bb = draw.textbbox((0, 0), ln, font=font_sub)
            lw = bb[2] - bb[0]
            lx = bx0 + (box_w - lw) // 2
            draw.text((lx, cy), ln, font=font_sub, fill=(185, 206, 232, 235))
            cy += sub_h

    return shadow


def render_brush_canvas(
    width: int,
    height: int,
    origin: tuple[int, int],
    strokes: list[dict[str, Any]],
) -> Image.Image:
    """Render all artistic & explanatory brush strokes onto a crisp 32-bit RGBA canvas."""
    ox, oy = origin
    canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    glow_layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)
    gdraw = ImageDraw.Draw(glow_layer)

    def _draw_poly_with_glow(
        pts: list[tuple[float, float]],
        rgba: tuple[int, int, int, int],
        fill_rgba: tuple[int, int, int, int] | None,
        thick: int,
        use_glow: bool,
        closed: bool = True,
    ) -> None:
        if fill_rgba and closed and len(pts) >= 3:
            draw.polygon(pts, fill=fill_rgba)
        if len(pts) >= 2:
            seq = [*pts, pts[0]] if closed else pts
            draw.line(seq, fill=rgba, width=thick, joint="curve")
            if use_glow:
                gdraw.line(seq, fill=(rgba[0], rgba[1], rgba[2], min(220, rgba[3])), width=thick + 6, joint="curve")

    for s in strokes:
        stype = str(s.get("type", "circle")).lower().strip()
        alpha = max(10, min(255, int(s.get("alpha", 245))))
        rgba = _parse_rgba(s.get("color", "cyan"), alpha)
        fill_raw = s.get("fill")
        fill_rgba = _parse_rgba(fill_raw, max(20, min(255, int(s.get("fill_alpha", 95))))) if fill_raw else None
        thick = max(1, min(32, int(s.get("thickness", 4))))
        use_glow = bool(s.get("glow", True))

        if stype == "spotlight":
            # Dim the whole canvas except a crisp glowing cutout around (x, y)
            dim_a = max(40, min(215, int(s.get("dim_alpha", 140))))
            dim_img = Image.new("RGBA", (width, height), (8, 12, 22, dim_a))
            mask = Image.new("L", (width, height), 255)
            md = ImageDraw.Draw(mask)
            cx = int(s["x"]) - ox
            cy = int(s["y"]) - oy
            if "width" in s and "height" in s:
                rw = max(20, int(s["width"]))
                rh = max(20, int(s["height"]))
                md.rounded_rectangle((cx - rw // 2, cy - rh // 2, cx + rw // 2, cy + rh // 2), radius=14, fill=0)
                mask = mask.filter(ImageFilter.GaussianBlur(radius=4))
                dim_img.putalpha(ImageChops.multiply(dim_img.getchannel("A"), mask))
                canvas = Image.alpha_composite(canvas, dim_img)
                draw = ImageDraw.Draw(canvas)
                draw.rounded_rectangle((cx - rw // 2, cy - rh // 2, cx + rw // 2, cy + rh // 2), radius=14, outline=rgba, width=thick)
                if use_glow:
                    gdraw.rounded_rectangle((cx - rw // 2, cy - rh // 2, cx + rw // 2, cy + rh // 2), radius=14, outline=rgba, width=thick + 6)
            else:
                r = max(24, int(s.get("radius", 90)))
                md.ellipse((cx - r, cy - r, cx + r, cy + r), fill=0)
                mask = mask.filter(ImageFilter.GaussianBlur(radius=5))
                dim_img.putalpha(ImageChops.multiply(dim_img.getchannel("A"), mask))
                canvas = Image.alpha_composite(canvas, dim_img)
                draw = ImageDraw.Draw(canvas)
                draw.ellipse((cx - r, cy - r, cx + r, cy + r), outline=rgba, width=thick)
                if use_glow:
                    gdraw.ellipse((cx - r, cy - r, cx + r, cy + r), outline=rgba, width=thick + 6)
            continue

        if stype == "circle":
            cx, cy = int(s["x"]) - ox, int(s["y"]) - oy
            r = max(8, int(s.get("radius", 38)))
            box = (cx - r, cy - r, cx + r, cy + r)
            if fill_rgba:
                draw.ellipse(box, fill=fill_rgba)
            draw.ellipse(box, outline=rgba, width=thick)
            if use_glow:
                gdraw.ellipse(box, outline=rgba, width=thick + 5)

        elif stype in ("rect", "rounded_rect"):
            rx, ry = int(s["x"]) - ox, int(s["y"]) - oy
            rw, rh = max(12, int(s.get("width", 140))), max(12, int(s.get("height", 50)))
            rad = int(s.get("radius", 12 if stype == "rounded_rect" else 0))
            box = (rx, ry, rx + rw, ry + rh)
            if rad > 0:
                if fill_rgba:
                    draw.rounded_rectangle(box, radius=rad, fill=fill_rgba)
                draw.rounded_rectangle(box, radius=rad, outline=rgba, width=thick)
                if use_glow:
                    gdraw.rounded_rectangle(box, radius=rad, outline=rgba, width=thick + 5)
            else:
                if fill_rgba:
                    draw.rectangle(box, fill=fill_rgba)
                draw.rectangle(box, outline=rgba, width=thick)
                if use_glow:
                    gdraw.rectangle(box, outline=rgba, width=thick + 5)

        elif stype in ("line", "arrow"):
            x1, y1 = int(s["x"]) - ox, int(s["y"]) - oy
            x2, y2 = int(s["x2"]) - ox, int(s["y2"]) - oy
            draw.line((x1, y1, x2, y2), fill=rgba, width=thick)
            if use_glow:
                gdraw.line((x1, y1, x2, y2), fill=rgba, width=thick + 5)
            if stype == "arrow":
                ang = math.atan2(y2 - y1, x2 - x1)
                head = max(14.0, thick * 4.2)
                p_left = (x2 - head * math.cos(ang - 0.45), y2 - head * math.sin(ang - 0.45))
                p_right = (x2 - head * math.cos(ang + 0.45), y2 - head * math.sin(ang + 0.45))
                draw.polygon([(x2, y2), p_left, p_right], fill=rgba)
                if use_glow:
                    gdraw.polygon([(x2, y2), p_left, p_right], fill=rgba)

        elif stype in ("path", "curve"):
            raw_pts = s.get("points") or []
            pts = [(float(p[0]) - ox, float(p[1]) - oy) for p in raw_pts if isinstance(p, (list, tuple)) and len(p) >= 2]
            if len(pts) >= 2:
                if stype == "curve" and len(pts) >= 3:
                    pts = _catmull_rom_points(pts, samples_per_seg=10)
                closed = bool(s.get("closed", False))
                _draw_poly_with_glow(pts, rgba, fill_rgba, thick, use_glow, closed=closed)

        elif stype == "star":
            cx, cy = int(s["x"]) - ox, int(s["y"]) - oy
            r_out = max(12, int(s.get("radius", 64)))
            r_in = r_out * float(s.get("inner_ratio", 0.42))
            n_pts = max(4, min(16, int(s.get("points_count", 5))))
            pts = []
            for k in range(n_pts * 2):
                ang = -math.pi / 2 + k * math.pi / n_pts
                rr = r_out if k % 2 == 0 else r_in
                pts.append((cx + rr * math.cos(ang), cy + rr * math.sin(ang)))
            _draw_poly_with_glow(pts, rgba, fill_rgba, thick, use_glow, closed=True)

        elif stype == "heart":
            cx, cy = int(s["x"]) - ox, int(s["y"]) - oy
            scale = max(1.0, int(s.get("radius", 60)) / 16.0)
            pts = []
            for deg in range(0, 360, 6):
                t = math.radians(deg)
                hx = 16.0 * (math.sin(t) ** 3)
                hy = -(13.0 * math.cos(t) - 5.0 * math.cos(2 * t) - 2.0 * math.cos(3 * t) - math.cos(4 * t))
                pts.append((cx + hx * scale, cy + hy * scale))
            _draw_poly_with_glow(pts, rgba, fill_rgba, thick, use_glow, closed=True)

        elif stype == "sparkle":
            cx, cy = int(s["x"]) - ox, int(s["y"]) - oy
            r = max(10, int(s.get("radius", 28)))
            r_in = r * 0.24
            pts = []
            for k in range(8):
                ang = k * math.pi / 4
                rr = r if k % 2 == 0 else r_in
                pts.append((cx + rr * math.cos(ang), cy + rr * math.sin(ang)))
            _draw_poly_with_glow(pts, rgba, fill_rgba or rgba, max(2, thick - 1), use_glow, closed=True)

        elif stype == "check":
            cx, cy = int(s["x"]) - ox, int(s["y"]) - oy
            r = max(12, int(s.get("radius", 28)))
            pts = [(cx - r * 0.75, cy + r * 0.05), (cx - r * 0.15, cy + r * 0.65), (cx + r * 0.85, cy - r * 0.65)]
            _draw_poly_with_glow(pts, rgba, None, max(4, thick), use_glow, closed=False)

        elif stype == "cross":
            cx, cy = int(s["x"]) - ox, int(s["y"]) - oy
            r = max(12, int(s.get("radius", 26)))
            draw.line((cx - r, cy - r, cx + r, cy + r), fill=rgba, width=max(4, thick))
            draw.line((cx + r, cy - r, cx - r, cy + r), fill=rgba, width=max(4, thick))
            if use_glow:
                gdraw.line((cx - r, cy - r, cx + r, cy + r), fill=rgba, width=max(4, thick) + 5)
                gdraw.line((cx + r, cy - r, cx - r, cy + r), fill=rgba, width=max(4, thick) + 5)

        elif stype in ("callout", "label", "toast"):
            txt = str(s.get("text", "")).strip()
            if not txt:
                continue
            tx, ty = int(s["x"]) - ox, int(s["y"]) - oy
            fs = max(14, min(40, int(s.get("font_size", 19))))
            font = _get_font(fs, bold=True)
            lines = _wrap_text(draw, txt, font, 420)[:3]
            lh = int(fs * 1.35)
            tw = max((draw.textbbox((0, 0), ln, font=font)[2] for ln in lines), default=80)
            th = len(lines) * lh
            pad_x, pad_y = 16, 10

            if stype == "callout":
                # Speech bubble above-right of target point (tx, ty) with pointer arrow to target!
                bx0 = max(12, min(width - tw - pad_x * 2 - 12, tx + 24))
                by0 = max(12, ty - th - pad_y * 2 - 28)
                bx1 = bx0 + tw + pad_x * 2
                by1 = by0 + th + pad_y * 2
                anchor = (bx0 + 18, by1)
                draw.line((anchor[0], anchor[1], tx, ty), fill=rgba, width=3)
                draw.ellipse((tx - 6, ty - 6, tx + 6, ty + 6), fill=rgba)
                if use_glow:
                    gdraw.ellipse((tx - 9, ty - 9, tx + 9, ty + 9), fill=rgba)
            else:
                bx0 = max(8, min(width - tw - pad_x * 2 - 8, tx))
                by0 = max(8, min(height - th - pad_y * 2 - 8, ty))
                bx1 = bx0 + tw + pad_x * 2
                by1 = by0 + th + pad_y * 2

            draw.rounded_rectangle((bx0, by0, bx1, by1), radius=14, fill=(14, 18, 30, 232))
            draw.rounded_rectangle((bx0, by0, bx1, by1), radius=14, outline=rgba, width=2)
            cy = by0 + pad_y
            for ln in lines:
                draw.text((bx0 + pad_x, cy), ln, font=font, fill=(255, 255, 255, 255))
                cy += lh

    if glow_layer.getbbox() is not None:
        half = glow_layer.resize((max(1, width // 2), max(1, height // 2)), Image.Resampling.BILINEAR)
        blurred = half.filter(ImageFilter.GaussianBlur(radius=3.5)).resize((width, height), Image.Resampling.BILINEAR)
        return Image.alpha_composite(blurred, canvas)
    return canvas


# ---- Win32 Layered Window Plumbing ----


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class _SIZE(ctypes.Structure):
    _fields_ = [("cx", ctypes.c_long), ("cy", ctypes.c_long)]


class _RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", _RECT), ("rcWork", _RECT), ("dwFlags", wt.DWORD)]


class _BLENDFUNCTION(ctypes.Structure):
    _fields_ = [
        ("BlendOp", ctypes.c_ubyte),
        ("BlendFlags", ctypes.c_ubyte),
        ("SourceConstantAlpha", ctypes.c_ubyte),
        ("AlphaFormat", ctypes.c_ubyte),
    ]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wt.DWORD),
        ("biWidth", ctypes.c_long),
        ("biHeight", ctypes.c_long),
        ("biPlanes", wt.WORD),
        ("biBitCount", wt.WORD),
        ("biCompression", wt.DWORD),
        ("biSizeImage", wt.DWORD),
        ("biXPelsPerMeter", ctypes.c_long),
        ("biYPelsPerMeter", ctypes.c_long),
        ("biClrUsed", wt.DWORD),
        ("biClrImportant", wt.DWORD),
    ]


class _MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", wt.HWND),
        ("message", wt.UINT),
        ("wParam", wt.WPARAM),
        ("lParam", wt.LPARAM),
        ("time", wt.DWORD),
        ("pt", _POINT),
    ]


_WNDPROC_TYPE = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)


class _WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.UINT),
        ("style", wt.UINT),
        ("lpfnWndProc", _WNDPROC_TYPE),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wt.HINSTANCE),
        ("hIcon", wt.HICON),
        ("hCursor", wt.HICON),
        ("hbrBackground", wt.HBRUSH),
        ("lpszMenuName", wt.LPCWSTR),
        ("lpszClassName", wt.LPCWSTR),
        ("hIconSm", wt.HICON),
    ]


class WindowsHudManager:
    """Thread-safe 3-layer Win32 per-pixel-alpha HUD (Indicator + Brush Canvas + Cinema Subtitles)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._ready = threading.Event()
        self._thread: threading.Thread | None = None

        # Isolated private WinDLL handles so argtypes NEVER collide with backends/windows.py or uiautomation!
        self._u32 = ctypes.WinDLL("user32", use_last_error=True)
        self._g32 = ctypes.WinDLL("gdi32", use_last_error=True)
        self._k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._u32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
        self._u32.PostMessageW.restype = wt.BOOL

        # Win32 window handles (owned by UI thread)
        self._ctrl_hwnd: int = 0
        self._border_hwnds: list[int] = []  # [top, bottom, left, right] slim 24px strips
        self._badge_hwnd: int = 0
        self._draw_hwnd: int = 0
        self._sub_hwnd: int = 0
        self._affinity_ok: bool = False
        self._last_blit_ok: bool = True
        self._mon_geo: tuple[int, int, int, int] = (0, 0, 1920, 1080)

        # Indicator state
        self._ind_style: str = "both"  # "both" | "border" | "badge" | "off"
        self._ind_auto: bool = True
        self._ind_active: bool = False
        self._ind_pinned: bool = False
        self._ind_status: str = "SkyDive 运行中"
        self._ind_accent: str = "cyan"
        self._ind_expire: float = 0.0
        self._border_frames: list[list[tuple[int, int, int, int, bytes]]] = []
        self._anim_idx: int = 0
        self._dirty_ind: bool = False

        # Brush draw state
        self._strokes: list[dict[str, Any]] = []
        self._draw_expire: float = 0.0
        self._dirty_draw: bool = False

        # Subtitle state
        self._sub_text: str = ""
        self._sub_subtext: str = ""
        self._sub_speaker: str = "SkyDive"
        self._sub_pos: str = "bottom"
        self._sub_font_size: int = 26
        self._sub_accent: str = "cyan"
        self._sub_expire: float = 0.0
        self._dirty_sub: bool = False

    def _ensure_started(self) -> bool:
        if self._thread is not None and self._thread.is_alive():
            return self._ctrl_hwnd != 0
        self._ready.clear()
        self._thread = threading.Thread(target=self._ui_loop, name="skydive-hud", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=3.0)
        return self._ctrl_hwnd != 0

    def _notify_ui(self) -> None:
        if self._ctrl_hwnd:
            self._u32.PostMessageW(wt.HWND(self._ctrl_hwnd), WM_APP_SYNC, 0, 0)

    def _primary_monitor_geo(self) -> tuple[int, int, int, int]:
        u = self._u32
        try:
            u.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        except Exception:
            pass
        u.GetMonitorInfoW.argtypes = [wt.HMONITOR, ctypes.POINTER(_MONITORINFO)]
        u.GetMonitorInfoW.restype = wt.BOOL
        found: list[tuple[bool, int, int, int, int]] = []
        cb_t = ctypes.WINFUNCTYPE(wt.BOOL, wt.HMONITOR, wt.HDC, ctypes.POINTER(_RECT), wt.LPARAM)
        u.EnumDisplayMonitors.argtypes = [wt.HDC, ctypes.c_void_p, cb_t, wt.LPARAM]
        u.EnumDisplayMonitors.restype = wt.BOOL

        def _cb(hmon: int, _hdc: int, _rc: Any, _lp: int) -> bool:
            mi = _MONITORINFO()
            mi.cbSize = ctypes.sizeof(_MONITORINFO)
            if u.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                r = mi.rcMonitor
                found.append((bool(mi.dwFlags & MONITORINFOF_PRIMARY), r.left, r.top, r.right - r.left, r.bottom - r.top))
            return True

        u.EnumDisplayMonitors(None, None, cb_t(_cb), 0)
        for is_p, x, y, w, h in found:
            if is_p:
                return (x, y, w, h)
        if found:
            _, x, y, w, h = found[0]
            return (x, y, w, h)
        return (0, 0, 1920, 1080)

    # ---- Public APIs ----

    def configure_indicator(
        self,
        *,
        style: str | None = None,
        active: bool | None = None,
        status: str | None = None,
        accent: str | None = None,
        auto_on_tool: bool | None = None,
        ttl_ms: int = 0,
    ) -> dict[str, Any]:
        if style == "off" or active is False:
            with self._lock:
                if style is not None:
                    self._ind_style = style
                if auto_on_tool is not None:
                    self._ind_auto = auto_on_tool
                self._ind_active = False
                self._ind_pinned = False
                self._ind_expire = 0.0
                self._dirty_ind = True
            self._notify_ui()
            return self.indicator_status()

        if not self._ensure_started():
            return {"ok": False, "error": "无法启动 HUD 执行标识窗口"}

        with self._lock:
            if style is not None:
                self._ind_style = style
            if auto_on_tool is not None:
                self._ind_auto = auto_on_tool
            if status is not None:
                self._ind_status = status
            if accent is not None:
                self._ind_accent = accent
            if active is not None:
                self._ind_active = active
            elif style and style != "off":
                self._ind_active = True
            if self._ind_active and ttl_ms > 0:
                self._ind_pinned = False
                self._ind_expire = time.monotonic() + ttl_ms / 1000.0
            elif self._ind_active:
                self._ind_pinned = True
                self._ind_expire = 0.0
            else:
                self._ind_pinned = False
                self._ind_expire = 0.0
            self._dirty_ind = True
        self._notify_ui()
        return self.indicator_status()

    def pulse_indicator(self, status_text: str, *, idle_hide_ms: int = 2600) -> None:
        """Auto-triggered when MCP tools execute (non-blocking, <1ms)."""
        with self._lock:
            if not self._ind_auto or self._ind_style == "off":
                return
        if not self._ensure_started():
            return
        with self._lock:
            self._ind_status = status_text
            self._ind_active = True
            if not self._ind_pinned:
                self._ind_expire = time.monotonic() + (max(400, idle_hide_ms) / 1000.0)
            self._dirty_ind = True
        self._notify_ui()

    def indicator_status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "ok": True,
                "style": self._ind_style,
                "active": self._ind_active,
                "status": self._ind_status,
                "auto_on_tool": self._ind_auto,
                "excluded_from_capture": self._affinity_ok,
            }

    def draw_strokes(
        self,
        shapes: list[dict[str, Any]],
        *,
        append: bool = False,
        undo: bool = False,
        clear: bool = False,
        ttl_ms: int = 0,
    ) -> dict[str, Any]:
        if clear:
            with self._lock:
                self._strokes = []
                self._draw_expire = 0.0
                self._dirty_draw = True
            self._notify_ui()
            return {"ok": True, "cleared": True, "stroke_count": 0, "excluded_from_capture": self._affinity_ok}

        if undo:
            with self._lock:
                if self._strokes:
                    self._strokes.pop()
                self._dirty_draw = True
                cnt = len(self._strokes)
            self._notify_ui()
            return {"ok": True, "undone": True, "stroke_count": cnt, "excluded_from_capture": self._affinity_ok}

        if not self._ensure_started():
            return {"ok": False, "error": "无法启动 HUD 画笔图层"}

        with self._lock:
            if append:
                self._strokes.extend(shapes)
            else:
                self._strokes = list(shapes)
            self._draw_expire = (time.monotonic() + ttl_ms / 1000.0) if (self._strokes and ttl_ms > 0) else 0.0
            self._dirty_draw = True
            cnt = len(self._strokes)
        self._notify_ui()
        return {
            "ok": True,
            "drawn": len(shapes),
            "stroke_count": cnt,
            "ttl_ms": ttl_ms,
            "excluded_from_capture": self._affinity_ok,
        }

    def show_subtitle(
        self,
        text: str = "",
        *,
        subtext: str = "",
        speaker: str = "SkyDive",
        position: str = "bottom",
        font_size: int = 26,
        accent: str = "cyan",
        ttl_ms: int = 6000,
        clear: bool = False,
    ) -> dict[str, Any]:
        if clear or not text.strip():
            with self._lock:
                self._sub_text = ""
                self._sub_subtext = ""
                self._sub_expire = 0.0
                self._dirty_sub = True
            self._notify_ui()
            return {"ok": True, "cleared": True, "excluded_from_capture": self._affinity_ok}

        if not self._ensure_started():
            return {"ok": False, "error": "无法启动 HUD 字幕窗口"}

        with self._lock:
            self._sub_text = text.strip()
            self._sub_subtext = subtext.strip()
            self._sub_speaker = speaker
            self._sub_pos = position if position in ("bottom", "top", "center") else "bottom"
            self._sub_font_size = max(16, min(56, int(font_size)))
            self._sub_accent = accent
            self._sub_expire = (time.monotonic() + ttl_ms / 1000.0) if ttl_ms > 0 else 0.0
            self._dirty_sub = True
        self._notify_ui()
        return {
            "ok": True,
            "subtitle": self._sub_text,
            "position": self._sub_pos,
            "ttl_ms": ttl_ms,
            "excluded_from_capture": self._affinity_ok,
        }

    def clear_all(self) -> dict[str, Any]:
        with self._lock:
            self._ind_active = False
            self._ind_pinned = False
            self._ind_expire = 0.0
            self._strokes = []
            self._draw_expire = 0.0
            self._sub_text = ""
            self._sub_subtext = ""
            self._sub_expire = 0.0
            self._dirty_ind = True
            self._dirty_draw = True
            self._dirty_sub = True
        self._notify_ui()
        return {"ok": True, "cleared_all": True}

    def render_preview_png(self, out_path: Path) -> Path:
        """Composite current HUD layers onto a dark preview canvas for visual verification."""
        mx, my, mw, mh = self._mon_geo if self._ctrl_hwnd else self._primary_monitor_geo()
        preview = Image.new("RGBA", (mw, mh), (18, 22, 34, 255))
        with self._lock:
            ind_active = self._ind_active
            ind_style = self._ind_style
            ind_status = self._ind_status
            ind_accent = self._ind_accent
            strokes = list(self._strokes)
            sub_text = self._sub_text
            sub_sub = self._sub_subtext
            sub_spk = self._sub_speaker
            sub_pos = self._sub_pos
            sub_fs = self._sub_font_size
            sub_acc = self._sub_accent

        if ind_active and ind_style in ("both", "border"):
            preview = Image.alpha_composite(preview, render_glow_border_frame(mw, mh, 0.15))
        if strokes:
            preview = Image.alpha_composite(preview, render_brush_canvas(mw, mh, (mx, my), strokes))
        if ind_active and ind_style in ("both", "badge"):
            badge = render_skydive_badge(ind_status, ind_accent, 0.25)
            preview.alpha_composite(badge, ((mw - badge.width) // 2, 8))
        if sub_text:
            sub_img = render_subtitle_bar(sub_text, subtext=sub_sub, speaker=sub_spk, font_size=sub_fs, accent=sub_acc, max_width=min(1380, mw - 120))
            sy = mh - sub_img.height - 76 if sub_pos == "bottom" else (78 if sub_pos == "top" else (mh - sub_img.height) // 2)
            preview.alpha_composite(sub_img, ((mw - sub_img.width) // 2, sy))
        preview.convert("RGB").resize((min(1280, mw), int(round(mh * min(1280, mw) / mw))), Image.Resampling.BILINEAR).save(out_path, "JPEG", quality=88)
        return out_path

    # ---- Win32 Layered Window Rendering Thread ----

    def _blit_layered(self, hwnd: int, x: int, y: int, w: int, h: int, bgra: bytes) -> None:
        u = self._u32
        g = self._g32

        hdc_scr = u.GetDC(0)
        hdc_mem = g.CreateCompatibleDC(hdc_scr)
        bmi = _BITMAPINFOHEADER()
        bmi.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.biWidth = w
        bmi.biHeight = -h  # Top-down DIB
        bmi.biPlanes = 1
        bmi.biBitCount = 32
        bmi.biCompression = 0

        bits = ctypes.c_void_p()
        hbmp = g.CreateDIBSection(hdc_mem, ctypes.byref(bmi), DIB_RGB_COLORS, ctypes.byref(bits), 0, 0)
        if not hbmp or not bits.value:
            g.DeleteDC(hdc_mem)
            u.ReleaseDC(0, hdc_scr)
            return

        try:
            ctypes.memmove(bits.value, bgra, len(bgra))
            old_bmp = g.SelectObject(hdc_mem, hbmp)
            pt_dst = _POINT(int(x), int(y))
            sz = _SIZE(int(w), int(h))
            pt_src = _POINT(0, 0)
            blend = _BLENDFUNCTION(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA)
            ok = bool(
                u.UpdateLayeredWindow(
                    wt.HWND(hwnd),
                    hdc_scr,
                    ctypes.byref(pt_dst),
                    ctypes.byref(sz),
                    hdc_mem,
                    ctypes.byref(pt_src),
                    0,
                    ctypes.byref(blend),
                    ULW_ALPHA,
                )
            )
            self._last_blit_ok = ok
            g.SelectObject(hdc_mem, old_bmp)
        finally:
            g.DeleteObject(hbmp)
            g.DeleteDC(hdc_mem)
            u.ReleaseDC(0, hdc_scr)

    def _ui_loop(self) -> None:
        u = self._u32
        g = self._g32
        k = self._k32

        u.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
        u.DefWindowProcW.restype = ctypes.c_ssize_t
        u.CreateWindowExW.argtypes = [
            wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID,
        ]
        u.CreateWindowExW.restype = wt.HWND
        u.RegisterClassExW.argtypes = [ctypes.POINTER(_WNDCLASSEXW)]
        u.RegisterClassExW.restype = wt.ATOM
        u.SetWindowDisplayAffinity.argtypes = [wt.HWND, wt.DWORD]
        u.SetWindowDisplayAffinity.restype = wt.BOOL
        u.UpdateLayeredWindow.argtypes = [
            wt.HWND, wt.HDC, ctypes.POINTER(_POINT), ctypes.POINTER(_SIZE),
            wt.HDC, ctypes.POINTER(_POINT), wt.COLORREF, ctypes.POINTER(_BLENDFUNCTION), wt.DWORD,
        ]
        u.UpdateLayeredWindow.restype = wt.BOOL
        u.GetDC.argtypes = [wt.HWND]
        u.GetDC.restype = wt.HDC
        u.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
        u.SetTimer.argtypes = [wt.HWND, ctypes.c_size_t, wt.UINT, ctypes.c_void_p]
        u.KillTimer.argtypes = [wt.HWND, ctypes.c_size_t]
        u.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
        u.GetMessageW.argtypes = [ctypes.POINTER(_MSG), wt.HWND, wt.UINT, wt.UINT]
        u.GetMessageW.restype = wt.BOOL
        u.TranslateMessage.argtypes = [ctypes.POINTER(_MSG)]
        u.DispatchMessageW.argtypes = [ctypes.POINTER(_MSG)]

        g.CreateCompatibleDC.argtypes = [wt.HDC]
        g.CreateCompatibleDC.restype = wt.HDC
        g.DeleteDC.argtypes = [wt.HDC]
        g.CreateDIBSection.argtypes = [wt.HDC, ctypes.c_void_p, wt.UINT, ctypes.POINTER(ctypes.c_void_p), wt.HANDLE, wt.DWORD]
        g.CreateDIBSection.restype = wt.HBITMAP
        g.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
        g.SelectObject.restype = wt.HGDIOBJ
        g.DeleteObject.argtypes = [wt.HGDIOBJ]
        k.GetModuleHandleW.argtypes = [wt.LPCWSTR]
        k.GetModuleHandleW.restype = wt.HMODULE

        mx, my, mw, mh = self._primary_monitor_geo()
        self._mon_geo = (mx, my, mw, mh)

        # Pre-render 24 silky-smooth slim edge-strip frames (~17MB total, <1ms blit, ~5.3s gentle cycle)
        self._border_frames = [
            render_glow_border_strips(mw, mh, i / float(BORDER_ANIM_FRAMES))
            for i in range(BORDER_ANIM_FRAMES)
        ]

        def _blit_border_frame(idx: int, *, show: bool = False) -> None:
            if not self._border_frames or len(self._border_hwnds) != 4:
                return
            strips = self._border_frames[idx % len(self._border_frames)]
            for hwnd_b, (rx, ry, sw_b, sh_b, bgra) in zip(self._border_hwnds, strips):
                if hwnd_b:
                    self._blit_layered(hwnd_b, mx + rx, my + ry, sw_b, sh_b, bgra)
                    if show:
                        u.ShowWindow(hwnd_b, SW_SHOWNOACTIVATE)

        def _hide_border() -> None:
            for hwnd_b in self._border_hwnds:
                if hwnd_b:
                    u.ShowWindow(hwnd_b, SW_HIDE)

        def _sync_all() -> None:
            now = time.monotonic()
            with self._lock:
                d_ind = self._dirty_ind
                d_draw = self._dirty_draw
                d_sub = self._dirty_sub
                self._dirty_ind = False
                self._dirty_draw = False
                self._dirty_sub = False

                ind_active = self._ind_active
                ind_style = self._ind_style
                ind_status = self._ind_status
                ind_accent = self._ind_accent
                ind_exp = self._ind_expire

                strokes = list(self._strokes)
                draw_exp = self._draw_expire

                sub_txt = self._sub_text
                sub_sub = self._sub_subtext
                sub_spk = self._sub_speaker
                sub_pos = self._sub_pos
                sub_fs = self._sub_font_size
                sub_acc = self._sub_accent
                sub_exp = self._sub_expire

            if d_ind:
                if ind_active and ind_style != "off":
                    if ind_style in ("both", "border") and self._border_frames:
                        _blit_border_frame(self._anim_idx, show=True)
                        u.SetTimer(self._ctrl_hwnd, TIMER_BORDER_ANIM, BORDER_ANIM_INTERVAL_MS, None)
                    else:
                        u.KillTimer(self._ctrl_hwnd, TIMER_BORDER_ANIM)
                        _hide_border()

                    if ind_style in ("both", "badge"):
                        badge_img = render_skydive_badge(ind_status, ind_accent, (self._anim_idx % BORDER_ANIM_FRAMES) / float(BORDER_ANIM_FRAMES))
                        bx = mx + (mw - badge_img.width) // 2
                        by = my + 6
                        self._blit_layered(self._badge_hwnd, bx, by, badge_img.width, badge_img.height, _pil_to_premul_bgra(badge_img))
                        u.ShowWindow(self._badge_hwnd, SW_SHOWNOACTIVATE)
                    else:
                        u.ShowWindow(self._badge_hwnd, SW_HIDE)

                    if ind_exp > 0:
                        rem = max(100, int((ind_exp - now) * 1000))
                        u.SetTimer(self._ctrl_hwnd, TIMER_IND_HIDE, rem, None)
                    else:
                        u.KillTimer(self._ctrl_hwnd, TIMER_IND_HIDE)
                else:
                    u.KillTimer(self._ctrl_hwnd, TIMER_BORDER_ANIM)
                    u.KillTimer(self._ctrl_hwnd, TIMER_IND_HIDE)
                    _hide_border()
                    u.ShowWindow(self._badge_hwnd, SW_HIDE)

            if d_draw:
                if strokes:
                    c_img = render_brush_canvas(mw, mh, (mx, my), strokes)
                    self._blit_layered(self._draw_hwnd, mx, my, mw, mh, _pil_to_premul_bgra(c_img))
                    u.ShowWindow(self._draw_hwnd, SW_SHOWNOACTIVATE)
                    if draw_exp > 0:
                        rem = max(100, int((draw_exp - now) * 1000))
                        u.SetTimer(self._ctrl_hwnd, TIMER_DRAW_HIDE, rem, None)
                    else:
                        u.KillTimer(self._ctrl_hwnd, TIMER_DRAW_HIDE)
                else:
                    u.KillTimer(self._ctrl_hwnd, TIMER_DRAW_HIDE)
                    u.ShowWindow(self._draw_hwnd, SW_HIDE)

            if d_sub:
                if sub_txt:
                    s_img = render_subtitle_bar(
                        sub_txt,
                        subtext=sub_sub,
                        speaker=sub_spk,
                        font_size=sub_fs,
                        accent=sub_acc,
                        max_width=min(1380, mw - 120),
                    )
                    sx = mx + (mw - s_img.width) // 2
                    if sub_pos == "top":
                        sy = my + 74
                    elif sub_pos == "center":
                        sy = my + (mh - s_img.height) // 2
                    else:
                        sy = my + mh - s_img.height - 76
                    self._blit_layered(self._sub_hwnd, sx, sy, s_img.width, s_img.height, _pil_to_premul_bgra(s_img))
                    u.ShowWindow(self._sub_hwnd, SW_SHOWNOACTIVATE)
                    if sub_exp > 0:
                        rem = max(100, int((sub_exp - now) * 1000))
                        u.SetTimer(self._ctrl_hwnd, TIMER_SUB_HIDE, rem, None)
                    else:
                        u.KillTimer(self._ctrl_hwnd, TIMER_SUB_HIDE)
                else:
                    u.KillTimer(self._ctrl_hwnd, TIMER_SUB_HIDE)
                    u.ShowWindow(self._sub_hwnd, SW_HIDE)

        def _wnd_proc(hwnd: int, msg: int, wp: int, lp: int) -> int:
            if msg == WM_APP_SYNC:
                _sync_all()
                return 0
            if msg == WM_TIMER:
                now = time.monotonic()
                if wp == TIMER_BORDER_ANIM:
                    with self._lock:
                        active = self._ind_active
                        style = self._ind_style
                    if active and style in ("both", "border") and self._border_frames:
                        self._anim_idx = (self._anim_idx + 1) % len(self._border_frames)
                        _blit_border_frame(self._anim_idx, show=False)
                    else:
                        u.KillTimer(self._ctrl_hwnd, TIMER_BORDER_ANIM)
                    return 0
                if wp == TIMER_IND_HIDE:
                    with self._lock:
                        if self._ind_expire > 0 and now >= self._ind_expire - 0.05:
                            self._ind_active = False
                            self._ind_expire = 0.0
                            self._dirty_ind = True
                    _sync_all()
                    return 0
                if wp == TIMER_DRAW_HIDE:
                    with self._lock:
                        if self._draw_expire > 0 and now >= self._draw_expire - 0.05:
                            self._strokes = []
                            self._draw_expire = 0.0
                            self._dirty_draw = True
                    _sync_all()
                    return 0
                if wp == TIMER_SUB_HIDE:
                    with self._lock:
                        if self._sub_expire > 0 and now >= self._sub_expire - 0.05:
                            self._sub_text = ""
                            self._sub_subtext = ""
                            self._sub_expire = 0.0
                            self._dirty_sub = True
                    _sync_all()
                    return 0
            if msg == WM_DESTROY:
                u.PostQuitMessage(0)
                return 0
            return u.DefWindowProcW(hwnd, msg, wp, lp)

        wndproc_ref = _WNDPROC_TYPE(_wnd_proc)
        hinst = k.GetModuleHandleW(None)
        cls_name = f"SkyDiveHud_{threading.get_ident()}"

        wc = _WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
        wc.lpfnWndProc = wndproc_ref
        wc.hInstance = hinst
        wc.lpszClassName = cls_name
        u.RegisterClassExW(ctypes.byref(wc))

        ex_style = WS_EX_TOPMOST | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE

        aff_flags: list[bool] = []

        def _make_win(title: str) -> int:
            h = int(u.CreateWindowExW(ex_style, cls_name, title, WS_POPUP, mx, my, 64, 64, 0, 0, hinst, None) or 0)
            if h:
                aff_flags.append(bool(u.SetWindowDisplayAffinity(h, WDA_EXCLUDEFROMCAPTURE)))
            return h

        self._ctrl_hwnd = _make_win("SkyDiveHudCtrl")
        self._border_hwnds = [
            _make_win("SkyDiveHudBorderTop"),
            _make_win("SkyDiveHudBorderBottom"),
            _make_win("SkyDiveHudBorderLeft"),
            _make_win("SkyDiveHudBorderRight"),
        ]
        self._badge_hwnd = _make_win("SkyDiveHudBadge")
        self._draw_hwnd = _make_win("SkyDiveHudDraw")
        self._sub_hwnd = _make_win("SkyDiveHudSubtitle")
        self._affinity_ok = bool(aff_flags) and all(aff_flags)

        self._ready.set()
        if not self._ctrl_hwnd:
            return

        msg = _MSG()
        while u.GetMessageW(ctypes.byref(msg), 0, 0, 0) > 0:
            u.TranslateMessage(ctypes.byref(msg))
            u.DispatchMessageW(ctypes.byref(msg))


_HUD_SINGLETON: WindowsHudManager | None = None


def get_windows_hud() -> WindowsHudManager:
    global _HUD_SINGLETON
    if _HUD_SINGLETON is None:
        _HUD_SINGLETON = WindowsHudManager()
    return _HUD_SINGLETON


# Backward compatibility alias
get_windows_overlay = get_windows_hud
