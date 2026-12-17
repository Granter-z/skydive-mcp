"""Minimal wake-word & acoustic-hygiene gate.

No brittle keyword/regex whitelists or blacklists:
- 1-char noise ("嗯/啊/哦") and explicit dismiss ("好了/退下") are handled locally at 0ms.
- Emergency stop/resume and wake words ("小天/SkyDive/助手") pass with allow_ignore=False.
- In "smart" mode (default), natural speech passes straight to the unified screen-aware AI
  (which sees the live screen + conversation context and natively outputs `ignore` vs actions).
- In "strict" mode, speech outside the 45s active window requires a wake word.
- In "open" mode, everything executes with allow_ignore=False.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass

ACTIVE_WINDOW_SECS = 45.0

_WAKE_PREFIX = re.compile(
    r"^(?:(?:嘿|嗨|喂|诶|哎|你好|哈喽|hey|hi)[,，\s]*)?"
    r"(?:小天|天际|skydive|sky\s*dive|deskdive|小助手|语音助手|电脑助手|助手|电脑)"
    r"[,，。！!？?\s]*",
    re.I,
)

_DISMISS_EXACT = {
    "好了", "先这样", "先这样吧", "退下", "退下吧", "没你事了", "不用了",
    "没事了", "闭嘴", "安静", "休息吧", "拜拜", "再见",
}


@dataclass(frozen=True)
class GateDecision:
    act: bool
    task: str = ""
    reason: str = ""
    dismiss: bool = False
    allow_ignore: bool = True


class IntentGate:
    """Tracks wake mode and the 45s active conversation window."""

    def __init__(self, *, mode: str = "smart", strict_wake: bool = False) -> None:
        self._mode = "strict" if strict_wake else mode
        self._active_until = 0.0
        self._recent_tasks: list[str] = []

    @property
    def mode(self) -> str:
        return self._mode

    @mode.setter
    def mode(self, value: str) -> None:
        self._mode = value if value in ("smart", "strict", "open") else "smart"

    @property
    def strict_wake(self) -> bool:
        return self._mode == "strict"

    @strict_wake.setter
    def strict_wake(self, val: bool) -> None:
        self._mode = "strict" if val else "smart"

    @property
    def is_active(self) -> bool:
        return time.monotonic() < self._active_until

    @property
    def active_remaining_s(self) -> float:
        return max(0.0, self._active_until - time.monotonic())

    def touch_active(self, task: str = "") -> None:
        self._active_until = time.monotonic() + ACTIVE_WINDOW_SECS
        if task:
            self._recent_tasks = (self._recent_tasks + [task])[-4:]

    def sleep_now(self) -> None:
        self._active_until = 0.0

    def evaluate(self, raw_text: str) -> GateDecision:
        """Minimal local hygiene & wake check; semantic filtering is handled by the vision brain."""
        text = raw_text.strip()
        clean_punct = re.sub(r"[，。！？、,.!?~\s]+", "", text).lower()

        if not clean_punct:
            return GateDecision(False, reason="空内容")
        if len(clean_punct) == 1 and clean_punct not in {"停"}:
            return GateDecision(False, reason="单字杂音")

        if clean_punct in _DISMISS_EXACT:
            self.sleep_now()
            return GateDecision(False, reason="已进入守候", dismiss=True)

        if clean_punct in {"停", "停止", "停一下", "别动", "暂停", "stop", "继续", "恢复", "resume"}:
            self.touch_active(clean_punct)
            return GateDecision(True, task=text, reason="控制指令", allow_ignore=False)

        m_wake = _WAKE_PREFIX.match(text)
        if m_wake:
            rest = text[m_wake.end():].strip()
            self.touch_active(rest)
            if not rest:
                return GateDecision(True, task="__WAKE_ONLY__", reason="唤醒", allow_ignore=False)
            return GateDecision(True, task=rest, reason="唤醒指令", allow_ignore=False)

        if self._mode == "open":
            self.touch_active(text)
            return GateDecision(True, task=text, reason="全响应直通", allow_ignore=False)

        if self._mode == "strict" and not self.is_active:
            return GateDecision(False, reason="守候态（未含唤醒词）")

        return GateDecision(True, task=text, reason="交由AI看屏判别", allow_ignore=True)
