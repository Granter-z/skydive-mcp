"""High-speed native Win32 UI Automation engine via single-IPC IUIAutomation::FindAllBuildCache.

Replaces slow child-by-child COM recursion (~450ms) with a single C++ FindAllBuildCache call (~25-45ms):
- Fetches Name, ControlType, BoundingRectangle, IsOffscreen, IsEnabled, IsPassword, Value, AutomationId in 1 IPC.
- Automatically redacts password fields (`IsPassword == True` or sensitive name hints).
- Provides `check_point_occlusion(target_hwnd, x, y)` via Win32 `WindowFromPoint` + `GetAncestor(GA_ROOT)`
  for deterministic pre-delivery reachability checks.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import threading
from dataclasses import dataclass
from typing import Any

from .base import UIElementInfo

GA_ROOT = 2

_PASSWORD_NAME_HINTS = ("password", "passwd", "密码", "口令", "pin码", "secret", "api key")

_CONTROL_TYPE_NAMES: dict[int, str] = {
    50000: "Button",
    50001: "Calendar",
    50002: "CheckBox",
    50003: "ComboBox",
    50004: "Edit",
    50005: "Link",
    50006: "Image",
    50007: "ListItem",
    50008: "List",
    50009: "Menu",
    50010: "MenuBar",
    50011: "MenuItem",
    50012: "ProgressBar",
    50013: "RadioButton",
    50014: "ScrollBar",
    50015: "Slider",
    50016: "Spinner",
    50017: "StatusBar",
    50018: "Tab",
    50019: "TabItem",
    50020: "Text",
    50021: "ToolBar",
    50022: "ToolTip",
    50023: "Tree",
    50024: "TreeItem",
    50025: "Custom",
    50026: "Group",
    50027: "Thumb",
    50028: "DataGrid",
    50029: "DataItem",
    50030: "Document",
    50031: "SplitButton",
    50032: "Window",
    50033: "Pane",
    50034: "Header",
    50035: "HeaderItem",
    50036: "Table",
    50037: "TitleBar",
    50038: "Separator",
}

_INTERACTIVE_TYPE_IDS = (
    50000,  # Button
    50002,  # CheckBox
    50003,  # ComboBox
    50004,  # Edit
    50005,  # Hyperlink
    50007,  # ListItem
    50011,  # MenuItem
    50013,  # RadioButton
    50015,  # Slider
    50016,  # Spinner
    50019,  # TabItem
    50024,  # TreeItem
    50029,  # DataItem
    50031,  # SplitButton
    50026,  # Group (filtered to compact ribbon/card groups)
)

_TLS = threading.local()


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


@dataclass(frozen=True)
class OcclusionResult:
    reachable: bool
    hit_hwnd: int
    hit_root_hwnd: int
    hit_title: str = ""
    hit_class: str = ""
    reason: str = ""


def _get_uia_ctx() -> tuple[Any, Any, Any, Any, Any]:
    """Thread-local initialized IUIAutomation + reusable CacheRequest and compiled conditions."""
    ctx = getattr(_TLS, "ctx", None)
    if ctx is not None:
        return ctx

    import comtypes
    import comtypes.client

    try:
        comtypes.CoInitialize()
    except Exception:
        pass

    mod = comtypes.client.GetModule("UIAutomationCore.dll")
    uia = comtypes.client.CreateObject(
        "{ff48dba4-60ef-4201-aa87-54103eef594e}",
        interface=mod.IUIAutomation,
    )

    cache = uia.CreateCacheRequest()
    for pid in (
        mod.UIA_NamePropertyId,
        mod.UIA_ControlTypePropertyId,
        mod.UIA_BoundingRectanglePropertyId,
        mod.UIA_IsOffscreenPropertyId,
        mod.UIA_IsEnabledPropertyId,
        mod.UIA_IsPasswordPropertyId,
        mod.UIA_ValueValuePropertyId,
        mod.UIA_AutomationIdPropertyId,
    ):
        cache.AddProperty(pid)

    not_off = uia.CreatePropertyCondition(mod.UIA_IsOffscreenPropertyId, False)
    cond_interactive = uia.CreateAndCondition(
        uia.CreateOrConditionFromArray(
            [uia.CreatePropertyCondition(mod.UIA_ControlTypePropertyId, ct) for ct in _INTERACTIVE_TYPE_IDS]
        ),
        not_off,
    )
    cond_with_text = uia.CreateAndCondition(
        uia.CreateOrConditionFromArray(
            [
                uia.CreatePropertyCondition(mod.UIA_ControlTypePropertyId, ct)
                for ct in (*_INTERACTIVE_TYPE_IDS, 50020, 50025)  # + Text, Custom
            ]
        ),
        not_off,
    )

    ctx = (mod, uia, cache, cond_interactive, cond_with_text)
    _TLS.ctx = ctx
    return ctx


def fast_inspect_hwnd(
    hwnd: int,
    ref_geo: tuple[int, int, int, int],
    *,
    max_elements: int = 120,
    include_text: bool = False,
    query: str = "",
) -> list[UIElementInfo]:
    """Fetch visible interactive UI elements for `hwnd` in a single C++ COM IPC call (~25-45ms)."""
    if not hwnd:
        return []

    gx, gy, gw, gh = ref_geo
    q_low = query.strip().lower()
    want_text = include_text or bool(q_low)

    try:
        mod, uia, cache, cond_interactive, cond_with_text = _get_uia_ctx()
        root = uia.ElementFromHandle(hwnd)
        if root is None:
            return []

        cond = cond_with_text if want_text else cond_interactive
        arr = root.FindAllBuildCache(mod.TreeScope_Descendants, cond, cache)
        if arr is None or arr.Length == 0:
            return []

        total = arr.Length
        results: list[UIElementInfo] = []
        seen: set[tuple[str, int, int]] = set()
        scan_cap = min(total, 1500)

        for i in range(scan_cap):
            if len(results) >= max_elements:
                break
            try:
                el = arr.GetElement(i)
                ctype = int(el.CachedControlType)
                cname = (el.CachedName or "").strip()

                if not cname and ctype != 50004:  # Keep unnamed Edit boxes
                    continue
                if q_low and q_low not in cname.lower():
                    continue

                r = el.CachedBoundingRectangle
                rw = int(r.right - r.left)
                rh = int(r.bottom - r.top)
                if rw <= 4 or rh <= 4:
                    continue
                # Skip invisible giant full-window containers for Group/Custom
                if ctype in (50026, 50025):
                    if not q_low and (rw > 260 or rh > 180 or len(cname) > 40):
                        continue

                cx = int((r.left + r.right) / 2)
                cy = int((r.top + r.bottom) / 2)
                dedup_key = (cname.lower(), cx // 8, cy // 8)
                if dedup_key in seen:
                    continue
                seen.add(dedup_key)

                is_pwd = False
                try:
                    is_pwd = bool(el.CachedIsPassword)
                except Exception:
                    pass
                name_low = cname.lower()
                if not is_pwd and any(h in name_low for h in _PASSWORD_NAME_HINTS):
                    is_pwd = True

                val = ""
                if is_pwd:
                    val = "[REDACTED_PASSWORD]"
                else:
                    try:
                        raw_val = el.GetCachedPropertyValue(mod.UIA_ValueValuePropertyId)
                        if isinstance(raw_val, str) and raw_val.strip():
                            val = raw_val.strip()[:120]
                    except Exception:
                        pass

                auto_id = ""
                try:
                    auto_id = (el.CachedAutomationId or "").strip()[:60]
                except Exception:
                    pass

                enabled = True
                try:
                    enabled = bool(el.CachedIsEnabled)
                except Exception:
                    pass

                role = _CONTROL_TYPE_NAMES.get(ctype, "Control")
                nx = max(0, min(1000, int(round((cx - gx) * 1000.0 / max(1, gw)))))
                ny = max(0, min(1000, int(round((cy - gy) * 1000.0 / max(1, gh)))))
                ref_id = f"e{len(results) + 1}"

                patterns: tuple[str, ...] = ("password",) if is_pwd else ()
                if auto_id:
                    patterns = (*patterns, f"aid:{auto_id}")

                results.append(
                    UIElementInfo(
                        ref=ref_id,
                        name=cname or f"({role})",
                        role=role,
                        rect=(int(r.left), int(r.top), rw, rh),
                        norm_center=(nx, ny),
                        value=val,
                        enabled=enabled,
                        patterns=patterns,
                    )
                )
            except Exception:
                continue

        return results
    except Exception:
        return []


def check_point_occlusion(target_hwnd: int, x: int, y: int) -> OcclusionResult:
    """Verify via Win32 WindowFromPoint whether `(x, y)` actually hits `target_hwnd` (or same-PID popup)."""
    user32 = ctypes.windll.user32
    user32.WindowFromPoint.argtypes = [_POINT]
    user32.WindowFromPoint.restype = wt.HWND
    user32.GetAncestor.argtypes = [wt.HWND, wt.UINT]
    user32.GetAncestor.restype = wt.HWND
    user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
    user32.GetWindowThreadProcessId.restype = wt.DWORD

    hit = int(user32.WindowFromPoint(_POINT(int(x), int(y))) or 0)
    if not hit:
        return OcclusionResult(False, 0, 0, reason="坐标点未命中任何窗口")

    hit_root = int(user32.GetAncestor(hit, GA_ROOT) or hit)
    if hit == target_hwnd or hit_root == target_hwnd:
        return OcclusionResult(True, hit, hit_root)

    # Allow only popups/dialogs directly owned by target_hwnd (not separate top-level UWP/Chrome windows sharing a PID!)
    GW_OWNER = 4
    user32.GetWindow.argtypes = [wt.HWND, wt.UINT]
    user32.GetWindow.restype = wt.HWND
    owner = int(user32.GetWindow(hit_root, GW_OWNER) or 0)
    if owner == target_hwnd:
        return OcclusionResult(True, hit, hit_root)

    # Read occluding window title & class for clear semantic error reporting
    tbuf = ctypes.create_unicode_buffer(256)
    cbuf = ctypes.create_unicode_buffer(128)
    user32.GetWindowTextW(hit_root, tbuf, 256)
    user32.GetClassNameW(hit_root, cbuf, 128)
    title = tbuf.value.strip()
    cls = cbuf.value.strip()
    return OcclusionResult(
        reachable=False,
        hit_hwnd=hit,
        hit_root_hwnd=hit_root,
        hit_title=title,
        hit_class=cls,
        reason=f"目标点 ({x},{y}) 被其他窗口遮挡: {title or cls} (hwnd=0x{hit_root:08x})",
    )
