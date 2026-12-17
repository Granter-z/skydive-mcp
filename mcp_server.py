#!/usr/bin/env python3
"""SkyDive MCP Server v4.2 — A11y+OCR Text-First Desktop Control, 4-in-1 Turn Fusion & Live Skydive HUD.

Zero API Key / Zero External LLM Calls — driven directly by ANY calling Agent's own default model:
1. `desktop_observe`:
   - `mode='a11y_diff'` (default, ~32ms): single-IPC native A11y semantic tree/diff (zero image tokens).
   - `mode='ocr'` (~30ms region / ~140ms window): native OS OCR (`Windows.Media.Ocr` / tesseract) returning
     compact clickable `[o1..oN]` text elements & semantic diffs (ZERO image tokens, ZERO host image offload!).
   - `mode='vision_zoom'` (~15ms): ultra-fast local high-res crop for opaque pixel/Canvas games.
   - `mode='hybrid'`: A11y + JPEG + optional Set-of-Mark annotations.
2. `desktop_act`: 4-in-1 single-turn atomic execution — optional inline `draw` & `subtitle` HUD, revision-guarded
   action batch (`click_element` supports A11y `[eN]` + OCR `[oN]`, `click`, `drag`, `type`, `key`, `scroll`,
   `wait` with `timeout_ms`/`ms`/`delay_ms`, `clipboard`, `command`), Win32 `WindowFromPoint` occlusion guard,
   high-risk `input_required` gate, AND inline post-action `verify_after='a11y_diff'|'ocr'|'vision_zoom'|'pixel'|'hybrid'|'none'`!
3. `desktop_draw`, `desktop_subtitle`, `desktop_indicator`, `desktop_app_control`, `desktop_emergency_stop`.
"""

from __future__ import annotations

import base64
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

# CRITICAL: Isolate JSON-RPC stdout from C-level / GTK / COM / library warnings before importing backends!
if sys.platform.startswith("linux"):
    os.environ.setdefault("DISPLAY", ":0")

_RPC_FD = os.dup(1)
os.dup2(2, 1)
_RPC_OUT = os.fdopen(_RPC_FD, "w", encoding="utf-8", newline="\n", buffering=1)

# Ensure UTF-8 JSON-RPC input on Windows (where default console codepage may be GBK/cp936)
if hasattr(sys.stdin, "reconfigure"):
    try:
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

APP_DIR = Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from backends import (  # noqa: E402
    capture_region_jpeg_mss,
    get_backend,
    normalize_key_combo,
    ocr_screen_region,
    region_visual_signature,
    signature_diff_ratio,
)
from desktop_state import get_state  # noqa: E402
import fast_actions  # noqa: E402

SUPPORTED_VERSIONS = ("2026-07-28", "2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
SERVER_INFO = {"name": "skydive-mcp", "version": "4.2.0"}

TOOLS: list[dict[str, Any]] = [
    {
        "name": "desktop_observe",
        "description": (
            "Observe the active or target window/desktop and mint a `revision_id`. "
            "TEXT-FIRST (ZERO image tokens, ZERO host image offload): "
            "`mode='a11y_diff'` (default, ~30ms native Accessibility Tree/diff with password redaction); "
            "`mode='ocr'` (~30ms region / ~140ms window native OS OCR returning clickable `[o1..oN]` text elements & diff — ideal for Canvas/web/video/games!). "
            "VISUAL FALLBACK: `mode='vision_zoom'` (~15ms tight local crop) or `mode='hybrid'` (A11y + JPEG + SoM)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "mode": {"type": "string", "enum": ["a11y_diff", "ocr", "hybrid", "vision_zoom"], "default": "a11y_diff"},
                "target_app": {"type": "string", "default": ""},
                "last_revision": {"type": "string", "default": ""},
                "query": {"type": "string", "default": ""},
                "region": {
                    "type": "object",
                    "properties": {
                        "x": {"type": "number"},
                        "y": {"type": "number"},
                        "width": {"type": "number"},
                        "height": {"type": "number"},
                    },
                },
                "annotate": {"type": "boolean", "default": False},
                "include_text": {"type": "boolean", "default": False},
                "include_a11y": {"type": "boolean", "description": "For vision_zoom: also run A11y inspect (default false for ~15ms crop speed).", "default": False},
                "max_elements": {"type": "integer", "default": 90, "minimum": 1, "maximum": 250},
                "monitor": {"type": "integer", "minimum": 0},
                "max_width": {"type": "integer", "default": 1280, "minimum": 320, "maximum": 2560},
                "quality": {"type": "integer", "default": 76, "minimum": 20, "maximum": 95},
                "draw_cursor": {"type": "boolean", "default": False},
            },
        },
    },
    {
        "name": "desktop_act",
        "description": (
            "4-in-1 single-turn atomic desktop execution: optional inline `draw` & `subtitle` HUD + revision-guarded "
            "action batch + Win32 `WindowFromPoint` occlusion check + high-risk `input_required` gate + automatic "
            "post-action verification (`verify_after='a11y_diff'|'ocr'|'vision_zoom'|'pixel'|'hybrid'|'none'`) in ONE call! "
            "Action ops: 'click_element' (by A11y ref `eN`, OCR ref `oN`, or name), 'click', 'drag', 'type', 'key', "
            "'scroll', 'wait' (accepts timeout_ms/ms/delay_ms), 'clipboard', 'command'."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "actions": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "op": {
                                "type": "string",
                                "enum": [
                                    "click_element",
                                    "click",
                                    "drag",
                                    "type",
                                    "key",
                                    "scroll",
                                    "wait",
                                    "clipboard",
                                    "command",
                                ],
                            },
                        },
                        "required": ["op"],
                    },
                    "minItems": 1,
                    "maxItems": 40,
                },
                "revision_id": {"type": "string", "default": ""},
                "target_app": {"type": "string", "default": ""},
                "coord_space": {"type": "string", "enum": ["window", "monitor"], "default": "window"},
                "check_occlusion": {"type": "boolean", "default": True},
                "verify_after": {
                    "type": "string",
                    "enum": ["a11y_diff", "ocr", "vision_zoom", "pixel", "hybrid", "none"],
                    "default": "a11y_diff",
                },
                "verify_region": {
                    "type": "object",
                    "description": "Optional 0..1000 normalized region {x, y, width, height} for verify_after='ocr' or 'vision_zoom'.",
                    "properties": {
                        "x": {"type": "number"},
                        "y": {"type": "number"},
                        "width": {"type": "number"},
                        "height": {"type": "number"},
                    },
                },
                "verify_query": {"type": "string", "description": "Optional text filter for verify_after='ocr'.", "default": ""},
                "verify_max_width": {"type": "integer", "default": 960, "minimum": 320, "maximum": 2560},
                "verify_quality": {"type": "integer", "default": 85, "minimum": 20, "maximum": 95},
                "draw": {
                    "type": "object",
                    "description": "Optional inline desktop_draw payload ({shapes, append?, undo?, clear?, ttl_ms?, normalized?, coord_space?}) rendered before actions in the same call.",
                },
                "subtitle": {
                    "type": "object",
                    "description": "Optional inline desktop_subtitle payload ({text, subtext?, speaker?, position?, font_size?, accent?, ttl_ms?, clear?}) rendered before actions in the same call.",
                },
                "settle_ms": {"type": "integer", "default": 80, "minimum": 0, "maximum": 3000},
                "stop_on_error": {"type": "boolean", "default": True},
                "confirm_dangerous": {"type": "boolean", "default": False},
                "status_label": {"type": "string", "description": "Optional custom label shown in the top SkyDive indicator pill during execution.", "default": ""},
            },
            "required": ["actions"],
        },
    },
    {
        "name": "desktop_draw",
        "description": (
            "Screen Brush Tool (32-bit anti-aliased neon HUD, click-through & invisible to AI captures via "
            "WDA_EXCLUDEFROMCAPTURE). Draw explanatory annotations for audiences OR beautiful artwork directly "
            "on screen! Supported shape types: 'circle', 'rect', 'rounded_rect', 'arrow', 'line', 'path' "
            "(polyline), 'curve' (smooth spline), 'star', 'heart', 'sparkle', 'check', 'cross', 'callout' "
            "(speech bubble pointing to a coordinate/ref with text), 'spotlight' (dim rest of screen except "
            "bright cutout around target), 'label'/'toast'. Supports `ref` (e.g. 'e8'), `glow`, `fill`, "
            "`append=true` (layer strokes), `undo=true`, `clear=true`, and `ttl_ms` (0 = stay until cleared)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "shapes": {
                    "type": "array",
                    "description": (
                        "Shapes to draw. Coordinates default to 0..1000 normalized on the monitor (or window if target_app is set). "
                        "Fields: type, ref?, x?, y?, x2?, y2?, width?, height?, radius?, points? ([[x,y],...]), "
                        "text?, color? (cyan/red/pink/purple/yellow/green/gold/white/#RRGGBB), fill?, fill_alpha?, "
                        "thickness?, alpha?, glow? (default true), closed?, points_count?, dim_alpha?."
                    ),
                    "items": {"type": "object"},
                    "default": [],
                },
                "append": {"type": "boolean", "description": "Keep previous strokes and add new ones (default: false).", "default": False},
                "undo": {"type": "boolean", "description": "Remove the last drawn stroke.", "default": False},
                "clear": {"type": "boolean", "description": "Clear the entire brush canvas.", "default": False},
                "ttl_ms": {"type": "integer", "description": "Auto-clear delay in ms (0 = keep until cleared; default: 6000).", "default": 6000, "minimum": 0, "maximum": 120000},
                "target_app": {"type": "string", "description": "Optional window ID or keyword when using window coordinates.", "default": ""},
                "coord_space": {"type": "string", "enum": ["monitor", "window"], "default": "monitor"},
                "normalized": {"type": "boolean", "default": True},
            },
        },
    },
    {
        "name": "desktop_subtitle",
        "description": (
            "Live Cinema Subtitle Bar on screen (click-through frosted dark-glass pill, invisible to AI captures "
            "via WDA_EXCLUDEFROMCAPTURE). Use this to answer the user visually on screen, narrate what you are "
            "doing step-by-step, or pair with future voice playback."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "Main subtitle text (Chinese/English, auto word-wrapped).", "default": ""},
                "subtext": {"type": "string", "description": "Optional secondary line (translation, step hint, progress).", "default": ""},
                "speaker": {"type": "string", "description": "Speaker badge label (default: 'SkyDive'; set '' to hide).", "default": "SkyDive"},
                "position": {"type": "string", "enum": ["bottom", "top", "center"], "default": "bottom"},
                "font_size": {"type": "integer", "default": 26, "minimum": 16, "maximum": 56},
                "accent": {"type": "string", "description": "Accent color (cyan/purple/pink/green/amber/gold/#RRGGBB).", "default": "cyan"},
                "ttl_ms": {"type": "integer", "description": "Auto-hide delay in ms (0 = keep until updated/cleared; default: 6500).", "default": 6500, "minimum": 0, "maximum": 120000},
                "clear": {"type": "boolean", "description": "Hide the subtitle bar immediately.", "default": False},
            },
        },
    },
    {
        "name": "desktop_indicator",
        "description": (
            "Control the SkyDive Execution Indicator HUD: an animated neon rainbow glow around the screen border "
            "and/or a top-center frosted-glass SkyDive emblem pill showing live status. Automatically activates "
            "whenever desktop_observe / desktop_act / desktop_app_control run, and is invisible to AI captures."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "style": {
                    "type": "string",
                    "enum": ["both", "border", "badge", "off"],
                    "description": "'both' (rainbow border + top SkyDive pill), 'border' only, 'badge' only, or 'off'.",
                },
                "active": {"type": "boolean", "description": "Turn indicator on or off immediately."},
                "status": {"type": "string", "description": "Live status label shown inside the top SkyDive pill."},
                "accent": {"type": "string", "description": "Pill accent color (cyan/purple/pink/green/amber/#RRGGBB)."},
                "auto_on_tool": {"type": "boolean", "description": "Automatically light up indicator during MCP tool calls (default: true)."},
                "ttl_ms": {"type": "integer", "description": "Auto-hide timeout in ms (0 = stay on until turned off; default: 0).", "default": 0, "minimum": 0, "maximum": 120000},
            },
        },
    },
    {
        "name": "desktop_app_control",
        "description": (
            "Manage desktop applications, windows, and session security policies: "
            "'list', 'launch', 'focus', 'minimize', 'maximize', 'restore', 'close', 'move_resize', 'open_url', or 'policy'."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["list", "launch", "focus", "minimize", "maximize", "restore", "close", "move_resize", "open_url", "policy"],
                },
                "target": {"type": "string", "default": ""},
                "x": {"type": "integer"},
                "y": {"type": "integer"},
                "width": {"type": "integer"},
                "height": {"type": "integer"},
                "allow_apps": {"type": "array", "items": {"type": "string"}},
                "block_apps": {"type": "array", "items": {"type": "string"}},
                "click_only_apps": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["action"],
        },
    },
    {
        "name": "desktop_emergency_stop",
        "description": (
            "Highest-priority instant kill switch: cancels in-flight desktop_act batches, invalidates all "
            "prior revision_ids, releases stuck modifier keys/mouse buttons, and clears all HUD layers "
            "(execution indicator, screen brush drawings, and subtitles)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "reason": {"type": "string", "default": "user_requested"},
            },
        },
    },
]


def _text_result(text: str, *, is_error: bool = False) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


def _resolve_target_window(target_app: str) -> str | None:
    t = target_app.strip()
    if not t:
        return None
    if t.lower().startswith("0x") or t.isdigit():
        return t
    tl = t.lower()
    for w in get_backend().list_windows():
        if tl in w.wm_class or tl in w.title.lower():
            return w.id
    return None


def _get_active_geo(coord_space: str, monitor: int | None, window_id: str | None) -> tuple[int, int, int, int]:
    backend = get_backend()
    if coord_space == "window":
        if window_id:
            w = backend.get_window_by_id(window_id)
            if w is not None and w.rect is not None:
                return w.rect
        top = backend.get_top_target_window()
        if top is not None:
            return (top[1], top[2], top[3], top[4])
    return backend.get_monitor_geo(monitor)


def _map_point(
    x: float,
    y: float,
    *,
    normalized: bool,
    coord_space: str,
    monitor: int | None,
    window_id: str | None,
) -> tuple[int, int]:
    if not normalized:
        return int(round(x)), int(round(y))
    gx, gy, gw, gh = _get_active_geo(coord_space, monitor, window_id)
    nx = max(0.0, min(1000.0, float(x)))
    ny = max(0.0, min(1000.0, float(y)))
    return (int(round(gx + (nx / 1000.0) * gw)), int(round(gy + (ny / 1000.0) * gh)))


def _compute_region_px(geo: tuple[int, int, int, int], reg: dict[str, Any] | None) -> tuple[int, int, int, int]:
    gx, gy, gw, gh = geo
    if not isinstance(reg, dict):
        return (gx, gy, gw, gh)
    rx = max(0.0, min(990.0, float(reg.get("x", 0))))
    ry = max(0.0, min(990.0, float(reg.get("y", 0))))
    rw = max(10.0, min(1000.0 - rx, float(reg.get("width", 400))))
    rh = max(10.0, min(1000.0 - ry, float(reg.get("height", 400))))
    cx = int(round(gx + (rx / 1000.0) * gw))
    cy = int(round(gy + (ry / 1000.0) * gh))
    cw = max(32, int(round((rw / 1000.0) * gw)))
    ch = max(32, int(round((rh / 1000.0) * gh)))
    return (cx, cy, cw, ch)


def _run_ocr_observation(
    win: Any,
    geo: tuple[int, int, int, int],
    reg: dict[str, Any] | None,
    *,
    last_revision: str | None = None,
    max_width: int = 1440,
    max_elements: int = 120,
    query: str = "",
) -> tuple[Any, str, str]:
    """Run native OS OCR on window or sub-region, mint revision with `[o1..oN]`, return (snap, text, engine)."""
    state = get_state()
    t0 = time.monotonic()
    cx, cy, cw, ch = _compute_region_px(geo, reg)
    elems, eng = ocr_screen_region(
        cx,
        cy,
        cw,
        ch,
        geo,
        max_width=max_width,
        max_elements=max_elements,
        query=query,
    )
    snap = state.record_observation(win, geo, elems, source="ocr")
    elapsed_ms = int((time.monotonic() - t0) * 1000)
    tag = f"OCR({eng}) {cw}x{ch}"
    text_out, _ = state.format_a11y_output(snap, last_revision=last_revision, elapsed_ms=elapsed_ms, extra_tag=tag)
    return (snap, text_out, eng)


def _apply_draw_payload(payload: dict[str, Any], *, default_wid: str | None = None) -> dict[str, Any]:
    backend = get_backend()
    state = get_state()

    if bool(payload.get("clear", False)):
        return backend.draw_screen([], clear=True)
    if bool(payload.get("undo", False)):
        return backend.draw_screen([], undo=True)

    raw_shapes = payload.get("shapes")
    if not isinstance(raw_shapes, list) or not raw_shapes:
        return {"ok": False, "error": "请提供 shapes 列表，或传 clear=true / undo=true"}

    target_app = str(payload.get("target_app") or "").strip()
    wid = _resolve_target_window(target_app) if target_app else default_wid
    coord_space = str(payload.get("coord_space", "window" if (target_app and wid) else "monitor")).lower().strip()
    normalized = bool(payload.get("normalized", True))
    append = bool(payload.get("append", False))
    ttl_ms = max(0, min(120000, int(payload.get("ttl_ms", 6000))))

    gx, gy, gw, gh = _get_active_geo(coord_space, None, wid)
    resolved: list[dict[str, Any]] = []

    for s in raw_shapes:
        if not isinstance(s, dict):
            continue
        stype = str(s.get("type", "circle")).lower().strip()
        item: dict[str, Any] = {
            "type": stype,
            "color": s.get("color", "cyan"),
            "thickness": int(s.get("thickness", 4)),
            "alpha": int(s.get("alpha", 245)),
            "glow": bool(s.get("glow", True)),
        }
        for opt_k in ("fill", "fill_alpha", "closed", "points_count", "inner_ratio", "dim_alpha", "font_size", "text"):
            if opt_k in s and s[opt_k] is not None:
                item[opt_k] = s[opt_k]

        if s.get("ref"):
            elem = state.resolve_ref(str(s["ref"]))
            if elem is not None:
                rx, ry, rw, rh = elem.rect
                cx, cy = rx + rw // 2, ry + rh // 2
                if stype in ("rect", "rounded_rect"):
                    item.update({"x": rx - 4, "y": ry - 4, "width": rw + 8, "height": rh + 8})
                elif stype == "spotlight":
                    item.update({"x": cx, "y": cy, "width": rw + 24, "height": rh + 24})
                elif stype in ("callout", "label", "toast"):
                    item.update({"x": cx, "y": ry, "text": str(s.get("text") or elem.name)})
                else:
                    item.update({"x": cx, "y": cy, "radius": int(s.get("radius", max(26, min(rw, rh) // 2 + 10)))})
                resolved.append(item)
                continue

        if stype in ("path", "curve") and isinstance(s.get("points"), list):
            mapped_pts = []
            for p in s["points"]:
                if isinstance(p, (list, tuple)) and len(p) >= 2:
                    px, py = _map_point(float(p[0]), float(p[1]), normalized=normalized, coord_space=coord_space, monitor=None, window_id=wid)
                    mapped_pts.append([px, py])
            if len(mapped_pts) >= 2:
                item["points"] = mapped_pts
                resolved.append(item)
            continue

        if "x" in s and "y" in s:
            px, py = _map_point(float(s["x"]), float(s["y"]), normalized=normalized, coord_space=coord_space, monitor=None, window_id=wid)
            item["x"] = px
            item["y"] = py
        else:
            continue

        if "x2" in s and "y2" in s:
            px2, py2 = _map_point(float(s["x2"]), float(s["y2"]), normalized=normalized, coord_space=coord_space, monitor=None, window_id=wid)
            item["x2"] = px2
            item["y2"] = py2

        if "width" in s and "height" in s:
            if normalized:
                item["width"] = int(round((float(s["width"]) / 1000.0) * gw))
                item["height"] = int(round((float(s["height"]) / 1000.0) * gh))
            else:
                item["width"] = int(s["width"])
                item["height"] = int(s["height"])

        if "radius" in s:
            item["radius"] = (
                int(round((float(s["radius"]) / 1000.0) * min(gw, gh)))
                if (normalized and float(s["radius"]) <= 500 and stype in ("star", "heart", "spotlight") and bool(s.get("normalized_radius", False)))
                else int(s["radius"])
            )

        resolved.append(item)

    return backend.draw_screen(resolved, append=append, ttl_ms=ttl_ms)


def _apply_subtitle_payload(payload: dict[str, Any]) -> dict[str, Any]:
    backend = get_backend()
    return backend.show_subtitle(
        text=str(payload.get("text") or ""),
        subtext=str(payload.get("subtext") or ""),
        speaker=str(payload.get("speaker", "SkyDive")),
        position=str(payload.get("position", "bottom")).lower().strip(),
        font_size=max(16, min(56, int(payload.get("font_size", 26)))),
        accent=str(payload.get("accent", "cyan")),
        ttl_ms=max(0, min(120000, int(payload.get("ttl_ms", 6500)))),
        clear=bool(payload.get("clear", False)),
    )


# ---- 1. desktop_observe ----


def _handle_desktop_observe(args: dict[str, Any]) -> dict[str, Any]:
    backend = get_backend()
    state = get_state()

    mode = str(args.get("mode", "a11y_diff")).lower().strip()
    if mode not in ("a11y_diff", "ocr", "hybrid", "vision_zoom"):
        return _text_result(f"不支持的 observe mode: {mode}", is_error=True)

    target_app = str(args.get("target_app") or "").strip()
    last_revision = str(args.get("last_revision") or "").strip() or None
    query = str(args.get("query") or "").strip()
    include_text = bool(args.get("include_text", False))
    include_a11y = bool(args.get("include_a11y", False))
    max_elements = max(1, min(250, int(args.get("max_elements", 90))))
    mon_raw = args.get("monitor")
    monitor = int(mon_raw) if mon_raw is not None else None
    max_width = max(320, min(2560, int(args.get("max_width", 1280 if mode == "ocr" else 1024))))
    quality = max(20, min(95, int(args.get("quality", 76))))
    annotate = bool(args.get("annotate", False))
    draw_cursor = bool(args.get("draw_cursor", False))

    backend.pulse_indicator(f"正在感知屏幕 ({target_app or mode})")

    t0 = time.monotonic()
    wid = _resolve_target_window(target_app) if target_app else None
    if target_app and not wid:
        return _text_result(f"未找到目标应用或窗口: {target_app}", is_error=True)

    if wid:
        backend.ensure_window_ready(wid)

    # Resolve window metadata cheaply without running UIA when mode is pure OCR or fast vision_zoom!
    if mode == "ocr":
        win = backend.get_window_by_id(wid) if wid else None
        if win is None:
            top = backend.get_top_target_window()
            if top is not None:
                win = backend.get_window_by_id(top[0])
        if win is not None:
            allowed, reason = state.check_app_allowed(win.wm_class, win.title)
            if not allowed:
                return _text_result(reason, is_error=True)
        geo = win.rect if (win and win.rect) else backend.get_monitor_geo(monitor)
        reg = args.get("region") if isinstance(args.get("region"), dict) else None
        _, text_ocr, eng = _run_ocr_observation(
            win,
            geo,
            reg,
            last_revision=last_revision,
            max_width=max_width,
            max_elements=max_elements,
            query=query,
        )
        if eng == "unavailable":
            return _text_result("本机未检测到可用原生 OCR 引擎（Windows 需 winrt OCR 包，Linux/macOS 需安装 tesseract）", is_error=True)
        return _text_result(text_ocr)

    if mode == "vision_zoom":
        reg = args.get("region")
        if not isinstance(reg, dict):
            return _text_result("vision_zoom 模式必须提供 region={x, y, width, height} (0..1000 归一化)", is_error=True)
        if include_a11y:
            win, elems = backend.inspect_elements(
                window_id=wid, max_elements=max_elements, include_text=include_text, include_patterns=False, query=query
            )
        else:
            win = backend.get_window_by_id(wid) if wid else None
            if win is None:
                top = backend.get_top_target_window()
                if top is not None:
                    win = backend.get_window_by_id(top[0])
            prev_snap = state.get_snapshot(None)
            elems = list(prev_snap.elements) if (prev_snap and win and prev_snap.window_id == win.id) else []
        if win is not None:
            allowed, reason = state.check_app_allowed(win.wm_class, win.title)
            if not allowed:
                return _text_result(reason, is_error=True)
        geo = win.rect if (win and win.rect) else backend.get_monitor_geo(monitor)
        snap = state.record_observation(win, geo, elems, source="a11y")
        cx, cy, cw, ch = _compute_region_px(geo, reg)
        cursor = backend.get_mouse_position() if draw_cursor else None
        jpg, img_sz = capture_region_jpeg_mss(
            cx, cy, cw, ch, max_width=max_width, quality=min(92, max(quality, 82)), cursor_pos=cursor
        )
        zoom_note = (
            f"ZOOM_GEO_PX: ({cx},{cy},{cw},{ch}) | IMG: {img_sz[0]}x{img_sz[1]} | "
            f"REV: {snap.revision_id} | TOTAL_MS: {int((time.monotonic() - t0) * 1000)}"
        )
        if include_a11y:
            text_tree, _ = state.format_a11y_output(snap, last_revision=last_revision, elapsed_ms=int((time.monotonic() - t0) * 1000))
            zoom_note = f"{zoom_note}\n{text_tree}"
        return {
            "content": [
                {"type": "image", "data": base64.b64encode(jpg).decode("ascii"), "mimeType": "image/jpeg"},
                {"type": "text", "text": zoom_note},
            ],
            "isError": False,
        }

    win, elems = backend.inspect_elements(
        window_id=wid,
        max_elements=max_elements,
        include_text=include_text,
        include_patterns=False,
        query=query,
    )
    if win is not None:
        allowed, reason = state.check_app_allowed(win.wm_class, win.title)
        if not allowed:
            return _text_result(reason, is_error=True)

    geo = win.rect if (win and win.rect) else backend.get_monitor_geo(monitor)
    snap = state.record_observation(win, geo, elems, source="a11y")
    elapsed_ms = int((time.monotonic() - t0) * 1000)

    text_tree, _ = state.format_a11y_output(snap, last_revision=last_revision, elapsed_ms=elapsed_ms)

    if mode == "a11y_diff":
        return _text_result(text_tree)

    jpg, cap_geo, img_sz = backend.capture_monitor_jpeg(
        monitor,
        max_width,
        quality,
        window_id=win.id if win else wid,
        draw_cursor=draw_cursor,
        annotations=elems[:60] if annotate else None,
    )
    hybrid_note = (
        f"HYBRID_CAPTURE: {cap_geo[2]}x{cap_geo[3]} -> {img_sz[0]}x{img_sz[1]} | "
        f"ANNOTATED={annotate} | TOTAL_MS={int((time.monotonic() - t0) * 1000)}"
    )
    return {
        "content": [
            {"type": "image", "data": base64.b64encode(jpg).decode("ascii"), "mimeType": "image/jpeg"},
            {"type": "text", "text": f"{hybrid_note}\n{text_tree}"},
        ],
        "isError": False,
    }


# ---- 2. desktop_act ----


def _exec_wait(step: dict[str, Any], active_wid: str | None) -> tuple[bool, Any, str | None]:
    backend = get_backend()
    wait_for = str(step.get("wait_for", "delay")).lower().strip()
    target = str(step.get("target") or "").strip()
    raw_to = step.get("timeout_ms")
    if raw_to is None:
        raw_to = step.get("ms")
    if raw_to is None:
        raw_to = step.get("delay_ms", 3000)
    timeout_ms = max(20, min(30000, int(raw_to)))
    t0 = time.monotonic()
    deadline = t0 + (timeout_ms / 1000.0)

    if wait_for == "delay":
        time.sleep(timeout_ms / 1000.0)
        return (True, {"waited_ms": int((time.monotonic() - t0) * 1000)}, active_wid)

    if wait_for == "window":
        tl = target.lower()
        while time.monotonic() < deadline:
            if get_state().cancel_event.is_set():
                return (False, "已被急停中断", active_wid)
            for w in backend.list_windows():
                if tl in w.wm_class or tl in w.title.lower():
                    return (True, {"found": True, "window": w.to_dict(), "ms": int((time.monotonic() - t0) * 1000)}, w.id)
            time.sleep(0.08)
        return (False, f"等待窗口超时 ({timeout_ms}ms): {target}", active_wid)

    if wait_for == "element":
        while time.monotonic() < deadline:
            if get_state().cancel_event.is_set():
                return (False, "已被急停中断", active_wid)
            _, elems = backend.inspect_elements(window_id=active_wid, max_elements=15, include_text=True, query=target)
            if elems:
                return (True, {"found": True, "element": elems[0].name, "ms": int((time.monotonic() - t0) * 1000)}, active_wid)
            time.sleep(0.1)
        return (False, f"等待控件超时 ({timeout_ms}ms): {target}", active_wid)

    if wait_for in ("screen_change", "screen_stable"):
        threshold = max(0.003, min(0.5, float(step.get("threshold", 0.015))))
        w = backend.get_window_by_id(active_wid) if active_wid else None
        geo = w.rect if (w and w.rect) else backend.get_monitor_geo(None)
        base_sig = region_visual_signature(*geo)

        if wait_for == "screen_change":
            while time.monotonic() < deadline:
                if get_state().cancel_event.is_set():
                    return (False, "已被急停中断", active_wid)
                time.sleep(0.06)
                diff = signature_diff_ratio(base_sig, region_visual_signature(*geo))
                if diff >= threshold:
                    return (True, {"changed": True, "diff": round(diff, 4), "ms": int((time.monotonic() - t0) * 1000)}, active_wid)
            return (True, {"changed": False, "ms": int((time.monotonic() - t0) * 1000)}, active_wid)

        stable_s = max(0.1, min(5.0, int(step.get("stable_ms", 300)) / 1000.0))
        prev_sig = base_sig
        stable_since = time.monotonic()
        while time.monotonic() < deadline:
            if get_state().cancel_event.is_set():
                return (False, "已被急停中断", active_wid)
            time.sleep(0.06)
            cur_sig = region_visual_signature(*geo)
            if signature_diff_ratio(prev_sig, cur_sig) >= threshold:
                prev_sig = cur_sig
                stable_since = time.monotonic()
            elif (time.monotonic() - stable_since) >= stable_s:
                return (True, {"stable": True, "ms": int((time.monotonic() - t0) * 1000)}, active_wid)
        return (True, {"stable": False, "ms": int((time.monotonic() - t0) * 1000)}, active_wid)

    return (False, f"不支持的 wait_for: {wait_for}", active_wid)


def _handle_desktop_act(args: dict[str, Any]) -> dict[str, Any]:
    backend = get_backend()
    state = get_state()
    state.clear_cancel()

    actions = args.get("actions")
    if not isinstance(actions, list) or not actions:
        return _text_result("actions 必须为非空数组", is_error=True)

    revision_id = str(args.get("revision_id") or "").strip() or None
    target_app = str(args.get("target_app") or "").strip()
    coord_space = str(args.get("coord_space", "window")).lower().strip()
    check_occ = bool(args.get("check_occlusion", True))
    verify_after = str(args.get("verify_after", "a11y_diff")).lower().strip()
    settle_ms = max(0, min(3000, int(args.get("settle_ms", 80))))
    stop_on_error = bool(args.get("stop_on_error", True))
    confirm_dangerous = bool(args.get("confirm_dangerous", False))
    status_label = str(args.get("status_label") or "").strip()

    first_op = str(actions[0].get("op", "act")) if isinstance(actions[0], dict) else "act"
    ind_label = status_label or (f"正在执行 {len(actions)} 步操作 ({first_op})" if len(actions) > 1 else f"正在执行: {first_op}")
    backend.pulse_indicator(ind_label)

    active_wid = _resolve_target_window(target_app) if target_app else None
    if target_app and not active_wid:
        return _text_result(f"未找到目标应用/窗口: {target_app}", is_error=True)

    snap_ref = state.get_snapshot(revision_id) if revision_id else state.get_snapshot(None)
    if active_wid is None and snap_ref is not None and snap_ref.window_id != "desktop":
        if backend.get_window_by_id(snap_ref.window_id) is not None:
            active_wid = snap_ref.window_id

    top_now = backend.get_top_target_window()
    current_fg_id = top_now[0] if top_now else None
    rev_ok, rev_msg = state.validate_revision(revision_id, current_window_id=active_wid or current_fg_id)
    if not rev_ok:
        return _text_result(
            json.dumps({"status": "stale_revision", "reason": rev_msg}, ensure_ascii=False),
            is_error=True,
        )

    if active_wid:
        backend.ensure_window_ready(active_wid)
    active_win_info = backend.get_window_by_id(active_wid) if active_wid else None
    if active_win_info is not None:
        allowed, reason = state.check_app_allowed(active_win_info.wm_class, active_win_info.title)
        if not allowed:
            return _text_result(reason, is_error=True)

    pre_geo = (
        active_win_info.rect
        if (active_win_info and active_win_info.rect)
        else backend.get_monitor_geo(None)
    )
    pre_sig = region_visual_signature(*pre_geo) if verify_after == "pixel" else b""

    # 4-in-1 Single-Turn Fusion: optionally render inline brush & subtitle BEFORE executing actions!
    hud_meta: dict[str, Any] = {}
    if isinstance(args.get("draw"), dict):
        hud_meta["draw"] = _apply_draw_payload(args["draw"], default_wid=active_wid)
    if isinstance(args.get("subtitle"), dict):
        hud_meta["subtitle"] = _apply_subtitle_payload(args["subtitle"])

    t0 = time.monotonic()
    step_logs: list[dict[str, Any]] = []
    any_error = False

    for idx, step in enumerate(actions):
        if state.cancel_event.is_set():
            step_logs.append({"step": idx, "ok": False, "error": "aborted_by_emergency_stop"})
            any_error = True
            break

        if not isinstance(step, dict):
            step_logs.append({"step": idx, "ok": False, "error": "step must be an object"})
            any_error = True
            if stop_on_error:
                break
            continue

        op = str(step.get("op", "")).lower().strip()
        wm_cls = active_win_info.wm_class if active_win_info else ""
        w_title = active_win_info.title if active_win_info else ""

        resolved_elem = None
        if op == "click_element" and step.get("ref"):
            resolved_elem = state.resolve_ref(str(step["ref"]), revision_id)

        safe_ok, safe_reason = state.check_action_safety(
            op,
            step,
            wm_class=wm_cls,
            title=w_title,
            target_elem=resolved_elem,
            confirm_dangerous=confirm_dangerous,
        )
        if not safe_ok:
            return _text_result(
                json.dumps(
                    {
                        "resultType": "input_required",
                        "status": "confirmation_required",
                        "step": idx,
                        "op": op,
                        "reason": safe_reason,
                        "hint": "请向用户确认后，带 confirm_dangerous=true 重新调用 desktop_act",
                    },
                    ensure_ascii=False,
                ),
                is_error=False,
            )

        st0 = time.monotonic()
        ok = False
        detail: Any = None

        try:
            if op == "click_element":
                ref = str(step.get("ref") or "").strip()
                name = str(step.get("name") or "").strip()
                role = str(step.get("role") or "").strip()
                index = max(0, int(step.get("index", 0)))
                act_kind = str(step.get("action") or "click").lower().strip()
                val = str(step.get("value") or "")

                elem = resolved_elem if ref else None
                if elem is None and ref:
                    detail = f"未找到引用控件 ref={ref}（请重新 desktop_observe）"
                elif elem is not None:
                    rx, ry, rw, rh = elem.rect
                    cx, cy = rx + rw // 2, ry + rh // 2
                    occ_ok, occ_reason = backend.check_occlusion(active_wid, cx, cy) if (check_occ and active_wid) else (True, "")
                    if not occ_ok:
                        detail = f"遮挡拦截: {occ_reason}"
                    elif act_kind == "set_value":
                        ok = backend.click(cx, cy, "left") and backend.send_key("ctrl+a") and backend.type_text(val, mode="auto")
                        detail = {"element": elem.name, "ref": elem.ref, "action": "set_value", "value": val}
                    else:
                        btn_e = "double" if act_kind == "double" else ("right" if act_kind == "right" else ("hover" if act_kind == "hover" else "left"))
                        ok = backend.click(cx, cy, btn_e)
                        detail = {"element": elem.name, "role": elem.role, "ref": elem.ref, "action": act_kind, "px": [cx, cy]}
                elif name:
                    hit = backend.interact_element(
                        name=name, role=role, index=index, action=act_kind, value=val, window_id=active_wid
                    )
                    if hit is not None:
                        ok = True
                        detail = hit
                    else:
                        # Fallback: match against latest OCR/A11y snapshot elements by text substring!
                        fb_elem = state.find_element_by_name(name, revision_id, index=index)
                        if fb_elem is not None:
                            rx, ry, rw, rh = fb_elem.rect
                            cx, cy = rx + rw // 2, ry + rh // 2
                            occ_ok, occ_reason = backend.check_occlusion(active_wid, cx, cy) if (check_occ and active_wid) else (True, "")
                            if not occ_ok:
                                detail = f"遮挡拦截: {occ_reason}"
                            elif act_kind == "set_value":
                                ok = backend.click(cx, cy, "left") and backend.send_key("ctrl+a") and backend.type_text(val, mode="auto")
                                detail = {"element": fb_elem.name, "ref": fb_elem.ref, "source": "snapshot", "action": "set_value", "value": val}
                            else:
                                btn_e = "double" if act_kind == "double" else ("right" if act_kind == "right" else ("hover" if act_kind == "hover" else "left"))
                                ok = backend.click(cx, cy, btn_e)
                                detail = {"element": fb_elem.name, "role": fb_elem.role, "ref": fb_elem.ref, "source": "snapshot", "action": act_kind, "px": [cx, cy]}
                        else:
                            detail = f"未找到可见控件「{name}」"
                else:
                    detail = "click_element 必须提供 ref 或 name"

            elif op == "click":
                sx, sy = _map_point(
                    float(step["x"]),
                    float(step["y"]),
                    normalized=bool(step.get("normalized", True)),
                    coord_space=str(step.get("coord_space", coord_space)).lower().strip(),
                    monitor=int(step["monitor"]) if step.get("monitor") is not None else None,
                    window_id=active_wid,
                )
                btn = str(step.get("button", "left")).lower().strip()
                mods = step.get("modifiers") if isinstance(step.get("modifiers"), list) else None
                occ_ok, occ_reason = backend.check_occlusion(active_wid, sx, sy) if (check_occ and active_wid and btn != "hover") else (True, "")
                if not occ_ok:
                    detail = f"遮挡拦截: {occ_reason}"
                else:
                    ok = backend.click(sx, sy, btn, modifiers=mods)
                    detail = {"clicked": btn, "px": [sx, sy]}

            elif op == "drag":
                norm = bool(step.get("normalized", True))
                cs = str(step.get("coord_space", coord_space)).lower().strip()
                mon = int(step["monitor"]) if step.get("monitor") is not None else None
                sx1, sy1 = _map_point(float(step["x1"]), float(step["y1"]), normalized=norm, coord_space=cs, monitor=mon, window_id=active_wid)
                sx2, sy2 = _map_point(float(step["x2"]), float(step["y2"]), normalized=norm, coord_space=cs, monitor=mon, window_id=active_wid)
                occ_ok, occ_reason = backend.check_occlusion(active_wid, sx1, sy1) if (check_occ and active_wid) else (True, "")
                if not occ_ok:
                    detail = f"拖拽起点被遮挡: {occ_reason}"
                else:
                    ok = backend.drag(
                        sx1, sy1, sx2, sy2,
                        button=str(step.get("button", "left")).lower(),
                        duration_ms=max(30, min(5000, int(step.get("duration_ms", 180)))),
                        steps=max(2, min(200, int(step.get("steps", 16)))),
                    )
                    detail = {"dragged": [sx1, sy1, sx2, sy2]}

            elif op == "type":
                txt = str(step.get("text", ""))
                mode = str(step.get("mode", "auto")).lower().strip()
                ok = backend.type_text(txt, mode=mode, preserve_clipboard=bool(step.get("preserve_clipboard", True)))
                if ok and bool(step.get("press_enter", False)):
                    time.sleep(0.025)
                    backend.send_key("Return")
                detail = {"typed_chars": len(txt), "enter": bool(step.get("press_enter", False))}

            elif op == "key":
                norm_k = normalize_key_combo(step.get("combo", ""))
                rep = max(1, min(20, int(step.get("repeat", 1))))
                if norm_k:
                    ok = True
                    for r_i in range(rep):
                        if not backend.send_key(norm_k):
                            ok = False
                            break
                        if r_i + 1 < rep:
                            time.sleep(0.03)
                    detail = {"key": norm_k, "repeat": rep}
                else:
                    detail = f"无效按键: {step.get('combo')}"

            elif op == "scroll":
                direction = str(step.get("direction", "down")).lower().strip()
                steps_n = max(1, min(20, int(step.get("steps", 6))))
                sx_s: int | None = None
                sy_s: int | None = None
                if step.get("x") is not None and step.get("y") is not None:
                    sx_s, sy_s = _map_point(
                        float(step["x"]),
                        float(step["y"]),
                        normalized=bool(step.get("normalized", True)),
                        coord_space=str(step.get("coord_space", coord_space)).lower().strip(),
                        monitor=int(step["monitor"]) if step.get("monitor") is not None else None,
                        window_id=active_wid,
                    )
                ok = backend.scroll(direction, steps=steps_n, x=sx_s, y=sy_s)
                detail = {"scroll": direction, "steps": steps_n}

            elif op == "wait":
                ok, detail, new_wid = _exec_wait(step, active_wid)
                if new_wid and new_wid != active_wid:
                    active_wid = new_wid
                    active_win_info = backend.get_window_by_id(active_wid)

            elif op == "clipboard":
                cact = str(step.get("action", "get")).lower().strip()
                if cact == "get":
                    ok = True
                    detail = {"text": backend.get_clipboard()}
                elif cact == "set":
                    ok = backend.set_clipboard(str(step.get("text", "")))
                    detail = {"copied_chars": len(str(step.get("text", "")))}
                else:
                    detail = f"不支持的 clipboard action: {cact}"

            elif op == "command":
                fast = fast_actions.try_fast_action(str(step.get("command", "")))
                if fast is not None:
                    ok = True
                    detail = {"kind": fast.kind, "feedback": fast.feedback}
                else:
                    detail = "未命中本地宏指令"
            else:
                detail = f"不支持的 op: {op}"
        except Exception as exc:
            ok = False
            detail = str(exc)

        step_logs.append({"step": idx, "op": op, "ok": ok, "ms": int((time.monotonic() - st0) * 1000), "detail": detail})
        if not ok:
            any_error = True
            if stop_on_error:
                break

    act_ms = int((time.monotonic() - t0) * 1000)

    if settle_ms > 0 and verify_after != "none":
        time.sleep(settle_ms / 1000.0)

    content: list[dict[str, Any]] = []
    meta_out: dict[str, Any] = {
        "ok": not any_error,
        "completed": len(step_logs),
        "total": len(actions),
        "act_ms": act_ms,
        "steps": step_logs,
    }
    if hud_meta:
        meta_out["hud"] = hud_meta

    verify_region = args.get("verify_region") if isinstance(args.get("verify_region"), dict) else None
    verify_query = str(args.get("verify_query") or "").strip()
    verify_max_w = max(320, min(2560, int(args.get("verify_max_width", 960))))
    verify_qual = max(20, min(95, int(args.get("verify_quality", 85))))

    if verify_after in ("a11y_diff", "hybrid"):
        vt0 = time.monotonic()
        shot_wid = active_wid if (active_wid and backend.get_window_by_id(active_wid) is not None) else None
        win_after, elems_after = backend.inspect_elements(window_id=shot_wid, max_elements=90, include_text=False)
        geo_after = win_after.rect if (win_after and win_after.rect) else backend.get_monitor_geo(None)
        new_snap = state.record_observation(win_after, geo_after, elems_after, source="a11y")
        diff_txt, _ = state.format_a11y_output(
            new_snap,
            last_revision=revision_id or (snap_ref.revision_id if snap_ref else None),
            elapsed_ms=int((time.monotonic() - vt0) * 1000),
        )
        meta_out["new_revision_id"] = new_snap.revision_id
        if verify_after == "hybrid":
            jpg, _, _ = backend.capture_monitor_jpeg(window_id=win_after.id if win_after else shot_wid, max_width=verify_max_w, quality=verify_qual)
            content.append({"type": "image", "data": base64.b64encode(jpg).decode("ascii"), "mimeType": "image/jpeg"})
        content.append({"type": "text", "text": json.dumps(meta_out, ensure_ascii=False) + "\n" + diff_txt})
    elif verify_after == "ocr":
        shot_wid = active_wid if (active_wid and backend.get_window_by_id(active_wid) is not None) else None
        win_after = backend.get_window_by_id(shot_wid) if shot_wid else None
        geo_after = win_after.rect if (win_after and win_after.rect) else backend.get_monitor_geo(None)
        new_snap, ocr_txt, eng = _run_ocr_observation(
            win_after,
            geo_after,
            verify_region,
            last_revision=revision_id or (snap_ref.revision_id if snap_ref else None),
            max_width=max(verify_max_w, 1280),
            max_elements=120,
            query=verify_query,
        )
        meta_out["new_revision_id"] = new_snap.revision_id
        meta_out["ocr_engine"] = eng
        content.append({"type": "text", "text": json.dumps(meta_out, ensure_ascii=False) + "\n" + ocr_txt})
    elif verify_after == "vision_zoom":
        vt0 = time.monotonic()
        shot_wid = active_wid if (active_wid and backend.get_window_by_id(active_wid) is not None) else None
        win_after = backend.get_window_by_id(shot_wid) if shot_wid else None
        geo_after = win_after.rect if (win_after and win_after.rect) else backend.get_monitor_geo(None)
        prev_elems = list(snap_ref.elements) if (snap_ref and win_after and snap_ref.window_id == win_after.id) else []
        new_snap = state.record_observation(win_after, geo_after, prev_elems, source="a11y")
        cx, cy, cw, ch = _compute_region_px(geo_after, verify_region)
        jpg, img_sz = capture_region_jpeg_mss(cx, cy, cw, ch, max_width=verify_max_w, quality=verify_qual)
        meta_out["new_revision_id"] = new_snap.revision_id
        meta_out["zoom_geo_px"] = [cx, cy, cw, ch]
        meta_out["zoom_img_sz"] = [img_sz[0], img_sz[1]]
        meta_out["verify_ms"] = int((time.monotonic() - vt0) * 1000)
        content.append({"type": "image", "data": base64.b64encode(jpg).decode("ascii"), "mimeType": "image/jpeg"})
        content.append({"type": "text", "text": json.dumps(meta_out, ensure_ascii=False)})
    elif verify_after == "pixel":
        post_sig = region_visual_signature(*pre_geo)
        pdiff = round(signature_diff_ratio(pre_sig, post_sig), 4)
        meta_out["pixel_diff"] = pdiff
        meta_out["screen_changed"] = pdiff >= 0.005
        content.append({"type": "text", "text": json.dumps(meta_out, ensure_ascii=False)})
    else:
        content.append({"type": "text", "text": json.dumps(meta_out, ensure_ascii=False)})

    return {"content": content, "isError": any_error}


# ---- 3. desktop_draw (Screen Brush) ----


def _handle_desktop_draw(args: dict[str, Any]) -> dict[str, Any]:
    res = _apply_draw_payload(args)
    return _text_result(json.dumps(res, ensure_ascii=False), is_error=not res.get("ok", False))


# ---- 4. desktop_subtitle ----


def _handle_desktop_subtitle(args: dict[str, Any]) -> dict[str, Any]:
    res = _apply_subtitle_payload(args)
    return _text_result(json.dumps(res, ensure_ascii=False), is_error=not res.get("ok", False))


# ---- 5. desktop_indicator ----


def _handle_desktop_indicator(args: dict[str, Any]) -> dict[str, Any]:
    backend = get_backend()
    style = str(args["style"]).lower().strip() if "style" in args and args["style"] is not None else None
    if style is not None and style not in ("both", "border", "badge", "off"):
        return _text_result(f"不支持的 indicator style: {style}", is_error=True)

    active = bool(args["active"]) if "active" in args and args["active"] is not None else None
    status = str(args["status"]) if "status" in args and args["status"] is not None else None
    accent = str(args["accent"]) if "accent" in args and args["accent"] is not None else None
    auto_on_tool = bool(args["auto_on_tool"]) if "auto_on_tool" in args and args["auto_on_tool"] is not None else None
    ttl_ms = max(0, min(120000, int(args.get("ttl_ms", 0))))

    res = backend.configure_indicator(
        style=style,
        active=active,
        status=status,
        accent=accent,
        auto_on_tool=auto_on_tool,
        ttl_ms=ttl_ms,
    )
    return _text_result(json.dumps(res, ensure_ascii=False), is_error=not res.get("ok", False))


# ---- 6. desktop_app_control ----


def _handle_desktop_app_control(args: dict[str, Any]) -> dict[str, Any]:
    backend = get_backend()
    state = get_state()
    action = str(args.get("action", "")).lower().strip()
    target = str(args.get("target", "")).strip()

    if action != "list" and action != "policy":
        backend.pulse_indicator(f"窗口操控: {action} {target[:16]}")

    if action == "list":
        return _text_result(
            json.dumps(
                {
                    "platform": backend.platform_name,
                    "windows": [w.to_dict() for w in backend.list_windows()],
                    "monitors": [m.to_dict() for m in backend.list_monitors()],
                },
                ensure_ascii=False,
            )
        )

    if action == "policy":
        if isinstance(args.get("allow_apps"), list):
            state.allowed_apps = {str(x).strip().lower() for x in args["allow_apps"] if str(x).strip()}
        if isinstance(args.get("block_apps"), list):
            state.blocked_apps = {str(x).strip().lower() for x in args["block_apps"] if str(x).strip()}
        if isinstance(args.get("click_only_apps"), list):
            state.click_only_apps = {str(x).strip().lower() for x in args["click_only_apps"] if str(x).strip()}
        return _text_result(
            json.dumps(
                {
                    "allow_apps": sorted(state.allowed_apps),
                    "block_apps": sorted(state.blocked_apps),
                    "click_only_apps": sorted(state.click_only_apps),
                },
                ensure_ascii=False,
            )
        )

    if action == "launch":
        if not target:
            return _text_result("launch 必须提供 target（应用名、命令或 URI）", is_error=True)
        if backend.launch_app(target):
            return _text_result(json.dumps({"launched": target}, ensure_ascii=False))
        return _text_result(f"启动应用失败: {target}", is_error=True)

    if action == "open_url":
        if not target.startswith(("http://", "https://")):
            return _text_result("open_url 需要 http:// 或 https:// 开头的网址", is_error=True)
        if backend.open_url(target):
            return _text_result(json.dumps({"opened_url": target}, ensure_ascii=False))
        return _text_result(f"打开网址失败: {target}", is_error=True)

    if action == "focus":
        wid = _resolve_target_window(target)
        if not wid:
            return _text_result(f"未找到匹配窗口: {target}", is_error=True)
        if backend.focus_window_by_id(wid):
            return _text_result(json.dumps({"focused": wid}, ensure_ascii=False))
        return _text_result(f"无法激活窗口: {wid}", is_error=True)

    if action in ("minimize", "maximize", "restore", "close"):
        wid = _resolve_target_window(target)
        if not wid:
            return _text_result(f"未找到匹配窗口: {target}", is_error=True)
        fn = {
            "minimize": backend.minimize_window,
            "maximize": backend.maximize_window,
            "restore": backend.restore_window,
            "close": backend.close_window_by_id,
        }[action]
        if fn(wid):
            return _text_result(json.dumps({"action": action, "window_id": wid}, ensure_ascii=False))
        return _text_result(f"{action} 操作失败: {wid}", is_error=True)

    if action == "move_resize":
        wid = _resolve_target_window(target)
        if not wid:
            return _text_result(f"未找到匹配窗口: {target}", is_error=True)
        for k in ("x", "y", "width", "height"):
            if k not in args:
                return _text_result("move_resize 必须提供 x, y, width, height", is_error=True)
        ok = backend.move_resize_window(wid, int(args["x"]), int(args["y"]), int(args["width"]), int(args["height"]))
        if ok:
            return _text_result(
                json.dumps(
                    {"moved_resized": wid, "rect": {k: int(args[k]) for k in ("x", "y", "width", "height")}},
                    ensure_ascii=False,
                )
            )
        return _text_result(f"move_resize 失败: {wid}", is_error=True)

    return _text_result(f"不支持的 action: {action}", is_error=True)


# ---- 7. desktop_emergency_stop ----


def _handle_desktop_emergency_stop(args: dict[str, Any]) -> dict[str, Any]:
    backend = get_backend()
    state = get_state()
    reason = str(args.get("reason") or "user_requested")
    new_rev = state.trigger_emergency_stop()
    backend.release_all_modifiers()
    backend.clear_overlay()
    return _text_result(
        json.dumps(
            {
                "stopped": True,
                "reason": reason,
                "invalidated_before_revision": new_rev,
                "modifiers_released": True,
                "hud_cleared": True,
            },
            ensure_ascii=False,
        )
    )


TOOL_HANDLERS = {
    "desktop_observe": _handle_desktop_observe,
    "desktop_act": _handle_desktop_act,
    "desktop_draw": _handle_desktop_draw,
    "desktop_subtitle": _handle_desktop_subtitle,
    "desktop_indicator": _handle_desktop_indicator,
    "desktop_app_control": _handle_desktop_app_control,
    "desktop_emergency_stop": _handle_desktop_emergency_stop,
}


def _send_json(payload: dict[str, Any]) -> None:
    _RPC_OUT.write(json.dumps(payload, ensure_ascii=False) + "\n")
    _RPC_OUT.flush()


def _send_result(req_id: Any, result: dict[str, Any]) -> None:
    _send_json({"jsonrpc": "2.0", "id": req_id, "result": result})


def _send_error(req_id: Any, code: int, message: str) -> None:
    _send_json({"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}})


def _dispatch_request(msg: dict[str, Any]) -> None:
    method = msg.get("method")
    req_id = msg.get("id")

    if req_id is None:
        return

    params = msg.get("params") or {}
    if not isinstance(params, dict):
        _send_error(req_id, -32602, "Invalid params: must be an object")
        return

    if method in ("initialize", "server/discover"):
        req_ver = str(params.get("protocolVersion", ""))
        ver = req_ver if req_ver in SUPPORTED_VERSIONS else "2025-11-25"
        _send_result(
            req_id,
            {
                "protocolVersion": ver,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": SERVER_INFO,
            },
        )
        return

    if method == "ping":
        _send_result(req_id, {})
        return

    if method == "tools/list":
        _send_result(req_id, {"tools": TOOLS})
        return

    if method == "tools/call":
        name = params.get("name")
        arguments = params.get("arguments") or {}
        if not isinstance(name, str) or name not in TOOL_HANDLERS:
            _send_result(req_id, _text_result(f"未知工具: {name}", is_error=True))
            return
        if not isinstance(arguments, dict):
            _send_result(req_id, _text_result("arguments 必须为 JSON 对象", is_error=True))
            return
        try:
            res = TOOL_HANDLERS[name](arguments)
        except Exception as exc:
            res = _text_result(f"工具执行异常 ({name}): {exc}", is_error=True)
        _send_result(req_id, res)
        return

    _send_error(req_id, -32601, f"Method not found: {method}")


def main() -> int:
    get_backend()
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as exc:
            _send_error(None, -32700, f"Parse error: {exc}")
            continue
        if not isinstance(msg, dict):
            _send_error(None, -32600, "Invalid Request")
            continue
        _dispatch_request(msg)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
