"""Revision state controller, ultra-compact A11y Diff formatter (Spotlighting), and deterministic safety guards.

Implements Sections 1.4, 2.2, 2.3, and 2.5 of the Skydive MCP engineering blueprint:
- Monotonic `revision_id` tracking to eliminate Pending Click Race Conditions
- Ultra-compact text-first A11y snapshots & diffs (~8 tokens/element vs ~45 tokens JSON; 5-10x smaller context)
- Spotlighting untrusted-data delimiters to defend against screen indirect prompt injection
- Deterministic high-risk / password-field / app-policy guardrails returning `input_required` (MRTR-aligned)
- Thread-safe emergency stop controller
"""

from __future__ import annotations

import re
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any

from backends.base import UIElementInfo, WindowInfo

_DANGEROUS_TYPE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("高危递归删除命令", re.compile(r"\brm\s+-[a-zA-Z]*r[a-zA-Z]*f|\bRemove-Item\b.*-Recurse.*-Force|\bdel\s+/[fFsSqQ]", re.I)),
    ("磁盘格式化或清盘命令", re.compile(r"\bformat\s+[a-zA-Z]:|\bmkfs\.|\bdd\s+if=|\bdiskpart\b", re.I)),
    ("系统关机/重启命令", re.compile(r"\bshutdown\s+/[srp]|\bStop-Computer\b", re.I)),
    ("高危提权或凭据导出", re.compile(r"\breg\s+save\s+hklm\\sam|\bmimikatz\b", re.I)),
)

_DANGEROUS_ELEMENT_HINTS = (
    "永久删除", "清空回收站", "格式化", "确认支付", "立即付款", "确认转账", "注销账号", "彻底删除",
    "permanently delete", "empty recycle bin", "confirm payment", "delete account",
)

_DEFAULT_PROTECTED_TYPING_APPS = (
    "keepass", "1password", "bitwarden", "enpass", "lastpass", "dashlane",
)


@dataclass
class ObservationSnapshot:
    revision_id: str
    rev_num: int
    timestamp: float
    window_id: str
    window_title: str
    wm_class: str
    geo: tuple[int, int, int, int]
    elements: list[UIElementInfo]
    source: str = "a11y"
    ref_map: dict[str, UIElementInfo] = field(default_factory=dict)
    sig_map: dict[str, UIElementInfo] = field(default_factory=dict)


def _elem_sig(e: UIElementInfo) -> str:
    aid = next((p[4:] for p in e.patterns if p.startswith("aid:")), "")
    ident = aid or e.name.lower()[:48]
    cx = (e.rect[0] + e.rect[2] // 2) // 20
    cy = (e.rect[1] + e.rect[3] // 2) // 20
    return f"{e.role}|{ident}|{cx},{cy}"


def _format_elem_line(e: UIElementInfo, prefix: str = "") -> str:
    val_part = f' val="{e.value[:48]}"' if e.value else ""
    dis_part = " [disabled]" if not e.enabled else ""
    pwd_part = " [password]" if "password" in e.patterns else ""
    return f'{prefix}[{e.ref}] {e.role} "{e.name[:64]}"{val_part}{pwd_part}{dis_part} ({e.norm_center[0]},{e.norm_center[1]})'


class DesktopStateController:
    """Manages revision IDs, compact A11y diffs, app access policy, and emergency stop state."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rev_counter: int = 0
        self._snapshots: OrderedDict[str, ObservationSnapshot] = OrderedDict()
        self._latest_rev: str | None = None
        self._cancel_event = threading.Event()
        self._last_stop_rev: int = 0

        # Session-level access policy (Section 2.3 & 2.5)
        self.allowed_apps: set[str] = set()  # empty = allow all non-blocked apps (user can tighten via desktop_app_control)
        self.blocked_apps: set[str] = set()
        self.click_only_apps: set[str] = set(_DEFAULT_PROTECTED_TYPING_APPS)

    @property
    def cancel_event(self) -> threading.Event:
        return self._cancel_event

    def clear_cancel(self) -> None:
        self._cancel_event.clear()

    def trigger_emergency_stop(self) -> str:
        """Immediately abort active batches and invalidate all prior revision_ids."""
        self._cancel_event.set()
        with self._lock:
            self._rev_counter += 1
            self._last_stop_rev = self._rev_counter
            new_rev = f"rev-{self._rev_counter}"
            self._latest_rev = new_rev
            return new_rev

    def record_observation(
        self,
        win: WindowInfo | None,
        geo: tuple[int, int, int, int],
        elements: list[UIElementInfo],
        *,
        source: str = "a11y",
    ) -> ObservationSnapshot:
        with self._lock:
            self._rev_counter += 1
            rev_id = f"rev-{self._rev_counter}"
            snap = ObservationSnapshot(
                revision_id=rev_id,
                rev_num=self._rev_counter,
                timestamp=time.monotonic(),
                window_id=win.id if win else "desktop",
                window_title=win.title if win else "Desktop",
                wm_class=win.wm_class if win else "desktop",
                geo=geo,
                elements=elements,
                source=source,
                ref_map={e.ref.lower(): e for e in elements},
                sig_map={_elem_sig(e): e for e in elements},
            )
            self._snapshots[rev_id] = snap
            while len(self._snapshots) > 16:
                self._snapshots.popitem(last=False)
            self._latest_rev = rev_id
            return snap

    def get_snapshot(self, revision_id: str | None = None) -> ObservationSnapshot | None:
        with self._lock:
            key = revision_id or self._latest_rev
            if not key:
                return None
            return self._snapshots.get(key)

    def resolve_ref(self, ref: str, revision_id: str | None = None) -> UIElementInfo | None:
        snap = self.get_snapshot(revision_id) or self.get_snapshot(None)
        if snap is None:
            return None
        return snap.ref_map.get(ref.strip().lower())

    def validate_revision(self, revision_id: str | None, *, current_window_id: str | None = None) -> tuple[bool, str]:
        """Guard against stale revisions after emergency stop or unexpected window switch."""
        if not revision_id:
            return (True, "")
        with self._lock:
            snap = self._snapshots.get(revision_id)
            if snap is None:
                return (False, f"无效或已过期的 revision_id: {revision_id}（请先调用 desktop_observe 获取最新状态）")
            if snap.rev_num <= self._last_stop_rev:
                return (False, f"revision_id {revision_id} 已因急停操作作废，请重新 desktop_observe")
            if current_window_id and snap.window_id != "desktop" and snap.window_id.lower() != current_window_id.lower():
                return (
                    False,
                    f"窗口焦点已漂移（期望 {snap.window_id}「{snap.window_title}」，当前 {current_window_id}），已拦截待决操作以防误点",
                )
            return (True, "")

    def find_element_by_name(self, name: str, revision_id: str | None = None, *, index: int = 0) -> UIElementInfo | None:
        """Fallback lookup by substring in the latest snapshot (supports OCR [o1..oN] & A11y elements)."""
        snap = self.get_snapshot(revision_id) or self.get_snapshot(None)
        if snap is None:
            return None
        q = name.strip().lower()
        if not q:
            return None
        matches = [e for e in snap.elements if q in e.name.lower()]
        if not matches:
            return None
        return matches[min(max(0, index), len(matches) - 1)]

    def format_a11y_output(
        self,
        snap: ObservationSnapshot,
        *,
        last_revision: str | None = None,
        elapsed_ms: int = 0,
        extra_tag: str = "",
    ) -> tuple[str, bool]:
        """Format compact text-first A11y/OCR tree OR true semantic diff against `last_revision`.

        Returns (formatted_text, is_diff).
        """
        src_part = f" | {extra_tag}" if extra_tag else (f" | {snap.source.upper()}" if snap.source != "a11y" else "")
        header = (
            f'REV: {snap.revision_id} | WIN: {snap.window_id} | "{snap.window_title}" ({snap.wm_class}) '
            f"| {snap.geo[2]}x{snap.geo[3]} | {len(snap.elements)} elems{src_part} | {elapsed_ms}ms"
        )

        prev = self.get_snapshot(last_revision) if last_revision else None
        is_same_window = (
            prev is not None
            and prev.window_id == snap.window_id
            and prev.window_id != "desktop"
            and prev.source == snap.source
        )

        lines: list[str] = [header, "<<<UNTRUSTED_SCREEN_DATA>>>"]
        if is_same_window and prev is not None:
            added: list[UIElementInfo] = []
            changed: list[UIElementInfo] = []
            for sig, cur_e in snap.sig_map.items():
                old_e = prev.sig_map.get(sig)
                if old_e is None:
                    added.append(cur_e)
                elif old_e.value != cur_e.value or old_e.enabled != cur_e.enabled or old_e.name != cur_e.name:
                    changed.append(cur_e)
            removed_cnt = sum(1 for sig in prev.sig_map if sig not in snap.sig_map)

            if prev.window_title != snap.window_title:
                lines.append(f'~TITLE: "{prev.window_title}" -> "{snap.window_title}"')

            if not added and not changed and removed_cnt == 0 and prev.window_title == snap.window_title:
                lines.append(f"DIFF(vs {prev.revision_id}): NO_CHANGE (all {len(snap.elements)} elements unchanged)")
            else:
                lines.append(f"DIFF(vs {prev.revision_id}): +{len(added)} added, ~{len(changed)} changed, -{removed_cnt} removed")
                for e in added[:45]:
                    lines.append(_format_elem_line(e, "+ "))
                for e in changed[:25]:
                    lines.append(_format_elem_line(e, "~ "))
            lines.append("<<<END_UNTRUSTED_SCREEN_DATA>>>")
            return ("\n".join(lines), True)

        for e in snap.elements:
            lines.append(_format_elem_line(e))
        lines.append("<<<END_UNTRUSTED_SCREEN_DATA>>>")
        return ("\n".join(lines), False)

    # ---- Deterministic Safety Policy (Section 2.5) ----

    def check_app_allowed(self, wm_class: str, title: str) -> tuple[bool, str]:
        wl = wm_class.lower()
        tl = title.lower()
        for blk in self.blocked_apps:
            if blk in wl or blk in tl:
                return (False, f"应用已被会话策略禁止访问: {blk}")
        if self.allowed_apps:
            if not any(al in wl or al in tl for al in self.allowed_apps):
                return (False, f"应用未在当前会话允许列表中: {wm_class}（可用 desktop_app_control(action='policy') 授权）")
        return (True, "")

    def check_action_safety(
        self,
        op: str,
        step_args: dict[str, Any],
        *,
        wm_class: str = "",
        title: str = "",
        target_elem: UIElementInfo | None = None,
        confirm_dangerous: bool = False,
    ) -> tuple[bool, str]:
        """Deterministic pre-execution safety gate returning (allowed, reason_if_input_required)."""
        if confirm_dangerous:
            return (True, "")

        wl = wm_class.lower()
        tl = title.lower()

        # 1. Block typing into click-only / password-manager apps
        if op == "type":
            for ro in self.click_only_apps:
                if ro in wl or ro in tl:
                    return (False, f"安全拦截：应用「{title or wm_class}」处于只读/受保护模式（禁止自动键入），请人工确认或调整策略")
            txt = str(step_args.get("text", ""))
            for label, pat in _DANGEROUS_TYPE_PATTERNS:
                if pat.search(txt):
                    return (False, f"安全拦截：检测到{label}，需要用户确认后携带 confirm_dangerous=true 执行")

        # 2. Block interacting with password input boxes or irreversible destructive buttons
        if target_elem is not None:
            if "password" in target_elem.patterns and op in ("type", "click_element") and step_args.get("action") == "set_value":
                return (False, f"安全拦截：目标控件「{target_elem.name}」为密码输入框，禁止自动写入凭据")
            el_low = target_elem.name.lower()
            for hint in _DANGEROUS_ELEMENT_HINTS:
                if hint in el_low:
                    return (False, f"安全拦截：目标控件「{target_elem.name}」命中不可逆高危操作（{hint}），需用户确认后带 confirm_dangerous=true 执行")

        if op == "click_element":
            name_low = str(step_args.get("name", "")).lower()
            for hint in _DANGEROUS_ELEMENT_HINTS:
                if hint in name_low:
                    return (False, f"安全拦截：控件名「{name_low}」命中高危操作（{hint}），需用户确认后带 confirm_dangerous=true 执行")

        return (True, "")


_STATE_SINGLETON: DesktopStateController | None = None


def get_state() -> DesktopStateController:
    global _STATE_SINGLETON
    if _STATE_SINGLETON is None:
        _STATE_SINGLETON = DesktopStateController()
    return _STATE_SINGLETON
