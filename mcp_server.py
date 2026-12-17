#!/usr/bin/env python3
"""SkyDive MCP Server v3.0 — Zero-API-key, Sky-class cross-platform (Windows / Linux / macOS) OS hands & eyes for ANY AI Agent.

Design philosophy:
- Pure local OS execution layer over MCP stdio (JSON-RPC 2.0): ZERO external LLM calls, ZERO API keys, ZERO model config.
- Works directly with whichever default model the calling Agent already runs (Claude Code, Codex, Antigravity,
  Cursor, Gemini CLI, Pi, OpenCode, Windsurf, etc.).
- Eyes: ~45ms monitor or window-cropped JPEG screenshot + live semantic UI Accessibility tree (`desktop_inspect`).
- Hands: Click/double/right/middle/hover, modifier chords, smooth hardware-level drag, 4-way scroll, dual-mode
  UTF-8 typing (native Unicode keystrokes + clipboard-preserving paste), hotkeys, clipboard get/set.
- Safety: Optional `window_id` focus-lock on every input tool to prevent focus-drift accidents.
- Fast Macros: <30ms local shortcut execution via `desktop_command` (no cloud round-trip).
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

from backends import get_backend, normalize_key_combo  # noqa: E402
import fast_actions  # noqa: E402

SUPPORTED_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
SERVER_INFO = {"name": "skydive-mcp", "version": "3.0.0"}

TOOLS: list[dict[str, Any]] = [
    {
        "name": "desktop_screenshot",
        "description": (
            "Capture a live desktop screenshot (~45ms) of a monitor OR cropped to a specific window_id, "
            "returning JPEG image + geometry metadata (0..1000 normalized coordinate system, monitors, active window)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "monitor": {
                    "type": "integer",
                    "description": "Optional monitor index (0, 1, ...). Ignored when window_id is specified.",
                    "minimum": 0,
                },
                "window_id": {
                    "type": "string",
                    "description": "Optional window ID (from desktop_windows) to focus and capture ONLY that window.",
                },
                "max_width": {
                    "type": "integer",
                    "description": "Downscale target width in pixels (default: 1280).",
                    "default": 1280,
                    "minimum": 320,
                    "maximum": 2560,
                },
                "quality": {
                    "type": "integer",
                    "description": "JPEG quality 20..95 (default: 75).",
                    "default": 75,
                    "minimum": 20,
                    "maximum": 95,
                },
                "draw_cursor": {
                    "type": "boolean",
                    "description": "Overlay a red crosshair at the current cursor position (default: false).",
                    "default": False,
                },
            },
        },
    },
    {
        "name": "desktop_inspect",
        "description": (
            "Inspect the live semantic UI accessibility tree of the active or target window "
            "(Windows UI Automation / Linux AT-SPI2 / macOS AX). Returns structured interactive controls "
            "with short `ref` IDs (e1, e2, ...), roles, localized names, current values, supported patterns, "
            "and 0..1000 normalized centers. Call this before desktop_click_element to avoid guessing control names."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "window_id": {
                    "type": "string",
                    "description": "Optional target window ID to inspect (defaults to active foreground window).",
                },
                "query": {
                    "type": "string",
                    "description": "Optional case-insensitive substring filter on control names.",
                    "default": "",
                },
                "max_elements": {
                    "type": "integer",
                    "description": "Maximum interactive elements to return (default: 100, max: 300).",
                    "default": 100,
                    "minimum": 1,
                    "maximum": 300,
                },
                "include_text": {
                    "type": "boolean",
                    "description": "Also include static text labels alongside interactive controls (default: false).",
                    "default": False,
                },
            },
        },
    },
    {
        "name": "desktop_click",
        "description": (
            "Click or hover at screen coordinates. By default x, y use 0..1000 normalized coordinates on the "
            "target monitor (or target window when coord_space='window'). Supports left/double/right/middle/hover "
            "and optional modifier keys (ctrl, shift, alt). Pass window_id to lock focus and prevent focus drift."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "x": {"type": "number", "description": "X coordinate (0..1000 normalized by default)."},
                "y": {"type": "number", "description": "Y coordinate (0..1000 normalized by default)."},
                "button": {
                    "type": "string",
                    "enum": ["left", "double", "right", "middle", "hover"],
                    "default": "left",
                },
                "modifiers": {
                    "type": "array",
                    "items": {"type": "string", "enum": ["ctrl", "shift", "alt", "super"]},
                    "description": "Optional modifier keys held during click (e.g. ['ctrl'] for Ctrl+Click).",
                },
                "normalized": {
                    "type": "boolean",
                    "description": "Interpret x, y as 0..1000 normalized coordinates (default: true).",
                    "default": True,
                },
                "coord_space": {
                    "type": "string",
                    "enum": ["monitor", "window"],
                    "description": "Reference coordinate space when normalized=true (default: 'monitor'; use 'window' with window_id).",
                    "default": "monitor",
                },
                "monitor": {
                    "type": "integer",
                    "description": "Optional monitor index (0, 1, ...) when coord_space='monitor'.",
                    "minimum": 0,
                },
                "window_id": {
                    "type": "string",
                    "description": "Optional window ID to verify/focus before clicking (prevents accidental clicks on wrong window).",
                },
            },
            "required": ["x", "y"],
        },
    },
    {
        "name": "desktop_drag",
        "description": (
            "Smoothly press and drag the mouse from (x1, y1) to (x2, y2). Essential for drawing shapes/lines "
            "(MS Paint, Figma), moving sliders, drag-and-drop files/tabs, selecting text, and resizing panes."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "x1": {"type": "number", "description": "Start X coordinate."},
                "y1": {"type": "number", "description": "Start Y coordinate."},
                "x2": {"type": "number", "description": "End X coordinate."},
                "y2": {"type": "number", "description": "End Y coordinate."},
                "button": {
                    "type": "string",
                    "enum": ["left", "right"],
                    "default": "left",
                },
                "duration_ms": {
                    "type": "integer",
                    "description": "Total drag duration in milliseconds (default: 300).",
                    "default": 300,
                    "minimum": 40,
                    "maximum": 5000,
                },
                "steps": {
                    "type": "integer",
                    "description": "Interpolation steps (default: 24).",
                    "default": 24,
                    "minimum": 2,
                    "maximum": 200,
                },
                "normalized": {"type": "boolean", "default": True},
                "coord_space": {"type": "string", "enum": ["monitor", "window"], "default": "monitor"},
                "monitor": {"type": "integer", "minimum": 0},
                "window_id": {
                    "type": "string",
                    "description": "Optional window ID to verify/focus before dragging.",
                },
            },
            "required": ["x1", "y1", "x2", "y2"],
        },
    },
    {
        "name": "desktop_click_element",
        "description": (
            "Interact with a visible UI control via OS accessibility API (Windows UIA / Linux AT-SPI2 / macOS AX) "
            "without needing coordinates. Target by `ref` (from desktop_inspect) OR `name` (+ optional `role` / `index`). "
            "Supports click, double, right, hover, focus, and set_value."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Visible accessible name (exact or substring match)."},
                "ref": {"type": "string", "description": "Short element ref from desktop_inspect (e.g. 'e12')."},
                "role": {"type": "string", "description": "Optional control role filter (e.g. 'Button', 'MenuItem', 'Edit')."},
                "index": {
                    "type": "integer",
                    "description": "0-based match index when multiple controls share the same name (default: 0).",
                    "default": 0,
                    "minimum": 0,
                },
                "action": {
                    "type": "string",
                    "enum": ["click", "double", "right", "hover", "focus", "set_value"],
                    "default": "click",
                },
                "value": {"type": "string", "description": "Text to set when action='set_value'."},
                "window_id": {"type": "string", "description": "Optional target window ID."},
            },
        },
    },
    {
        "name": "desktop_type",
        "description": (
            "Type UTF-8 text (Chinese/English/Emoji/symbols/newlines) into the focused or specified window. "
            "Supports `mode='auto'` (native Unicode keystrokes for short text & apps that hijack Ctrl+V like "
            "Paint/Calculator; clipboard paste for huge blocks), `mode='keystroke'`, or `mode='clipboard'`."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "UTF-8 text to type."},
                "mode": {
                    "type": "string",
                    "enum": ["auto", "keystroke", "clipboard"],
                    "description": "Input strategy (default: 'auto'). Use 'keystroke' for apps blocking Ctrl+V.",
                    "default": "auto",
                },
                "press_enter": {
                    "type": "boolean",
                    "description": "Send Return key after typing (default: false).",
                    "default": False,
                },
                "preserve_clipboard": {
                    "type": "boolean",
                    "description": "Restore previous clipboard contents after clipboard paste (default: true).",
                    "default": True,
                },
                "window_id": {
                    "type": "string",
                    "description": "Optional window ID to verify/focus before typing.",
                },
            },
            "required": ["text"],
        },
    },
    {
        "name": "desktop_key",
        "description": "Send a keyboard key or shortcut combo (e.g. 'Return', 'Escape', 'ctrl+c', 'super+r', 'alt+Left', 'Page_Down').",
        "inputSchema": {
            "type": "object",
            "properties": {
                "combo": {"type": "string", "description": "Key or hotkey combination."},
                "repeat": {
                    "type": "integer",
                    "description": "Number of times to send the key combo (default: 1, max: 20).",
                    "default": 1,
                    "minimum": 1,
                    "maximum": 20,
                },
                "window_id": {"type": "string", "description": "Optional target window ID."},
            },
            "required": ["combo"],
        },
    },
    {
        "name": "desktop_scroll",
        "description": "Scroll vertically or horizontally ('down', 'up', 'left', 'right') in the target window or at a coordinate.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "direction": {"type": "string", "enum": ["down", "up", "left", "right"]},
                "steps": {
                    "type": "integer",
                    "description": "Scroll ticks 1..20 (default: 6).",
                    "default": 6,
                    "minimum": 1,
                    "maximum": 20,
                },
                "x": {"type": "number", "description": "Optional normalized X (0..1000)."},
                "y": {"type": "number", "description": "Optional normalized Y (0..1000)."},
                "coord_space": {"type": "string", "enum": ["monitor", "window"], "default": "monitor"},
                "monitor": {"type": "integer", "minimum": 0},
                "window_id": {"type": "string", "description": "Optional target window ID."},
            },
            "required": ["direction"],
        },
    },
    {
        "name": "desktop_windows",
        "description": (
            "Full desktop window & app orchestration: list open windows/monitors (with is_minimized/is_maximized/pid), "
            "focus, launch any app/exe/URI (e.g. 'mspaint', 'calc', 'ms-settings:display'), open_url, "
            "minimize, maximize, restore, close, or move_resize a window."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["list", "focus", "launch", "open_url", "minimize", "maximize", "restore", "close", "move_resize"],
                },
                "target": {
                    "type": "string",
                    "description": "Window ID / title / keyword for window actions; app/exe/URI for 'launch'; http(s) URL for 'open_url'.",
                    "default": "",
                },
                "x": {"type": "integer", "description": "Target X pixel for move_resize."},
                "y": {"type": "integer", "description": "Target Y pixel for move_resize."},
                "width": {"type": "integer", "description": "Target width in pixels for move_resize."},
                "height": {"type": "integer", "description": "Target height in pixels for move_resize."},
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
                "text": {"type": "string", "description": "Text to copy when action='set'."},
            },
            "required": ["action"],
        },
    },
    {
        "name": "desktop_wait",
        "description": (
            "Smart synchronization wait: pause for a fixed delay, OR poll until a window title/app appears "
            "(wait_for='window') or a UI control appears (wait_for='element') up to timeout_ms."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "wait_for": {
                    "type": "string",
                    "enum": ["delay", "window", "element"],
                    "default": "delay",
                },
                "target": {
                    "type": "string",
                    "description": "Window keyword (for wait_for='window') or UI element name (for wait_for='element').",
                    "default": "",
                },
                "timeout_ms": {
                    "type": "integer",
                    "description": "Delay duration (for 'delay') or max wait timeout in ms (default: 3000, max: 30000).",
                    "default": 3000,
                    "minimum": 50,
                    "maximum": 30000,
                },
                "window_id": {"type": "string", "description": "Optional window ID for wait_for='element'."},
            },
        },
    },
    {
        "name": "desktop_command",
        "description": (
            "Execute common desktop intents locally in <30ms with ZERO external API calls or API keys "
            "(open/focus apps, open URLs & site searches like '打开B站搜索VLA', scroll, window management, "
            "volume/media, common shortcuts, accessibility button clicks). If a complex task does not match "
            "a local macro, returns immediately so the calling Agent's own model can plan with desktop_inspect / "
            "desktop_screenshot + desktop_click / desktop_drag / desktop_type."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "command": {
                    "type": "string",
                    "description": "Short natural-language desktop command in Chinese or English (e.g. '打开B站搜索VLA', '往下翻一翻', '打开计算器').",
                },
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
    """Resolve a window target (ID or keyword) to a concrete window ID."""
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


def _handle_desktop_screenshot(args: dict[str, Any]) -> dict[str, Any]:
    backend = get_backend()
    mon_raw = args.get("monitor")
    monitor = int(mon_raw) if mon_raw is not None else None
    window_id = str(args.get("window_id") or "").strip() or None
    max_width = max(320, min(2560, int(args.get("max_width", 1280))))
    quality = max(20, min(95, int(args.get("quality", 75))))
    draw_cursor = bool(args.get("draw_cursor", False))

    jpg, geo, img_size = backend.capture_monitor_jpeg(
        monitor, max_width, quality, window_id=window_id, draw_cursor=draw_cursor
    )
    b64 = base64.b64encode(jpg).decode("ascii")
    top = backend.get_top_target_window()
    meta = {
        "platform": backend.platform_name,
        "capture_scope": f"window:{window_id}" if window_id else "monitor",
        "monitor_geo": {"x": geo[0], "y": geo[1], "width": geo[2], "height": geo[3]},
        "image_size": {"width": img_size[0], "height": img_size[1]},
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
    return {
        "content": [
            {"type": "image", "data": b64, "mimeType": "image/jpeg"},
            {"type": "text", "text": json.dumps(meta, ensure_ascii=False)},
        ],
        "isError": False,
    }


def _handle_desktop_inspect(args: dict[str, Any]) -> dict[str, Any]:
    backend = get_backend()
    window_id = str(args.get("window_id") or "").strip() or None
    query = str(args.get("query") or "").strip()
    max_elements = max(1, min(300, int(args.get("max_elements", 100))))
    include_text = bool(args.get("include_text", False))

    t0 = time.monotonic()
    win, elems = backend.inspect_elements(
        window_id=window_id,
        max_elements=max_elements,
        include_text=include_text,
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
    return _text_result(
        json.dumps({"clicked": button, "x_px": sx, "y_px": sy, "window_id": window_id}, ensure_ascii=False)
    )


def _handle_desktop_drag(args: dict[str, Any]) -> dict[str, Any]:
    for k in ("x1", "y1", "x2", "y2"):
        if k not in args:
            return _text_result("必须提供 x1, y1, x2, y2 坐标", is_error=True)

    button = str(args.get("button", "left")).lower().strip()
    if button not in ("left", "right"):
        return _text_result(f"drag 仅支持 left 或 right 按键: {button}", is_error=True)

    duration_ms = max(40, min(5000, int(args.get("duration_ms", 300))))
    steps = max(2, min(200, int(args.get("steps", 24))))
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
    return _text_result(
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


def _handle_desktop_click_element(args: dict[str, Any]) -> dict[str, Any]:
    name = str(args.get("name") or "").strip()
    ref = str(args.get("ref") or "").strip()
    role = str(args.get("role") or "").strip()
    index = max(0, int(args.get("index", 0)))
    action = str(args.get("action") or "click").lower().strip()
    value = str(args.get("value") or "")
    window_id = str(args.get("window_id") or "").strip() or None

    if not name and not ref:
        return _text_result("必须提供 name 或 ref（可通过 desktop_inspect 获取）", is_error=True)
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
        return _text_result(json.dumps(hit, ensure_ascii=False))
    target_desc = f"ref={ref}" if ref else f"「{name}」"
    return _text_result(f"未找到可见控件 {target_desc}（建议先调用 desktop_inspect 查看实时控件列表）", is_error=True)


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
        time.sleep(0.05)
        backend.send_key("Return")
    return _text_result(
        json.dumps({"typed": text, "mode": mode, "press_enter": press_enter, "window_id": window_id}, ensure_ascii=False)
    )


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
            time.sleep(0.04)
    return _text_result(json.dumps({"key": norm, "repeat": repeat, "window_id": window_id}, ensure_ascii=False))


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
    return _text_result(json.dumps({"direction": direction, "steps": steps, "window_id": window_id}, ensure_ascii=False))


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
            return _text_result("launch 操作必须提供 target（应用名、命令或 URI，如 mspaint / ms-settings:display）", is_error=True)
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
            time.sleep(0.15)
        return _text_result(f"等待窗口超时 ({timeout_ms}ms): {target}", is_error=True)

    if wait_for == "element":
        if not target:
            return _text_result("wait_for='element' 必须提供 target 控件名", is_error=True)
        while time.monotonic() < deadline:
            _, elems = backend.inspect_elements(window_id=window_id, max_elements=20, include_text=True, query=target)
            if elems:
                return _text_result(
                    json.dumps(
                        {"found": True, "elapsed_ms": int((time.monotonic() - t0) * 1000), "element": elems[0].to_dict()},
                        ensure_ascii=False,
                    )
                )
            time.sleep(0.2)
        return _text_result(f"等待控件超时 ({timeout_ms}ms): {target}", is_error=True)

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
                    "未命中本地极速宏指令。MCP 模式不消耗独立模型/API Key，"
                    "请直接使用当前 Agent 自身模型配合 desktop_inspect / desktop_screenshot + "
                    "desktop_click / desktop_drag / desktop_type / desktop_key 完成该复杂任务。"
                ),
            },
            ensure_ascii=False,
        )
    )


TOOL_HANDLERS = {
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
