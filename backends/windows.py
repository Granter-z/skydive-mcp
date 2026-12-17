"""Native Windows Sky-class desktop backend: Win32 API (ctypes) + mss/Pillow + Windows UI Automation.

Features:
- Per-Monitor DPI-Aware V2 coordinate consistency
- Window-scoped capture & actions (eliminates focus drift)
- Full mouse primitives: left/double/right/middle/hover, modifier clicks, smooth drag, 4-way scroll (WHEEL + HWHEEL)
- Dual-mode UTF-8 typing: native KEYEVENTF_UNICODE keystroke synthesis (handles Emoji surrogate pairs & apps
  that block/hijack Ctrl+V like Win11 Calculator Graphing & Paint Text!) + clipboard-preserving fast paste
- Deep semantic UI Automation inspection (`inspect_elements`) with pattern discovery & cached `e1..eN` refs
- Universal app launcher (`launch_app`) & full window lifecycle (focus/minimize/maximize/restore/close/move_resize)
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import shlex
import shutil
import subprocess
import time
from typing import Any

from . import capture_region_jpeg_mss
from .base import DesktopBackend, MonitorInfo, UIElementInfo, WindowInfo, is_skydive_window
from .win_overlay import get_windows_hud
from .win_uia import check_point_occlusion, fast_inspect_hwnd

# ---- Win32 constants ----

MONITORINFOF_PRIMARY = 0x00000001
GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_APPWINDOW = 0x00040000
DWMWA_CLOAKED = 14
DWMWA_EXTENDED_FRAME_BOUNDS = 9
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

WM_CLOSE = 0x0010

SW_RESTORE = 9
SW_SHOWMAXIMIZED = 3
SW_MINIMIZE = 6
SW_SHOW = 5
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x01000
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000
WHEEL_DELTA = 120

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002

ULONG_PTR = ctypes.c_size_t


class RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


class POINT(ctypes.Structure):
    _fields_ = [
        ("x", ctypes.c_long),
        ("y", ctypes.c_long),
    ]


class MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.DWORD),
        ("rcMonitor", RECT),
        ("rcWork", RECT),
        ("dwFlags", wt.DWORD),
    ]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", ctypes.c_long),
        ("dy", ctypes.c_long),
        ("mouseData", wt.DWORD),
        ("dwFlags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wt.WORD),
        ("wScan", wt.WORD),
        ("dwFlags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wt.DWORD),
        ("wParamL", wt.WORD),
        ("wParamH", wt.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", MOUSEINPUT),
        ("ki", KEYBDINPUT),
        ("hi", HARDWAREINPUT),
    ]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [
        ("type", wt.DWORD),
        ("u", _INPUT_UNION),
    ]


_EXTENDED_VKS = {
    0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28,
    0x2D, 0x2E, 0x5B, 0x5C, 0xA3, 0xA5,
}

_WIN_VK: dict[str, int] = {
    "return": 0x0D, "enter": 0x0D,
    "escape": 0x1B, "esc": 0x1B,
    "backspace": 0x08, "bksp": 0x08,
    "delete": 0x2E, "del": 0x2E,
    "tab": 0x09, "space": 0x20,
    "ctrl": 0x11, "control": 0x11,
    "alt": 0x12, "menu": 0x12, "option": 0x12,
    "shift": 0x10,
    "super": 0x5B, "win": 0x5B, "meta": 0x5B, "cmd": 0x5B,
    "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "page_up": 0x21, "pageup": 0x21,
    "page_down": 0x22, "pagedown": 0x22,
    "home": 0x24, "end": 0x23, "insert": 0x2D,
    "equal": 0xBB, "plus": 0xBB, "=": 0xBB, "+": 0xBB,
    "minus": 0xBD, "-": 0xBD,
    "comma": 0xBC, ",": 0xBC,
    "period": 0xBE, ".": 0xBE,
    "slash": 0xBF, "/": 0xBF,
    "semicolon": 0xBA, ";": 0xBA,
    "apostrophe": 0xDE, "'": 0xDE,
    "bracketleft": 0xDB, "[": 0xDB,
    "bracketright": 0xDD, "]": 0xDD,
    "backslash": 0xDC, "\\": 0xDC,
    "grave": 0xC0, "`": 0xC0,
    "printscreen": 0x2C, "snapshot": 0x2C,
    "xf86audionext": 0xB0, "xf86audioprev": 0xB1, "xf86audioplay": 0xB3,
    "xf86audiomute": 0xAD, "xf86audiolowervolume": 0xAE, "xf86audioraisevolume": 0xAF,
}
for _i in range(1, 13):
    _WIN_VK[f"f{_i}"] = 0x6F + _i
for _ch in "abcdefghijklmnopqrstuvwxyz":
    _WIN_VK[_ch] = ord(_ch.upper())
for _ch in "0123456789":
    _WIN_VK[_ch] = ord(_ch)

_SKIP_CLASSES = (
    "progman", "workerw", "shell_traywnd", "shell_secondarytraywnd",
    "windows.ui.core.corewindow", "ime", "msctfime ui",
)

_SKIP_TITLES = (
    "program manager", "windows input experience",
    "microsoft text input application", "default ime", "msctfime ui",
)

_TERMINAL_HINTS = (
    "windowsterminal", "cascadia_hosting_window_class",
    "mintty", "alacritty", "wezterm", "kitty",
)

# Apps where Ctrl+V is hijacked (e.g. Paste Image in Paint) or ignored (e.g. Calculator Graphing RichEditBox)
_KEYSTROKE_PREFERRED_APPS = (
    "mspaint", "calculator", "applicationframehost",
)

_WIN_APP_CATALOG: list[tuple[tuple[str, ...], tuple[str, ...], str | list[str]]] = [
    (("浏览器", "chrome", "谷歌浏览器", "网页"), ("chrome", "msedge", "firefox"), "https://"),
    (("edge", "微软浏览器"), ("msedge", "edge"), ["cmd", "/c", "start", "", "msedge"]),
    (("微信", "wechat"), ("wechat", "weixin", "微信"), ["cmd", "/c", "start", "", "WeChat"]),
    (("终端", "命令行", "terminal", "tilix", "powershell", "cmd"), ("windowsterminal", "powershell", "pwsh", "cmd", "终端"), "terminal"),
    (("设置", "系统设置", "settings"), ("systemsettings", "设置", "settings"), "ms-settings:"),
    (("文件", "文件管理器", "资源管理器", "文件夹"), ("explorer", "文件资源管理器", "file explorer"), ["explorer.exe"]),
    (("记事本", "notepad"), ("notepad", "记事本"), ["notepad.exe"]),
    (("画图", "paint", "mspaint"), ("mspaint", "画图", "paint"), ["mspaint.exe"]),
    (("计算器", "calculator"), ("calculator", "计算器"), ["calc.exe"]),
    (("任务管理器", "taskmgr"), ("taskmgr", "任务管理器", "task manager"), ["taskmgr.exe"]),
    (("截屏", "截图工具", "snippingtool"), ("snippingtool", "截图工具"), ["explorer.exe", "ms-screenclip:"]),
    (("vscode", "vs code", "代码编辑器"), ("code", "visual studio code"), ["cmd", "/c", "start", "", "code"]),
    (("obsidian", "笔记"), ("obsidian",), ["cmd", "/c", "start", "", "obsidian://"]),
    (("qq", "扣扣"), ("qq",), ["cmd", "/c", "start", "", "QQ"]),
    (("xmind", "思维导图"), ("xmind",), ["cmd", "/c", "start", "", "xmind"]),
    (("claude", "克劳德"), ("claude",), ["cmd", "/c", "start", "", "claude"]),
]

_WIN_FOLDER_MAP: dict[str, tuple[str, str]] = {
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

_UIA_INTERACTIVE_ROLES = {
    "ButtonControl",
    "MenuItemControl",
    "TabItemControl",
    "HyperlinkControl",
    "CheckBoxControl",
    "RadioButtonControl",
    "SplitButtonControl",
    "ListItemControl",
    "TreeItemControl",
    "ComboBoxControl",
    "EditControl",
    "SliderControl",
    "SpinnerControl",
    "DataItemControl",
    "MenuBarControl",
    "ScrollBarControl",
    "DocumentControl",
}

_UIA_CONTAINER_CANDIDATE_ROLES = {
    "GroupControl",
    "CustomControl",
    "PaneControl",
    "TextControl",
}


class WindowsBackend(DesktopBackend):
    """Native Windows Sky-class desktop backend with DPI awareness and full Win32/UIA capabilities."""

    platform_name = "windows"

    def __init__(self) -> None:
        super().__init__()
        self._user32 = ctypes.windll.user32
        self._kernel32 = ctypes.windll.kernel32
        self._dwmapi = getattr(ctypes.windll, "dwmapi", None)
        self._setup_win32_signatures()
        self._enable_dpi_awareness()

    def _setup_win32_signatures(self) -> None:
        u = self._user32
        k = self._kernel32

        u.GetForegroundWindow.restype = wt.HWND
        u.GetWindowTextLengthW.argtypes = [wt.HWND]
        u.GetWindowTextLengthW.restype = ctypes.c_int
        u.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
        u.GetWindowTextW.restype = ctypes.c_int
        u.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
        u.GetClassNameW.restype = ctypes.c_int
        u.IsWindow.argtypes = [wt.HWND]
        u.IsWindow.restype = wt.BOOL
        u.IsWindowVisible.argtypes = [wt.HWND]
        u.IsWindowVisible.restype = wt.BOOL
        u.IsIconic.argtypes = [wt.HWND]
        u.IsIconic.restype = wt.BOOL
        u.IsZoomed.argtypes = [wt.HWND]
        u.IsZoomed.restype = wt.BOOL
        u.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(RECT)]
        u.GetWindowRect.restype = wt.BOOL
        u.GetWindowLongW.argtypes = [wt.HWND, ctypes.c_int]
        u.GetWindowLongW.restype = ctypes.c_long
        u.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
        u.GetWindowThreadProcessId.restype = wt.DWORD
        u.SetForegroundWindow.argtypes = [wt.HWND]
        u.SetForegroundWindow.restype = wt.BOOL
        u.BringWindowToTop.argtypes = [wt.HWND]
        u.BringWindowToTop.restype = wt.BOOL
        u.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
        u.ShowWindow.restype = wt.BOOL
        u.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.UINT]
        u.SetWindowPos.restype = wt.BOOL
        u.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
        u.PostMessageW.restype = wt.BOOL
        u.AttachThreadInput.argtypes = [wt.DWORD, wt.DWORD, wt.BOOL]
        u.AttachThreadInput.restype = wt.BOOL
        u.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
        u.SetCursorPos.restype = wt.BOOL
        u.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
        u.GetCursorPos.restype = wt.BOOL
        u.GetSystemMetrics.argtypes = [ctypes.c_int]
        u.GetSystemMetrics.restype = ctypes.c_int
        u.SendInput.argtypes = [wt.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
        u.SendInput.restype = wt.UINT
        u.GetMonitorInfoW.argtypes = [wt.HMONITOR, ctypes.POINTER(MONITORINFO)]
        u.GetMonitorInfoW.restype = wt.BOOL
        u.OpenClipboard.argtypes = [wt.HWND]
        u.OpenClipboard.restype = wt.BOOL
        u.EmptyClipboard.restype = wt.BOOL
        u.CloseClipboard.restype = wt.BOOL
        u.GetClipboardData.argtypes = [wt.UINT]
        u.GetClipboardData.restype = ctypes.c_void_p
        u.SetClipboardData.argtypes = [wt.UINT, ctypes.c_void_p]
        u.SetClipboardData.restype = ctypes.c_void_p

        k.GetCurrentThreadId.restype = wt.DWORD
        k.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
        k.OpenProcess.restype = wt.HANDLE
        k.CloseHandle.argtypes = [wt.HANDLE]
        k.CloseHandle.restype = wt.BOOL
        k.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
        k.QueryFullProcessImageNameW.restype = wt.BOOL
        k.GlobalAlloc.argtypes = [wt.UINT, ctypes.c_size_t]
        k.GlobalAlloc.restype = ctypes.c_void_p
        k.GlobalLock.argtypes = [ctypes.c_void_p]
        k.GlobalLock.restype = ctypes.c_void_p
        k.GlobalUnlock.argtypes = [ctypes.c_void_p]
        k.GlobalUnlock.restype = wt.BOOL
        k.GlobalFree.argtypes = [ctypes.c_void_p]
        k.GlobalFree.restype = ctypes.c_void_p

    def _enable_dpi_awareness(self) -> None:
        try:
            self._user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
            self._user32.SetProcessDpiAwarenessContext.restype = wt.BOOL
            if self._user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
                return
        except Exception:
            pass
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
            return
        except Exception:
            pass
        try:
            self._user32.SetProcessDPIAware()
        except Exception:
            pass

    # ---- Low-level Win32 helpers ----

    def _is_cloaked(self, hwnd: int) -> bool:
        if self._dwmapi is None:
            return False
        cloaked = wt.DWORD(0)
        try:
            res = self._dwmapi.DwmGetWindowAttribute(
                wt.HWND(hwnd), wt.DWORD(DWMWA_CLOAKED), ctypes.byref(cloaked), ctypes.sizeof(cloaked)
            )
            return res == 0 and cloaked.value != 0
        except Exception:
            return False

    def _hwnd_title(self, hwnd: int) -> str:
        length = self._user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(length + 1)
        self._user32.GetWindowTextW(hwnd, buf, length + 1)
        return buf.value.strip()

    def _hwnd_class(self, hwnd: int) -> str:
        buf = ctypes.create_unicode_buffer(256)
        self._user32.GetClassNameW(hwnd, buf, 256)
        return buf.value.strip().lower()

    def _hwnd_pid_and_process(self, hwnd: int) -> tuple[int, str]:
        pid = wt.DWORD(0)
        self._user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return (0, "")
        handle = self._kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if not handle:
            return (int(pid.value), "")
        try:
            size = wt.DWORD(512)
            buf = ctypes.create_unicode_buffer(512)
            if self._kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                exe = os.path.basename(buf.value).lower()
                return (int(pid.value), exe[:-4] if exe.endswith(".exe") else exe)
        finally:
            self._kernel32.CloseHandle(handle)
        return (int(pid.value), "")

    def _hwnd_wm_class(self, hwnd: int) -> tuple[int, str]:
        pid, proc = self._hwnd_pid_and_process(hwnd)
        cls = self._hwnd_class(hwnd)
        if proc and cls:
            return (pid, f"{proc}.{cls}")
        return (pid, proc or cls)

    def _hwnd_rect(self, hwnd: int) -> tuple[int, int, int, int] | None:
        if self._user32.IsIconic(hwnd):
            return None
        r = RECT()
        # Prefer DWM extended frame bounds for crisp shadow-free bounds on Win10/11
        got_dwm = False
        if self._dwmapi is not None:
            try:
                res = self._dwmapi.DwmGetWindowAttribute(
                    wt.HWND(hwnd), wt.DWORD(DWMWA_EXTENDED_FRAME_BOUNDS), ctypes.byref(r), ctypes.sizeof(r)
                )
                got_dwm = (res == 0 and (r.right - r.left) > 0 and (r.bottom - r.top) > 0)
            except Exception:
                got_dwm = False
        if not got_dwm and not self._user32.GetWindowRect(hwnd, ctypes.byref(r)):
            return None
        w = r.right - r.left
        h = r.bottom - r.top
        if w <= 0 or h <= 0 or r.left <= -30000 or r.top <= -30000:
            return None
        return (r.left, r.top, w, h)

    def _build_window_info(self, hwnd: int, fg_hwnd: int, *, allow_minimized: bool = True) -> WindowInfo | None:
        if not self._user32.IsWindowVisible(hwnd):
            return None
        if self._is_cloaked(hwnd):
            return None
        title = self._hwnd_title(hwnd)
        if not title or title.lower() in _SKIP_TITLES:
            return None
        ex_style = self._user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        if (ex_style & WS_EX_TOOLWINDOW) and not (ex_style & WS_EX_APPWINDOW):
            return None
        cls = self._hwnd_class(hwnd)
        if cls in _SKIP_CLASSES:
            return None
        pid, wclass = self._hwnd_wm_class(hwnd)
        if is_skydive_window(wclass, title):
            return None

        is_min = bool(self._user32.IsIconic(hwnd))
        is_max = bool(self._user32.IsZoomed(hwnd))
        if is_min and not allow_minimized:
            return None

        rect = None if is_min else self._hwnd_rect(hwnd)
        if not is_min and (rect is None or rect[2] < 40 or rect[3] < 40):
            return None

        return WindowInfo(
            id=f"0x{hwnd:08x}",
            wm_class=wclass,
            title=title,
            rect=rect,
            is_active=(hwnd == fg_hwnd),
            is_minimized=is_min,
            is_maximized=is_max,
            pid=pid,
        )

    @staticmethod
    def _parse_hwnd(wid: str) -> int | None:
        s = wid.strip().lower()
        try:
            return int(s, 16) if s.startswith("0x") else int(s, 10)
        except ValueError:
            return None

    def _send_inputs(self, items: list[INPUT]) -> bool:
        if not items:
            return True
        arr = (INPUT * len(items))(*items)
        sent = self._user32.SendInput(len(items), arr, ctypes.sizeof(INPUT))
        return sent == len(items)

    @staticmethod
    def _mouse_input(flags: int, mouse_data: int = 0, dx: int = 0, dy: int = 0) -> INPUT:
        inp = INPUT()
        inp.type = INPUT_MOUSE
        inp.mi.dx = int(dx)
        inp.mi.dy = int(dy)
        inp.mi.dwFlags = flags
        inp.mi.mouseData = mouse_data & 0xFFFFFFFF
        return inp

    def _to_virtual_abs(self, x: int, y: int) -> tuple[int, int]:
        vx = self._user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
        vy = self._user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
        vw = max(1, self._user32.GetSystemMetrics(SM_CXVIRTUALSCREEN))
        vh = max(1, self._user32.GetSystemMetrics(SM_CYVIRTUALSCREEN))
        ax = int(round(((x - vx) + 0.5) * 65535.0 / vw))
        ay = int(round(((y - vy) + 0.5) * 65535.0 / vh))
        return (max(0, min(65535, ax)), max(0, min(65535, ay)))

    @staticmethod
    def _key_input(vk: int, *, up: bool = False) -> INPUT:
        flags = 0
        if vk in _EXTENDED_VKS:
            flags |= KEYEVENTF_EXTENDEDKEY
        if up:
            flags |= KEYEVENTF_KEYUP
        inp = INPUT()
        inp.type = INPUT_KEYBOARD
        inp.ki.wVk = vk
        inp.ki.dwFlags = flags
        return inp

    @staticmethod
    def _unicode_input(code_unit: int, *, up: bool = False) -> INPUT:
        flags = KEYEVENTF_UNICODE | (KEYEVENTF_KEYUP if up else 0)
        inp = INPUT()
        inp.type = INPUT_KEYBOARD
        inp.ki.wVk = 0
        inp.ki.wScan = code_unit & 0xFFFF
        inp.ki.dwFlags = flags
        return inp

    # ---- Monitors & Screenshots ----

    def list_monitors(self) -> list[MonitorInfo]:
        monitors: list[MonitorInfo] = []
        callback_type = ctypes.WINFUNCTYPE(wt.BOOL, wt.HMONITOR, wt.HDC, ctypes.POINTER(RECT), wt.LPARAM)

        def _cb(hmon: int, _hdc: int, _rect: Any, _lparam: int) -> bool:
            mi = MONITORINFO()
            mi.cbSize = ctypes.sizeof(MONITORINFO)
            if self._user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                rc = mi.rcMonitor
                monitors.append(
                    MonitorInfo(
                        index=len(monitors),
                        primary=bool(mi.dwFlags & MONITORINFOF_PRIMARY),
                        x=rc.left,
                        y=rc.top,
                        width=rc.right - rc.left,
                        height=rc.bottom - rc.top,
                    )
                )
            return True

        self._user32.EnumDisplayMonitors(0, 0, callback_type(_cb), 0)
        return monitors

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

    def list_windows(self) -> list[WindowInfo]:
        fg = int(self._user32.GetForegroundWindow() or 0)
        wins: list[WindowInfo] = []
        enum_proc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

        def _cb(hwnd: int, _lparam: int) -> bool:
            info = self._build_window_info(hwnd, fg, allow_minimized=True)
            if info is not None:
                wins.append(info)
            return True

        self._user32.EnumWindows(enum_proc(_cb), 0)
        return wins

    def get_top_target_window(self) -> tuple[str, int, int, int, int] | None:
        fg = int(self._user32.GetForegroundWindow() or 0)
        if fg:
            info = self._build_window_info(fg, fg, allow_minimized=False)
            if info is not None and info.rect is not None:
                return (info.id, *info.rect)

        top_found: list[tuple[str, int, int, int, int]] = []
        enum_proc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

        def _cb(hwnd: int, _lparam: int) -> bool:
            info = self._build_window_info(hwnd, fg, allow_minimized=False)
            if info is not None and info.rect is not None:
                top_found.append((info.id, *info.rect))
                return False
            return True

        self._user32.EnumWindows(enum_proc(_cb), 0)
        return top_found[0] if top_found else None

    def get_window_by_id(self, wid: str) -> WindowInfo | None:
        """O(1) direct Win32 lookup by HWND (~0.05ms vs ~15ms full EnumWindows)."""
        hwnd = self._parse_hwnd(wid)
        if not hwnd or not self._user32.IsWindow(hwnd):
            return None
        fg = int(self._user32.GetForegroundWindow() or 0)
        return self._build_window_info(hwnd, fg, allow_minimized=True)

    def ensure_window_ready(self, window_id: str | None) -> tuple[str, int, int, int, int] | None:
        """Zero-sleep fast path when target HWND is already foreground."""
        if not window_id:
            return self.ensure_target_window_focused()
        hwnd = self._parse_hwnd(window_id)
        if not hwnd or not self._user32.IsWindow(hwnd) or not self._user32.IsWindowVisible(hwnd):
            raise RuntimeError(f"目标窗口不存在或无法聚焦: {window_id}")
        fg = int(self._user32.GetForegroundWindow() or 0)
        already_fg = (fg == hwnd) and not bool(self._user32.IsIconic(hwnd))
        if not already_fg:
            if not self.focus_window_by_id(window_id):
                raise RuntimeError(f"目标窗口不存在或无法聚焦: {window_id}")
            time.sleep(0.03)
        rect = self._hwnd_rect(hwnd)
        if rect is not None:
            return (f"0x{hwnd:08x}", *rect)
        return self.get_top_target_window()

    def focus_window_by_id(self, wid: str) -> bool:
        hwnd = self._parse_hwnd(wid)
        if hwnd is None or hwnd <= 0 or not self._user32.IsWindow(hwnd):
            return False
        if not self._user32.IsWindowVisible(hwnd):
            return False

        if self._user32.IsIconic(hwnd):
            self._user32.ShowWindow(hwnd, SW_RESTORE)
            time.sleep(0.05)

        fg = int(self._user32.GetForegroundWindow() or 0)
        if fg == hwnd:
            return True

        cur_tid = self._kernel32.GetCurrentThreadId()
        fg_tid = self._user32.GetWindowThreadProcessId(fg, None) if fg else 0
        target_tid = self._user32.GetWindowThreadProcessId(hwnd, None)

        attached_fg = False
        attached_target = False
        try:
            if fg_tid and fg_tid != cur_tid:
                attached_fg = bool(self._user32.AttachThreadInput(cur_tid, fg_tid, True))
            if target_tid and target_tid != cur_tid and target_tid != fg_tid:
                attached_target = bool(self._user32.AttachThreadInput(cur_tid, target_tid, True))

            self._user32.BringWindowToTop(hwnd)
            ok = bool(self._user32.SetForegroundWindow(hwnd))
            if not ok:
                self._send_inputs([self._key_input(0x12, up=False), self._key_input(0x12, up=True)])
                ok = bool(self._user32.SetForegroundWindow(hwnd))
            return ok or int(self._user32.GetForegroundWindow() or 0) == hwnd
        finally:
            if attached_target:
                self._user32.AttachThreadInput(cur_tid, target_tid, False)
            if attached_fg:
                self._user32.AttachThreadInput(cur_tid, fg_tid, False)

    def ensure_target_window_focused(self) -> tuple[str, int, int, int, int] | None:
        fg = int(self._user32.GetForegroundWindow() or 0)
        if fg:
            info = self._build_window_info(fg, fg, allow_minimized=False)
            if info is not None and info.rect is not None:
                return (info.id, *info.rect)

        top = self.get_top_target_window()
        if top is not None:
            self.focus_window_by_id(top[0])
            time.sleep(0.05)
        return top

    def maximize_window(self, wid: str) -> bool:
        hwnd = self._parse_hwnd(wid)
        return bool(hwnd and self._user32.ShowWindow(hwnd, SW_SHOWMAXIMIZED))

    def restore_window(self, wid: str) -> bool:
        hwnd = self._parse_hwnd(wid)
        return bool(hwnd and self._user32.ShowWindow(hwnd, SW_RESTORE))

    def minimize_window(self, wid: str) -> bool:
        hwnd = self._parse_hwnd(wid)
        return bool(hwnd and self._user32.ShowWindow(hwnd, SW_MINIMIZE))

    def close_window_by_id(self, wid: str) -> bool:
        hwnd = self._parse_hwnd(wid)
        if not hwnd or not self._user32.IsWindow(hwnd):
            return False
        return bool(self._user32.PostMessageW(hwnd, WM_CLOSE, 0, 0))

    def move_resize_window(self, wid: str, x: int, y: int, width: int, height: int) -> bool:
        hwnd = self._parse_hwnd(wid)
        if not hwnd or not self._user32.IsWindow(hwnd):
            return False
        if self._user32.IsIconic(hwnd) or self._user32.IsZoomed(hwnd):
            self._user32.ShowWindow(hwnd, SW_RESTORE)
        return bool(self._user32.SetWindowPos(hwnd, 0, int(x), int(y), int(width), int(height), SWP_NOZORDER))

    # ---- Mouse ----

    def get_mouse_position(self) -> tuple[int, int] | None:
        pt = POINT()
        if self._user32.GetCursorPos(ctypes.byref(pt)):
            return (pt.x, pt.y)
        return None

    def move_mouse(self, x: int, y: int) -> bool:
        ax, ay = self._to_virtual_abs(int(x), int(y))
        ok = self._send_inputs([
            self._mouse_input(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, 0, ax, ay)
        ])
        if not ok:
            return bool(self._user32.SetCursorPos(int(x), int(y)))
        return True

    def click(
        self,
        x: int,
        y: int,
        button: str = "left",
        modifiers: list[str] | None = None,
    ) -> bool:
        if not self.move_mouse(x, y):
            return False
        if button == "hover":
            return True
        time.sleep(0.008)

        mod_vks: list[int] = []
        if modifiers:
            for m in modifiers:
                vk = _WIN_VK.get(m.strip().lower())
                if vk is not None:
                    mod_vks.append(vk)

        if mod_vks:
            self._send_inputs([self._key_input(vk, up=False) for vk in mod_vks])
            time.sleep(0.015)

        try:
            if button == "left":
                return self._send_inputs([
                    self._mouse_input(MOUSEEVENTF_LEFTDOWN),
                    self._mouse_input(MOUSEEVENTF_LEFTUP),
                ])
            if button == "double":
                ok1 = self._send_inputs([
                    self._mouse_input(MOUSEEVENTF_LEFTDOWN),
                    self._mouse_input(MOUSEEVENTF_LEFTUP),
                ])
                time.sleep(0.06)
                ok2 = self._send_inputs([
                    self._mouse_input(MOUSEEVENTF_LEFTDOWN),
                    self._mouse_input(MOUSEEVENTF_LEFTUP),
                ])
                return ok1 and ok2
            if button == "right":
                return self._send_inputs([
                    self._mouse_input(MOUSEEVENTF_RIGHTDOWN),
                    self._mouse_input(MOUSEEVENTF_RIGHTUP),
                ])
            if button == "middle":
                return self._send_inputs([
                    self._mouse_input(MOUSEEVENTF_MIDDLEDOWN),
                    self._mouse_input(MOUSEEVENTF_MIDDLEUP),
                ])
            return False
        finally:
            if mod_vks:
                time.sleep(0.015)
                self._send_inputs([self._key_input(vk, up=True) for vk in reversed(mod_vks)])

    def drag(
        self,
        x1: int,
        y1: int,
        x2: int,
        y2: int,
        button: str = "left",
        duration_ms: int = 180,
        steps: int = 16,
    ) -> bool:
        down_flag = MOUSEEVENTF_RIGHTDOWN if button == "right" else MOUSEEVENTF_LEFTDOWN
        up_flag = MOUSEEVENTF_RIGHTUP if button == "right" else MOUSEEVENTF_LEFTUP

        if not self.move_mouse(x1, y1):
            return False
        time.sleep(0.015)
        if not self._send_inputs([self._mouse_input(down_flag)]):
            return False

        n_steps = max(2, min(200, int(steps)))
        step_delay = max(0.003, (max(30, int(duration_ms)) / 1000.0) / n_steps)
        try:
            time.sleep(0.015)
            for i in range(1, n_steps + 1):
                t = i / float(n_steps)
                eased = t * t * (3.0 - 2.0 * t)
                cx = int(round(x1 + (x2 - x1) * eased))
                cy = int(round(y1 + (y2 - y1) * eased))
                self.move_mouse(cx, cy)
                time.sleep(step_delay)
            time.sleep(0.015)
        finally:
            self._send_inputs([self._mouse_input(up_flag)])
        return True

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

        if direction in ("down", "up"):
            flag = MOUSEEVENTF_WHEEL
            delta = -WHEEL_DELTA if direction == "down" else WHEEL_DELTA
        elif direction in ("left", "right"):
            flag = MOUSEEVENTF_HWHEEL
            delta = WHEEL_DELTA if direction == "right" else -WHEEL_DELTA
        else:
            return False

        ok = True
        for _ in range(max(1, steps)):
            if not self._send_inputs([self._mouse_input(flag, delta)]):
                ok = False
            time.sleep(0.006)
        return ok

    # ---- Keyboard, Clipboard & Dual-Mode UTF-8 Text ----

    def send_key(self, combo: str) -> bool:
        raw = combo.strip()
        if not raw:
            return False
        if raw.endswith("++"):
            raw = raw[:-1] + "plus"
        elif raw == "+":
            raw = "plus"
        parts = [p.strip().lower() for p in raw.split("+") if p.strip()]
        vks: list[int] = []
        for p in parts:
            vk = _WIN_VK.get(p)
            if vk is None:
                return False
            vks.append(vk)

        downs = [self._key_input(vk, up=False) for vk in vks]
        ups = [self._key_input(vk, up=True) for vk in reversed(vks)]
        return self._send_inputs(downs + ups)

    def get_clipboard(self) -> str:
        for _ in range(10):
            if self._user32.OpenClipboard(0):
                break
            time.sleep(0.01)
        else:
            return ""
        try:
            h = self._user32.GetClipboardData(CF_UNICODETEXT)
            if not h:
                return ""
            ptr = self._kernel32.GlobalLock(h)
            if not ptr:
                return ""
            try:
                return ctypes.wstring_at(ptr)
            finally:
                self._kernel32.GlobalUnlock(h)
        finally:
            self._user32.CloseClipboard()

    def set_clipboard(self, text: str) -> bool:
        data = (text + "\x00").encode("utf-16-le")
        for _ in range(10):
            if self._user32.OpenClipboard(0):
                break
            time.sleep(0.01)
        else:
            return False

        try:
            self._user32.EmptyClipboard()
            h_mem = self._kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
            if not h_mem:
                return False
            ptr = self._kernel32.GlobalLock(h_mem)
            if not ptr:
                self._kernel32.GlobalFree(h_mem)
                return False
            try:
                ctypes.memmove(ptr, data, len(data))
            finally:
                self._kernel32.GlobalUnlock(h_mem)

            if not self._user32.SetClipboardData(CF_UNICODETEXT, h_mem):
                self._kernel32.GlobalFree(h_mem)
                return False
            return True
        finally:
            self._user32.CloseClipboard()

    def _type_unicode_keystrokes(self, text: str) -> bool:
        """Batched Win32 KEYEVENTF_UNICODE synthesis (<3ms per sentence, handles Emoji surrogate pairs & newlines)."""
        normalized = text.replace("\r\n", "\n").replace("\r", "\n")
        events: list[INPUT] = []
        for ch in normalized:
            if ch == "\n":
                events.append(self._key_input(0x0D, up=False))
                events.append(self._key_input(0x0D, up=True))
                continue
            if ch == "\t":
                events.append(self._key_input(0x09, up=False))
                events.append(self._key_input(0x09, up=True))
                continue

            utf16 = ch.encode("utf-16-le")
            units = [int.from_bytes(utf16[i : i + 2], "little") for i in range(0, len(utf16), 2)]
            if len(units) == 1:
                events.append(self._unicode_input(units[0], up=False))
                events.append(self._unicode_input(units[0], up=True))
            else:
                events.append(self._unicode_input(units[0], up=False))
                events.append(self._unicode_input(units[1], up=False))
                events.append(self._unicode_input(units[0], up=True))
                events.append(self._unicode_input(units[1], up=True))

        # Send in atomic batches of 64 INPUT structs (~1ms per batch)
        chunk_size = 64
        for i in range(0, len(events), chunk_size):
            if not self._send_inputs(events[i : i + chunk_size]):
                return False
            if i + chunk_size < len(events):
                time.sleep(0.002)
        return True

    def type_text(
        self,
        text: str,
        *,
        mode: str = "auto",
        preserve_clipboard: bool = True,
    ) -> bool:
        self.ensure_target_window_focused()
        fg = int(self._user32.GetForegroundWindow() or 0)
        _, wclass = self._hwnd_wm_class(fg) if fg else (0, "")

        chosen = mode.lower().strip()
        if chosen == "auto":
            if any(h in wclass for h in _KEYSTROKE_PREFERRED_APPS) or len(text) <= 120:
                chosen = "keystroke"
            else:
                chosen = "clipboard"

        if chosen == "keystroke":
            return self._type_unicode_keystrokes(text)

        prev_clip = self.get_clipboard() if preserve_clipboard else None
        if not self.set_clipboard(text):
            return self._type_unicode_keystrokes(text)
        is_term = any(t in wclass for t in _TERMINAL_HINTS)
        combo = "ctrl+shift+v" if is_term else "ctrl+v"
        time.sleep(0.03)
        ok = self.send_key(combo)
        if preserve_clipboard and prev_clip is not None:
            time.sleep(0.08)
            self.set_clipboard(prev_clip)
        return ok

    # ---- Deep Semantic Windows UI Automation ----

    @staticmethod
    def _extract_uia_patterns_and_value(node: Any) -> tuple[tuple[str, ...], str]:
        patterns: list[str] = []
        val = ""
        try:
            if node.GetPattern(10000):  # InvokePattern
                patterns.append("invoke")
        except Exception:
            pass
        try:
            tp = node.GetPattern(10015)  # TogglePattern
            if tp:
                patterns.append("toggle")
                st = getattr(tp, "ToggleState", None)
                if st is not None:
                    val = "on" if st == 1 else ("off" if st == 0 else "indeterminate")
        except Exception:
            pass
        try:
            sp = node.GetPattern(10010)  # SelectionItemPattern
            if sp:
                patterns.append("select")
                if getattr(sp, "IsSelected", False) and not val:
                    val = "selected"
        except Exception:
            pass
        try:
            ep = node.GetPattern(10005)  # ExpandCollapsePattern
            if ep:
                patterns.append("expand")
        except Exception:
            pass
        try:
            vp = node.GetPattern(10002)  # ValuePattern
            if vp:
                patterns.append("value")
                v = getattr(vp, "Value", None)
                if v:
                    val = str(v).strip()[:120]
        except Exception:
            pass
        try:
            rvp = node.GetPattern(10003)  # RangeValuePattern (Sliders)
            if rvp:
                patterns.append("range")
                if not val:
                    val = str(round(float(getattr(rvp, "Value", 0)), 2))
        except Exception:
            pass
        return (tuple(patterns), val)

    def inspect_elements(
        self,
        *,
        window_id: str | None = None,
        max_elements: int = 120,
        include_text: bool = False,
        include_patterns: bool = False,
        query: str = "",
    ) -> tuple[WindowInfo | None, list[UIElementInfo]]:
        target_win: WindowInfo | None = None
        if window_id:
            self.ensure_window_ready(window_id)
            target_win = self.get_window_by_id(window_id)
            hwnd = self._parse_hwnd(window_id)
        else:
            fg = int(self._user32.GetForegroundWindow() or 0)
            hwnd = fg if fg else None
            if fg:
                target_win = self._build_window_info(fg, fg, allow_minimized=False)

        if target_win is not None and target_win.rect is not None:
            ref_geo = target_win.rect
        else:
            ref_geo = self.get_monitor_geo(None)

        # Primary ultra-fast single-IPC C++ FindAllBuildCache (~25-45ms!)
        results: list[UIElementInfo] = []
        if hwnd and not include_patterns:
            results = fast_inspect_hwnd(
                hwnd,
                ref_geo,
                max_elements=max_elements,
                include_text=include_text,
                query=query,
            )

        # Fallback to full uiautomation walker only when deep patterns explicitly requested or single-IPC returned empty
        if not results:
            results = self._inspect_elements_uiautomation_fallback(
                hwnd,
                ref_geo,
                max_elements=max_elements,
                include_text=include_text,
                include_patterns=include_patterns,
                query=query,
            )

        q_low = query.strip().lower()
        if not q_low:
            self._last_inspect_refs = {e.ref: e for e in results}
            self._last_inspect_window_id = target_win.id if target_win else None
        else:
            for e in results:
                self._last_inspect_refs[e.ref] = e
        return (target_win, results)

    def _inspect_elements_uiautomation_fallback(
        self,
        hwnd: int | None,
        ref_geo: tuple[int, int, int, int],
        *,
        max_elements: int = 120,
        include_text: bool = False,
        include_patterns: bool = False,
        query: str = "",
    ) -> list[UIElementInfo]:
        try:
            import uiautomation as auto
        except ImportError:
            return []

        gx, gy, gw, gh = ref_geo
        q_low = query.strip().lower()
        results: list[UIElementInfo] = []
        seen_keys: set[tuple[str, int, int]] = set()

        try:
            with auto.UIAutomationInitializerInThread():
                root = auto.ControlFromHandle(hwnd) if hwnd else auto.GetForegroundControl()
                if root is None:
                    root = auto.GetForegroundControl()
                if root is None:
                    return []

                queue = [root]
                visited = 0
                node_limit = 1400
                child_limit = 100

                while queue and visited < node_limit and len(results) < max_elements:
                    node = queue.pop(0)
                    visited += 1
                    try:
                        children = node.GetChildren()
                        if children:
                            queue.extend(children[:child_limit])

                        ctype = node.ControlTypeName or ""
                        cname = (node.Name or "").strip()
                        if not cname and ctype != "EditControl":
                            continue
                        if q_low and q_low not in cname.lower():
                            continue
                        if node.IsOffscreen:
                            continue

                        rect = node.BoundingRectangle
                        rw = rect.right - rect.left
                        rh = rect.bottom - rect.top
                        if rw <= 4 or rh <= 4:
                            continue

                        is_interactive_role = ctype in _UIA_INTERACTIVE_ROLES
                        patterns: tuple[str, ...] = ()
                        val = ""

                        if is_interactive_role:
                            if include_patterns:
                                patterns, val = self._extract_uia_patterns_and_value(node)
                        elif ctype in _UIA_CONTAINER_CANDIDATE_ROLES:
                            is_compact_ribbon_group = (
                                ctype == "GroupControl"
                                and 1 <= len(cname) <= 24
                                and 24 <= rw <= 220
                                and 24 <= rh <= 160
                            )
                            if include_patterns:
                                patterns, val = self._extract_uia_patterns_and_value(node)
                            if not patterns and not is_compact_ribbon_group and not (include_text and ctype == "TextControl"):
                                if not (q_low and ctype in ("GroupControl", "CustomControl", "TextControl")):
                                    continue
                        else:
                            continue

                        cx = int((rect.left + rect.right) / 2)
                        cy = int((rect.top + rect.bottom) / 2)
                        dedup_key = (cname.lower(), cx // 8, cy // 8)
                        if dedup_key in seen_keys:
                            continue
                        seen_keys.add(dedup_key)

                        nx = max(0, min(1000, int(round((cx - gx) * 1000.0 / max(1, gw)))))
                        ny = max(0, min(1000, int(round((cy - gy) * 1000.0 / max(1, gh)))))
                        role_clean = ctype[:-7] if ctype.endswith("Control") else ctype
                        ref_id = f"e{len(results) + 1}"
                        results.append(
                            UIElementInfo(
                                ref=ref_id,
                                name=cname or f"({role_clean})",
                                role=role_clean,
                                rect=(rect.left, rect.top, rw, rh),
                                norm_center=(nx, ny),
                                value=val,
                                enabled=bool(getattr(node, "IsEnabled", True)),
                                patterns=patterns,
                            )
                        )
                        if q_low and cname.lower() == q_low and is_interactive_role:
                            break
                    except Exception:
                        continue
        except Exception:
            pass
        return results

    def check_occlusion(self, window_id: str | None, x: int, y: int) -> tuple[bool, str]:
        if not window_id:
            return (True, "")
        hwnd = self._parse_hwnd(window_id)
        if not hwnd:
            return (True, "")
        occ = check_point_occlusion(hwnd, int(x), int(y))
        return (occ.reachable, occ.reason)

    def show_overlay(self, shapes: list[dict[str, Any]], ttl_ms: int = 4000) -> dict[str, Any]:
        return get_windows_hud().draw_strokes(shapes, append=False, ttl_ms=ttl_ms)

    def clear_overlay(self) -> dict[str, Any]:
        return get_windows_hud().clear_all()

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
        return get_windows_hud().configure_indicator(
            style=style, active=active, status=status, accent=accent, auto_on_tool=auto_on_tool, ttl_ms=ttl_ms
        )

    def pulse_indicator(self, status_text: str, *, idle_hide_ms: int = 2600) -> None:
        get_windows_hud().pulse_indicator(status_text, idle_hide_ms=idle_hide_ms)

    def draw_screen(
        self,
        shapes: list[dict[str, Any]],
        *,
        append: bool = False,
        undo: bool = False,
        clear: bool = False,
        ttl_ms: int = 0,
    ) -> dict[str, Any]:
        return get_windows_hud().draw_strokes(shapes, append=append, undo=undo, clear=clear, ttl_ms=ttl_ms)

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
        return get_windows_hud().show_subtitle(
            text=text,
            subtext=subtext,
            speaker=speaker,
            position=position,
            font_size=font_size,
            accent=accent,
            ttl_ms=ttl_ms,
            clear=clear,
        )

    def release_all_modifiers(self) -> None:
        self._send_inputs([
            self._key_input(0x11, up=True),  # Ctrl
            self._key_input(0x12, up=True),  # Alt
            self._key_input(0x10, up=True),  # Shift
            self._key_input(0x5B, up=True),  # LWin
            self._mouse_input(MOUSEEVENTF_LEFTUP),
            self._mouse_input(MOUSEEVENTF_RIGHTUP),
        ])

    def click_element_by_name(self, name: str) -> str | None:
        target = name.strip()
        if not target or len(target) > 64:
            return None
        res = self.interact_element(name=target, action="click")
        return str(res["element"]) if res else None

    # ---- Apps / URLs / Folders / Media / Terminal ----

    def _spawn_detached(self, cmd: list[str]) -> bool:
        try:
            flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
            subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=flags,
            )
            return True
        except Exception:
            return False

    def open_url(self, url: str) -> bool:
        try:
            os.startfile(url)  # type: ignore[attr-defined]
            return True
        except Exception:
            return self._spawn_detached(["cmd", "/c", "start", "", url])

    def open_folder(self, folder_key: str) -> str | None:
        hit = _WIN_FOLDER_MAP.get(folder_key)
        if not hit:
            return None
        raw_dir, msg = hit
        path = os.path.normpath(os.path.expanduser(raw_dir))
        try:
            os.startfile(path)  # type: ignore[attr-defined]
        except Exception:
            self._spawn_detached(["explorer.exe", path])
        return msg

    def launch_app(self, target: str) -> bool:
        t = target.strip()
        if not t:
            return False
        # Pure URI schemes (ms-settings:, https://..., obsidian://...) or direct existing file paths
        is_pure_uri = (" " not in t) and (
            "://" in t or t.startswith(("ms-settings:", "ms-screenclip:", "shell:"))
        )
        if is_pure_uri or os.path.exists(t):
            try:
                os.startfile(t)  # type: ignore[attr-defined]
                return True
            except Exception:
                return self._spawn_detached(["cmd", "/c", "start", "", t])
        parts = shlex.split(t, posix=False)
        exe = parts[0] if parts else t
        if shutil.which(exe):
            return self._spawn_detached(parts)
        return self._spawn_detached(["cmd", "/c", "start", "", *parts])

    def open_or_focus_app(self, alias: str) -> str | None:
        for aliases, kw_match, launch_spec in _WIN_APP_CATALOG:
            if alias in aliases:
                hit = self.activate_window_matching(kw_match)
                if hit:
                    return f"已切到 {aliases[0]}"
                if launch_spec == "https://":
                    self.open_url("about:blank")
                elif launch_spec == "terminal":
                    if shutil.which("wt.exe"):
                        self._spawn_detached(["wt.exe"])
                    else:
                        self._spawn_detached(["cmd", "/c", "start", "", "powershell.exe"])
                elif isinstance(launch_spec, str):
                    self.launch_app(launch_spec)
                else:
                    self._spawn_detached(launch_spec)
                return f"已打开 {aliases[0]}"
        return None

    def launch_terminal_command(self, cmd: str) -> bool:
        if shutil.which("wt.exe"):
            return self._spawn_detached(["wt.exe", "powershell.exe", "-NoExit", "-Command", cmd])
        flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
        try:
            subprocess.Popen(["powershell.exe", "-NoExit", "-Command", cmd], creationflags=flags)
            return True
        except Exception:
            return False

    def volume_change(self, action: str) -> bool:
        if action == "up":
            return self._send_inputs([self._key_input(0xAF, up=False), self._key_input(0xAF, up=True)] * 2)
        if action == "down":
            return self._send_inputs([self._key_input(0xAE, up=False), self._key_input(0xAE, up=True)] * 2)
        if action == "mute":
            return self._send_inputs([self._key_input(0xAD, up=False), self._key_input(0xAD, up=True)])
        return False

    def media_control(self, action: str) -> bool:
        vk_map = {"next": 0xB0, "prev": 0xB1, "play_pause": 0xB3}
        vk = vk_map.get(action)
        if vk is None:
            return False
        return self._send_inputs([self._key_input(vk, up=False), self._key_input(vk, up=True)])
