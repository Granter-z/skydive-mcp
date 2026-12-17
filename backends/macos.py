"""macOS Sky-class desktop backend using Quartz (pyobjc) / mss+Pillow + pbcopy/pbpaste + AppleScript AX."""

from __future__ import annotations

import os
import subprocess
import time
from typing import Any

from . import capture_region_jpeg_mss
from .base import DesktopBackend, MonitorInfo, UIElementInfo, WindowInfo, is_skydive_window

_MAC_KEYCODES: dict[str, int] = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9,
    "b": 11, "q": 12, "w": 13, "e": 14, "r": 15, "y": 16, "t": 17, "1": 18, "2": 19,
    "3": 20, "4": 21, "6": 22, "5": 23, "equal": 24, "plus": 24, "=": 24, "+": 24,
    "9": 25, "7": 26, "minus": 27, "-": 27, "8": 28, "0": 29, "bracketright": 30,
    "o": 31, "u": 32, "bracketleft": 33, "i": 34, "p": 35, "return": 36, "enter": 36,
    "l": 37, "j": 38, "apostrophe": 39, "k": 40, "semicolon": 41, "backslash": 42,
    "comma": 43, "slash": 44, "n": 45, "m": 46, "period": 47, "tab": 48, "space": 49,
    "grave": 50, "backspace": 51, "bksp": 51, "escape": 53, "esc": 53,
    "f5": 96, "f6": 97, "f7": 98, "f3": 99, "f8": 100, "f9": 101, "f11": 103,
    "f10": 109, "f12": 111, "home": 115, "page_up": 116, "pageup": 116,
    "delete": 117, "del": 117, "f4": 118, "end": 119, "f2": 120,
    "page_down": 121, "pagedown": 121, "f1": 122,
    "left": 123, "right": 124, "down": 125, "up": 126,
}

_MAC_APP_CATALOG: list[tuple[tuple[str, ...], str]] = [
    (("浏览器", "chrome", "谷歌浏览器", "网页"), "Google Chrome"),
    (("safari",), "Safari"),
    (("微信", "wechat"), "WeChat"),
    (("终端", "命令行", "terminal", "tilix"), "Terminal"),
    (("设置", "系统设置", "settings"), "System Settings"),
    (("文件", "文件管理器", "资源管理器", "文件夹", "finder"), "Finder"),
    (("计算器", "calculator"), "Calculator"),
    (("记事本", "notepad", "备忘录"), "Notes"),
    (("vscode", "vs code"), "Visual Studio Code"),
    (("obsidian", "笔记"), "Obsidian"),
    (("qq", "扣扣"), "QQ"),
    (("xmind", "思维导图"), "Xmind"),
    (("claude", "克劳德"), "Claude"),
]

_MAC_FOLDER_MAP: dict[str, tuple[str, str]] = {
    "主目录": ("~", "已打开主目录"),
    "家目录": ("~", "已打开主目录"),
    "home": ("~", "已打开主目录"),
    "下载": ("~/Downloads", "已打开下载目录"),
    "下载目录": ("~/Downloads", "已打开下载目录"),
    "下载文件夹": ("~/Downloads", "已打开下载目录"),
    "文档": ("~/Documents", "已打开文档目录"),
    "文档目录": ("~/Documents", "已打开文档目录"),
    "文档文件夹": ("~/Documents", "已打开文档目录"),
    "桌面文件夹": ("~/Desktop", "已打开桌面目录"),
    "桌面目录": ("~/Desktop", "已打开桌面目录"),
}


class MacOSBackend(DesktopBackend):
    """macOS Sky-class desktop backend using Quartz CGEvent + mss/Pillow + AppleScript AX."""

    platform_name = "macos"

    def __init__(self) -> None:
        super().__init__()
        self._quartz: Any = None
        try:
            import Quartz  # type: ignore[import-not-found]

            self._quartz = Quartz
        except Exception:
            self._quartz = None

    @staticmethod
    def _osascript(script: str, timeout: float = 3.0) -> str:
        res = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=timeout)
        if res.returncode != 0:
            raise RuntimeError(res.stderr.strip() or "osascript failed")
        return res.stdout.strip()

    @staticmethod
    def _escape_applescript(s: str) -> str:
        return s.replace("\\", "\\\\").replace('"', '\\"')

    def _mod_flags(self, mods: list[str] | set[str]) -> int:
        if self._quartz is None:
            return 0
        q = self._quartz
        flags = 0
        for m in mods:
            ml = m.strip().lower()
            if ml in ("ctrl", "control"):
                flags |= q.kCGEventFlagMaskControl
            elif ml in ("alt", "option"):
                flags |= q.kCGEventFlagMaskAlternate
            elif ml == "shift":
                flags |= q.kCGEventFlagMaskShift
            elif ml in ("super", "cmd", "meta", "win"):
                flags |= q.kCGEventFlagMaskCommand
        return flags

    # ---- Monitors & Screenshots ----

    def list_monitors(self) -> list[MonitorInfo]:
        try:
            import mss

            with mss.mss() as sct:
                raw_mons = sct.monitors[1:] if len(sct.monitors) > 1 else sct.monitors
                return [
                    MonitorInfo(
                        index=i,
                        primary=(i == 0),
                        x=int(m["left"]),
                        y=int(m["top"]),
                        width=int(m["width"]),
                        height=int(m["height"]),
                    )
                    for i, m in enumerate(raw_mons)
                ]
        except Exception:
            pass

        if self._quartz is not None:
            q = self._quartz
            err, ids, count = q.CGGetActiveDisplayList(16, None, None)
            if err == 0 and count:
                primary_id = q.CGMainDisplayID()
                out: list[MonitorInfo] = []
                for idx, did in enumerate(ids[:count]):
                    b = q.CGDisplayBounds(did)
                    out.append(
                        MonitorInfo(
                            index=idx,
                            primary=(did == primary_id),
                            x=int(b.origin.x),
                            y=int(b.origin.y),
                            width=int(b.size.width),
                            height=int(b.size.height),
                        )
                    )
                return out
        return []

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
        if window_id:
            ready = self.ensure_window_ready(window_id)
            if ready is None:
                raise RuntimeError(f"无法获取目标窗口区域: {window_id}")
            _, gx, gy, gw, gh = ready
        else:
            gx, gy, gw, gh = self.get_monitor_geo(monitor)

        cursor = self.get_mouse_position() if draw_cursor else None
        jpg, img_size = capture_region_jpeg_mss(
            gx, gy, gw, gh, max_width=max_width, quality=quality, cursor_pos=cursor, annotations=annotations
        )
        return jpg, (gx, gy, gw, gh), img_size

    # ---- Windows ----

    def _frontmost_app_name(self) -> str:
        try:
            return self._osascript(
                'tell application "System Events" to get name of first application process whose frontmost is true'
            )
        except Exception:
            return ""

    def list_windows(self) -> list[WindowInfo]:
        front_app = self._frontmost_app_name().lower()
        if self._quartz is not None:
            q = self._quartz
            opts = q.kCGWindowListOptionOnScreenOnly | q.kCGWindowListExcludeDesktopElements
            raw = q.CGWindowListCopyWindowInfo(opts, q.kCGNullWindowID) or []
            wins: list[WindowInfo] = []
            for item in raw:
                if int(item.get("kCGWindowLayer", 0)) != 0:
                    continue
                owner = str(item.get("kCGWindowOwnerName", "") or "")
                title = str(item.get("kCGWindowName", "") or owner)
                if not owner or is_skydive_window(owner, title):
                    continue
                b = item.get("kCGWindowBounds") or {}
                w = int(b.get("Width", 0))
                h = int(b.get("Height", 0))
                if w < 40 or h < 40:
                    continue
                wid = str(int(item.get("kCGWindowNumber", 0)))
                pid = int(item.get("kCGWindowOwnerPID", 0))
                rect = (int(b.get("X", 0)), int(b.get("Y", 0)), w, h)
                wins.append(
                    WindowInfo(
                        id=wid,
                        wm_class=owner.lower(),
                        title=title,
                        rect=rect,
                        is_active=(owner.lower() == front_app),
                        pid=pid,
                    )
                )
            return wins

        try:
            out = self._osascript(
                'tell application "System Events" to get name of every application process whose background only is false'
            )
            names = [n.strip() for n in out.split(",") if n.strip()]
            return [
                WindowInfo(id=n, wm_class=n.lower(), title=n, rect=None, is_active=(n.lower() == front_app))
                for n in names
                if not is_skydive_window(n, n)
            ]
        except Exception:
            return []

    def get_top_target_window(self) -> tuple[str, int, int, int, int] | None:
        wins = self.list_windows()
        for w in wins:
            if w.is_active and w.rect is not None:
                return (w.id, *w.rect)
        for w in wins:
            if w.rect is not None:
                return (w.id, *w.rect)
        return None

    def focus_window_by_id(self, wid: str) -> bool:
        wins = self.list_windows()
        target_app = wid
        for w in wins:
            if w.id == wid or w.wm_class == wid.lower():
                target_app = w.wm_class
                break
        try:
            esc = self._escape_applescript(target_app)
            self._osascript(f'tell application "{esc}" to activate')
            return True
        except Exception:
            return False

    def ensure_target_window_focused(self) -> tuple[str, int, int, int, int] | None:
        return self.get_top_target_window()

    def maximize_window(self, wid: str) -> bool:
        return self.send_key("ctrl+super+f")

    def restore_window(self, wid: str) -> bool:
        return self.send_key("ctrl+super+f")

    def minimize_window(self, wid: str) -> bool:
        return self.send_key("super+m")

    def close_active_window(self) -> bool:
        return self.send_key("super+w")

    def show_desktop(self) -> bool:
        return self.send_key("F11")

    # ---- Mouse ----

    def get_mouse_position(self) -> tuple[int, int] | None:
        if self._quartz is not None:
            ev = self._quartz.CGEventCreate(None)
            loc = self._quartz.CGEventGetLocation(ev)
            return (int(loc.x), int(loc.y))
        return None

    def move_mouse(self, x: int, y: int) -> bool:
        if self._quartz is None:
            return False
        q = self._quartz
        ev = q.CGEventCreateMouseEvent(None, q.kCGEventMouseMoved, (float(x), float(y)), q.kCGMouseButtonLeft)
        q.CGEventPost(q.kCGHIDEventTap, ev)
        return True

    def click(
        self,
        x: int,
        y: int,
        button: str = "left",
        modifiers: list[str] | None = None,
    ) -> bool:
        if self._quartz is None:
            return False
        q = self._quartz
        pt = (float(x), float(y))
        self.move_mouse(x, y)
        if button == "hover":
            return True
        time.sleep(0.02)
        flags = self._mod_flags(modifiers or [])

        if button == "right":
            down_t, up_t, btn, clicks = q.kCGEventRightMouseDown, q.kCGEventRightMouseUp, q.kCGMouseButtonRight, 1
        elif button == "middle":
            down_t, up_t, btn, clicks = q.kCGEventOtherMouseDown, q.kCGEventOtherMouseUp, q.kCGMouseButtonCenter, 1
        elif button == "double":
            down_t, up_t, btn, clicks = q.kCGEventLeftMouseDown, q.kCGEventLeftMouseUp, q.kCGMouseButtonLeft, 2
        else:
            down_t, up_t, btn, clicks = q.kCGEventLeftMouseDown, q.kCGEventLeftMouseUp, q.kCGMouseButtonLeft, 1

        for c in range(1, clicks + 1):
            ev_d = q.CGEventCreateMouseEvent(None, down_t, pt, btn)
            ev_u = q.CGEventCreateMouseEvent(None, up_t, pt, btn)
            if flags:
                q.CGEventSetFlags(ev_d, flags)
                q.CGEventSetFlags(ev_u, flags)
            q.CGEventSetIntegerValueField(ev_d, q.kCGMouseEventClickState, c)
            q.CGEventSetIntegerValueField(ev_u, q.kCGMouseEventClickState, c)
            q.CGEventPost(q.kCGHIDEventTap, ev_d)
            q.CGEventPost(q.kCGHIDEventTap, ev_u)
            if c < clicks:
                time.sleep(0.05)
        return True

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
        if self._quartz is None:
            return False
        q = self._quartz
        if button == "right":
            down_t, drag_t, up_t, btn = (
                q.kCGEventRightMouseDown, q.kCGEventRightMouseDragged, q.kCGEventRightMouseUp, q.kCGMouseButtonRight
            )
        else:
            down_t, drag_t, up_t, btn = (
                q.kCGEventLeftMouseDown, q.kCGEventLeftMouseDragged, q.kCGEventLeftMouseUp, q.kCGMouseButtonLeft
            )

        self.move_mouse(x1, y1)
        time.sleep(0.03)
        q.CGEventPost(q.kCGHIDEventTap, q.CGEventCreateMouseEvent(None, down_t, (float(x1), float(y1)), btn))

        n_steps = max(2, min(200, int(steps)))
        step_delay = max(0.004, (max(40, int(duration_ms)) / 1000.0) / n_steps)
        try:
            for i in range(1, n_steps + 1):
                t = i / float(n_steps)
                eased = t * t * (3.0 - 2.0 * t)
                cx = float(x1 + (x2 - x1) * eased)
                cy = float(y1 + (y2 - y1) * eased)
                q.CGEventPost(q.kCGHIDEventTap, q.CGEventCreateMouseEvent(None, drag_t, (cx, cy), btn))
                time.sleep(step_delay)
        finally:
            q.CGEventPost(q.kCGHIDEventTap, q.CGEventCreateMouseEvent(None, up_t, (float(x2), float(y2)), btn))
        return True

    def scroll(
        self,
        direction: str,
        steps: int = 6,
        x: int | None = None,
        y: int | None = None,
    ) -> bool:
        if self._quartz is None:
            return False
        if x is not None and y is not None:
            self.move_mouse(x, y)
            time.sleep(0.02)
        else:
            self.ensure_pointer_in_target_window()
        q = self._quartz
        for _ in range(max(1, steps)):
            if direction in ("down", "up"):
                delta = -3 if direction == "down" else 3
                ev = q.CGEventCreateScrollWheelEvent(None, q.kCGScrollEventUnitLine, 1, delta)
            elif direction in ("left", "right"):
                hdelta = -3 if direction == "right" else 3
                ev = q.CGEventCreateScrollWheelEvent(None, q.kCGScrollEventUnitLine, 2, 0, hdelta)
            else:
                return False
            q.CGEventPost(q.kCGHIDEventTap, ev)
            time.sleep(0.015)
        return True

    # ---- Keyboard, Clipboard & Text ----

    def send_key(self, combo: str) -> bool:
        raw = combo.strip()
        if not raw:
            return False
        if raw.endswith("++"):
            raw = raw[:-1] + "plus"
        elif raw == "+":
            raw = "plus"
        parts = [p.strip().lower() for p in raw.split("+") if p.strip()]
        if not parts:
            return False

        key_part = parts[-1]
        mods = set(parts[:-1])
        kc = _MAC_KEYCODES.get(key_part)
        if kc is None:
            return False

        if self._quartz is not None:
            q = self._quartz
            flags = self._mod_flags(mods)
            ev_d = q.CGEventCreateKeyboardEvent(None, kc, True)
            ev_u = q.CGEventCreateKeyboardEvent(None, kc, False)
            if flags:
                q.CGEventSetFlags(ev_d, flags)
                q.CGEventSetFlags(ev_u, flags)
            q.CGEventPost(q.kCGHIDEventTap, ev_d)
            q.CGEventPost(q.kCGHIDEventTap, ev_u)
            return True

        using_parts: list[str] = []
        if "ctrl" in mods or "control" in mods:
            using_parts.append("control down")
        if "alt" in mods or "option" in mods:
            using_parts.append("option down")
        if "shift" in mods:
            using_parts.append("shift down")
        if "super" in mods or "cmd" in mods or "meta" in mods or "win" in mods:
            using_parts.append("command down")
        using_clause = f" using {{{', '.join(using_parts)}}}" if using_parts else ""
        try:
            self._osascript(f'tell application "System Events" to key code {kc}{using_clause}')
            return True
        except Exception:
            return False

    def get_clipboard(self) -> str:
        try:
            return subprocess.check_output(["pbpaste"], text=True, stderr=subprocess.DEVNULL, timeout=1.0)
        except Exception:
            return ""

    def set_clipboard(self, text: str) -> bool:
        try:
            proc = subprocess.Popen(["pbcopy"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            proc.communicate(input=text.encode("utf-8"), timeout=1.0)
            return True
        except Exception:
            return False

    def _type_unicode_quartz(self, text: str) -> bool:
        if self._quartz is None:
            return False
        q = self._quartz
        for ch in text.replace("\r\n", "\n").replace("\r", "\n"):
            if ch == "\n":
                self.send_key("Return")
                continue
            ev_d = q.CGEventCreateKeyboardEvent(None, 0, True)
            ev_u = q.CGEventCreateKeyboardEvent(None, 0, False)
            q.CGEventKeyboardSetUnicodeString(ev_d, len(ch), ch)
            q.CGEventKeyboardSetUnicodeString(ev_u, len(ch), ch)
            q.CGEventPost(q.kCGHIDEventTap, ev_d)
            q.CGEventPost(q.kCGHIDEventTap, ev_u)
            time.sleep(0.005)
        return True

    def type_text(
        self,
        text: str,
        *,
        mode: str = "auto",
        preserve_clipboard: bool = True,
    ) -> bool:
        if mode == "keystroke" and self._quartz is not None:
            return self._type_unicode_quartz(text)
        prev_clip = self.get_clipboard() if preserve_clipboard else None
        if not self.set_clipboard(text):
            return self._type_unicode_quartz(text)
        time.sleep(0.03)
        ok = self.send_key("super+v")
        if preserve_clipboard and prev_clip is not None:
            time.sleep(0.08)
            self.set_clipboard(prev_clip)
        return ok

    # ---- Accessibility ----

    def inspect_elements(
        self,
        *,
        window_id: str | None = None,
        max_elements: int = 120,
        include_text: bool = False,
        include_patterns: bool = False,
        query: str = "",
    ) -> tuple[WindowInfo | None, list[UIElementInfo]]:
        if window_id:
            self.ensure_window_ready(window_id)
        gx, gy, gw, gh = self.get_monitor_geo(None)
        script = f'''
tell application "System Events"
    set frontProc to first application process whose frontmost is true
    set outList to ""
    set cnt to 0
    tell frontProc
        repeat with e in entire contents of window 1
            if cnt >= {int(max_elements)} then exit repeat
            try
                set r to role of e as text
                set n to name of e
                if n is not missing value and (n as text) is not "" then
                    set p to position of e
                    set s to size of e
                    set outList to outList & r & "\\t" & (n as text) & "\\t" & (item 1 of p) & "," & (item 2 of p) & "," & (item 1 of s) & "," & (item 2 of s) & linefeed
                    set cnt to cnt + 1
                end if
            end try
        end repeat
    end tell
    return outList
end tell
'''
        q_low = query.strip().lower()
        results: list[UIElementInfo] = []
        try:
            raw = self._osascript(script, timeout=5.0)
            for line in raw.splitlines():
                parts = line.split("\t")
                if len(parts) < 3:
                    continue
                role, name, coords = parts[0], parts[1].strip(), parts[2]
                if q_low and q_low not in name.lower():
                    continue
                nums = [int(float(v)) for v in coords.split(",")]
                if len(nums) != 4 or nums[2] <= 4 or nums[3] <= 4:
                    continue
                x, y, w, h = nums
                cx, cy = x + w // 2, y + h // 2
                nx = max(0, min(1000, int(round((cx - gx) * 1000.0 / max(1, gw)))))
                ny = max(0, min(1000, int(round((cy - gy) * 1000.0 / max(1, gh)))))
                ref_id = f"e{len(results) + 1}"
                results.append(UIElementInfo(ref=ref_id, name=name, role=role, rect=(x, y, w, h), norm_center=(nx, ny)))
        except Exception:
            pass
        for e in results:
            self._last_inspect_refs[e.ref] = e
        return (None, results)

    def click_element_by_name(self, name: str) -> str | None:
        target = self._escape_applescript(name.strip())
        if not target:
            return None
        script = f'''
tell application "System Events"
    set frontProc to first application process whose frontmost is true
    tell frontProc
        set elems to entire contents of window 1
        repeat with e in elems
            try
                set n to name of e
                if n is not missing value and (n as text) contains "{target}" then
                    click e
                    return n as text
                end if
            end try
        end repeat
    end tell
end tell
return ""
'''
        try:
            matched = self._osascript(script, timeout=4.0)
            return matched or None
        except Exception:
            return None

    # ---- Apps / URLs / Folders / Media / Terminal ----

    def open_url(self, url: str) -> bool:
        try:
            subprocess.Popen(["open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
        except Exception:
            return False

    def open_folder(self, folder_key: str) -> str | None:
        hit = _MAC_FOLDER_MAP.get(folder_key)
        if not hit:
            return None
        raw_dir, msg = hit
        subprocess.Popen(["open", os.path.expanduser(raw_dir)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return msg

    def launch_app(self, target: str) -> bool:
        t = target.strip()
        if not t:
            return False
        try:
            if "://" in t or os.path.exists(t):
                subprocess.Popen(["open", t], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            else:
                subprocess.Popen(["open", "-a", t], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
        except Exception:
            return False

    def open_or_focus_app(self, alias: str) -> str | None:
        for aliases, app_name in _MAC_APP_CATALOG:
            if alias in aliases:
                subprocess.Popen(["open", "-a", app_name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return f"已打开 {aliases[0]}"
        return None

    def launch_terminal_command(self, cmd: str) -> bool:
        esc = self._escape_applescript(cmd)
        try:
            self._osascript(f'tell application "Terminal"\nactivate\ndo script "{esc}"\nend tell')
            return True
        except Exception:
            return False

    def volume_change(self, action: str) -> bool:
        try:
            if action == "up":
                self._osascript("set volume output volume ((output volume of (get volume settings)) + 10)")
            elif action == "down":
                self._osascript("set volume output volume ((output volume of (get volume settings)) - 10)")
            elif action == "mute":
                self._osascript("set volume output muted not (output muted of (get volume settings))")
            else:
                return False
            return True
        except Exception:
            return False

    def media_control(self, action: str) -> bool:
        return False
