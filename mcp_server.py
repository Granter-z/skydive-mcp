#!/usr/bin/env python3
"""SkyDive MCP Server v3.1 (Turbo) — Zero-API-key, OpenAI-SDK-speed cross-platform OS Eyes & Hands.

Speed architecture:
- Atomic `desktop_batch`: Execute entire multi-step action sequences (launch -> wait -> click -> type ->
  scroll -> drag -> click_element) in ONE single MCP tool call at native OS speed, returning the final
  screenshot (with optional Set-of-Mark `[e1..eN]` boxes) in the same response. Cuts 5-10 LLM turns down to 1!
- Set-of-Mark (`annotate=true`): Overlay numbered `[e1..eN]` tags on screenshots + return element refs in 1 turn.
- Smart visual waits (`wait_for="screen_change" | "screen_stable"`): Instant pixel-diff polling (~10ms/frame)
  replaces blind multi-second sleeps.
- Sub-25ms hot paths: Thread-local persistent `mss`, O(1) HWND lookup, zero-sleep focus fast path,
  single-syscall batched `KEYEVENTF_UNICODE` typing, lazy UIA pattern fetching.
- Zero API Key / Zero external LLM calls: Driven directly by the calling Agent's own default model.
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
    get_backend,
    normalize_key_combo,
    region_visual_signature,
    signature_diff_ratio,
)
import fast_actions  # noqa: E402

SUPPORTED_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
SERVER_INFO = {"name": "skydive-mcp", "version": "3.1.0"}

TOOLS: list[dict[str, Any]] = [
    {
        "name": "desktop_batch",
        "description": (
            "FASTEST TOOL (OpenAI Computer-Use style): Execute an ordered sequence of desktop actions in ONE "
            "single call at native OS speed (<10ms per action) instead of one LLM turn per click/type/scroll! "
            "Optionally returns the updated screenshot (and Set-of-Mark [e1..eN] labels) in the same response. "
            "PREFER desktop_batch whenever chaining 2+ actions (e.g. click search -> type -> press enter -> "
            "wait screen_change -> screenshot; or like -> favorite -> scroll down -> screenshot)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "actions": {
                    "type": "array",
                    "description": (
                        "Ordered action objects. Each has `op` in: "
                        "'click', 'drag', 'type', 'key', 'scroll', 'click_element', 'window', 'wait', 'clipboard', 'command', "
                        "plus the same fields as the corresponding single tool."
                    ),
                    "items": {
                        "type": "object",
                        "properties": {
                            "op": {
                                "type": "string",
                                "enum": [
                                    "click",
                                    "drag",
                                    "type",
                                    "key",
                                    "scroll",
                                    "click_element",
                                    "window",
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
                "window_id": {
                    "type": "string",
                    "description": "Default target window ID inherited by all steps (auto-binds if a wait(window) step finds one).",
                },
                "coord_space": {
                    "type": "string",
                    "enum": ["monitor", "window"],
                    "description": "Default coordinate space inherited by click/drag/scroll steps (default: 'monitor').",
                    "default": "monitor",
                },
                "stop_on_error": {
                    "type": "boolean",
                    "description": "Abort remaining actions if a step fails (default: true).",
                    "default": True,
                },
                "screenshot_after": {
                    "type": "boolean",
                    "description": "Capture and return the resulting screenshot in this same response (default: true).",
                    "default": True,
                },
                "annotate": {
                    "type": "boolean",
                    "description": "Overlay Set-of-Mark [e1..eN] tags and return element refs on screenshot_after (default: false).",
                    "default": False,
                },
                "settle_ms": {
                    "type": "integer",
                    "description": "Brief settle delay in ms before capturing screenshot_after (default: 100).",
                    "default": 100,
                    "minimum": 0,
                    "maximum": 3000,
                },
                "max_width": {"type": "integer", "default": 1024, "minimum": 320, "maximum": 2560},
                "quality": {"type": "integer", "default": 72, "minimum": 20, "maximum": 95},
            },
            "required": ["actions"],
        },
    },
    {
        "name": "desktop_screenshot",
        "description": (
            "Capture a live desktop screenshot (~20ms) of a monitor OR cropped to a specific window_id. "
            "Set `annotate=true` for Set-of-Mark mode: overlays numbered `[e1..eN]` bounding boxes directly on "
            "the image and returns their exact element list so you can click by `ref` without guessing pixels."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "monitor": {"type": "integer", "minimum": 0},
                "window_id": {"type": "string", "description": "Optional window ID to focus and crop capture to."},
                "annotate": {
                    "type": "boolean",
                    "description": "Draw Set-of-Mark [e1..eN] tags on visible interactive UI elements and return ref map (default: false).",
                    "default": False,
                },
                "max_elements": {"type": "integer", "default": 60, "minimum": 1, "maximum": 150},
                "max_width": {"type": "integer", "default": 1024, "minimum": 320, "maximum": 2560},
                "quality": {"type": "integer", "default": 72, "minimum": 20, "maximum": 95},
                "draw_cursor": {"type": "boolean", "default": False},
            },
        },
    },
    {
        "name": "desktop_inspect",
        "description": (
            "Inspect the live semantic UI accessibility tree of the active or target window "
            "(Windows UIA / Linux AT-SPI2 / macOS AX). Returns interactive controls with short `ref` IDs "
            "(e1, e2, ...), roles, localized names, and 0..1000 centers."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "window_id": {"type": "string"},
                "query": {"type": "string", "default": ""},
                "max_elements": {"type": "integer", "default": 100, "minimum": 1, "maximum": 300},
                "include_text": {"type": "boolean", "default": False},
                "include_patterns": {
                    "type": "boolean",
                    "description": "Also query UIA/AX patterns & values (slower; default: false for max speed).",
                    "default": False,
                },
            },
        },
    },
    {
        "name": "desktop_click",
        "description": (
            "Click or hover at screen coordinates (0..1000 normalized by default). Supports left/double/right/middle/hover, "
            "modifiers, window_id focus-lock, and optional `screenshot_after=true` to avoid an extra round-trip."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "x": {"type": "number"},
                "y": {"type": "number"},
                "button": {"type": "string", "enum": ["left", "double", "right", "middle", "hover"], "default": "left"},
                "modifiers": {"type": "array", "items": {"type": "string", "enum": ["ctrl", "shift", "alt", "super"]}},
                "normalized": {"type": "boolean", "default": True},
                "coord_space": {"type": "string", "enum": ["monitor", "window"], "default": "monitor"},
                "monitor": {"type": "integer", "minimum": 0},
                "window_id": {"type": "string"},
                "screenshot_after": {"type": "boolean", "default": False},
                "annotate": {"type": "boolean", "default": False},
                "settle_ms": {"type": "integer", "default": 120, "minimum": 0, "maximum": 3000},
            },
            "required": ["x", "y"],
        },
    },
    {
        "name": "desktop_drag",
        "description": (
            "Smoothly press and drag from (x1, y1) to (x2, y2). Essential for drawing (Paint/Figma), "
            "moving sliders, dragging windows by titlebar, drag-and-drop, and text selection."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "x1": {"type": "number"},
                "y1": {"type": "number"},
                "x2": {"type": "number"},
                "y2": {"type": "number"},
                "button": {"type": "string", "enum": ["left", "right"], "default": "left"},
                "duration_ms": {"type": "integer", "default": 180, "minimum": 30, "maximum": 5000},
                "steps": {"type": "integer", "default": 16, "minimum": 2, "maximum": 200},
                "normalized": {"type": "boolean", "default": True},
                "coord_space": {"type": "string", "enum": ["monitor", "window"], "default": "monitor"},
                "monitor": {"type": "integer", "minimum": 0},
                "window_id": {"type": "string"},
                "screenshot_after": {"type": "boolean", "default": False},
            },
            "required": ["x1", "y1", "x2", "y2"],
        },
    },
    {
        "name": "desktop_click_element",
        "description": (
            "Interact with a visible UI control by `ref` (from desktop_inspect or annotated screenshot) or `name` "
            "(+ optional `role`/`index`). Supports click, double, right, hover, focus, set_value."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "ref": {"type": "string"},
                "role": {"type": "string"},
                "index": {"type": "integer", "default": 0, "minimum": 0},
                "action": {"type": "string", "enum": ["click", "double", "right", "hover", "focus", "set_value"], "default": "click"},
                "value": {"type": "string"},
                "window_id": {"type": "string"},
                "screenshot_after": {"type": "boolean", "default": False},
                "annotate": {"type": "boolean", "default": False},
                "settle_ms": {"type": "integer", "default": 120, "minimum": 0, "maximum": 3000},
            },
        },
    },
    {
        "name": "desktop_type",
        "description": (
            "Ultra-fast dual-mode UTF-8 typing (<3ms batched KEYEVENTF_UNICODE keystrokes OR clipboard-preserving paste). "
            "Works in apps that block/hijack Ctrl+V (Calculator, Paint, password fields) and handles Emoji/CJK/newlines."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string"},
                "mode": {"type": "string", "enum": ["auto", "keystroke", "clipboard"], "default": "auto"},
                "press_enter": {"type": "boolean", "default": False},
                "preserve_clipboard": {"type": "boolean", "default": True},
                "window_id": {"type": "string"},
                "screenshot_after": {"type": "boolean", "default": False},
                "settle_ms": {"type": "integer", "default": 120, "minimum": 0, "maximum": 3000},
            },
            "required": ["text"],
        },
    },
    {
        "name": "desktop_key",
        "description": "Send a key or hotkey combo (e.g. 'Return', 'Escape', 'ctrl+l', 'ctrl+c', 'super+r', 'Down', 'Up', 'z', 'c').",
        "inputSchema": {
            "type": "object",
            "properties": {
                "combo": {"type": "string"},
                "repeat": {"type": "integer", "default": 1, "minimum": 1, "maximum": 20},
                "window_id": {"type": "string"},
                "screenshot_after": {"type": "boolean", "default": False},
                "settle_ms": {"type": "integer", "default": 120, "minimum": 0, "maximum": 3000},
            },
            "required": ["combo"],
        },
    },
    {
        "name": "desktop_scroll",
        "description": "Fast 4-way scroll ('down', 'up', 'left', 'right') in the target window or at an optional coordinate.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "direction": {"type": "string", "enum": ["down", "up", "left", "right"]},
                "steps": {"type": "integer", "default": 6, "minimum": 1, "maximum": 20},
                "x": {"type": "number"},
                "y": {"type": "number"},
                "coord_space": {"type": "string", "enum": ["monitor", "window"], "default": "monitor"},
                "monitor": {"type": "integer", "minimum": 0},
                "window_id": {"type": "string"},
                "screenshot_after": {"type": "boolean", "default": False},
                "settle_ms": {"type": "integer", "default": 150, "minimum": 0, "maximum": 3000},
            },
            "required": ["direction"],
        },
    },
    {
        "name": "desktop_windows",
        "description": (
            "Full desktop window & app orchestration: list, focus, launch (any app/exe/CLI/URI), open_url, "
            "minimize, maximize, restore, close, or move_resize."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["list", "focus", "launch", "open_url", "minimize", "maximize", "restore", "close", "move_resize"],
                },
                "target": {"type": "string", "default": ""},
                "x": {"type": "integer"},
                "y": {"type": "integer"},
                "width": {"type": "integer"},
                "height": {"type": "integer"},
            },
            "required": ["action"],
        },
    },
    {
        "name": "desktop_clipboard",
        "description": "Read ('get') or write ('set') UTF-8 text on the system clipboard.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["get", "set"]},
                "text": {"type": "string"},
            },
            "required": ["action"],
        },
    },
    {
        "name": "desktop_wait",
        "description": (
            "Smart fast synchronization: 'screen_change' (returns the instant pixels change after navigation/click), "
            "'screen_stable' (returns when page/animation stops changing), 'window' (poll for window title), "
            "'element' (poll for UI control), or fixed 'delay'."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "wait_for": {
                    "type": "string",
                    "enum": ["delay", "window", "element", "screen_change", "screen_stable"],
                    "default": "delay",
                },
                "target": {"type": "string", "default": ""},
                "timeout_ms": {"type": "integer", "default": 3000, "minimum": 50, "maximum": 30000},
                "stable_ms": {
                    "type": "integer",
                    "description": "Consecutive unchanged ms required for wait_for='screen_stable' (default: 350).",
                    "default": 350,
                    "minimum": 100,
                    "maximum": 5000,
                },
                "threshold": {
                    "type": "number",
                    "description": "Normalized pixel-diff threshold 0.005..0.5 for screen_change/screen_stable (default: 0.015).",
                    "default": 0.015,
                },
                "window_id": {"type": "string"},
                "monitor": {"type": "integer", "minimum": 0},
            },
        },
    },
    {
        "name": "desktop_command",
        "description": (
            "Execute common desktop macros locally in <15ms with ZERO API keys (open apps/URLs/site searches, "
            "scroll, shortcuts, media). Unmatched tasks return immediately so your own model uses desktop_batch."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "command": {"type": "string"},
            },
            "required": ["command"],
        },
    },
]


def _text_result(text: str, *, is_error: bool = False) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


def _resolve_geo(coord_space: str, monitor: int | None, window_id: str | None) -> tuple[int, int, int, int]:
    backend = get_backend()
    if coord_space == "window":
        if window_id:
            w = backend.get_window_by_id(window_id)
            if w is None or w.rect is None:
                raise RuntimeError(f"无法获取窗口坐标区域: {window_id}")
            return w.rect
        top = backend.get_top_target_window()
        if top is None:
            raise RuntimeError("未找到活动目标窗口")
        return (top[1], top[2], top[3], top[4])
    return backend.get_monitor_geo(monitor)


def _map_point(
    x: float,
    y: float,
    normalized: bool,
    monitor: int | None,
    coord_space: str = "monitor",
    window_id: str | None = None,
) -> tuple[int, int]:
    if not normalized:
        return int(round(x)), int(round(y))
    gx, gy, gw, gh = _resolve_geo(coord_space, monitor, window_id)
    nx = max(0.0, min(1000.0, float(x)))
    ny = max(0.0, min(1000.0, float(y)))
    sx = int(round(gx + (nx / 1000.0) * gw))
    sy = int(round(gy + (ny / 1000.0) * gh))
    return sx, sy


def _resolve_window_id_arg(target: str) -> str | None:
    t = target.strip()
    if not t:
        return None
    if t.lower().startswith("0x") or t.isdigit():
        return t
    tl = t.lower()
    for w in get_backend().list_windows():
        if tl in w.wm_class or tl in w.title.lower():
            return w.id
    return None


def _capture_payload(
    *,
    monitor: int | None = None,
    window_id: str | None = None,
    max_width: int = 1024,
    quality: int = 72,
    draw_cursor: bool = False,
    annotate: bool = False,
    max_elements: int = 60,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Capture screenshot (with optional Set-of-Mark annotations) returning (image_block, meta_dict)."""
    backend = get_backend()
    t0 = time.monotonic()
    elems = []
    if annotate:
        _, elems = backend.inspect_elements(
            window_id=window_id,
            max_elements=max(1, min(150, max_elements)),
            include_text=False,
            include_patterns=False,
        )

    jpg, geo, img_size = backend.capture_monitor_jpeg(
        monitor,
        max_width,
        quality,
        window_id=window_id,
        draw_cursor=draw_cursor,
        annotations=elems if annotate else None,
    )
    b64 = base64.b64encode(jpg).decode("ascii")
    top = backend.get_top_target_window()
    meta: dict[str, Any] = {
        "platform": backend.platform_name,
        "capture_scope": f"window:{window_id}" if window_id else "monitor",
        "monitor_geo": {"x": geo[0], "y": geo[1], "width": geo[2], "height": geo[3]},
        "image_size": {"width": img_size[0], "height": img_size[1]},
        "capture_ms": int((time.monotonic() - t0) * 1000),
        "coordinate_system": (
            "0..1000 normalized on this window (use coord_space='window')"
            if window_id
            else "0..1000 normalized on this monitor_geo"
        ),
        "top_target_window": (
            {"id": top[0], "x": top[1], "y": top[2], "width": top[3], "height": top[4]}
            if top is not None
            else None
        ),
        "monitors": [m.to_dict() for m in backend.list_monitors()],
    }
    if annotate:
        meta["annotated_elements"] = [
            {"ref": e.ref, "role": e.role, "name": e.name, "center": {"x": e.norm_center[0], "y": e.norm_center[1]}}
            for e in elems
        ]
    return ({"type": "image", "data": b64, "mimeType": "image/jpeg"}, meta)


def _maybe_attach_screenshot(res: dict[str, Any], args: dict[str, Any], *, window_id: str | None = None) -> dict[str, Any]:
    if res.get("isError") or not bool(args.get("screenshot_after", False)):
        return res
    settle_ms = max(0, min(3000, int(args.get("settle_ms", 120))))
    if settle_ms > 0:
        time.sleep(settle_ms / 1000.0)
    mon_raw = args.get("monitor")
    monitor = int(mon_raw) if mon_raw is not None else None
    wid = window_id or (str(args.get("window_id") or "").strip() or None)
    img_block, meta = _capture_payload(
        monitor=monitor,
        window_id=wid,
        max_width=max(320, min(2560, int(args.get("max_width", 1024)))),
        quality=max(20, min(95, int(args.get("quality", 72)))),
        annotate=bool(args.get("annotate", False)),
    )
    res["content"] = [img_block, *res["content"], {"type": "text", "text": json.dumps({"screen": meta}, ensure_ascii=False)}]
    return res


def _handle_desktop_screenshot(args: dict[str, Any]) -> dict[str, Any]:
    mon_raw = args.get("monitor")
    monitor = int(mon_raw) if mon_raw is not None else None
    window_id = str(args.get("window_id") or "").strip() or None
    max_width = max(320, min(2560, int(args.get("max_width", 1024))))
    quality = max(20, min(95, int(args.get("quality", 72))))
    draw_cursor = bool(args.get("draw_cursor", False))
    annotate = bool(args.get("annotate", False))
    max_elements = max(1, min(150, int(args.get("max_elements", 60))))

    img_block, meta = _capture_payload(
        monitor=monitor,
        window_id=window_id,
        max_width=max_width,
        quality=quality,
        draw_cursor=draw_cursor,
        annotate=annotate,
        max_elements=max_elements,
    )
    return {
        "content": [img_block, {"type": "text", "text": json.dumps(meta, ensure_ascii=False)}],
        "isError": False,
    }


def _handle_desktop_inspect(args: dict[str, Any]) -> dict[str, Any]:
    backend = get_backend()
    window_id = str(args.get("window_id") or "").strip() or None
    query = str(args.get("query") or "").strip()
    max_elements = max(1, min(300, int(args.get("max_elements", 100))))
    include_text = bool(args.get("include_text", False))
    include_patterns = bool(args.get("include_patterns", False))

    t0 = time.monotonic()
    win, elems = backend.inspect_elements(
        window_id=window_id,
        max_elements=max_elements,
        include_text=include_text,
        include_patterns=include_patterns,
        query=query,
    )
    ms = int((time.monotonic() - t0) * 1000)
    return _text_result(
        json.dumps(
            {
                "platform": backend.platform_name,
                "window": win.to_dict() if win else None,
                "count": len(elems),
                "elapsed_ms": ms,
                "elements": [e.to_dict() for e in elems],
            },
            ensure_ascii=False,
        )
    )


def _handle_desktop_click(args: dict[str, Any]) -> dict[str, Any]:
    if "x" not in args or "y" not in args:
        return _text_result("必须提供 x 和 y 坐标", is_error=True)
    x = float(args["x"])
    y = float(args["y"])
    button = str(args.get("button", "left")).lower().strip()
    normalized = bool(args.get("normalized", True))
    coord_space = str(args.get("coord_space", "monitor")).lower().strip()
    mon_raw = args.get("monitor")
    monitor = int(mon_raw) if mon_raw is not None else None
    window_id = str(args.get("window_id") or "").strip() or None
    modifiers = args.get("modifiers") if isinstance(args.get("modifiers"), list) else None

    if button not in ("left", "double", "right", "middle", "hover"):
        return _text_result(f"不支持的按键类型: {button}", is_error=True)

    backend = get_backend()
    if window_id:
        backend.ensure_window_ready(window_id)

    sx, sy = _map_point(x, y, normalized, monitor, coord_space=coord_space, window_id=window_id)
    ok = backend.click(sx, sy, button, modifiers=modifiers)
    if not ok:
        return _text_result(f"点击执行失败: ({sx}, {sy})", is_error=True)
    res = _text_result(
        json.dumps({"clicked": button, "x_px": sx, "y_px": sy, "window_id": window_id}, ensure_ascii=False)
    )
    return _maybe_attach_screenshot(res, args, window_id=window_id)


def _handle_desktop_drag(args: dict[str, Any]) -> dict[str, Any]:
    for k in ("x1", "y1", "x2", "y2"):
        if k not in args:
            return _text_result("必须提供 x1, y1, x2, y2 坐标", is_error=True)

    button = str(args.get("button", "left")).lower().strip()
    if button not in ("left", "right"):
        return _text_result(f"drag 仅支持 left 或 right 按键: {button}", is_error=True)

    duration_ms = max(30, min(5000, int(args.get("duration_ms", 180))))
    steps = max(2, min(200, int(args.get("steps", 16))))
    normalized = bool(args.get("normalized", True))
    coord_space = str(args.get("coord_space", "monitor")).lower().strip()
    mon_raw = args.get("monitor")
    monitor = int(mon_raw) if mon_raw is not None else None
    window_id = str(args.get("window_id") or "").strip() or None

    backend = get_backend()
    if window_id:
        backend.ensure_window_ready(window_id)

    sx1, sy1 = _map_point(float(args["x1"]), float(args["y1"]), normalized, monitor, coord_space=coord_space, window_id=window_id)
    sx2, sy2 = _map_point(float(args["x2"]), float(args["y2"]), normalized, monitor, coord_space=coord_space, window_id=window_id)

    ok = backend.drag(sx1, sy1, sx2, sy2, button=button, duration_ms=duration_ms, steps=steps)
    if not ok:
        return _text_result(f"拖拽执行失败: ({sx1},{sy1}) -> ({sx2},{sy2})", is_error=True)
    res = _text_result(
        json.dumps(
            {
                "dragged": button,
                "from_px": {"x": sx1, "y": sy1},
                "to_px": {"x": sx2, "y": sy2},
                "duration_ms": duration_ms,
                "window_id": window_id,
            },
            ensure_ascii=False,
        )
    )
    return _maybe_attach_screenshot(res, args, window_id=window_id)


def _handle_desktop_click_element(args: dict[str, Any]) -> dict[str, Any]:
    name = str(args.get("name") or "").strip()
    ref = str(args.get("ref") or "").strip()
    role = str(args.get("role") or "").strip()
    index = max(0, int(args.get("index", 0)))
    action = str(args.get("action") or "click").lower().strip()
    value = str(args.get("value") or "")
    window_id = str(args.get("window_id") or "").strip() or None

    if not name and not ref:
        return _text_result("必须提供 name 或 ref（可通过 desktop_inspect 或 annotate 截图获取）", is_error=True)
    if action not in ("click", "double", "right", "hover", "focus", "set_value"):
        return _text_result(f"不支持的 action: {action}", is_error=True)

    hit = get_backend().interact_element(
        name=name,
        ref=ref,
        role=role,
        index=index,
        action=action,
        value=value,
        window_id=window_id,
    )
    if hit:
        res = _text_result(json.dumps(hit, ensure_ascii=False))
        return _maybe_attach_screenshot(res, args, window_id=window_id)
    target_desc = f"ref={ref}" if ref else f"「{name}」"
    return _text_result(f"未找到可见控件 {target_desc}（建议先调用 desktop_inspect 或 desktop_screenshot(annotate=true)）", is_error=True)


def _handle_desktop_type(args: dict[str, Any]) -> dict[str, Any]:
    text = str(args.get("text", ""))
    if not text:
        return _text_result("text 不能为空", is_error=True)
    mode = str(args.get("mode", "auto")).lower().strip()
    if mode not in ("auto", "keystroke", "clipboard"):
        return _text_result(f"不支持的 mode: {mode}", is_error=True)
    press_enter = bool(args.get("press_enter", False))
    preserve_clipboard = bool(args.get("preserve_clipboard", True))
    window_id = str(args.get("window_id") or "").strip() or None

    backend = get_backend()
    if window_id:
        backend.ensure_window_ready(window_id)

    ok = backend.type_text(text, mode=mode, preserve_clipboard=preserve_clipboard)
    if not ok:
        return _text_result("文本输入失败", is_error=True)
    if press_enter:
        time.sleep(0.025)
        backend.send_key("Return")
    res = _text_result(
        json.dumps({"typed": text, "mode": mode, "press_enter": press_enter, "window_id": window_id}, ensure_ascii=False)
    )
    return _maybe_attach_screenshot(res, args, window_id=window_id)


def _handle_desktop_key(args: dict[str, Any]) -> dict[str, Any]:
    combo = str(args.get("combo", "")).strip()
    if not combo:
        return _text_result("combo 不能为空", is_error=True)
    norm = normalize_key_combo(combo)
    if not norm:
        return _text_result(f"无效按键组合: {combo}", is_error=True)
    repeat = max(1, min(20, int(args.get("repeat", 1))))
    window_id = str(args.get("window_id") or "").strip() or None

    backend = get_backend()
    if window_id:
        backend.ensure_window_ready(window_id)
    else:
        backend.ensure_target_window_focused()

    for i in range(repeat):
        if not backend.send_key(norm):
            return _text_result(f"按键发送失败: {norm}", is_error=True)
        if i + 1 < repeat:
            time.sleep(0.03)
    res = _text_result(json.dumps({"key": norm, "repeat": repeat, "window_id": window_id}, ensure_ascii=False))
    return _maybe_attach_screenshot(res, args, window_id=window_id)


def _handle_desktop_scroll(args: dict[str, Any]) -> dict[str, Any]:
    direction = str(args.get("direction", "down")).lower().strip()
    if direction not in ("down", "up", "left", "right"):
        return _text_result(f"direction 必须为 down/up/left/right: {direction}", is_error=True)
    steps = max(1, min(20, int(args.get("steps", 6))))
    coord_space = str(args.get("coord_space", "monitor")).lower().strip()
    mon_raw = args.get("monitor")
    monitor = int(mon_raw) if mon_raw is not None else None
    window_id = str(args.get("window_id") or "").strip() or None

    backend = get_backend()
    if window_id:
        backend.ensure_window_ready(window_id)

    sx: int | None = None
    sy: int | None = None
    if args.get("x") is not None and args.get("y") is not None:
        sx, sy = _map_point(float(args["x"]), float(args["y"]), True, monitor, coord_space=coord_space, window_id=window_id)

    ok = backend.scroll(direction, steps=steps, x=sx, y=sy)
    if not ok:
        return _text_result("滚动执行失败", is_error=True)
    res = _text_result(json.dumps({"direction": direction, "steps": steps, "window_id": window_id}, ensure_ascii=False))
    return _maybe_attach_screenshot(res, args, window_id=window_id)


def _handle_desktop_windows(args: dict[str, Any]) -> dict[str, Any]:
    backend = get_backend()
    action = str(args.get("action", "")).lower().strip()
    target = str(args.get("target", "")).strip()

    if action == "list":
        windows = [w.to_dict() for w in backend.list_windows()]
        monitors = [m.to_dict() for m in backend.list_monitors()]
        return _text_result(
            json.dumps({"platform": backend.platform_name, "windows": windows, "monitors": monitors}, ensure_ascii=False)
        )

    if action == "focus":
        if not target:
            return _text_result("focus 操作必须提供 target（窗口ID或名称关键词）", is_error=True)
        if target.lower().startswith("0x") or target.isdigit():
            if backend.focus_window_by_id(target):
                return _text_result(json.dumps({"focused_id": target}, ensure_ascii=False))
            return _text_result(f"未找到或无法激活窗口: {target}", is_error=True)
        hit = backend.activate_window_matching((target,))
        if hit:
            return _text_result(json.dumps({"focused_title": hit}, ensure_ascii=False))
        return _text_result(f"未找到匹配窗口: {target}", is_error=True)

    if action == "launch":
        if not target:
            return _text_result("launch 操作必须提供 target（应用名、命令或 URI）", is_error=True)
        if backend.launch_app(target):
            return _text_result(json.dumps({"launched": target}, ensure_ascii=False))
        return _text_result(f"启动应用失败: {target}", is_error=True)

    if action == "open_url":
        if not target.startswith(("http://", "https://")):
            return _text_result("open_url 需要 http:// 或 https:// 开头的网址", is_error=True)
        if backend.open_url(target):
            return _text_result(json.dumps({"opened_url": target}, ensure_ascii=False))
        return _text_result(f"打开网址失败: {target}", is_error=True)

    if action in ("minimize", "maximize", "restore", "close"):
        wid = _resolve_window_id_arg(target)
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
        wid = _resolve_window_id_arg(target)
        if not wid:
            return _text_result(f"未找到匹配窗口: {target}", is_error=True)
        for k in ("x", "y", "width", "height"):
            if k not in args:
                return _text_result("move_resize 必须提供 x, y, width, height", is_error=True)
        ok = backend.move_resize_window(wid, int(args["x"]), int(args["y"]), int(args["width"]), int(args["height"]))
        if ok:
            return _text_result(
                json.dumps(
                    {
                        "moved_resized": wid,
                        "rect": {
                            "x": int(args["x"]),
                            "y": int(args["y"]),
                            "width": int(args["width"]),
                            "height": int(args["height"]),
                        },
                    },
                    ensure_ascii=False,
                )
            )
        return _text_result(f"move_resize 失败: {wid}", is_error=True)

    return _text_result(f"不支持的 action: {action}", is_error=True)


def _handle_desktop_clipboard(args: dict[str, Any]) -> dict[str, Any]:
    backend = get_backend()
    action = str(args.get("action", "")).lower().strip()
    if action == "get":
        return _text_result(json.dumps({"text": backend.get_clipboard()}, ensure_ascii=False))
    if action == "set":
        text = str(args.get("text", ""))
        ok = backend.set_clipboard(text)
        if not ok:
            return _text_result("写入剪贴板失败", is_error=True)
        return _text_result(json.dumps({"copied_chars": len(text)}, ensure_ascii=False))
    return _text_result(f"不支持的 clipboard action: {action}", is_error=True)


def _handle_desktop_wait(args: dict[str, Any]) -> dict[str, Any]:
    backend = get_backend()
    wait_for = str(args.get("wait_for", "delay")).lower().strip()
    target = str(args.get("target") or "").strip()
    timeout_ms = max(50, min(30000, int(args.get("timeout_ms", 3000))))
    window_id = str(args.get("window_id") or "").strip() or None
    mon_raw = args.get("monitor")
    monitor = int(mon_raw) if mon_raw is not None else None

    t0 = time.monotonic()
    deadline = t0 + (timeout_ms / 1000.0)

    if wait_for == "delay":
        time.sleep(timeout_ms / 1000.0)
        return _text_result(json.dumps({"waited_ms": int((time.monotonic() - t0) * 1000)}, ensure_ascii=False))

    if wait_for == "window":
        if not target:
            return _text_result("wait_for='window' 必须提供 target 关键词", is_error=True)
        tl = target.lower()
        while time.monotonic() < deadline:
            for w in backend.list_windows():
                if tl in w.wm_class or tl in w.title.lower():
                    return _text_result(
                        json.dumps(
                            {"found": True, "elapsed_ms": int((time.monotonic() - t0) * 1000), "window": w.to_dict()},
                            ensure_ascii=False,
                        )
                    )
            time.sleep(0.08)
        return _text_result(f"等待窗口超时 ({timeout_ms}ms): {target}", is_error=True)

    if wait_for == "element":
        if not target:
            return _text_result("wait_for='element' 必须提供 target 控件名", is_error=True)
        while time.monotonic() < deadline:
            _, elems = backend.inspect_elements(
                window_id=window_id, max_elements=20, include_text=True, include_patterns=False, query=target
            )
            if elems:
                return _text_result(
                    json.dumps(
                        {"found": True, "elapsed_ms": int((time.monotonic() - t0) * 1000), "element": elems[0].to_dict()},
                        ensure_ascii=False,
                    )
                )
            time.sleep(0.12)
        return _text_result(f"等待控件超时 ({timeout_ms}ms): {target}", is_error=True)

    if wait_for in ("screen_change", "screen_stable"):
        threshold = max(0.003, min(0.5, float(args.get("threshold", 0.015))))
        if window_id:
            w = backend.get_window_by_id(window_id)
            geo = w.rect if (w and w.rect) else backend.get_monitor_geo(monitor)
        else:
            geo = backend.get_monitor_geo(monitor)

        base_sig = region_visual_signature(*geo)
        if wait_for == "screen_change":
            while time.monotonic() < deadline:
                time.sleep(0.06)
                cur_sig = region_visual_signature(*geo)
                diff = signature_diff_ratio(base_sig, cur_sig)
                if diff >= threshold:
                    return _text_result(
                        json.dumps(
                            {"changed": True, "diff": round(diff, 4), "elapsed_ms": int((time.monotonic() - t0) * 1000)},
                            ensure_ascii=False,
                        )
                    )
            return _text_result(
                json.dumps({"changed": False, "elapsed_ms": int((time.monotonic() - t0) * 1000)}, ensure_ascii=False)
            )

        # wait_for == "screen_stable"
        stable_s = max(0.1, min(5.0, int(args.get("stable_ms", 350)) / 1000.0))
        prev_sig = base_sig
        stable_since = time.monotonic()
        while time.monotonic() < deadline:
            time.sleep(0.07)
            cur_sig = region_visual_signature(*geo)
            diff = signature_diff_ratio(prev_sig, cur_sig)
            if diff >= threshold:
                prev_sig = cur_sig
                stable_since = time.monotonic()
            elif (time.monotonic() - stable_since) >= stable_s:
                return _text_result(
                    json.dumps(
                        {"stable": True, "elapsed_ms": int((time.monotonic() - t0) * 1000)},
                        ensure_ascii=False,
                    )
                )
        return _text_result(
            json.dumps({"stable": False, "elapsed_ms": int((time.monotonic() - t0) * 1000)}, ensure_ascii=False)
        )

    return _text_result(f"不支持的 wait_for: {wait_for}", is_error=True)


def _handle_desktop_command(args: dict[str, Any]) -> dict[str, Any]:
    cmd = str(args.get("command", "")).strip()
    if not cmd:
        return _text_result("command 不能为空", is_error=True)

    t0 = time.monotonic()
    fast = fast_actions.try_fast_action(cmd)
    ms = int((time.monotonic() - t0) * 1000)
    if fast is not None:
        return _text_result(
            json.dumps(
                {
                    "matched": True,
                    "tier": "fast_local",
                    "platform": get_backend().platform_name,
                    "kind": fast.kind,
                    "feedback": fast.feedback,
                    "elapsed_ms": ms,
                },
                ensure_ascii=False,
            )
        )

    return _text_result(
        json.dumps(
            {
                "matched": False,
                "tier": "none",
                "platform": get_backend().platform_name,
                "elapsed_ms": ms,
                "hint": (
                    "未命中本地极速宏指令。MCP 模式零 API Key，"
                    "请直接使用 desktop_batch + desktop_screenshot(annotate=true) 由当前 Agent 自身模型高速执行。"
                ),
            },
            ensure_ascii=False,
        )
    )


_BATCH_OP_MAP = {
    "click": _handle_desktop_click,
    "drag": _handle_desktop_drag,
    "type": _handle_desktop_type,
    "key": _handle_desktop_key,
    "scroll": _handle_desktop_scroll,
    "click_element": _handle_desktop_click_element,
    "window": _handle_desktop_windows,
    "wait": _handle_desktop_wait,
    "clipboard": _handle_desktop_clipboard,
    "command": _handle_desktop_command,
}


def _handle_desktop_batch(args: dict[str, Any]) -> dict[str, Any]:
    actions = args.get("actions")
    if not isinstance(actions, list) or not actions:
        return _text_result("actions 必须为非空数组", is_error=True)

    active_wid = str(args.get("window_id") or "").strip() or None
    default_space = str(args.get("coord_space", "monitor")).lower().strip()
    stop_on_error = bool(args.get("stop_on_error", True))
    screenshot_after = bool(args.get("screenshot_after", True))
    annotate = bool(args.get("annotate", False))
    settle_ms = max(0, min(3000, int(args.get("settle_ms", 100))))
    max_width = max(320, min(2560, int(args.get("max_width", 1024))))
    quality = max(20, min(95, int(args.get("quality", 72))))

    t0 = time.monotonic()
    step_results: list[dict[str, Any]] = []
    any_error = False

    for idx, raw_step in enumerate(actions):
        if not isinstance(raw_step, dict):
            step_results.append({"step": idx, "ok": False, "error": "step must be an object"})
            any_error = True
            if stop_on_error:
                break
            continue

        op = str(raw_step.get("op", "")).lower().strip()
        handler = _BATCH_OP_MAP.get(op)
        if handler is None:
            step_results.append({"step": idx, "op": op, "ok": False, "error": f"不支持的 op: {op}"})
            any_error = True
            if stop_on_error:
                break
            continue

        step_args = dict(raw_step)
        step_args.pop("op", None)
        step_args["screenshot_after"] = False  # Batch captures one single screenshot at the end!
        if active_wid and "window_id" not in step_args and op in ("click", "drag", "type", "key", "scroll", "click_element", "wait"):
            step_args["window_id"] = active_wid
        if "coord_space" not in step_args and op in ("click", "drag", "scroll"):
            step_args["coord_space"] = default_space
        if op == "window" and active_wid and "target" not in step_args and step_args.get("action") in (
            "focus", "minimize", "maximize", "restore", "close", "move_resize"
        ):
            step_args["target"] = active_wid

        st0 = time.monotonic()
        try:
            res = handler(step_args)
            is_err = bool(res.get("isError", False))
            txt = res["content"][0]["text"] if res.get("content") else ""
            try:
                parsed = json.loads(txt)
            except Exception:
                parsed = txt
        except Exception as exc:
            is_err = True
            parsed = str(exc)

        sms = int((time.monotonic() - st0) * 1000)
        step_results.append({"step": idx, "op": op, "ok": not is_err, "ms": sms, "result": parsed})

        # Auto-bind newly discovered window_id from wait(wait_for='window') so subsequent steps lock onto it!
        if not is_err and op == "wait" and isinstance(parsed, dict) and isinstance(parsed.get("window"), dict):
            found_id = parsed["window"].get("id")
            if found_id:
                active_wid = str(found_id)

        if is_err:
            any_error = True
            if stop_on_error:
                break

    total_ms = int((time.monotonic() - t0) * 1000)
    summary: dict[str, Any] = {
        "completed_steps": len(step_results),
        "total_steps": len(actions),
        "window_id": active_wid,
        "elapsed_ms": total_ms,
        "steps": step_results,
    }

    content: list[dict[str, Any]] = []
    if screenshot_after:
        if settle_ms > 0:
            time.sleep(settle_ms / 1000.0)
        try:
            # Verify active_wid still exists before cropping to it (e.g. if last step closed the window!)
            shot_wid = active_wid if (active_wid and get_backend().get_window_by_id(active_wid) is not None) else None
            img_block, meta = _capture_payload(
                window_id=shot_wid,
                max_width=max_width,
                quality=quality,
                annotate=annotate,
            )
            content.append(img_block)
            summary["screen"] = meta
        except Exception as exc:
            summary["screenshot_error"] = str(exc)

    content.append({"type": "text", "text": json.dumps(summary, ensure_ascii=False)})
    return {"content": content, "isError": any_error}


TOOL_HANDLERS = {
    "desktop_batch": _handle_desktop_batch,
    "desktop_screenshot": _handle_desktop_screenshot,
    "desktop_inspect": _handle_desktop_inspect,
    "desktop_click": _handle_desktop_click,
    "desktop_drag": _handle_desktop_drag,
    "desktop_click_element": _handle_desktop_click_element,
    "desktop_type": _handle_desktop_type,
    "desktop_key": _handle_desktop_key,
    "desktop_scroll": _handle_desktop_scroll,
    "desktop_windows": _handle_desktop_windows,
    "desktop_clipboard": _handle_desktop_clipboard,
    "desktop_wait": _handle_desktop_wait,
    "desktop_command": _handle_desktop_command,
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

    if method == "initialize":
        req_ver = str(params.get("protocolVersion", ""))
        ver = req_ver if req_ver in SUPPORTED_VERSIONS else "2024-11-05"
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
