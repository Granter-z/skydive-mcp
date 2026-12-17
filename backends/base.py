"""Abstract desktop control backend interface for cross-platform SkyDive MCP v3.0."""

from __future__ import annotations

import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class MonitorInfo:
    index: int
    primary: bool
    x: int
    y: int
    width: int
    height: int

    def to_dict(self) -> dict[str, int | bool]:
        return {
            "index": self.index,
            "primary": self.primary,
            "x": self.x,
            "y": self.y,
            "width": self.width,
            "height": self.height,
        }


@dataclass(frozen=True)
class WindowInfo:
    id: str
    wm_class: str
    title: str
    rect: tuple[int, int, int, int] | None
    is_active: bool = False
    is_minimized: bool = False
    is_maximized: bool = False
    pid: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "wm_class": self.wm_class,
            "title": self.title,
            "rect": (
                {
                    "x": self.rect[0],
                    "y": self.rect[1],
                    "width": self.rect[2],
                    "height": self.rect[3],
                }
                if (self.rect is not None and not self.is_minimized)
                else None
            ),
            "is_active": self.is_active,
            "is_minimized": self.is_minimized,
            "is_maximized": self.is_maximized,
            "pid": self.pid,
        }


@dataclass(frozen=True)
class UIElementInfo:
    ref: str
    name: str
    role: str
    rect: tuple[int, int, int, int]  # (x, y, width, height) in desktop pixels
    norm_center: tuple[int, int]  # (nx, ny) in 0..1000 on reference geo
    value: str = ""
    enabled: bool = True
    patterns: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "ref": self.ref,
            "role": self.role,
            "name": self.name,
            "center": {"x": self.norm_center[0], "y": self.norm_center[1]},
            "rect_px": {
                "x": self.rect[0],
                "y": self.rect[1],
                "width": self.rect[2],
                "height": self.rect[3],
            },
        }
        if self.value:
            d["value"] = self.value
        if not self.enabled:
            d["enabled"] = False
        if self.patterns:
            d["patterns"] = list(self.patterns)
        return d


_KEY_ALIASES: dict[str, str] = {
    "enter": "Return",
    "return": "Return",
    "esc": "Escape",
    "escape": "Escape",
    "backspace": "BackSpace",
    "bksp": "BackSpace",
    "del": "Delete",
    "delete": "Delete",
    "tab": "Tab",
    "space": "space",
    "ctrl": "ctrl",
    "control": "ctrl",
    "alt": "alt",
    "option": "alt",
    "shift": "shift",
    "super": "super",
    "meta": "super",
    "cmd": "super",
    "win": "super",
    "up": "Up",
    "down": "Down",
    "left": "Left",
    "right": "Right",
    "pageup": "Page_Up",
    "page_up": "Page_Up",
    "pagedown": "Page_Down",
    "page_down": "Page_Down",
    "home": "Home",
    "end": "End",
    "=": "equal",
    "-": "minus",
    "+": "plus",
}


def normalize_key_combo(raw: str | list[str]) -> str:
    """Normalize key or hotkey chord into canonical form (e.g. 'ctrl+c', 'Return', 'alt+Left')."""
    if isinstance(raw, list):
        parts = [str(x).strip() for x in raw if str(x).strip()]
    elif isinstance(raw, str):
        s_raw = raw.strip()
        if s_raw.endswith("++"):
            s_raw = s_raw[:-1] + "plus"
        elif s_raw == "+":
            s_raw = "plus"
        parts = [p.strip() for p in s_raw.split("+") if p.strip()]
    else:
        return ""
    return "+".join(_KEY_ALIASES.get(p.lower(), p) for p in parts)


def is_skydive_window(wclass: str, title: str) -> bool:
    wl = wclass.lower()
    return title.strip() == "SkyDive" or "skydive" in wl or "app.py.app.py" in wl


def in_rect(x: int, y: int, rect: tuple[int, int, int, int]) -> bool:
    rx, ry, rw, rh = rect
    return rx <= x < rx + rw and ry <= y < ry + rh


class DesktopBackend(ABC):
    """Unified Sky-class interface for OS-native desktop automation (Windows, Linux, macOS)."""

    platform_name: str = "unknown"

    def __init__(self) -> None:
        self._last_inspect_refs: dict[str, UIElementInfo] = {}
        self._last_inspect_window_id: str | None = None

    # ---- Monitors & Screenshots ----

    @abstractmethod
    def list_monitors(self) -> list[MonitorInfo]:
        """Return all connected monitors in desktop pixel coordinates."""

    def get_monitor_at_point(self, x: int, y: int) -> MonitorInfo | None:
        monitors = self.list_monitors()
        for mon in monitors:
            if mon.x <= x < mon.x + mon.width and mon.y <= y < mon.y + mon.height:
                return mon
        return None

    def get_monitor_geo(self, monitor: int | None = None) -> tuple[int, int, int, int]:
        monitors = self.list_monitors()
        if not monitors:
            raise RuntimeError("未检测到可用显示器")

        mon: MonitorInfo | None = None
        if monitor is not None:
            if monitor < 0 or monitor >= len(monitors):
                raise ValueError(f"monitor 索引超出范围: {monitor} (可用 0..{len(monitors) - 1})")
            mon = monitors[monitor]

        if mon is None:
            top = self.get_top_target_window()
            if top is not None:
                _, tx, ty, tw, th = top
                mon = self.get_monitor_at_point(tx + tw // 2, ty + th // 2)

        if mon is None:
            pos = self.get_mouse_position()
            if pos is not None:
                mon = self.get_monitor_at_point(pos[0], pos[1])

        if mon is None:
            mon = next((m for m in monitors if m.primary), monitors[0])

        return (mon.x, mon.y, mon.width, mon.height)

    @abstractmethod
    def capture_monitor_jpeg(
        self,
        monitor: int | None = None,
        max_width: int = 1024,
        quality: int = 72,
        *,
        window_id: str | None = None,
        draw_cursor: bool = False,
        annotations: list[UIElementInfo] | None = None,
    ) -> tuple[bytes, tuple[int, int, int, int], tuple[int, int]]:
        """Capture a monitor or specific window as JPEG bytes.

        Returns (jpeg_bytes, (gx, gy, gw, gh), (img_w, img_h)).
        """

    # ---- Windows ----

    @abstractmethod
    def list_windows(self) -> list[WindowInfo]:
        """List visible non-SkyDive application windows."""

    @abstractmethod
    def get_top_target_window(self) -> tuple[str, int, int, int, int] | None:
        """Return topmost non-SkyDive window as (wid, x, y, width, height)."""

    def get_skydive_rect(self) -> tuple[int, int, int, int] | None:
        return None

    def get_window_by_id(self, wid: str) -> WindowInfo | None:
        wl = wid.strip().lower()
        for w in self.list_windows():
            if w.id.lower() == wl:
                return w
        return None

    @abstractmethod
    def focus_window_by_id(self, wid: str) -> bool:
        """Activate/focus a window by platform window ID."""

    def ensure_window_ready(self, window_id: str | None) -> tuple[str, int, int, int, int] | None:
        """If window_id is given, focus and return its geometry (raising if missing); else ensure active target."""
        if not window_id:
            return self.ensure_target_window_focused()
        if not self.focus_window_by_id(window_id):
            raise RuntimeError(f"目标窗口不存在或无法聚焦: {window_id}")
        w = self.get_window_by_id(window_id)
        if w is not None and w.rect is not None and not w.is_minimized:
            return (w.id, *w.rect)
        return self.get_top_target_window()

    def activate_window_matching(self, keywords: tuple[str, ...]) -> str | None:
        wins = self.list_windows()
        for kw in keywords:
            kl = kw.lower()
            for w in wins:
                if kl == w.wm_class or (kl in w.wm_class and not w.wm_class.startswith("crx_")):
                    if self.focus_window_by_id(w.id):
                        return w.title
        for kw in keywords:
            kl = kw.lower()
            for w in wins:
                if kl in w.title.lower():
                    if self.focus_window_by_id(w.id):
                        return w.title
        return None

    @abstractmethod
    def ensure_target_window_focused(self) -> tuple[str, int, int, int, int] | None:
        """Ensure a non-SkyDive target window is focused and return its geometry."""

    @abstractmethod
    def maximize_window(self, wid: str) -> bool:
        """Maximize target window."""

    @abstractmethod
    def restore_window(self, wid: str) -> bool:
        """Restore target window from maximized/minimized state."""

    @abstractmethod
    def minimize_window(self, wid: str) -> bool:
        """Minimize target window."""

    def close_window_by_id(self, wid: str) -> bool:
        if not self.focus_window_by_id(wid):
            return False
        time.sleep(0.05)
        return self.close_active_window()

    def move_resize_window(self, wid: str, x: int, y: int, width: int, height: int) -> bool:
        return False

    def close_active_window(self) -> bool:
        self.ensure_target_window_focused()
        return self.send_key("alt+F4")

    def show_desktop(self) -> bool:
        return self.send_key("super+d")

    def snap_window(self, side: str) -> bool:
        self.ensure_target_window_focused()
        key = "super+Left" if side == "left" else "super+Right"
        return self.send_key(key)

    # ---- Mouse ----

    @abstractmethod
    def get_mouse_position(self) -> tuple[int, int] | None:
        """Return current cursor position (x, y) in desktop pixels."""

    @abstractmethod
    def move_mouse(self, x: int, y: int) -> bool:
        """Move cursor to desktop pixel coordinate (x, y)."""

    @abstractmethod
    def click(
        self,
        x: int,
        y: int,
        button: str = "left",
        modifiers: list[str] | None = None,
    ) -> bool:
        """Click/hover at (x, y) with button in {'left', 'double', 'right', 'middle', 'hover'}."""

    @abstractmethod
    def drag(
        self,
        x1: int,
        y1: int,
        x2: int,
        y2: int,
        button: str = "left",
        duration_ms: int = 300,
        steps: int = 24,
    ) -> bool:
        """Smoothly press mouse button at (x1, y1), drag to (x2, y2), and release."""

    @abstractmethod
    def scroll(
        self,
        direction: str,
        steps: int = 6,
        x: int | None = None,
        y: int | None = None,
    ) -> bool:
        """Scroll ('down' | 'up' | 'left' | 'right') at (x, y) or inside target window."""

    def ensure_pointer_in_target_window(self) -> None:
        """Ensure cursor rests inside the top target window (never over SkyDive)."""
        target = self.get_top_target_window()
        if target is None:
            return
        _, tx, ty, tw, th = target
        t_rect = (tx, ty, tw, th)
        sky = self.get_skydive_rect()

        pos = self.get_mouse_position()
        if pos is not None:
            px, py = pos
            if in_rect(px, py, t_rect) and (sky is None or not in_rect(px, py, sky)):
                return

        candidates = [
            (tx + tw // 2, ty + th // 2),
            (tx + int(tw * 0.35), ty + th // 2),
            (tx + int(tw * 0.25), ty + int(th * 0.35)),
        ]
        ax, ay = candidates[0]
        for cx, cy in candidates:
            if sky is None or not in_rect(cx, cy, sky):
                ax, ay = cx, cy
                break
        self.move_mouse(ax, ay)
        time.sleep(0.015)

    # ---- Keyboard, Text & Clipboard ----

    @abstractmethod
    def send_key(self, combo: str) -> bool:
        """Send a canonical key or shortcut combo (e.g. 'Return', 'ctrl+c', 'alt+Left')."""

    @abstractmethod
    def get_clipboard(self) -> str:
        """Read current UTF-8 text from OS clipboard."""

    @abstractmethod
    def set_clipboard(self, text: str) -> bool:
        """Write UTF-8 text to OS clipboard."""

    @abstractmethod
    def type_text(
        self,
        text: str,
        *,
        mode: str = "auto",
        preserve_clipboard: bool = True,
    ) -> bool:
        """Type UTF-8 text via keystroke synthesis or clipboard paste."""

    # ---- Semantic Accessibility (Inspect + Interact) ----

    def inspect_elements(
        self,
        *,
        window_id: str | None = None,
        max_elements: int = 120,
        include_text: bool = False,
        include_patterns: bool = False,
        query: str = "",
    ) -> tuple[WindowInfo | None, list[UIElementInfo]]:
        """Inspect actionable UI elements in the active or target window."""
        return (None, [])

    @abstractmethod
    def click_element_by_name(self, name: str) -> str | None:
        """Click a visible UI control by accessible name. Returns matched element name or None."""

    def interact_element(
        self,
        *,
        name: str = "",
        ref: str = "",
        role: str = "",
        index: int = 0,
        action: str = "click",
        value: str = "",
        window_id: str | None = None,
    ) -> dict[str, Any] | None:
        """Interact with a UI element by cached ref or name/role/index."""
        if window_id:
            self.ensure_window_ready(window_id)

        elem: UIElementInfo | None = None
        if ref:
            elem = self._last_inspect_refs.get(ref.strip().lower())
            if elem is None:
                return None
        else:
            _, elems = self.inspect_elements(
                window_id=window_id,
                max_elements=200,
                include_text=True,
                include_patterns=False,
                query=name,
            )
            target_low = name.strip().lower()
            role_low = role.strip().lower()
            exact_hits: list[UIElementInfo] = []
            partial_hits: list[UIElementInfo] = []
            for e in elems:
                if role_low and role_low not in e.role.lower():
                    continue
                el = e.name.lower()
                if el == target_low:
                    exact_hits.append(e)
                elif target_low and target_low in el:
                    partial_hits.append(e)
            matches = exact_hits or partial_hits
            if not matches:
                # Fallback to backend's direct fast clicker when action == click
                if action == "click" and name:
                    hit = self.click_element_by_name(name)
                    if hit:
                        return {"element": hit, "action": "click", "method": "direct"}
                return None
            idx = max(0, min(index, len(matches) - 1))
            elem = matches[idx]

        rx, ry, rw, rh = elem.rect
        cx = rx + rw // 2
        cy = ry + rh // 2

        if action == "focus":
            ok = self.click(cx, cy, "left")
            return {"element": elem.name, "role": elem.role, "ref": elem.ref, "action": "focus", "x_px": cx, "y_px": cy} if ok else None

        if action == "set_value":
            if not self.click(cx, cy, "left"):
                return None
            time.sleep(0.05)
            self.send_key("ctrl+a")
            time.sleep(0.03)
            ok = self.type_text(value, mode="auto")
            return {"element": elem.name, "role": elem.role, "ref": elem.ref, "action": "set_value", "value": value} if ok else None

        btn = "double" if action == "double" else ("right" if action == "right" else ("hover" if action == "hover" else "left"))
        ok = self.click(cx, cy, btn)
        if not ok:
            return None
        return {
            "element": elem.name,
            "role": elem.role,
            "ref": elem.ref,
            "action": action,
            "x_px": cx,
            "y_px": cy,
        }

    # ---- Apps / URLs / Folders / Media / Terminal ----

    @abstractmethod
    def open_url(self, url: str) -> bool:
        """Open an HTTP(S) URL in the default browser and raise the browser."""

    @abstractmethod
    def open_folder(self, folder_key: str) -> str | None:
        """Open a common user folder (home/downloads/documents/desktop). Returns feedback or None."""

    @abstractmethod
    def open_or_focus_app(self, alias: str) -> str | None:
        """Focus or launch a known app by spoken alias. Returns feedback or None."""

    def launch_app(self, target: str) -> bool:
        """Launch any application, executable, or URI cleanly."""
        return False

    # ---- Pre-Delivery Occlusion Check, Overlay & Emergency Release ----

    def check_occlusion(self, window_id: str | None, x: int, y: int) -> tuple[bool, str]:
        """Verify whether desktop pixel `(x, y)` is unoccluded and hits `window_id`."""
        return (True, "")

    def show_overlay(self, shapes: list[dict[str, Any]], ttl_ms: int = 4000) -> dict[str, Any]:
        """Render non-activating, capture-excluded visual guide shapes on screen."""
        return self.draw_screen(shapes, ttl_ms=ttl_ms)

    def clear_overlay(self) -> dict[str, Any]:
        """Clear all active screen HUD layers (indicator, brush, subtitles)."""
        return {"ok": True, "cleared": True}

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
        """Configure or toggle the active execution indicator (glow border / SkyDive top badge)."""
        return {"ok": False, "error": f"当前平台 ({self.platform_name}) 暂未实现执行标识 HUD"}

    def pulse_indicator(self, status_text: str, *, idle_hide_ms: int = 2600) -> None:
        """Briefly illuminate the execution indicator during live MCP tool execution."""
        return None

    def draw_screen(
        self,
        shapes: list[dict[str, Any]],
        *,
        append: bool = False,
        undo: bool = False,
        clear: bool = False,
        ttl_ms: int = 0,
    ) -> dict[str, Any]:
        """Draw artistic or explanatory strokes on the transparent screen brush canvas."""
        return {"ok": False, "error": f"当前平台 ({self.platform_name}) 暂未实现屏幕画笔"}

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
        """Render floating live subtitles on screen."""
        return {"ok": False, "error": f"当前平台 ({self.platform_name}) 暂未实现屏幕字幕"}

    def release_all_modifiers(self) -> None:
        """Release any held modifier keys or mouse buttons on emergency stop."""
        return None

    @abstractmethod
    def launch_terminal_command(self, cmd: str) -> bool:
        """Launch a fresh interactive terminal window running cmd."""

    @abstractmethod
    def volume_change(self, action: str) -> bool:
        """Adjust system volume: action in {'up', 'down', 'mute'}."""

    @abstractmethod
    def media_control(self, action: str) -> bool:
        """Control media playback: action in {'next', 'prev', 'play_pause'}."""
