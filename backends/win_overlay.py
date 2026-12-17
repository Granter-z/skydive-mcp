"""Native Windows click-through transparent screen overlay with WDA_EXCLUDEFROMCAPTURE (anti-self-sight).

Draws Skydive-style circles, rectangles, arrows, and guide toasts on top of the physical desktop:
- WS_EX_TOPMOST | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
  (100% click-through, never steals focus, never appears in Alt-Tab/Taskbar)
- SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)
  (visible to the human eye on physical monitors, 100% INVISIBLE to mss/DWM screen capture -> zero self-sight loop!)
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import math
import queue
import threading
import time
from typing import Any

WS_POPUP = 0x80000000
WS_EX_TOPMOST = 0x00000008
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000

SW_SHOWNOACTIVATE = 4
SW_HIDE = 0
LWA_COLORKEY = 0x00000001
WDA_EXCLUDEFROMCAPTURE = 0x00000011

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

WM_DESTROY = 0x0002
WM_PAINT = 0x000F
WM_TIMER = 0x0113
WM_APP_UPDATE = 0x8001

PS_SOLID = 0
NULL_BRUSH = 5
TRANSPARENT_BK = 1
DT_LEFT = 0x00000000
DT_VCENTER = 0x00000004
DT_SINGLELINE = 0x00000020
DT_CALCRECT = 0x00000400

# Magenta color key (BGR = 0x00FF00FF) treated as 100% transparent by DWM
_CHROMA_KEY = 0x00FF00FF

_COLOR_MAP: dict[str, int] = {
    "red": 0x003333FF,      # BGR for vivid red-orange
    "green": 0x0050E030,    # BGR
    "blue": 0x00FF8820,     # BGR
    "yellow": 0x0020E0FF,   # BGR
    "cyan": 0x00FFE020,     # BGR
    "white": 0x00FFFFFF,
    "orange": 0x002090FF,
}


def _parse_color_bgr(color: str) -> int:
    c = (color or "red").strip().lower()
    if c in _COLOR_MAP:
        return _COLOR_MAP[c]
    if c.startswith("#") and len(c) == 7:
        try:
            r = int(c[1:3], 16)
            g = int(c[3:5], 16)
            b = int(c[5:7], 16)
            val = (b << 16) | (g << 8) | r
            return val if val != _CHROMA_KEY else 0x00FE00FF
        except ValueError:
            pass
    return _COLOR_MAP["red"]


class _RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


class _PAINTSTRUCT(ctypes.Structure):
    _fields_ = [
        ("hdc", wt.HDC),
        ("fErase", wt.BOOL),
        ("rcPaint", _RECT),
        ("fRestore", wt.BOOL),
        ("fIncUpdate", wt.BOOL),
        ("rgbReserved", ctypes.c_byte * 32),
    ]


class _MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", wt.HWND),
        ("message", wt.UINT),
        ("wParam", wt.WPARAM),
        ("lParam", wt.LPARAM),
        ("time", wt.DWORD),
        ("pt", wt.POINT),
    ]


_WNDPROC_TYPE = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)


class _WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.UINT),
        ("style", wt.UINT),
        ("lpfnWndProc", _WNDPROC_TYPE),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wt.HINSTANCE),
        ("hIcon", wt.HICON),
        ("hCursor", wt.HICON),
        ("hbrBackground", wt.HBRUSH),
        ("lpszMenuName", wt.LPCWSTR),
        ("lpszClassName", wt.LPCWSTR),
        ("hIconSm", wt.HICON),
    ]


class WindowsOverlay:
    """Thread-safe native Win32 click-through overlay excluded from screen capture."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._shapes: list[dict[str, Any]] = []
        self._expire_at: float = 0.0
        self._hwnd: int = 0
        self._origin: tuple[int, int] = (0, 0)
        self._affinity_ok: bool = False
        self._ready = threading.Event()
        self._thread: threading.Thread | None = None
        self._cmd_q: queue.Queue[str] = queue.Queue()

    def _ensure_started(self) -> bool:
        if self._thread is not None and self._thread.is_alive():
            return self._hwnd != 0
        self._ready.clear()
        self._thread = threading.Thread(target=self._ui_loop, name="skydive-overlay", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=2.0)
        return self._hwnd != 0

    def show(self, shapes: list[dict[str, Any]], ttl_ms: int = 4000) -> dict[str, Any]:
        if not self._ensure_started():
            return {"ok": False, "error": "无法创建 Windows 透明覆层窗口"}
        with self._lock:
            self._shapes = list(shapes)
            self._expire_at = time.monotonic() + (max(100, min(60000, int(ttl_ms))) / 1000.0) if shapes else 0.0
        ctypes.windll.user32.PostMessageW(wt.HWND(self._hwnd), WM_APP_UPDATE, 1, 0)
        return {
            "ok": True,
            "shapes_drawn": len(shapes),
            "ttl_ms": ttl_ms,
            "excluded_from_capture": self._affinity_ok,
        }

    def clear(self) -> dict[str, Any]:
        if self._hwnd == 0:
            return {"ok": True, "cleared": True}
        with self._lock:
            self._shapes = []
            self._expire_at = 0.0
        ctypes.windll.user32.PostMessageW(wt.HWND(self._hwnd), WM_APP_UPDATE, 0, 0)
        return {"ok": True, "cleared": True}

    def _ui_loop(self) -> None:
        u = ctypes.windll.user32
        g = ctypes.windll.gdi32
        k = ctypes.windll.kernel32

        u.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
        u.DefWindowProcW.restype = ctypes.c_ssize_t
        u.SetLayeredWindowAttributes.argtypes = [wt.HWND, wt.COLORREF, ctypes.c_ubyte, wt.DWORD]
        u.SetLayeredWindowAttributes.restype = wt.BOOL
        u.SetWindowDisplayAffinity.argtypes = [wt.HWND, wt.DWORD]
        u.SetWindowDisplayAffinity.restype = wt.BOOL
        u.CreateWindowExW.argtypes = [
            wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID,
        ]
        u.CreateWindowExW.restype = wt.HWND
        u.RegisterClassExW.argtypes = [ctypes.POINTER(_WNDCLASSEXW)]
        u.RegisterClassExW.restype = wt.ATOM
        u.BeginPaint.argtypes = [wt.HWND, ctypes.POINTER(_PAINTSTRUCT)]
        u.BeginPaint.restype = wt.HDC
        u.EndPaint.argtypes = [wt.HWND, ctypes.POINTER(_PAINTSTRUCT)]
        u.EndPaint.restype = wt.BOOL
        u.FillRect.argtypes = [wt.HDC, ctypes.POINTER(_RECT), wt.HBRUSH]
        u.DrawTextW.argtypes = [wt.HDC, wt.LPCWSTR, ctypes.c_int, ctypes.POINTER(_RECT), wt.UINT]
        u.DrawTextW.restype = ctypes.c_int
        u.SetTimer.argtypes = [wt.HWND, ctypes.c_size_t, wt.UINT, ctypes.c_void_p]
        u.KillTimer.argtypes = [wt.HWND, ctypes.c_size_t]

        g.CreateSolidBrush.argtypes = [wt.COLORREF]
        g.CreateSolidBrush.restype = wt.HBRUSH
        g.CreatePen.argtypes = [ctypes.c_int, ctypes.c_int, wt.COLORREF]
        g.CreatePen.restype = wt.HPEN
        g.CreateFontW.argtypes = [
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, wt.LPCWSTR,
        ]
        g.CreateFontW.restype = wt.HFONT
        g.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
        g.SelectObject.restype = wt.HGDIOBJ
        g.DeleteObject.argtypes = [wt.HGDIOBJ]
        g.GetStockObject.argtypes = [ctypes.c_int]
        g.GetStockObject.restype = wt.HGDIOBJ
        g.SetBkMode.argtypes = [wt.HDC, ctypes.c_int]
        g.SetTextColor.argtypes = [wt.HDC, wt.COLORREF]
        g.Ellipse.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
        g.Rectangle.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
        g.RoundRect.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
        g.MoveToEx.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
        g.LineTo.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int]
        k.GetModuleHandleW.argtypes = [wt.LPCWSTR]
        k.GetModuleHandleW.restype = wt.HMODULE

        key_brush = g.CreateSolidBrush(_CHROMA_KEY)
        null_brush = g.GetStockObject(NULL_BRUSH)
        toast_font = g.CreateFontW(-20, 0, 0, 0, 700, 0, 0, 0, 1, 0, 0, 5, 0, "Microsoft YaHei UI")

        def _paint(hwnd: int) -> None:
            ps = _PAINTSTRUCT()
            hdc = u.BeginPaint(hwnd, ctypes.byref(ps))
            if not hdc:
                return
            try:
                u.FillRect(hdc, ctypes.byref(ps.rcPaint), key_brush)
                with self._lock:
                    shapes = list(self._shapes)
                ox, oy = self._origin

                for s in shapes:
                    stype = str(s.get("type", "circle")).lower()
                    bgr = _parse_color_bgr(str(s.get("color", "red")))
                    thickness = max(2, min(12, int(s.get("thickness", 4))))

                    if stype == "circle":
                        cx = int(s["x"]) - ox
                        cy = int(s["y"]) - oy
                        r = max(10, int(s.get("radius", 34)))
                        pen = g.CreatePen(PS_SOLID, thickness, bgr)
                        old_p = g.SelectObject(hdc, pen)
                        old_b = g.SelectObject(hdc, null_brush)
                        g.Ellipse(hdc, cx - r, cy - r, cx + r, cy + r)
                        g.SelectObject(hdc, old_p)
                        g.SelectObject(hdc, old_b)
                        g.DeleteObject(pen)
                    elif stype == "rect":
                        rx = int(s["x"]) - ox
                        ry = int(s["y"]) - oy
                        rw = max(12, int(s.get("width", 120)))
                        rh = max(12, int(s.get("height", 44)))
                        pen = g.CreatePen(PS_SOLID, thickness, bgr)
                        old_p = g.SelectObject(hdc, pen)
                        old_b = g.SelectObject(hdc, null_brush)
                        g.Rectangle(hdc, rx, ry, rx + rw, ry + rh)
                        g.SelectObject(hdc, old_p)
                        g.SelectObject(hdc, old_b)
                        g.DeleteObject(pen)
                    elif stype == "arrow":
                        x1 = int(s["x"]) - ox
                        y1 = int(s["y"]) - oy
                        x2 = int(s["x2"]) - ox
                        y2 = int(s["y2"]) - oy
                        pen = g.CreatePen(PS_SOLID, thickness, bgr)
                        old_p = g.SelectObject(hdc, pen)
                        g.MoveToEx(hdc, x1, y1, None)
                        g.LineTo(hdc, x2, y2)
                        ang = math.atan2(y2 - y1, x2 - x1)
                        head = 16.0
                        for side in (-0.45, 0.45):
                            ax = int(round(x2 - head * math.cos(ang + side)))
                            ay = int(round(y2 - head * math.sin(ang + side)))
                            g.MoveToEx(hdc, x2, y2, None)
                            g.LineTo(hdc, ax, ay)
                        g.SelectObject(hdc, old_p)
                        g.DeleteObject(pen)
                    elif stype == "toast":
                        txt = str(s.get("text", "")).strip()
                        if not txt:
                            continue
                        tx = int(s["x"]) - ox
                        ty = int(s["y"]) - oy
                        old_f = g.SelectObject(hdc, toast_font)
                        calc_r = _RECT(0, 0, 0, 0)
                        u.DrawTextW(hdc, txt, -1, ctypes.byref(calc_r), DT_SINGLELINE | DT_CALCRECT)
                        pad_x, pad_y = 14, 8
                        box = _RECT(tx, ty, tx + calc_r.right + pad_x * 2, ty + calc_r.bottom + pad_y * 2)
                        bg_brush = g.CreateSolidBrush(0x00241D18)  # Deep slate dark pill
                        pen = g.CreatePen(PS_SOLID, 2, bgr)
                        old_p = g.SelectObject(hdc, pen)
                        old_b = g.SelectObject(hdc, bg_brush)
                        g.RoundRect(hdc, box.left, box.top, box.right, box.bottom, 14, 14)
                        g.SetBkMode(hdc, TRANSPARENT_BK)
                        g.SetTextColor(hdc, 0x00FFFFFF)
                        text_r = _RECT(box.left + pad_x, box.top + pad_y, box.right - pad_x, box.bottom - pad_y)
                        u.DrawTextW(hdc, txt, -1, ctypes.byref(text_r), DT_LEFT | DT_VCENTER | DT_SINGLELINE)
                        g.SelectObject(hdc, old_p)
                        g.SelectObject(hdc, old_b)
                        g.SelectObject(hdc, old_f)
                        g.DeleteObject(pen)
                        g.DeleteObject(bg_brush)
            finally:
                u.EndPaint(hwnd, ctypes.byref(ps))

        def _wnd_proc(hwnd: int, msg: int, wp: int, lp: int) -> int:
            if msg == WM_PAINT:
                _paint(hwnd)
                return 0
            if msg == WM_APP_UPDATE:
                with self._lock:
                    has_shapes = bool(self._shapes)
                    ttl = max(100, int((self._expire_at - time.monotonic()) * 1000)) if has_shapes else 0
                if has_shapes:
                    u.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
                    u.InvalidateRect(hwnd, None, True)
                    u.SetTimer(hwnd, 1, ttl, None)
                else:
                    u.KillTimer(hwnd, 1)
                    u.ShowWindow(hwnd, SW_HIDE)
                return 0
            if msg == WM_TIMER:
                with self._lock:
                    if time.monotonic() >= self._expire_at - 0.05:
                        self._shapes = []
                        u.KillTimer(hwnd, 1)
                        u.ShowWindow(hwnd, SW_HIDE)
                return 0
            if msg == WM_DESTROY:
                u.PostQuitMessage(0)
                return 0
            return u.DefWindowProcW(hwnd, msg, wp, lp)

        wndproc_ref = _WNDPROC_TYPE(_wnd_proc)
        hinst = k.GetModuleHandleW(None)
        cls_name = f"SkyDiveOverlay_{threading.get_ident()}"

        wc = _WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
        wc.lpfnWndProc = wndproc_ref
        wc.hInstance = hinst
        wc.hbrBackground = key_brush
        wc.lpszClassName = cls_name
        u.RegisterClassExW(ctypes.byref(wc))

        vx = u.GetSystemMetrics(SM_XVIRTUALSCREEN)
        vy = u.GetSystemMetrics(SM_YVIRTUALSCREEN)
        vw = max(1, u.GetSystemMetrics(SM_CXVIRTUALSCREEN))
        vh = max(1, u.GetSystemMetrics(SM_CYVIRTUALSCREEN))
        self._origin = (vx, vy)

        ex_style = WS_EX_TOPMOST | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
        hwnd = int(
            u.CreateWindowExW(ex_style, cls_name, "SkyDiveOverlay", WS_POPUP, vx, vy, vw, vh, 0, 0, hinst, None) or 0
        )
        if hwnd:
            u.SetLayeredWindowAttributes(hwnd, _CHROMA_KEY, 0, LWA_COLORKEY)
            self._affinity_ok = bool(u.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE))
            self._hwnd = hwnd

        self._ready.set()
        if not hwnd:
            return

        msg = _MSG()
        while u.GetMessageW(ctypes.byref(msg), 0, 0, 0) > 0:
            u.TranslateMessage(ctypes.byref(msg))
            u.DispatchMessageW(ctypes.byref(msg))


_OVERLAY_SINGLETON: WindowsOverlay | None = None


def get_windows_overlay() -> WindowsOverlay:
    global _OVERLAY_SINGLETON
    if _OVERLAY_SINGLETON is None:
        _OVERLAY_SINGLETON = WindowsOverlay()
    return _OVERLAY_SINGLETON
