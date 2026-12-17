"""Native Windows desktop backend using Win32 API (ctypes) + mss/Pillow + Windows UI Automation."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import shutil
import subprocess
import time
from typing import Any

from . import capture_region_jpeg_mss
from .base import DesktopBackend, MonitorInfo, WindowInfo, is_skydive_window

# ---- Win32 constants ----

MONITORINFOF_PRIMARY = 0x00000001
GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_APPWINDOW = 0x00040000
DWMWA_CLOAKED = 14
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

SW_RESTORE = 9
SW_SHOWMAXIMIZED = 3
SW_MINIMIZE = 6
SW_SHOW = 5

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_WHEEL = 0x0800
WHEEL_DELTA = 120

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002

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
    0x21,  # Page Up
    0x22,  # Page Down
    0x23,  # End
    0x24,  # Home
    0x25,  # Left
    0x26,  # Up
    0x27,  # Right
    0x28,  # Down
    0x2D,  # Insert
    0x2E,  # Delete
    0x5B,  # LWin
    0x5C,  # RWin
    0xA3,  # RControl
    0xA5,  # RMenu
}

_WIN_VK: dict[str, int] = {
    "return": 0x0D,
    "enter": 0x0D,
    "escape": 0x1B,
    "esc": 0x1B,
    "backspace": 0x08,
    "bksp": 0x08,
    "delete": 0x2E,
    "del": 0x2E,
    "tab": 0x09,
    "space": 0x20,
    "ctrl": 0x11,
    "control": 0x11,
    "alt": 0x12,
    "menu": 0x12,
    "shift": 0x10,
    "super": 0x5B,
    "win": 0x5B,
    "meta": 0x5B,
    "cmd": 0x5B,
    "up": 0x26,
    "down": 0x28,
    "left": 0x25,
    "right": 0x27,
    "page_up": 0x21,
    "pageup": 0x21,
    "page_down": 0x22,
    "pagedown": 0x22,
    "home": 0x24,
    "end": 0x23,
    "insert": 0x2D,
    "equal": 0xBB,
    "plus": 0xBB,
    "=": 0xBB,
    "+": 0xBB,
    "minus": 0xBD,
    "-": 0xBD,
    "comma": 0xBC,
    ",": 0xBC,
    "period": 0xBE,
    ".": 0xBE,
    "slash": 0xBF,
    "/": 0xBF,
    "semicolon": 0xBA,
    ";": 0xBA,
    "apostrophe": 0xDE,
    "'": 0xDE,
    "bracketleft": 0xDB,
    "[": 0xDB,
    "bracketright": 0xDD,
    "]": 0xDD,
    "backslash": 0xDC,
    "\\": 0xDC,
    "grave": 0xC0,
    "`": 0xC0,
    "xf86audionext": 0xB0,
    "xf86audioprev": 0xB1,
    "xf86audioplay": 0xB3,
    "xf86audiomute": 0xAD,
    "xf86audiolowervolume": 0xAE,
    "xf86audioraisevolume": 0xAF,
}
for _i in range(1, 13):
    _WIN_VK[f"f{_i}"] = 0x6F + _i
for _ch in "abcdefghijklmnopqrstuvwxyz":
    _WIN_VK[_ch] = ord(_ch.upper())
for _ch in "0123456789":
    _WIN_VK[_ch] = ord(_ch)

_SKIP_CLASSES = (
    "progman",
    "workerw",
    "shell_traywnd",
    "shell_secondarytraywnd",
    "windows.ui.core.corewindow",
    "ime",
    "msctfime ui",
)

_SKIP_TITLES = (
    "program manager",
    "windows input experience",
    "microsoft text input application",
    "default ime",
    "msctfime ui",
)

_TERMINAL_HINTS = (
    "windowsterminal",
    "cascadia_hosting_window_class",
    "mintty",
    "alacritty",
    "wezterm",
    "kitty",
)

# Spoken aliases -> (window match keywords, launch spec)
_WIN_APP_CATALOG: list[tuple[tuple[str, ...], tuple[str, ...], str | list[str]]] = [
    (("浏览器", "chrome", "谷歌浏览器", "网页"), ("chrome", "msedge", "firefox"), "https://"),
    (("edge", "微软浏览器"), ("msedge", "edge"), ["cmd", "/c", "start", "", "msedge"]),
    (("微信", "wechat"), ("wechat", "weixin", "微信"), ["cmd", "/c", "start", "", "WeChat"]),
    (("终端", "命令行", "terminal", "tilix", "powershell", "cmd"), ("windowsterminal", "powershell", "pwsh", "cmd", "终端"), "terminal"),
    (("设置", "系统设置", "settings"), ("systemsettings", "设置", "settings"), "ms-settings:"),
    (("文件", "文件管理器", "资源管理器", "文件夹"), ("explorer", "文件资源管理器", "file explorer"), ["explorer.exe"]),
    (("记事本", "notepad"), ("notepad", "记事本"), ["notepad.exe"]),
    (("计算器", "calculator"), ("calculator", "计算器"), ["calc.exe"]),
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

_UIA_CLICKABLE_CONTROLS = {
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
}


class WindowsBackend(DesktopBackend):
    """Native Windows desktop backend with DPI awareness and zero external binary dependencies."""

    platform_name = "windows"

    def __init__(self) -> None:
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
        u.IsWindowVisible.argtypes = [wt.HWND]
        u.IsWindowVisible.restype = wt.BOOL
        u.IsIconic.argtypes = [wt.HWND]
        u.IsIconic.restype = wt.BOOL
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
        u.AttachThreadInput.argtypes = [wt.DWORD, wt.DWORD, wt.BOOL]
        u.AttachThreadInput.restype = wt.BOOL
        u.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
        u.SetCursorPos.restype = wt.BOOL
        u.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
        u.GetCursorPos.restype = wt.BOOL
        u.SendInput.argtypes = [wt.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
        u.SendInput.restype = wt.UINT
        u.GetMonitorInfoW.argtypes = [wt.HMONITOR, ctypes.POINTER(MONITORINFO)]
        u.GetMonitorInfoW.restype = wt.BOOL
        u.OpenClipboard.argtypes = [wt.HWND]
        u.OpenClipboard.restype = wt.BOOL
        u.EmptyClipboard.restype = wt.BOOL
        u.CloseClipboard.restype = wt.BOOL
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
            # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = (DPI_AWARENESS_CONTEXT)-4
            self._user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
            self._user32.SetProcessDpiAwarenessContext.restype = wt.BOOL
            if self._user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
                return
        except Exception:
            pass
        try:
            shcore = ctypes.windll.shcore
            shcore.SetProcessDpiAwareness(2)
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
                wt.HWND(hwnd),
                wt.DWORD(DWMWA_CLOAKED),
                ctypes.byref(cloaked),
                ctypes.sizeof(cloaked),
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

    def _hwnd_process_name(self, hwnd: int) -> str:
        pid = wt.DWORD(0)
        self._user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return ""
        handle = self._kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if not handle:
            return ""
        try:
            size = wt.DWORD(512)
            buf = ctypes.create_unicode_buffer(512)
            if self._kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                exe = os.path.basename(buf.value).lower()
                return exe[:-4] if exe.endswith(".exe") else exe
        finally:
            self._kernel32.CloseHandle(handle)
        return ""

    def _hwnd_wm_class(self, hwnd: int) -> str:
        proc = self._hwnd_process_name(hwnd)
        cls = self._hwnd_class(hwnd)
        if proc and cls:
            return f"{proc}.{cls}"
        return proc or cls

    def _hwnd_rect(self, hwnd: int) -> tuple[int, int, int, int] | None:
        r = RECT()
        if not self._user32.GetWindowRect(hwnd, ctypes.byref(r)):
            return None
        w = r.right - r.left
        h = r.bottom - r.top
        if w <= 0 or h <= 0:
            return None
        return (r.left, r.top, w, h)

    def _is_valid_app_window(self, hwnd: int, *, allow_minimized: bool = True) -> tuple[str, str, tuple[int, int, int, int] | None] | None:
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
        wclass = self._hwnd_wm_class(hwnd)
        if is_skydive_window(wclass, title):
            return None
        if not allow_minimized and self._user32.IsIconic(hwnd):
            return None
        rect = self._hwnd_rect(hwnd)
        if rect is None or rect[2] < 40 or rect[3] < 40:
            if not (allow_minimized and self._user32.IsIconic(hwnd)):
                return None
        return (wclass, title, rect)

    @staticmethod
    def _parse_hwnd(wid: str) -> int | None:
        s = wid.strip().lower()
        try:
            if s.startswith("0x"):
                return int(s, 16)
            return int(s, 10)
        except ValueError:
            return None

    def _send_inputs(self, items: list[INPUT]) -> bool:
        if not items:
            return True
        arr = (INPUT * len(items))(*items)
        sent = self._user32.SendInput(len(items), arr, ctypes.sizeof(INPUT))
        return sent == len(items)

    @staticmethod
    def _mouse_input(flags: int, mouse_data: int = 0) -> INPUT:
        inp = INPUT()
        inp.type = INPUT_MOUSE
        inp.mi.dwFlags = flags
        inp.mi.mouseData = mouse_data & 0xFFFFFFFF
        return inp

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
        max_width: int = 1280,
        quality: int = 75,
    ) -> tuple[bytes, tuple[int, int, int, int], tuple[int, int]]:
        gx, gy, gw, gh = self.get_monitor_geo(monitor)
        jpg, img_size = capture_region_jpeg_mss(gx, gy, gw, gh, max_width=max_width, quality=quality)
        return jpg, (gx, gy, gw, gh), img_size

    # ---- Windows ----

    def list_windows(self) -> list[WindowInfo]:
        fg = int(self._user32.GetForegroundWindow() or 0)
        wins: list[WindowInfo] = []
        enum_proc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

        def _cb(hwnd: int, _lparam: int) -> bool:
            info = self._is_valid_app_window(hwnd, allow_minimized=True)
            if info is not None:
                wclass, title, rect = info
                wins.append(
                    WindowInfo(
                        id=f"0x{hwnd:08x}",
                        wm_class=wclass,
                        title=title,
                        rect=rect,
                        is_active=(hwnd == fg),
                    )
                )
            return True

        self._user32.EnumWindows(enum_proc(_cb), 0)
        return wins

    def get_top_target_window(self) -> tuple[str, int, int, int, int] | None:
        fg = int(self._user32.GetForegroundWindow() or 0)
        if fg:
            info = self._is_valid_app_window(fg, allow_minimized=False)
            if info is not None and info[2] is not None:
                return (f"0x{fg:08x}", *info[2])

        # EnumWindows returns windows in Z-order (top to bottom)
        top_found: list[tuple[str, int, int, int, int]] = []
        enum_proc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

        def _cb(hwnd: int, _lparam: int) -> bool:
            info = self._is_valid_app_window(hwnd, allow_minimized=False)
            if info is not None and info[2] is not None:
                top_found.append((f"0x{hwnd:08x}", *info[2]))
                return False
            return True

        self._user32.EnumWindows(enum_proc(_cb), 0)
        return top_found[0] if top_found else None

    def focus_window_by_id(self, wid: str) -> bool:
        hwnd = self._parse_hwnd(wid)
        if hwnd is None or hwnd <= 0:
            return False
        if not self._user32.IsWindowVisible(hwnd):
            return False

        if self._user32.IsIconic(hwnd):
            self._user32.ShowWindow(hwnd, SW_RESTORE)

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
                # Standard Win32 workaround when foreground lock is active: tap Alt keyup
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
            info = self._is_valid_app_window(fg, allow_minimized=False)
            if info is not None and info[2] is not None:
                return (f"0x{fg:08x}", *info[2])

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

    # ---- Mouse ----

    def get_mouse_position(self) -> tuple[int, int] | None:
        pt = POINT()
        if self._user32.GetCursorPos(ctypes.byref(pt)):
            return (pt.x, pt.y)
        return None

    def move_mouse(self, x: int, y: int) -> bool:
        return bool(self._user32.SetCursorPos(int(x), int(y)))

    def click(self, x: int, y: int, button: str = "left") -> bool:
        if not self.move_mouse(x, y):
            return False
        time.sleep(0.02)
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

        delta = -WHEEL_DELTA if direction == "down" else WHEEL_DELTA
        ok = True
        for _ in range(max(1, steps)):
            if not self._send_inputs([self._mouse_input(MOUSEEVENTF_WHEEL, delta)]):
                ok = False
            time.sleep(0.015)
        return ok

    # ---- Keyboard & Text ----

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

    def _set_clipboard_text(self, text: str) -> bool:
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

    def type_text(self, text: str) -> bool:
        self.ensure_target_window_focused()
        if not self._set_clipboard_text(text):
            return False
        fg = int(self._user32.GetForegroundWindow() or 0)
        wclass = self._hwnd_wm_class(fg) if fg else ""
        is_term = any(t in wclass for t in _TERMINAL_HINTS)
        combo = "ctrl+shift+v" if is_term else "ctrl+v"
        time.sleep(0.03)
        return self.send_key(combo)

    # ---- Windows UI Automation ----

    def click_element_by_name(self, name: str) -> str | None:
        target = name.strip().lower()
        if not target or len(target) > 32:
            return None
        try:
            import uiautomation as auto
        except ImportError:
            return None

        try:
            with auto.UIAutomationInitializerInThread():
                root = auto.GetForegroundControl()
                if root is None:
                    return None
                queue = [root]
                visited = 0
                best: tuple[str, int, int] | None = None

                while queue and visited < 260:
                    node = queue.pop(0)
                    visited += 1
                    try:
                        cname = (node.Name or "").strip()
                        ctype = node.ControlTypeName
                        if cname and ctype in _UIA_CLICKABLE_CONTROLS:
                            low = cname.lower()
                            if low == target or target in low:
                                if not node.IsOffscreen:
                                    rect = node.BoundingRectangle
                                    w = rect.right - rect.left
                                    h = rect.bottom - rect.top
                                    if w > 4 and h > 4:
                                        cx = int((rect.left + rect.right) / 2)
                                        cy = int((rect.top + rect.bottom) / 2)
                                        best = (cname, cx, cy)
                                        if low == target:
                                            break
                        children = node.GetChildren()
                        if children:
                            queue.extend(children[:40])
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
                    try:
                        os.startfile(launch_spec)  # type: ignore[attr-defined]
                    except Exception:
                        self._spawn_detached(["cmd", "/c", "start", "", launch_spec])
                else:
                    self._spawn_detached(launch_spec)
                return f"已打开 {aliases[0]}"
        return None

    def launch_terminal_command(self, cmd: str) -> bool:
        if shutil.which("wt.exe"):
            return self._spawn_detached(["wt.exe", "powershell.exe", "-NoExit", "-Command", cmd])
        flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
        try:
            subprocess.Popen(
                ["powershell.exe", "-NoExit", "-Command", cmd],
                creationflags=flags,
            )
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
