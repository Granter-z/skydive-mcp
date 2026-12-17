#!/usr/bin/env python3
"""SkyDive Desktop — Native Linux hands-free live voice & screen desktop agent.

Core capabilities:
1. 3-Layer Conversational Noise & Intent Gate:
   - Acoustic SNR + 300ms minimum speech gate rejects clicks, coughs, and distant noise
   - Smart Standby vs 15s Active Conversation Window + Wake Words ("小天 / SkyDive / 助手")
   - Fast text-only LLM classifier filters out side-chatter with colleagues inside active sessions
2. 3-Tier Ultra-Fast Parallel Desktop Control:
   - Tier 1 (<30ms): Native X11/OS router (app open/switch, web search, Chinese typing, scroll,
     volume, window layout, shortcuts) + AT-SPI2 local button click (~40ms)
   - Tier 2 (~2.5-3s): Single-shot fast vision executor (50ms GdkPixbuf capture -> 1-shot JSON
     action plan -> parallel spoken reply + native X11 execution + inline destructive confirmation)
   - Tier 3: Persistent DeskDive Rust engine for complex multi-step loops & screen annotations
"""

from __future__ import annotations

import os
import re
import signal
import socket
import sys
import threading
import time
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk, Pango

from asr_engine import AsrProvider, ContinuousVoiceLoop, discover_providers
from deskdive_bridge import MODEL_PROFILES, DeskDiveBridge, read_active_profile
from fast_actions import try_fast_action, try_prefire_action
from fast_vision import (
    VisionPlan,
    capture_active_monitor_jpeg,
    execute_actions,
    stream_and_execute_visual,
)
from intent_gate import IntentGate
from tts_engine import StreamingTts

APP_DIR = Path(__file__).resolve().parent
ICON_PATH = APP_DIR / "skydive.svg"
SOCK_PATH = Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp")) / "skydive-desktop.sock"

CSS = """
window.skydive-root {
    background-color: #0e1219;
    color: #e6edf7;
    font-family: "Noto Sans CJK SC", "PingFang SC", "Ubuntu", sans-serif;
    font-size: 13.5px;
}

.header-bar {
    background-color: #141924;
    border-bottom: 1px solid #232a38;
    padding: 8px 12px;
}

.app-title {
    font-size: 15px;
    font-weight: 700;
    color: #f8fafc;
    letter-spacing: 0.3px;
}

.status-pill {
    border-radius: 999px;
    padding: 2px 9px;
    font-size: 11.5px;
    font-weight: 600;
}

.status-standby { background-color: rgba(100, 116, 139, 0.22); color: #94a3b8; }
.status-active { background-color: rgba(34, 197, 94, 0.18); color: #4ade80; }
.status-running { background-color: rgba(56, 189, 248, 0.22); color: #38bdf8; }
.status-paused { background-color: rgba(245, 158, 11, 0.20); color: #fbbf24; }
.status-reviewing { background-color: rgba(168, 85, 247, 0.22); color: #c084fc; }
.status-stopped { background-color: rgba(239, 68, 68, 0.20); color: #f87171; }
.status-speaking { background-color: rgba(14, 165, 233, 0.25); color: #7dd3fc; }
.status-hearing { background-color: rgba(239, 68, 68, 0.26); color: #ff6b6b; }

.toolbar-row {
    background-color: #111620;
    border-bottom: 1px solid #1e2533;
    padding: 6px 12px;
}

.toolbar-label {
    color: #8b95a7;
    font-size: 11.5px;
}

combobox button.combo {
    background-color: #1a2130;
    color: #dbe4f3;
    border: 1px solid #2b3446;
    border-radius: 7px;
    padding: 2px 8px;
    min-height: 24px;
    font-size: 12px;
}

combobox button.combo:hover {
    background-color: #222b3c;
    border-color: #3b4760;
}

.icon-btn {
    background-color: #1a2130;
    color: #cbd5e1;
    border: 1px solid #2a3345;
    border-radius: 7px;
    padding: 3px 8px;
    min-height: 24px;
    font-size: 12px;
}

.icon-btn:hover {
    background-color: #252f42;
    color: #ffffff;
}

.chat-scroll {
    background-color: #0e1219;
}

.chat-list {
    padding: 12px;
}

.bubble-user {
    background-color: #1d4ed8;
    color: #ffffff;
    border-radius: 14px 14px 4px 14px;
    padding: 8px 12px;
    font-size: 13.5px;
}

.bubble-ai {
    background-color: #181f2c;
    color: #e6edf7;
    border: 1px solid #252f42;
    border-radius: 14px 14px 14px 4px;
    padding: 8px 12px;
    font-size: 13.5px;
}

.bubble-instant {
    background-color: rgba(16, 185, 129, 0.14);
    color: #6ee7b7;
    border: 1px solid rgba(16, 185, 129, 0.28);
    border-radius: 10px;
    padding: 5px 10px;
    font-size: 12px;
}

.bubble-filtered {
    background-color: rgba(100, 116, 139, 0.10);
    color: #64748b;
    border-radius: 8px;
    padding: 3px 9px;
    font-size: 11px;
}

.bubble-notice {
    background-color: #161b26;
    color: #94a3b8;
    border-radius: 8px;
    padding: 5px 10px;
    font-size: 11.5px;
}

.bubble-error {
    background-color: rgba(239, 68, 68, 0.14);
    color: #fca5a5;
    border: 1px solid rgba(239, 68, 68, 0.3);
    border-radius: 8px;
    padding: 6px 10px;
    font-size: 12px;
}

.confirm-bar {
    background-color: rgba(217, 119, 6, 0.18);
    border: 1px solid rgba(245, 158, 11, 0.45);
    border-radius: 9px;
    padding: 7px 10px;
}

.confirm-text {
    color: #fde68a;
    font-size: 12px;
    font-weight: 600;
}

.live-caption {
    background-color: #131b29;
    border: 1px solid #23324a;
    border-radius: 9px;
    padding: 6px 10px;
    color: #bae6fd;
    font-size: 13px;
}

.live-caption-idle {
    color: #64748b;
    font-size: 12px;
}

.dock {
    background-color: #141923;
    border-top: 1px solid #232a38;
    padding: 9px 12px 10px 12px;
}

entry.cmd-entry {
    background-color: #0b0f16;
    color: #f1f5f9;
    caret-color: #38bdf8;
    border: 1px solid #2b3446;
    border-radius: 9px;
    padding: 6px 10px;
    font-size: 13px;
    min-height: 34px;
}

entry.cmd-entry:focus {
    border-color: #38bdf8;
}

button.call-btn-on {
    background-color: #059669;
    color: #ffffff;
    border: none;
    border-radius: 10px;
    padding: 0 14px;
    min-height: 36px;
    font-weight: 700;
    font-size: 13px;
}

button.call-btn-on:hover { background-color: #10b981; }

button.call-btn-off {
    background-color: #334155;
    color: #e2e8f0;
    border: 1px solid #475569;
    border-radius: 10px;
    padding: 0 14px;
    min-height: 36px;
    font-weight: 700;
    font-size: 13px;
}

button.call-btn-off:hover { background-color: #475569; }

button.stop-btn {
    background-color: #dc2626;
    color: #ffffff;
    border: none;
    border-radius: 10px;
    padding: 0 12px;
    min-height: 36px;
    font-weight: 700;
    font-size: 12.5px;
}

button.stop-btn:hover { background-color: #ef4444; }

button.resume-btn {
    background-color: #d97706;
    color: #ffffff;
    border: none;
    border-radius: 10px;
    padding: 0 12px;
    min-height: 36px;
    font-weight: 700;
    font-size: 12.5px;
}

button.send-btn {
    background-color: #2563eb;
    color: #ffffff;
    border: none;
    border-radius: 9px;
    padding: 0 12px;
    min-height: 34px;
    font-weight: 600;
    font-size: 12.5px;
}

checkbutton {
    color: #94a3b8;
    font-size: 11.5px;
}

.hint-text {
    color: #64748b;
    font-size: 11px;
}
"""


def _ui(fn, *args) -> None:
    """Schedule a one-shot GTK main-thread call; always returns False so GLib never loops."""
    def _once() -> bool:
        fn(*args)
        return False

    GLib.idle_add(_once)


class LevelBar(Gtk.DrawingArea):
    """Real-time voice activity bar rendered with Cairo."""

    def __init__(self) -> None:
        super().__init__()
        self._level = 0.0
        self._hearing = False
        self._live = False
        self.set_size_request(-1, 5)
        self.connect("draw", self._on_draw)

    def update(self, level: float, hearing: bool, live: bool) -> None:
        self._level = max(0.0, min(1.0, level))
        self._hearing = hearing
        self._live = live
        self.queue_draw()

    def _on_draw(self, widget: Gtk.Widget, cr) -> bool:
        w = widget.get_allocated_width()
        h = widget.get_allocated_height()
        cr.set_source_rgba(0.14, 0.18, 0.26, 1.0)
        cr.rectangle(0, 0, w, h)
        cr.fill()
        if not self._live:
            return False
        bar_w = max(6.0, w * self._level)
        if self._hearing:
            cr.set_source_rgba(0.94, 0.27, 0.27, 0.95)
        else:
            cr.set_source_rgba(0.06, 0.72, 0.51, 0.85)
        cr.rectangle(0, 0, bar_w, h)
        cr.fill()
        return False


class SkyDiveWindow(Gtk.Window):
    def __init__(self, *, start_muted: bool = False) -> None:
        super().__init__(title="SkyDive")
        self.get_style_context().add_class("skydive-root")
        self.set_decorated(False)
        self.set_keep_above(True)
        self.set_resizable(True)
        self.set_default_size(440, 580)
        self.set_size_request(340, 88)
        self.stick()

        if ICON_PATH.is_file():
            try:
                self.set_icon_from_file(str(ICON_PATH))
            except Exception:
                pass

        self._collapsed = False
        self._expanded_size = (440, 580)
        self._providers: list[AsrProvider] = discover_providers()
        self._gate = IntentGate(strict_wake=False)
        self._current_ai_label: Gtk.Label | None = None
        self._current_ai_text = ""
        self._welcome_box: Gtk.Box | None = None
        self._engine_state = "idle"
        self._engine_label = "就绪"
        self._vision_busy = False
        self._vision_gen = 0
        self._vision_cancel = threading.Event()
        self._pending_plan: VisionPlan | None = None
        self._hearing = False
        self._tts_speaking = False
        self._suppress_combo = False
        self._last_badge: tuple[str, str] | None = None
        self._history: list[tuple[str, str]] = []
        self._prefire_timer_id: int | None = None
        self._status_timer_id: int | None = None
        self._autostart_timer_id: int | None = None
        self._prefired_norm: str = ""
        self._prefired_raw: str = ""
        self._prefired_action_desc: str = ""

        self._build_ui()
        self._position_bottom_right()

        self.connect("destroy", self._on_destroy)
        self.connect("key-press-event", self._on_key_press)

        self._tts = StreamingTts(
            on_speaking=lambda sp: _ui(self._on_tts_speaking, sp),
        )

        self._bridge = DeskDiveBridge(
            on_state=lambda c, l: _ui(self._handle_engine_state, c, l),
            on_text=lambda t: _ui(self._handle_engine_text, t),
            on_turn_end=lambda: _ui(self._handle_turn_end),
            on_notice=lambda m, e: _ui(self._append_notice, m, e),
        )

        self._voice = ContinuousVoiceLoop(
            self._selected_provider,
            is_tts_speaking=lambda: self._tts.is_speaking,
            on_level=lambda lv, hr: _ui(self._on_voice_level, lv, hr),
            on_partial=lambda txt: _ui(self._on_voice_partial, txt),
            on_utterance=lambda txt: _ui(self._on_voice_utterance, txt),
            on_error=lambda err: _ui(self._append_notice, err, True),
        )

        # Periodically refresh standby/active window countdown badge
        self._status_timer_id = GLib.timeout_add(1000, self._tick_status)

        if not start_muted:
            self._autostart_timer_id = GLib.timeout_add(300, self._auto_start_live)

    @staticmethod
    def _cancel_timer(tid: int | None) -> None:
        if tid is not None:
            try:
                GLib.source_remove(tid)
            except Exception:
                pass

    def _auto_start_live(self) -> bool:
        self._autostart_timer_id = None
        if self._providers:
            self._set_live_voice(True)
        return False

    def _tick_status(self) -> bool:
        self._refresh_status_badge()
        return True

    def _position_bottom_right(self) -> None:
        display = Gdk.Display.get_default()
        if not display:
            return
        mon = display.get_primary_monitor() or display.get_monitor(0)
        if not mon:
            return
        geo = mon.get_workarea()
        w, h = self._expanded_size
        x = max(geo.x + 12, geo.x + geo.width - w - 24)
        y = max(geo.y + 12, geo.y + geo.height - h - 24)
        self.move(x, y)

    def _build_ui(self) -> None:
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.add(root)

        # ---- Header Bar ----
        header_ev = Gtk.EventBox()
        header_ev.connect("button-press-event", self._on_header_drag)
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        header.get_style_context().add_class("header-bar")
        header_ev.add(header)
        root.pack_start(header_ev, False, False, 0)

        title = Gtk.Label(label="SkyDive")
        title.get_style_context().add_class("app-title")
        header.pack_start(title, False, False, 0)

        self._status_lbl = Gtk.Label(label="● 连接中...")
        self._status_lbl.get_style_context().add_class("status-pill")
        self._status_lbl.get_style_context().add_class("status-running")
        header.pack_start(self._status_lbl, False, False, 0)

        header.pack_start(Gtk.Box(), True, True, 0)

        self._collapse_btn = Gtk.Button(label="收起")
        self._collapse_btn.get_style_context().add_class("icon-btn")
        self._collapse_btn.set_tooltip_text("收起为悬浮语音条")
        self._collapse_btn.connect("clicked", lambda _: self._toggle_collapse())
        header.pack_start(self._collapse_btn, False, False, 0)

        close_btn = Gtk.Button(label="✕")
        close_btn.get_style_context().add_class("icon-btn")
        close_btn.set_tooltip_text("退出 SkyDive")
        close_btn.connect("clicked", lambda _: self.close())
        header.pack_start(close_btn, False, False, 0)

        # ---- Toolbar: Model + Filter Mode ----
        self._toolbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self._toolbar.get_style_context().add_class("toolbar-row")
        root.pack_start(self._toolbar, False, False, 0)

        self._model_combo = Gtk.ComboBoxText()
        active_profile = read_active_profile()
        active_idx = 0
        for idx, (pid, plabel) in enumerate(MODEL_PROFILES):
            self._model_combo.append(pid, plabel)
            if pid == active_profile:
                active_idx = idx
        self._suppress_combo = True
        self._model_combo.set_active(active_idx)
        self._suppress_combo = False
        self._model_combo.connect("changed", self._on_model_changed)
        self._toolbar.pack_start(self._model_combo, True, True, 0)

        self._filter_combo = Gtk.ComboBoxText()
        self._filter_combo.append("smart", "🧠 AI看屏过滤")
        self._filter_combo.append("strict", "🔒 仅唤醒词(小天)")
        self._filter_combo.append("open", "🔓 关闭过滤(全响)")
        self._filter_combo.set_active(0)
        self._filter_combo.set_tooltip_text(
            "AI看屏过滤：由多模态大模型结合当前屏幕画面与上下文判断是下指令还是旁人闲聊；\n"
            "仅唤醒词：需说「小天/助手/SkyDive」唤醒，随后45秒内可连续对话；\n"
            "关闭过滤：只要说话全部响应，适合安静独处环境"
        )
        self._filter_combo.connect("changed", self._on_filter_changed)
        self._toolbar.pack_start(self._filter_combo, False, False, 0)

        self._asr_combo = Gtk.ComboBoxText()
        if self._providers:
            for p in self._providers:
                self._asr_combo.append(p.id, p.label.split()[0])
            self._asr_combo.set_active(0)
        else:
            self._asr_combo.append("none", "无ASR")
            self._asr_combo.set_active(0)
        self._toolbar.pack_start(self._asr_combo, False, False, 0)

        # ---- Chat Feed ----
        self._scroll = Gtk.ScrolledWindow()
        self._scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self._scroll.get_style_context().add_class("chat-scroll")
        root.pack_start(self._scroll, True, True, 0)

        self._chat_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7)
        self._chat_box.get_style_context().add_class("chat-list")
        self._scroll.add(self._chat_box)

        self._build_welcome()

        # ---- Inline Confirmation Bar (hidden unless high-risk click) ----
        self._confirm_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self._confirm_bar.get_style_context().add_class("confirm-bar")
        self._confirm_bar.set_margin_start(10)
        self._confirm_bar.set_margin_end(10)
        self._confirm_bar.set_margin_bottom(6)
        self._confirm_lbl = Gtk.Label(label="⚠️ 确认执行高危操作？")
        self._confirm_lbl.get_style_context().add_class("confirm-text")
        self._confirm_lbl.set_line_wrap(True)
        self._confirm_lbl.set_xalign(0.0)
        self._confirm_bar.pack_start(self._confirm_lbl, True, True, 0)

        yes_btn = Gtk.Button(label="确认")
        yes_btn.get_style_context().add_class("call-btn-on")
        yes_btn.connect("clicked", lambda _: self._resolve_confirm(True))
        self._confirm_bar.pack_start(yes_btn, False, False, 0)

        no_btn = Gtk.Button(label="取消")
        no_btn.get_style_context().add_class("stop-btn")
        no_btn.connect("clicked", lambda _: self._resolve_confirm(False))
        self._confirm_bar.pack_start(no_btn, False, False, 0)
        self._confirm_bar.set_no_show_all(True)
        root.pack_end(self._confirm_bar, False, False, 0)

        # ---- Bottom Live Dock ----
        dock = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7)
        dock.get_style_context().add_class("dock")
        root.pack_end(dock, False, False, 0)

        self._level_bar = LevelBar()
        dock.pack_start(self._level_bar, False, False, 0)

        self._caption_lbl = Gtk.Label(label="智能守候中：直接说电脑指令，或喊「小天」唤醒…")
        self._caption_lbl.set_xalign(0.0)
        self._caption_lbl.set_line_wrap(True)
        self._caption_lbl.set_max_width_chars(42)
        self._caption_lbl.get_style_context().add_class("live-caption")
        self._caption_lbl.get_style_context().add_class("live-caption-idle")
        dock.pack_start(self._caption_lbl, False, False, 0)

        call_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        dock.pack_start(call_row, False, False, 0)

        self._call_btn = Gtk.Button(label="🎙 开启实时对话")
        self._call_btn.get_style_context().add_class("call-btn-off")
        self._call_btn.set_tooltip_text("开关实时语音监听（快捷键 Ctrl+Space）")
        self._call_btn.connect("clicked", lambda _: self._set_live_voice(not self._voice.running))
        call_row.pack_start(self._call_btn, True, True, 0)

        self._ctrl_btn = Gtk.Button(label="■ 停止")
        self._ctrl_btn.get_style_context().add_class("stop-btn")
        self._ctrl_btn.connect("clicked", self._on_ctrl_clicked)
        self._ctrl_btn.set_no_show_all(True)
        call_row.pack_start(self._ctrl_btn, False, False, 0)

        self._text_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        dock.pack_start(self._text_row, False, False, 0)

        self._entry = Gtk.Entry()
        self._entry.get_style_context().add_class("cmd-entry")
        self._entry.set_placeholder_text("打字指令免过滤，回车立即执行…")
        self._entry.connect("activate", lambda _: self._submit_entry())
        self._text_row.pack_start(self._entry, True, True, 0)

        send_btn = Gtk.Button(label="发")
        send_btn.get_style_context().add_class("send-btn")
        send_btn.connect("clicked", lambda _: self._submit_entry())
        self._text_row.pack_start(send_btn, False, False, 0)

        self._footer_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        dock.pack_start(self._footer_row, False, False, 0)

        self._tts_chk = Gtk.CheckButton(label="语音回复")
        self._tts_chk.set_active(True)
        self._tts_chk.connect("toggled", self._on_tts_toggled)
        self._footer_row.pack_start(self._tts_chk, False, False, 0)

        clear_btn = Gtk.Button(label="清空")
        clear_btn.get_style_context().add_class("icon-btn")
        clear_btn.connect("clicked", lambda _: self._clear_chat())
        self._footer_row.pack_start(clear_btn, False, False, 0)

        hint = Gtk.Label(label="喊「小天」唤醒 · 说「停」急停 · 说「好了」休眠")
        hint.get_style_context().add_class("hint-text")
        hint.set_xalign(1.0)
        self._footer_row.pack_end(hint, True, True, 0)

    def _build_welcome(self) -> None:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(16)
        box.set_margin_bottom(10)

        intro = Gtk.Label(
            label="已开启「AI看屏语义过滤 + 边说边动极速控屏」\n\n"
                  "🧠 AI 看屏过滤旁白：\n"
                  "• 由视觉大模型结合当前屏幕与上下文判断你是下任务还是跟旁边人聊天，不靠死板规则\n"
                  "• 常用指令（打开应用/B站/搜索/主目录/滚动/快捷键）<20ms 本地直达，边说边执行\n"
                  "• 多人嘈杂环境可切顶部「🔒 仅唤醒词(小天)」，独处时可切「🔓 关闭过滤」"
        )
        intro.set_line_wrap(True)
        intro.set_justify(Gtk.Justification.LEFT)
        intro.get_style_context().add_class("toolbar-label")
        box.pack_start(intro, False, False, 0)

        self._welcome_box = box
        self._chat_box.pack_start(box, False, False, 0)

    def _remove_welcome(self) -> None:
        if self._welcome_box is not None:
            self._chat_box.remove(self._welcome_box)
            self._welcome_box = None

    def _clear_chat(self) -> None:
        for child in list(self._chat_box.get_children()):
            self._chat_box.remove(child)
        self._current_ai_label = None
        self._current_ai_text = ""
        self._build_welcome()
        self._chat_box.show_all()

    def _on_header_drag(self, _widget: Gtk.Widget, event: Gdk.EventButton) -> bool:
        if event.button == 1:
            self.begin_move_drag(event.button, int(event.x_root), int(event.y_root), event.time)
            return True
        return False

    def _on_key_press(self, _widget: Gtk.Widget, event: Gdk.EventKey) -> bool:
        ctrl = bool(event.state & Gdk.ModifierType.CONTROL_MASK)
        if ctrl and event.keyval == Gdk.KEY_space:
            self._set_live_voice(not self._voice.running)
            return True
        if event.keyval == Gdk.KEY_Escape:
            self._stop_all_actions()
            return False
        return False

    def _toggle_collapse(self) -> None:
        if not self._collapsed:
            self._expanded_size = self.get_size()
            self._toolbar.hide()
            self._scroll.hide()
            self._text_row.hide()
            self._footer_row.hide()
            self._collapse_btn.set_label("展开")
            self.resize(370, 128)
            self._collapsed = True
        else:
            self._toolbar.show()
            self._scroll.show()
            self._text_row.show()
            self._footer_row.show()
            self._collapse_btn.set_label("收起")
            self.resize(*self._expanded_size)
            self._collapsed = False

    def _on_model_changed(self, combo: Gtk.ComboBoxText) -> None:
        if self._suppress_combo:
            return
        pid = combo.get_active_id()
        if pid:
            self._bridge.switch_profile(pid)

    def _on_filter_changed(self, combo: Gtk.ComboBoxText) -> None:
        mode = combo.get_active_id() or "smart"
        self._gate.mode = mode
        if mode == "strict":
            self._gate.sleep_now()
            self._append_notice("已切换为「仅唤醒词模式」：需先说「小天 / SkyDive / 助手」唤醒，之后45秒内可连续对话。", False)
        elif mode == "open":
            self._append_notice("已切换为「关闭过滤(全响)」：你说的所有句子都会直接响应执行。", False)
        else:
            self._append_notice("已切换为「AI看屏过滤」：大模型结合当前屏幕与上下文自动过滤闲聊。", False)
        self._refresh_status_badge()

    def _on_tts_toggled(self, btn: Gtk.CheckButton) -> None:
        self._tts.enabled = btn.get_active()
        if not self._tts.enabled:
            self._tts.interrupt()

    def _selected_provider(self) -> AsrProvider | None:
        pid = self._asr_combo.get_active_id()
        for p in self._providers:
            if p.id == pid:
                return p
        return self._providers[0] if self._providers else None

    def _selected_model_profile(self) -> str:
        return self._model_combo.get_active_id() or "fast"

    # ---- Continuous Hands-Free Voice ----
    def _set_live_voice(self, enable: bool) -> None:
        ctx = self._call_btn.get_style_context()
        if enable:
            if not self._providers:
                self._append_notice("未检测到可用的流式语音引擎", True)
                return
            self._voice.start()
            ctx.remove_class("call-btn-off")
            ctx.add_class("call-btn-on")
            self._call_btn.set_label("🟢 实时监听中（点此静音）")
            self._set_caption("智能守候中：直接说电脑指令，或喊「小天」唤醒…", idle=True)
        else:
            self._voice.stop()
            self._tts.interrupt()
            ctx.remove_class("call-btn-on")
            ctx.add_class("call-btn-off")
            self._call_btn.set_label("🎙 开启实时对话")
            self._set_caption("语音已静音（点上方按钮或按 Ctrl+Space 开启）", idle=True)
        self._refresh_status_badge()

    def _set_caption(self, text: str, *, idle: bool) -> None:
        ctx = self._caption_lbl.get_style_context()
        if idle:
            ctx.add_class("live-caption-idle")
        else:
            ctx.remove_class("live-caption-idle")
        self._caption_lbl.set_text(text)

    def _on_voice_level(self, level: float, hearing: bool) -> None:
        changed = hearing != self._hearing
        self._hearing = hearing
        self._level_bar.update(level, hearing, self._voice.running)
        if changed:
            self._refresh_status_badge()

    def _on_voice_partial(self, text: str) -> None:
        if text:
            self._set_caption(f"🎤 {text}", idle=False)
            cleaned = text.strip()
            if len(cleaned) >= 2:
                self._cancel_timer(self._prefire_timer_id)
                self._prefire_timer_id = GLib.timeout_add(360, self._try_prefire, cleaned)
        elif self._voice.running:
            idle_msg = (
                "活跃对话中，直接继续说…"
                if self._gate.is_active
                else "智能守候中：直接说电脑指令，或喊「小天」唤醒…"
            )
            self._set_caption(idle_msg, idle=True)

    @staticmethod
    def _norm_utterance(text: str) -> str:
        return re.sub(r"[，。！？、,.!?~\s]+", "", text).lower()

    @staticmethod
    def _norm_dedup_key(text: str) -> str:
        norm = re.sub(r"[，。！？、,.!?~\s]+", "", text).lower()
        return re.sub(r"(?:啊|吧|呀|呢|哦|一下|一翻|翻|点|儿)+$", "", norm)

    def _try_prefire(self, snapshot_text: str) -> bool:
        """Execute safe complete commands speculatively while the user is still speaking."""
        self._prefire_timer_id = None
        norm = self._norm_utterance(snapshot_text)
        if not norm or norm == self._prefired_norm:
            return False

        # Respect strict wake mode without ever hitting cloud classifier during partial speech
        task = snapshot_text
        m_wake = re.match(
            r"^(?:(?:嘿|嗨|喂|诶|哎|你好|哈喽|hey|hi)[,，\s]*)?"
            r"(?:小天|天际|skydive|sky\s*dive|deskdive|小助手|语音助手|电脑助手|助手|电脑)[,，。！!？?\s]*(.*)$",
            snapshot_text,
            re.I,
        )
        if m_wake:
            task = m_wake.group(1).strip()
            self._gate.touch_active(task)
        elif self._gate.mode == "strict" and not self._gate.is_active:
            return False

        if not task:
            return False

        fast = try_prefire_action(task)
        if fast is None:
            return False

        self._prefired_norm = norm
        self._prefired_raw = snapshot_text
        self._prefired_action_desc = fast.feedback
        self._gate.touch_active(task)
        self._remove_welcome()
        self._hide_confirm()
        if fast.kind == "stop":
            self._stop_all_actions(quiet=True)
        elif fast.kind == "resume":
            self._bridge.resume()
        self._append_bubble("🎤 " + task, is_user=True)
        self._append_instant(f"⚡ 边说边执行：{fast.feedback}")
        self._refresh_status_badge()
        return False

    def _on_voice_utterance(self, raw_text: str) -> None:
        self._cancel_timer(self._prefire_timer_id)
        self._prefire_timer_id = None

        cleaned = raw_text.strip()
        if self._voice.running:
            self._on_voice_partial("")
        if not cleaned:
            self._prefired_norm = ""
            self._prefired_raw = ""
            self._prefired_action_desc = ""
            return

        pref_norm = self._prefired_norm
        pref_desc = self._prefired_action_desc
        self._prefired_norm = ""
        self._prefired_raw = ""
        self._prefired_action_desc = ""

        if pref_norm:
            cur_key = self._norm_dedup_key(cleaned)
            pre_key = self._norm_dedup_key(pref_norm)
            if cur_key and cur_key == pre_key:
                return
            # Avoid duplicate scroll/exact fast action when WeType refined wording mid-utterance
            if pref_desc and ("滚动" in pref_desc or "翻页" in pref_desc):
                maybe_fast = try_fast_action(cleaned)
                if maybe_fast is not None and maybe_fast.feedback == pref_desc:
                    return

        # Run 3-layer IntentGate off the GTK main thread so UI never stutters
        threading.Thread(target=self._process_voice_gated, args=(cleaned,), daemon=True).start()

    def _process_voice_gated(self, raw_text: str) -> None:
        decision = self._gate.evaluate(raw_text)
        if not decision.act:
            if decision.dismiss:
                _ui(self._append_filtered, f"💤 {raw_text}（已进入静默守候）")
                self._tts.speak_now("好的，有需要再叫我")
            else:
                _ui(self._append_filtered, f"🔇 已过滤（{decision.reason}）：{raw_text}")
            _ui(self._refresh_status_badge)
            return

        if decision.task == "__WAKE_ONLY__":
            _ui(self._append_instant, "✨ 已唤醒（45秒内可直接连续下达指令）")
            _ui(self._refresh_status_badge)
            self._tts.speak_now("在呢，请说")
            return

        _ui(self._dispatch_user_input, decision.task, True, decision.allow_ignore)

    def _on_tts_speaking(self, speaking: bool) -> None:
        self._tts_speaking = speaking
        if not speaking and self._gate.is_active:
            self._gate.touch_active()
        self._refresh_status_badge()

    # ---- 3-Tier Ultra-Fast Parallel Execution ----
    def _submit_entry(self) -> None:
        text = self._entry.get_text().strip()
        if not text:
            return
        self._entry.set_text("")
        self._gate.touch_active(text)
        self._dispatch_user_input(text, from_voice=False)

    def _remember_history(self, user_text: str, ai_text: str) -> None:
        self._history = (self._history + [(user_text, ai_text)])[-4:]

    def _dispatch_user_input(self, text: str, from_voice: bool, allow_ignore: bool = False) -> None:
        self._remove_welcome()
        self._tts.interrupt()
        self._hide_confirm()
        prefix = "🎤 " if from_voice else ""

        # ---- Tier 1: <30ms Local OS/X11/AT-SPI Fast Action ----
        t0 = time.monotonic()
        fast = try_fast_action(text)
        if fast is not None:
            ms = int((time.monotonic() - t0) * 1000)
            self._append_bubble(prefix + text, is_user=True)
            self._gate.touch_active(text)
            self._refresh_status_badge()
            if fast.kind == "stop":
                self._stop_all_actions(quiet=True)
            elif fast.kind == "resume":
                self._bridge.resume()
            self._append_instant(f"⚡ {fast.feedback}  ({ms}ms)")
            self._remember_history(text, fast.feedback)
            if from_voice:
                self._tts.speak_now(fast.feedback)
            return

        # ---- Explicit multi-step / screen-annotation request -> Tier 3 DeskDive ----
        if any(k in text for k in ("画圈", "标注", "圈出", "指给我看", "持续监控")):
            self._append_bubble(prefix + text, is_user=True)
            self._gate.touch_active(text)
            self._refresh_status_badge()
            self._send_to_deskdive(text)
            return

        # ---- Tier 2: Unified Screen-Aware AI + Streaming Line Execution ----
        self._run_fast_vision(text, from_voice=from_voice, allow_ignore=allow_ignore)

    def _run_fast_vision(self, task: str, *, from_voice: bool = False, allow_ignore: bool = False) -> None:
        self._vision_cancel.set()
        cancel_ev = threading.Event()
        self._vision_cancel = cancel_ev
        self._vision_gen += 1
        my_gen = self._vision_gen

        self._vision_busy = True
        self._update_ctrl_button()
        self._refresh_status_badge()

        # Always capture a fresh high-clarity screenshot (~50ms) so clicks match the live screen
        try:
            jpg, geo, _ = capture_active_monitor_jpeg(max_width=1280, quality=72)
        except Exception as exc:
            self._vision_busy = False
            self._update_ctrl_button()
            self._refresh_status_badge()
            self._append_bubble(("🎤 " if from_voice else "") + task, is_user=True)
            self._append_notice(f"极速截屏失败，转交 DeskDive：{exc}", False)
            self._send_to_deskdive(task)
            return

        profile = self._selected_model_profile()
        history_snap = list(self._history)
        in_active = self._gate.is_active
        t0 = time.monotonic()
        bubble_lock = threading.Lock()
        bubble_shown = False

        def ensure_user_bubble() -> None:
            nonlocal bubble_shown
            if cancel_ev.is_set():
                return
            with bubble_lock:
                if bubble_shown:
                    return
                bubble_shown = True
            _ui(self._append_bubble, ("🎤 " if from_voice else "") + task, True)

        if not allow_ignore:
            ensure_user_bubble()

        def _on_action(_a) -> None:
            if not cancel_ev.is_set():
                ensure_user_bubble()

        def _on_say(s: str) -> None:
            if not cancel_ev.is_set():
                ensure_user_bubble()
                if from_voice:
                    self._tts.speak_now(s)

        def _on_confirm(plan: VisionPlan) -> None:
            if not cancel_ev.is_set():
                ensure_user_bubble()
                _ui(self._show_confirm_with_tts, plan)

        def _on_delegate() -> None:
            if not cancel_ev.is_set():
                ensure_user_bubble()
                _ui(self._finish_vision_busy, my_gen)
                _ui(self._append_notice, "复杂多步任务，已切换 DeskDive 持续执行…", False)
                _ui(self._send_to_deskdive, task)

        def _worker() -> None:
            try:
                say_text, acted, status = stream_and_execute_visual(
                    task,
                    jpg,
                    geo,
                    profile=profile,
                    history=history_snap,
                    allow_ignore=allow_ignore,
                    in_active_window=in_active,
                    cancel_check=cancel_ev.is_set,
                    on_action=_on_action,
                    on_say=_on_say,
                    on_confirm=_on_confirm,
                    on_delegate=_on_delegate,
                )
                dt = time.monotonic() - t0
                if cancel_ev.is_set() or status == "deferred":
                    return

                if status == "ignored":
                    _ui(self._append_filtered, f"🔇 AI看屏过滤（非任务）：{task}")
                    return

                ensure_user_bubble()
                badge = f" ({dt:.1f}s · {acted}步)" if acted else f" ({dt:.1f}s)"
                _ui(self._append_bubble, say_text + badge, False)
                self._remember_history(task, say_text)
                self._gate.touch_active(task)
            except Exception as exc:
                if cancel_ev.is_set():
                    return
                ensure_user_bubble()
                msg = str(exc).splitlines()[0][:120] or "视觉执行失败"
                _ui(self._append_notice, f"执行受阻：{msg}", True)
            finally:
                _ui(self._finish_vision_busy, my_gen)

        threading.Thread(target=_worker, name="skydive-fast-vision", daemon=True).start()

    def _show_confirm_with_tts(self, plan: VisionPlan) -> None:
        self._show_confirm(plan)
        if plan.say:
            self._tts.speak_now(f"{plan.say}，请确认是否执行")

    def _finish_vision_busy(self, gen: int | None = None) -> None:
        if gen is not None and gen != self._vision_gen:
            return
        self._vision_busy = False
        self._update_ctrl_button()
        self._refresh_status_badge()

    def _show_confirm(self, plan: VisionPlan) -> None:
        self._pending_plan = plan
        self._confirm_lbl.set_text(f"⚠️ 高危操作确认：{plan.say or '即将执行点击/输入'}")
        self._confirm_bar.show_all()

    def _hide_confirm(self) -> None:
        self._pending_plan = None
        self._confirm_bar.hide()

    def _resolve_confirm(self, approved: bool) -> None:
        plan = self._pending_plan
        self._hide_confirm()
        if not plan:
            return
        if not approved:
            self._append_notice("已取消高危操作", False)
            self._tts.speak_now("已取消")
            return

        def _exec() -> None:
            acted = execute_actions(plan, self._vision_cancel.is_set)
            _ui(self._append_instant, f"✅ 已确认并执行 {acted} 步操作")
            self._tts.speak_now("已执行")

        threading.Thread(target=_exec, daemon=True).start()

    def _send_to_deskdive(self, text: str) -> None:
        self._current_ai_label = None
        self._current_ai_text = ""
        threading.Thread(target=self._bridge.send_command, args=(text,), daemon=True).start()

    def _stop_all_actions(self, *, quiet: bool = False) -> None:
        self._vision_cancel.set()
        self._vision_busy = False
        self._hide_confirm()
        self._tts.interrupt()
        if self._engine_state in ("running", "reviewing"):
            self._bridge.stop_current_and_reset(quiet=quiet)
        self._update_ctrl_button()
        self._refresh_status_badge()

    def _on_ctrl_clicked(self, _btn: Gtk.Button) -> None:
        if self._engine_state == "paused" and not self._vision_busy:
            self._bridge.resume()
        else:
            self._stop_all_actions()

    def _handle_engine_state(self, code: str, label: str) -> None:
        self._engine_state = code
        self._engine_label = label
        self._update_ctrl_button()
        self._refresh_status_badge()

    def _update_ctrl_button(self) -> None:
        ctx = self._ctrl_btn.get_style_context()
        ctx.remove_class("stop-btn")
        ctx.remove_class("resume-btn")
        if self._vision_busy or self._engine_state in ("running", "reviewing"):
            self._ctrl_btn.set_label("■ 停止")
            ctx.add_class("stop-btn")
            self._ctrl_btn.show()
        elif self._engine_state == "paused":
            self._ctrl_btn.set_label("▶ 继续")
            ctx.add_class("resume-btn")
            self._ctrl_btn.show()
        else:
            self._ctrl_btn.hide()

    def _refresh_status_badge(self) -> None:
        if self._hearing:
            target_cls, target_text = "status-hearing", "● 正在听你说…"
        elif self._vision_busy or self._engine_state == "running":
            target_cls, target_text = "status-running", "● 极速操控中…"
        elif self._tts_speaking:
            target_cls, target_text = "status-speaking", "● 语音播报中"
        elif self._engine_state == "reviewing" or self._pending_plan is not None:
            target_cls, target_text = "status-reviewing", "● 等待确认"
        elif self._engine_state == "paused":
            target_cls, target_text = "status-paused", "● 已暂停（人工接管）"
        elif self._voice.running:
            if self._gate.is_active:
                rem = int(self._gate.active_remaining_s) + 1
                target_cls, target_text = "status-active", f"● 活跃对话 ({rem}s)"
            else:
                target_cls, target_text = "status-standby", "● 守候过滤中"
        else:
            target_cls, target_text = "status-standby", "● 已静音"

        badge = (target_cls, target_text)
        if badge == self._last_badge:
            return
        self._last_badge = badge

        ctx = self._status_lbl.get_style_context()
        for cls in (
            "status-standby",
            "status-active",
            "status-running",
            "status-paused",
            "status-reviewing",
            "status-stopped",
            "status-speaking",
            "status-hearing",
        ):
            if cls != target_cls:
                ctx.remove_class(cls)
        ctx.add_class(target_cls)
        self._status_lbl.set_text(target_text)

    def _handle_engine_text(self, delta: str) -> None:
        self._remove_welcome()
        self._tts.feed(delta)
        if self._current_ai_label is None:
            self._current_ai_text = delta
            self._current_ai_label = self._append_bubble(self._current_ai_text, is_user=False)
        else:
            self._current_ai_text += delta
            self._current_ai_label.set_text(self._current_ai_text.strip())
            self._scroll_to_bottom()

    def _handle_turn_end(self) -> None:
        self._tts.flush()
        self._current_ai_label = None
        self._current_ai_text = ""

    def _append_bubble(self, text: str, is_user: bool) -> Gtk.Label:
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        lbl = Gtk.Label(label=text)
        lbl.set_line_wrap(True)
        lbl.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        lbl.set_selectable(True)
        lbl.set_max_width_chars(38)
        lbl.set_xalign(0.0)
        lbl.get_style_context().add_class("bubble-user" if is_user else "bubble-ai")
        if is_user:
            row.pack_end(lbl, False, False, 0)
        else:
            row.pack_start(lbl, False, False, 0)
        self._chat_box.pack_start(row, False, False, 0)
        row.show_all()
        self._scroll_to_bottom()
        return lbl

    def _append_instant(self, text: str) -> None:
        lbl = Gtk.Label(label=text)
        lbl.set_line_wrap(True)
        lbl.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        lbl.set_max_width_chars(40)
        lbl.set_xalign(0.0)
        lbl.get_style_context().add_class("bubble-instant")
        self._chat_box.pack_start(lbl, False, False, 0)
        lbl.show()
        self._scroll_to_bottom()

    def _append_filtered(self, text: str) -> None:
        self._remove_welcome()
        lbl = Gtk.Label(label=text)
        lbl.set_line_wrap(True)
        lbl.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        lbl.set_max_width_chars(40)
        lbl.set_xalign(0.0)
        lbl.get_style_context().add_class("bubble-filtered")
        self._chat_box.pack_start(lbl, False, False, 0)
        lbl.show()
        self._scroll_to_bottom()

    def _append_notice(self, text: str, is_error: bool) -> None:
        self._remove_welcome()
        lbl = Gtk.Label(label=text)
        lbl.set_line_wrap(True)
        lbl.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        lbl.set_xalign(0.0)
        lbl.get_style_context().add_class("bubble-error" if is_error else "bubble-notice")
        self._chat_box.pack_start(lbl, False, False, 0)
        lbl.show()
        self._scroll_to_bottom()

    def _scroll_to_bottom(self) -> None:
        def _do() -> bool:
            adj = self._scroll.get_vadjustment()
            adj.set_value(adj.get_upper() - adj.get_page_size())
            return False

        GLib.idle_add(_do)

    def wake_from_ipc(self, cmd: str) -> None:
        if self._collapsed:
            self._toggle_collapse()
        self.present()
        if cmd == "voice" and not self._voice.running:
            self._set_live_voice(True)

    def _on_destroy(self, _widget: Gtk.Widget) -> None:
        self._vision_cancel.set()
        self._cancel_timer(self._prefire_timer_id)
        self._cancel_timer(self._status_timer_id)
        self._cancel_timer(self._autostart_timer_id)
        self._prefire_timer_id = None
        self._status_timer_id = None
        self._autostart_timer_id = None
        self._voice.stop()
        self._tts.shutdown()
        self._bridge.shutdown()
        try:
            SOCK_PATH.unlink(missing_ok=True)
        except Exception:
            pass
        Gtk.main_quit()


def _try_wake_existing(cmd: str) -> bool:
    if not SOCK_PATH.exists():
        return False
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(0.6)
            s.connect(str(SOCK_PATH))
            s.sendall(cmd.encode("utf-8"))
        return True
    except OSError:
        try:
            SOCK_PATH.unlink(missing_ok=True)
        except Exception:
            pass
        return False


def _start_ipc_server(win: SkyDiveWindow) -> None:
    try:
        SOCK_PATH.unlink(missing_ok=True)
    except Exception:
        pass
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(str(SOCK_PATH))
    srv.listen(4)

    def _loop() -> None:
        while True:
            try:
                conn, _ = srv.accept()
                with conn:
                    data = conn.recv(64).decode("utf-8", errors="ignore").strip()
                _ui(win.wake_from_ipc, data or "show")
            except OSError:
                break

    threading.Thread(target=_loop, name="skydive-ipc", daemon=True).start()


def main() -> int:
    GLib.set_prgname("skydive-desktop")
    GLib.set_application_name("SkyDive")
    start_muted = "--muted" in sys.argv[1:]
    if _try_wake_existing("voice" if not start_muted else "show"):
        return 0

    provider = Gtk.CssProvider()
    provider.load_from_data(CSS.encode("utf-8"))
    screen = Gdk.Screen.get_default()
    if screen is not None:
        Gtk.StyleContext.add_provider_for_screen(screen, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    win = SkyDiveWindow(start_muted=start_muted)
    _start_ipc_server(win)

    signal.signal(signal.SIGINT, lambda *_: _ui(win.close))
    signal.signal(signal.SIGTERM, lambda *_: _ui(win.close))

    win.show_all()
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
