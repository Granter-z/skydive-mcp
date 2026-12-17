#!/usr/bin/env python3
"""SkyDive MCP Server — Cross-platform (Windows / Linux / macOS) desktop control via MCP stdio (JSON-RPC 2.0).

Reuses SkyDive's two-tier desktop control engine directly:
- Tier 1 (<30ms): fast_actions (OS-native Win32/X11/Quartz apps, sites, searches, scrolling, shortcuts, UTF-8 typing, UIA/AT-SPI2/AX)
- Tier 2 (~2s): fast_vision (active-monitor capture + streaming OpenAI-compatible vision execution)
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

from backends import get_backend  # noqa: E402
import fast_actions  # noqa: E402
import fast_vision  # noqa: E402

SUPPORTED_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
SERVER_INFO = {"name": "skydive-mcp", "version": "2.0.0"}

TOOLS: list[dict[str, Any]] = [
    {
        "name": "desktop_command",
        "description": (
            "Execute a natural-language desktop instruction via SkyDive's two-tier cross-platform engine: "
            "<30ms local OS fast path (open/focus apps, URL/site search, scrolling, shortcuts, "
            "Claude Code terminal launch) with automatic fallback to streaming screen-aware AI control."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "command": {
                    "type": "string",
                    "description": "Natural-language desktop instruction in Chinese or English (e.g. '打开B站搜索VLA', '往下翻一翻', '点击右上角登录按钮').",
                },
                "use_vision": {
                    "type": "boolean",
                    "description": "Allow fallback to visual screen AI if local fast actions don't match (default: true).",
                    "default": True,
                },
                "profile": {
                    "type": "string",
                    "enum": ["fast", "carbon", "mimo", "neon"],
                    "description": "Vision model profile when use_vision is triggered (default: 'fast').",
                    "default": "fast",
                },
                "allow_dangerous": {
                    "type": "boolean",
                    "description": "Whether destructive/irreversible actions detected by safety confirmation may execute immediately (default: false).",
                    "default": False,
                },
            },
            "required": ["command"],
        },
    },
    {
        "name": "desktop_screenshot",
        "description": (
            "Capture a live desktop screenshot (~50ms) and return the JPEG image plus display/window "
            "geometry metadata (monitor coordinates, active window, OS platform)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "monitor": {
                    "type": "integer",
                    "description": "Optional monitor index (0, 1, ...). Omit to auto-select the monitor containing the active/top target window.",
                    "minimum": 0,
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
            },
        },
    },
    {
        "name": "desktop_click",
        "description": (
            "Click at screen coordinates. By default x and y use 0..1000 normalized coordinates on the "
            "target/active monitor (matching screenshots); set normalized=false for raw desktop pixels."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "x": {"type": "number", "description": "X coordinate (0..1000 normalized by default)."},
                "y": {"type": "number", "description": "Y coordinate (0..1000 normalized by default)."},
                "button": {
                    "type": "string",
                    "enum": ["left", "double", "right"],
                    "default": "left",
                },
                "normalized": {
                    "type": "boolean",
                    "description": "Interpret x, y as 0..1000 normalized monitor coordinates (default: true).",
                    "default": True,
                },
                "monitor": {
                    "type": "integer",
                    "description": "Optional monitor index (0, 1, ...) when normalized=true.",
                    "minimum": 0,
                },
            },
            "required": ["x", "y"],
        },
    },
    {
        "name": "desktop_type",
        "description": "Type UTF-8 text (Chinese/English/symbols) into the focused non-SkyDive window via clipboard paste (<30ms).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "Text to paste/type."},
                "press_enter": {
                    "type": "boolean",
                    "description": "Send Return key after typing (default: false).",
                    "default": False,
                },
            },
            "required": ["text"],
        },
    },
    {
        "name": "desktop_key",
        "description": "Send a keyboard key or shortcut combo (e.g. 'Return', 'Escape', 'ctrl+c', 'ctrl+r', 'alt+Left', 'Page_Down') to the active target window.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "combo": {"type": "string", "description": "Key or hotkey combination."},
            },
            "required": ["combo"],
        },
    },
    {
        "name": "desktop_scroll",
        "description": "Scroll vertically inside the target window or at an optional normalized (0..1000) coordinate.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "direction": {"type": "string", "enum": ["down", "up"]},
                "steps": {
                    "type": "integer",
                    "description": "Scroll wheel ticks 1..20 (default: 6).",
                    "default": 6,
                    "minimum": 1,
                    "maximum": 20,
                },
                "x": {"type": "number", "description": "Optional normalized X (0..1000)."},
                "y": {"type": "number", "description": "Optional normalized Y (0..1000)."},
                "monitor": {"type": "integer", "minimum": 0},
            },
            "required": ["direction"],
        },
    },
    {
        "name": "desktop_windows",
        "description": "List open desktop windows & monitors, focus a window by ID or keyword, or open a URL in the browser.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["list", "focus", "open_url"]},
                "target": {
                    "type": "string",
                    "description": "Window ID / title / app keyword for 'focus', or https:// URL for 'open_url'.",
                    "default": "",
                },
            },
            "required": ["action"],
        },
    },
    {
        "name": "desktop_click_element",
        "description": "Click a UI button, tab, link, or menu item by visible accessible name via OS accessibility API (Windows UIA / Linux AT-SPI2 / macOS AX) without needing coordinates.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Visible accessible name of the UI control (1..32 chars)."},
            },
            "required": ["name"],
        },
    },
]


def _text_result(text: str, *, is_error: bool = False) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


def _map_point(x: float, y: float, normalized: bool, monitor: int | None) -> tuple[int, int]:
    if not normalized:
        return int(round(x)), int(round(y))
    gx, gy, gw, gh = get_backend().get_monitor_geo(monitor)
    nx = max(0.0, min(1000.0, float(x)))
    ny = max(0.0, min(1000.0, float(y)))
    sx = int(round(gx + (nx / 1000.0) * gw))
    sy = int(round(gy + (ny / 1000.0) * gh))
    return sx, sy


def _handle_desktop_command(args: dict[str, Any]) -> dict[str, Any]:
    cmd = str(args.get("command", "")).strip()
    if not cmd:
        return _text_result("command 不能为空", is_error=True)

    use_vision = bool(args.get("use_vision", True))
    profile = str(args.get("profile", "fast")).strip() or "fast"
    allow_dangerous = bool(args.get("allow_dangerous", False))

    t0 = time.monotonic()
    fast = fast_actions.try_fast_action(cmd)
    if fast is not None:
        ms = int((time.monotonic() - t0) * 1000)
        return _text_result(
            json.dumps(
                {
                    "tier": "fast_local",
                    "platform": get_backend().platform_name,
                    "kind": fast.kind,
                    "feedback": fast.feedback,
                    "elapsed_ms": ms,
                },
                ensure_ascii=False,
            )
        )

    if not use_vision:
        return _text_result(
            json.dumps(
                {
                    "tier": "none",
                    "feedback": "未命中本地快速指令，且 use_vision=false",
                },
                ensure_ascii=False,
            ),
            is_error=True,
        )

    jpg, geo, _ = fast_vision.capture_active_monitor_jpeg(max_width=1280, quality=72)
    confirm_plans: list[fast_vision.VisionPlan] = []
    delegated = False

    def _on_confirm(plan: fast_vision.VisionPlan) -> None:
        confirm_plans.append(plan)

    def _on_delegate() -> None:
        nonlocal delegated
        delegated = True

    say_text, acted, status = fast_vision.stream_and_execute_visual(
        cmd,
        jpg,
        geo,
        profile=profile,
        allow_ignore=False,
        on_confirm=_on_confirm,
        on_delegate=_on_delegate,
    )
    ms = int((time.monotonic() - t0) * 1000)

    if confirm_plans:
        plan = confirm_plans[0]
        if allow_dangerous:
            done = fast_vision.execute_actions(plan, lambda: False)
            return _text_result(
                json.dumps(
                    {
                        "tier": "vision",
                        "status": "executed_dangerous",
                        "acted": done,
                        "say": plan.say,
                        "elapsed_ms": ms,
                    },
                    ensure_ascii=False,
                )
            )
        return _text_result(
            json.dumps(
                {
                    "tier": "vision",
                    "status": "confirmation_required",
                    "reason": plan.say,
                    "pending_actions": plan.actions,
                    "hint": "如需执行高危操作，请带 allow_dangerous=true 重新调用或使用精细工具确认",
                    "elapsed_ms": ms,
                },
                ensure_ascii=False,
            )
        )

    if delegated:
        return _text_result(
            json.dumps(
                {
                    "tier": "vision",
                    "status": "delegated_needed",
                    "feedback": "该任务需要多步连续探索，建议分步调用 desktop_screenshot + desktop_click / desktop_type 完成",
                    "elapsed_ms": ms,
                },
                ensure_ascii=False,
            )
        )

    return _text_result(
        json.dumps(
            {
                "tier": "vision",
                "status": status,
                "acted": acted,
                "say": say_text,
                "elapsed_ms": ms,
            },
            ensure_ascii=False,
        )
    )


def _handle_desktop_screenshot(args: dict[str, Any]) -> dict[str, Any]:
    backend = get_backend()
    mon_raw = args.get("monitor")
    monitor = int(mon_raw) if mon_raw is not None else None
    max_width = max(320, min(2560, int(args.get("max_width", 1280))))
    quality = max(20, min(95, int(args.get("quality", 75))))

    jpg, geo, img_size = backend.capture_monitor_jpeg(monitor, max_width, quality)
    b64 = base64.b64encode(jpg).decode("ascii")
    top = backend.get_top_target_window()
    meta = {
        "platform": backend.platform_name,
        "monitor_geo": {"x": geo[0], "y": geo[1], "width": geo[2], "height": geo[3]},
        "image_size": {"width": img_size[0], "height": img_size[1]},
        "coordinate_system": "0..1000 normalized on this monitor_geo",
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


def _handle_desktop_click(args: dict[str, Any]) -> dict[str, Any]:
    if "x" not in args or "y" not in args:
        return _text_result("必须提供 x 和 y 坐标", is_error=True)
    x = float(args["x"])
    y = float(args["y"])
    button = str(args.get("button", "left")).lower().strip()
    normalized = bool(args.get("normalized", True))
    mon_raw = args.get("monitor")
    monitor = int(mon_raw) if mon_raw is not None else None

    if button not in ("left", "double", "right"):
        return _text_result(f"不支持的按键类型: {button}", is_error=True)

    sx, sy = _map_point(x, y, normalized, monitor)
    ok = get_backend().click(sx, sy, button)
    if not ok:
        return _text_result(f"点击执行失败: ({sx}, {sy})", is_error=True)
    return _text_result(json.dumps({"clicked": button, "x_px": sx, "y_px": sy}, ensure_ascii=False))


def _handle_desktop_type(args: dict[str, Any]) -> dict[str, Any]:
    text = str(args.get("text", ""))
    if not text:
        return _text_result("text 不能为空", is_error=True)
    press_enter = bool(args.get("press_enter", False))
    backend = get_backend()
    ok = backend.type_text(text)
    if not ok:
        return _text_result("文本输入失败", is_error=True)
    if press_enter:
        time.sleep(0.05)
        backend.send_key("Return")
    return _text_result(json.dumps({"typed": text, "press_enter": press_enter}, ensure_ascii=False))


def _handle_desktop_key(args: dict[str, Any]) -> dict[str, Any]:
    combo = str(args.get("combo", "")).strip()
    if not combo:
        return _text_result("combo 不能为空", is_error=True)
    norm = fast_vision._normalize_key_combo(combo)
    if not norm:
        return _text_result(f"无效按键组合: {combo}", is_error=True)
    backend = get_backend()
    backend.ensure_target_window_focused()
    ok = backend.send_key(norm)
    if not ok:
        return _text_result(f"按键发送失败: {norm}", is_error=True)
    return _text_result(json.dumps({"key": norm}, ensure_ascii=False))


def _handle_desktop_scroll(args: dict[str, Any]) -> dict[str, Any]:
    direction = str(args.get("direction", "down")).lower().strip()
    if direction not in ("down", "up"):
        return _text_result(f"direction 必须为 down 或 up: {direction}", is_error=True)
    steps = max(1, min(20, int(args.get("steps", 6))))
    mon_raw = args.get("monitor")
    monitor = int(mon_raw) if mon_raw is not None else None

    sx: int | None = None
    sy: int | None = None
    if args.get("x") is not None and args.get("y") is not None:
        sx, sy = _map_point(float(args["x"]), float(args["y"]), True, monitor)

    ok = get_backend().scroll(direction, steps=steps, x=sx, y=sy)
    if not ok:
        return _text_result("滚动执行失败", is_error=True)
    return _text_result(json.dumps({"direction": direction, "steps": steps}, ensure_ascii=False))


def _handle_desktop_windows(args: dict[str, Any]) -> dict[str, Any]:
    backend = get_backend()
    action = str(args.get("action", "")).lower().strip()
    target = str(args.get("target", "")).strip()

    if action == "list":
        windows = [w.to_dict() for w in backend.list_windows()]
        monitors = [m.to_dict() for m in backend.list_monitors()]
        return _text_result(
            json.dumps(
                {"platform": backend.platform_name, "windows": windows, "monitors": monitors},
                ensure_ascii=False,
            )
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

    if action == "open_url":
        if not target.startswith(("http://", "https://")):
            return _text_result("open_url 需要 http:// 或 https:// 开头的网址", is_error=True)
        if backend.open_url(target):
            return _text_result(json.dumps({"opened_url": target}, ensure_ascii=False))
        return _text_result(f"打开网址失败: {target}", is_error=True)

    return _text_result(f"不支持的 action: {action}", is_error=True)


def _handle_desktop_click_element(args: dict[str, Any]) -> dict[str, Any]:
    name = str(args.get("name", "")).strip()
    if not name:
        return _text_result("name 不能为空", is_error=True)
    clicked = get_backend().click_element_by_name(name)
    if clicked:
        return _text_result(json.dumps({"clicked_element": clicked}, ensure_ascii=False))
    return _text_result(f"当前活动窗口未找到可见控件「{name}」", is_error=True)


TOOL_HANDLERS = {
    "desktop_command": _handle_desktop_command,
    "desktop_screenshot": _handle_desktop_screenshot,
    "desktop_click": _handle_desktop_click,
    "desktop_type": _handle_desktop_type,
    "desktop_key": _handle_desktop_key,
    "desktop_scroll": _handle_desktop_scroll,
    "desktop_windows": _handle_desktop_windows,
    "desktop_click_element": _handle_desktop_click_element,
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

    # Notifications have no "id" -> must not send any response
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
    # Warm up backend (e.g. Windows DPI awareness) before serving requests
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
