"""Abstract desktop control backend interface for cross-platform SkyDive MCP."""

from __future__ import annotations

import time
from abc import ABC, abstractmethod
from dataclasses import dataclass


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

    def to_dict(self) -> dict[str, object]:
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
                if self.rect is not None
                else None
            ),
            "is_active": self.is_active,
        }


def is_skydive_window(wclass: str, title: str) -> bool:
    wl = wclass.lower()
    return title.strip() == "SkyDive" or "skydive" in wl or "app.py.app.py" in wl


def in_rect(x: int, y: int, rect: tuple[int, int, int, int]) -> bool:
    rx, ry, rw, rh = rect
    return rx <= x < rx + rw and ry <= y < ry + rh


class DesktopBackend(ABC):
    """Unified interface for OS-native desktop automation (Windows, Linux, macOS)."""

    platform_name: str = "unknown"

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
        max_width: int = 1280,
        quality: int = 75,
    ) -> tuple[bytes, tuple[int, int, int, int], tuple[int, int]]:
        """Capture a monitor as JPEG bytes.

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

    @abstractmethod
    def focus_window_by_id(self, wid: str) -> bool:
        """Activate/focus a window by platform window ID."""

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
    def click(self, x: int, y: int, button: str = "left") -> bool:
        """Click at (x, y) with button in {'left', 'double', 'right'}."""

    @abstractmethod
    def scroll(
        self,
        direction: str,
        steps: int = 6,
        x: int | None = None,
        y: int | None = None,
    ) -> bool:
        """Scroll vertically ('down' | 'up') at (x, y) or inside target window."""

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

    # ---- Keyboard & Text ----

    @abstractmethod
    def send_key(self, combo: str) -> bool:
        """Send a canonical key or shortcut combo (e.g. 'Return', 'ctrl+c', 'alt+Left')."""

    @abstractmethod
    def type_text(self, text: str) -> bool:
        """Type UTF-8 text into the focused target window via clipboard paste."""

    # ---- Accessibility ----

    @abstractmethod
    def click_element_by_name(self, name: str) -> str | None:
        """Click a visible UI control by accessible name. Returns matched element name or None."""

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

    @abstractmethod
    def launch_terminal_command(self, cmd: str) -> bool:
        """Launch a fresh interactive terminal window running cmd."""

    @abstractmethod
    def volume_change(self, action: str) -> bool:
        """Adjust system volume: action in {'up', 'down', 'mute'}."""

    @abstractmethod
    def media_control(self, action: str) -> bool:
        """Control media playback: action in {'next', 'prev', 'play_pause'}."""
