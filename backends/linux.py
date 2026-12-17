"""Native Linux (X11 + GTK3/mss + xdotool + wmctrl + xclip + AT-SPI2) desktop backend."""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import time
from typing import Any

from . import capture_region_jpeg_mss
from .base import DesktopBackend, MonitorInfo, WindowInfo, is_skydive_window

_SKIP_CLASSES = ("budgie-panel", "plank", "nemo-desktop", "showtime_desktop")

_LINUX_APP_CATALOG: list[tuple[tuple[str, ...], tuple[str, ...], list[str]]] = [
    (("浏览器", "chrome", "谷歌浏览器", "网页"), ("google-chrome.google-chrome", "firefox"), ["google-chrome"]),
    (("微信", "wechat"), ("wechat.wechat", "wechat", "微信"), ["wechat"]),
    (("终端", "命令行", "terminal", "tilix"), ("tilix.tilix", "tilix", "gnome-terminal", "terminal"), ["tilix"]),
    (("设置", "系统设置", "settings"), ("gnome-control-center", "budgie-control-center", "设置"), ["gnome-control-center"]),
    (("文件", "文件管理器", "资源管理器", "文件夹"), ("nemo.nemo", "nautilus", "files", "主目录"), ["nemo"]),
    (("obsidian", "笔记"), ("obsidian",), ["gtk-launch", "obsidian.desktop"]),
    (("qq", "扣扣"), ("qq.qq", "qq"), ["gtk-launch", "qq.desktop"]),
    (("xmind", "思维导图"), ("xmind",), ["gtk-launch", "xmind.desktop"]),
    (("magpie", "喜鹊"), ("magpie",), ["gtk-launch", "magpie.desktop"]),
    (("claude", "克劳德"), ("claude",), ["gtk-launch", "com.anthropic.Claude.desktop"]),
    (("计算器", "calculator"), ("gnome-calculator", "calculator"), ["gnome-calculator"]),
]

_LINUX_FOLDER_MAP: dict[str, tuple[str, str]] = {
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


class LinuxBackend(DesktopBackend):
    """Linux X11 backend preserving full SkyDive native speed, with mss fallback if PyGObject is absent."""

    platform_name = "linux"

    def __init__(self) -> None:
        os.environ.setdefault("DISPLAY", ":0")
        self._gdk: Any = None
        try:
            import gi

            gi.require_version("Gdk", "3.0")
            from gi.repository import Gdk

            self._gdk = Gdk
        except Exception:
            self._gdk = None

    @staticmethod
    def _run_bg(cmd: list[str]) -> bool:
        try:
            subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            return True
        except Exception:
            return False

    @staticmethod
    def _run_xdotool(*args: str, timeout: float = 2.0) -> bool:
        try:
            res = subprocess.run(
                ["xdotool", *args],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=timeout,
            )
            return res.returncode == 0
        except Exception:
            return False

    @staticmethod
    def _get_window_rect(wid: str) -> tuple[int, int, int, int] | None:
        try:
            geom = subprocess.check_output(
                ["xdotool", "getwindowgeometry", "--shell", wid],
                text=True,
                stderr=subprocess.DEVNULL,
                timeout=0.4,
            )
            vals: dict[str, int] = {}
            for line in geom.splitlines():
                if "=" in line:
                    k, v = line.split("=", 1)
                    vals[k.strip()] = int(v.strip())
            if all(k in vals for k in ("X", "Y", "WIDTH", "HEIGHT")):
                return vals["X"], vals["Y"], vals["WIDTH"], vals["HEIGHT"]
        except Exception:
            return None
        return None

    @staticmethod
    def _wmctrl_window_map() -> dict[int, tuple[str, str, str]]:
        result: dict[int, tuple[str, str, str]] = {}
        try:
            out = subprocess.check_output(["wmctrl", "-lx"], text=True, stderr=subprocess.DEVNULL, timeout=0.6)
        except Exception:
            return result
        for line in out.splitlines():
            parts = line.split(None, 4)
            if len(parts) < 5:
                continue
            wid_hex, _desk, wclass, _host, title = parts
            try:
                wid_int = int(wid_hex, 16)
            except ValueError:
                continue
            result[wid_int] = (wid_hex, wclass.lower(), title)
        return result

    @staticmethod
    def _window_class_and_title(wid: str) -> tuple[str, str]:
        wclass = ""
        title = ""
        try:
            wclass = subprocess.check_output(
                ["xprop", "-id", wid, "WM_CLASS"], text=True, stderr=subprocess.DEVNULL, timeout=0.3
            ).lower()
        except Exception:
            pass
        try:
            title = subprocess.check_output(
                ["xdotool", "getwindowname", wid], text=True, stderr=subprocess.DEVNULL, timeout=0.3
            ).strip()
        except Exception:
            pass
        return wclass, title

    def _active_window_class(self) -> str:
        try:
            wid = subprocess.check_output(
                ["xdotool", "getactivewindow"], text=True, stderr=subprocess.DEVNULL, timeout=0.3
            ).strip()
            out = subprocess.check_output(
                ["xprop", "-id", wid, "WM_CLASS"], text=True, stderr=subprocess.DEVNULL, timeout=0.3
            )
            return out.lower()
        except Exception:
            return ""

    # ---- Monitors & Screenshots ----

    def list_monitors(self) -> list[MonitorInfo]:
        if self._gdk is not None:
            display = self._gdk.Display.get_default()
            if display is not None:
                out: list[MonitorInfo] = []
                for idx in range(display.get_n_monitors()):
                    mon = display.get_monitor(idx)
                    if mon is None:
                        continue
                    geo = mon.get_geometry()
                    out.append(
                        MonitorInfo(
                            index=idx,
                            primary=bool(mon.is_primary()),
                            x=geo.x,
                            y=geo.y,
                            width=geo.width,
                            height=geo.height,
                        )
                    )
                if out:
                    return out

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
            return []

    def capture_monitor_jpeg(
        self,
        monitor: int | None = None,
        max_width: int = 1280,
        quality: int = 75,
    ) -> tuple[bytes, tuple[int, int, int, int], tuple[int, int]]:
        gx, gy, gw, gh = self.get_monitor_geo(monitor)
        if self._gdk is not None:
            root = self._gdk.get_default_root_window()
            if root is not None:
                pb = self._gdk.pixbuf_get_from_window(root, gx, gy, gw, gh)
                if pb is not None:
                    if gw > max_width:
                        scale = max_width / float(gw)
                        w2 = max_width
                        h2 = max(1, int(round(gh * scale)))
                        pb = pb.scale_simple(w2, h2, 2)
                    else:
                        w2, h2 = gw, gh
                    ok, jpg = pb.save_to_bufferv("jpeg", ["quality"], [str(quality)])
                    if ok:
                        return bytes(jpg), (gx, gy, gw, gh), (w2, h2)

        jpg, img_size = capture_region_jpeg_mss(gx, gy, gw, gh, max_width=max_width, quality=quality)
        return jpg, (gx, gy, gw, gh), img_size

    # ---- Windows ----

    def get_skydive_rect(self) -> tuple[int, int, int, int] | None:
        wmap = self._wmctrl_window_map()
        for wid_hex, wclass, title in wmap.values():
            if is_skydive_window(wclass, title):
                rect = self._get_window_rect(wid_hex)
                if rect and rect[2] > 50 and rect[3] > 50:
                    return rect
        return None

    def list_windows(self) -> list[WindowInfo]:
        active_int: int | None = None
        try:
            aw = subprocess.check_output(
                ["xdotool", "getactivewindow"], text=True, stderr=subprocess.DEVNULL, timeout=0.3
            ).strip()
            if aw:
                active_int = int(aw)
        except Exception:
            pass

        try:
            out = subprocess.check_output(["wmctrl", "-lx"], text=True, stderr=subprocess.DEVNULL, timeout=0.6)
        except Exception:
            return []

        wins: list[WindowInfo] = []
        for line in out.splitlines():
            parts = line.split(None, 4)
            if len(parts) < 5:
                continue
            wid, _desk, wclass, _host, title = parts
            wl = wclass.lower()
            if is_skydive_window(wl, title) or any(sc in wl for sc in _SKIP_CLASSES):
                continue
            rect = self._get_window_rect(wid)
            try:
                is_active = active_int is not None and int(wid, 16) == active_int
            except ValueError:
                is_active = False
            wins.append(WindowInfo(id=wid, wm_class=wl, title=title, rect=rect, is_active=is_active))
        return wins

    def get_top_target_window(self) -> tuple[str, int, int, int, int] | None:
        try:
            active_wid = subprocess.check_output(
                ["xdotool", "getactivewindow"], text=True, stderr=subprocess.DEVNULL, timeout=0.3
            ).strip()
            if active_wid:
                wclass, title = self._window_class_and_title(active_wid)
                if not is_skydive_window(wclass, title) and not any(sc in wclass for sc in _SKIP_CLASSES):
                    rect = self._get_window_rect(active_wid)
                    if rect and rect[2] > 50 and rect[3] > 50:
                        return (active_wid, *rect)
        except Exception:
            pass

        wmap = self._wmctrl_window_map()
        try:
            stack_out = subprocess.check_output(
                ["xprop", "-root", "_NET_CLIENT_LIST_STACKING"],
                text=True,
                stderr=subprocess.DEVNULL,
                timeout=0.4,
            )
            hex_ids = re.findall(r"0x[0-9a-fA-F]+", stack_out)
            for wid_hex in reversed(hex_ids):
                try:
                    wid_int = int(wid_hex, 16)
                except ValueError:
                    continue
                info = wmap.get(wid_int)
                if info:
                    wid_s, wclass, title = info
                else:
                    wid_s = wid_hex
                    wclass, title = self._window_class_and_title(wid_s)
                if is_skydive_window(wclass, title) or any(sc in wclass for sc in _SKIP_CLASSES):
                    continue
                rect = self._get_window_rect(wid_s)
                if rect and rect[2] > 50 and rect[3] > 50:
                    return (wid_s, *rect)
        except Exception:
            pass
        return None

    def focus_window_by_id(self, wid: str) -> bool:
        target = wid.strip()
        wid_arg = target if target.lower().startswith("0x") else (hex(int(target)) if target.isdigit() else target)
        try:
            res = subprocess.run(
                ["wmctrl", "-ia", wid_arg],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=1.0,
            )
            if res.returncode == 0:
                return True
        except Exception:
            pass
        return self._run_xdotool("windowactivate", wid_arg, timeout=0.6)

    def ensure_target_window_focused(self) -> tuple[str, int, int, int, int] | None:
        try:
            active_wid = subprocess.check_output(
                ["xdotool", "getactivewindow"], text=True, stderr=subprocess.DEVNULL, timeout=0.3
            ).strip()
            if active_wid:
                wclass, title = self._window_class_and_title(active_wid)
                if not is_skydive_window(wclass, title) and not any(sc in wclass for sc in _SKIP_CLASSES):
                    rect = self._get_window_rect(active_wid)
                    if rect and rect[2] > 50 and rect[3] > 50:
                        return (active_wid, *rect)
        except Exception:
            pass

        top = self.get_top_target_window()
        if top is not None:
            self.focus_window_by_id(top[0])
            time.sleep(0.06)
        return top

    def maximize_window(self, wid: str) -> bool:
        return self._run_bg(["wmctrl", "-ir", wid, "-b", "add,maximized_vert,maximized_horz"])

    def restore_window(self, wid: str) -> bool:
        return self._run_bg(["wmctrl", "-ir", wid, "-b", "remove,maximized_vert,maximized_horz"])

    def minimize_window(self, wid: str) -> bool:
        return self._run_xdotool("windowminimize", wid)

    # ---- Mouse ----

    def get_mouse_position(self) -> tuple[int, int] | None:
        try:
            out = subprocess.check_output(
                ["xdotool", "getmouselocation", "--shell"], text=True, stderr=subprocess.DEVNULL, timeout=0.3
            )
            vals: dict[str, int] = {}
            for line in out.splitlines():
                if "=" in line:
                    k, v = line.split("=", 1)
                    if k.strip() in ("X", "Y"):
                        vals[k.strip()] = int(v.strip())
            if "X" in vals and "Y" in vals:
                return (vals["X"], vals["Y"])
        except Exception:
            pass
        return None

    def move_mouse(self, x: int, y: int) -> bool:
        return self._run_xdotool("mousemove", str(int(x)), str(int(y)))

    def click(self, x: int, y: int, button: str = "left") -> bool:
        if not self.move_mouse(x, y):
            return False
        time.sleep(0.02)
        if button == "left":
            return self._run_xdotool("click", "1")
        if button == "double":
            return self._run_xdotool("click", "--repeat", "2", "--delay", "60", "1")
        if button == "right":
            return self._run_xdotool("click", "3")
        return False

    def scroll(
        self,
        direction: str,
        steps: int = 6,
        x: int | None = None,
        y: int | None = None,
    ) -> bool:
        if x is not None and y is not None:
            self.move_mouse(x, y)
            time.sleep(0.02)
        else:
            self.ensure_pointer_in_target_window()
        btn = "5" if direction == "down" else "4"
        return self._run_xdotool("click", "--repeat", str(max(1, steps)), "--delay", "18", btn)

    # ---- Keyboard & Text ----

    def send_key(self, combo: str) -> bool:
        return self._run_xdotool("key", "--clearmodifiers", combo)

    def type_text(self, text: str) -> bool:
        self.ensure_target_window_focused()
        clip_cmd = ["xclip", "-selection", "clipboard"] if shutil.which("xclip") else ["xsel", "--clipboard", "--input"]
        try:
            proc = subprocess.Popen(
                clip_cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            try:
                proc.communicate(input=text.encode("utf-8"), timeout=1.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.communicate()
        except Exception:
            return False

        wclass = self._active_window_class()
        is_term = any(t in wclass for t in ("terminal", "tilix", "kitty", "alacritty", "konsole", "xterm", "wezterm"))
        combo = "ctrl+shift+v" if is_term else "ctrl+v"
        time.sleep(0.03)
        return self._run_xdotool("key", "--clearmodifiers", combo, timeout=1.0)

    # ---- AT-SPI2 ----

    def click_element_by_name(self, name: str) -> str | None:
        target = name.strip().lower()
        if not target or len(target) > 16:
            return None
        try:
            import gi

            gi.require_version("Atspi", "2.0")
            from gi.repository import Atspi

            desktop = Atspi.get_desktop(0)
            if desktop is None:
                return None

            active_win = None
            for i in range(desktop.get_child_count()):
                app = desktop.get_child_at_index(i)
                if not app:
                    continue
                app_name = (app.get_name() or "").lower()
                if "skydive" in app_name or app_name == "app.py":
                    continue
                for j in range(app.get_child_count()):
                    win = app.get_child_at_index(j)
                    if not win:
                        continue
                    st = win.get_state_set()
                    if st and st.contains(Atspi.StateType.ACTIVE):
                        active_win = win
                        break
                if active_win:
                    break

            if active_win is None:
                return None

            clickable_roles = {
                Atspi.Role.PUSH_BUTTON,
                Atspi.Role.TOGGLE_BUTTON,
                Atspi.Role.MENU_ITEM,
                Atspi.Role.PAGE_TAB,
                Atspi.Role.LINK,
                Atspi.Role.CHECK_BOX,
                Atspi.Role.RADIO_BUTTON,
            }
            queue = [active_win]
            visited = 0
            best: tuple[str, int, int] | None = None
            while queue and visited < 260:
                node = queue.pop(0)
                visited += 1
                try:
                    role = node.get_role()
                    elem_name = (node.get_name() or "").strip()
                    if elem_name and role in clickable_roles:
                        low = elem_name.lower()
                        if low == target or target in low:
                            st = node.get_state_set()
                            if st and st.contains(Atspi.StateType.SHOWING) and st.contains(Atspi.StateType.VISIBLE):
                                comp = node.get_component_iface()
                                if comp:
                                    ext = comp.get_extents(Atspi.CoordType.SCREEN)
                                    if ext.width > 4 and ext.height > 4:
                                        cx = int(ext.x + ext.width / 2)
                                        cy = int(ext.y + ext.height / 2)
                                        best = (elem_name, cx, cy)
                                        if low == target:
                                            break
                    n_child = min(node.get_child_count(), 40)
                    for k in range(n_child):
                        ch = node.get_child_at_index(k)
                        if ch is not None:
                            queue.append(ch)
                except Exception:
                    continue

            if best:
                matched_name, cx, cy = best
                if self.click(cx, cy, "left"):
                    return matched_name
        except Exception:
            return None
        return None

    # ---- Apps / URLs / Folders / Media / Terminal ----

    def open_url(self, url: str) -> bool:
        ok = self._run_bg(["xdg-open", url])
        self.activate_window_matching(("google-chrome.google-chrome", "firefox"))
        return ok

    def open_folder(self, folder_key: str) -> str | None:
        hit = _LINUX_FOLDER_MAP.get(folder_key)
        if not hit:
            return None
        raw_dir, msg = hit
        if folder_key in ("主目录", "家目录", "home"):
            for w in self.list_windows():
                if "nemo" in w.wm_class and w.title.strip() in ("主目录", os.path.basename(os.path.expanduser("~"))):
                    self.focus_window_by_id(w.id)
                    return msg
        fm = "nemo" if shutil.which("nemo") else "xdg-open"
        self._run_bg([fm, os.path.expanduser(raw_dir)])
        if fm == "nemo":
            self.activate_window_matching(("nemo.nemo", "主目录"))
        return msg

    def open_or_focus_app(self, alias: str) -> str | None:
        for aliases, wm_keys, launch_cmd in _LINUX_APP_CATALOG:
            if alias in aliases:
                hit = self.activate_window_matching(wm_keys)
                if hit:
                    return f"已切到 {aliases[0]}"
                self._run_bg(launch_cmd)
                return f"已打开 {aliases[0]}"
        return None

    def launch_terminal_command(self, cmd: str) -> bool:
        inner = f'export PATH="$HOME/.local/bin:$PATH"; {cmd}; exec bash'
        wrapped = f"bash -lc {shlex.quote(inner)}"
        if shutil.which("tilix"):
            return self._run_bg(["tilix", "-e", wrapped])
        if shutil.which("gnome-terminal"):
            return self._run_bg(["gnome-terminal", "--", "bash", "-lc", inner])
        return self._run_bg(["x-terminal-emulator", "-e", wrapped])

    def volume_change(self, action: str) -> bool:
        if action == "up":
            return self._run_bg(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "10%+"])
        if action == "down":
            return self._run_bg(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "10%-"])
        if action == "mute":
            return self._run_bg(["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "toggle"])
        return False

    def media_control(self, action: str) -> bool:
        key_map = {"next": "XF86AudioNext", "prev": "XF86AudioPrev", "play_pause": "XF86AudioPlay"}
        key = key_map.get(action)
        return bool(key and self._run_xdotool("key", key))
