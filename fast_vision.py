"""Cross-platform streaming line-by-line visual desktop executor with 0-1000 normalized coordinates.

Supports one-command-per-line SSE streaming:
- click X Y / double X Y / right X Y   (0..1000 normalized -> active monitor desktop pixels)
- drag X1 Y1 X2 Y2                     (smooth interpolated mouse drag)
- key COMBO
- type TEXT
- scroll down|up|left|right N [X Y]
- url https://...
- wait MS
- confirm REASON
- delegate
- say TEXT

Supports configurable OpenAI-compatible Vision endpoints via environment variables:
- SKYDIVE_API_URL (default: http://127.0.0.1:3425/v1/chat/completions)
- SKYDIVE_API_KEY (optional Bearer token)
- SKYDIVE_VISION_MODEL (optional default model override; auto-discovers from /v1/models on HTTP 404)
"""

from __future__ import annotations

import base64
import json
import os
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable

from backends import get_backend

MAGPIE_CHAT_URL = os.environ.get("SKYDIVE_API_URL", "http://127.0.0.1:3425/v1/chat/completions")

VISION_MODELS: dict[str, str] = {
    "fast": "google/models/gemini-4-hydrogen",
    "carbon": "google/models/gemini-4-carbon",
    "mimo": "auto/mimo-v2.6-pro",
    "neon": "google/models/gemini-4-neon",
}

_DISCOVERED_MODEL_CACHE: dict[str, list[str]] = {}

_VISION_MODEL_PREFERENCE = (
    "gemini-4-hydrogen",
    "gemini",
    "grok-4.7-build-fast",
    "grok-4",
    "gpt-4o-mini",
    "gpt-4o",
    "gpt-5",
    "claude-sonnet",
    "claude-fable",
    "claude-opus",
    "qwen",
    "vl",
    "vision",
    "fast",
    "flash",
)

_DANGEROUS_HINTS = ("删除", "清空", "格式化", "付款", "支付", "转账", "确认购买", "注销", "卸载")
_XML_BLOCK_RE = re.compile(r"<(?:tool_call|thought|function|parameter)[^>]*>.*?</(?:tool_call|thought|function|parameter)>|<[^>]+>", re.S)

_KEY_ALIASES: dict[str, str] = {
    "enter": "Return",
    "return": "Return",
    "esc": "Escape",
    "escape": "Escape",
    "backspace": "BackSpace",
    "bksp": "BackSpace",
    "del": "Delete",
    "delete": "Delete",
    "tab": "Tab",
    "space": "space",
    "ctrl": "ctrl",
    "control": "ctrl",
    "alt": "alt",
    "option": "alt",
    "shift": "shift",
    "super": "super",
    "meta": "super",
    "cmd": "super",
    "win": "super",
    "up": "Up",
    "down": "Down",
    "left": "Left",
    "right": "Right",
    "pageup": "Page_Up",
    "page_up": "Page_Up",
    "pagedown": "Page_Down",
    "page_down": "Page_Down",
    "home": "Home",
    "end": "End",
    "=": "equal",
    "-": "minus",
    "+": "plus",
}


@dataclass
class VisionPlan:
    say: str
    actions: list[dict[str, Any]]
    confirm: bool = False
    delegate_deskdive: bool = False
    capture_geo: tuple[int, int, int, int] = (0, 0, 1920, 1080)
    image_size: tuple[int, int] = (1000, 1000)


def _clean_say(text: str) -> str:
    s = _XML_BLOCK_RE.sub("", text)
    s = s.replace("```", "").strip().strip('"\'“”')
    return s


def _normalize_key_combo(act_or_raw: dict[str, Any] | str) -> str:
    if isinstance(act_or_raw, str):
        raw: Any = act_or_raw
    else:
        raw = act_or_raw.get("combo") or act_or_raw.get("key") or act_or_raw.get("keys")
    if isinstance(raw, list):
        parts = [str(x).strip() for x in raw if str(x).strip()]
    elif isinstance(raw, str):
        s_raw = raw.strip()
        if s_raw.endswith("++"):
            s_raw = s_raw[:-1] + "plus"
        elif s_raw == "+":
            s_raw = "plus"
        parts = [p.strip() for p in s_raw.split("+") if p.strip()]
    else:
        return ""
    normed = [_KEY_ALIASES.get(p.lower(), p) for p in parts]
    return "+".join(normed)


def _discover_vision_models(api_url: str, headers: dict[str, str]) -> list[str]:
    """Query OpenAI-compatible GET /v1/models and return ranked vision-capable model candidates."""
    cached = _DISCOVERED_MODEL_CACHE.get(api_url)
    if cached:
        return list(cached)

    if "/chat/completions" in api_url:
        models_url = api_url.replace("/chat/completions", "/models")
    else:
        models_url = api_url.rstrip("/") + "/models"

    req_headers = {k: v for k, v in headers.items() if k.lower() != "content-type"}
    try:
        req = urllib.request.Request(models_url, headers=req_headers)
        with urllib.request.urlopen(req, timeout=4) as resp:
            data = json.loads(resp.read().decode("utf-8", "ignore"))
        items = data.get("data") if isinstance(data, dict) else None
        if not isinstance(items, list):
            return []
        ids = [str(m.get("id", "")).strip() for m in items if isinstance(m, dict) and m.get("id")]
        direct_ids = [i for i in ids if not i.startswith("group/")]
        pool = direct_ids or ids
        ranked: list[str] = []
        for kw in _VISION_MODEL_PREFERENCE:
            for mid in pool:
                if kw in mid.lower() and mid not in ranked:
                    ranked.append(mid)
        for mid in pool:
            if mid not in ranked:
                ranked.append(mid)
        if ranked:
            _DISCOVERED_MODEL_CACHE[api_url] = ranked
        return ranked
    except Exception:
        return []


def _discover_vision_model(api_url: str, headers: dict[str, str]) -> str | None:
    models = _discover_vision_models(api_url, headers)
    return models[0] if models else None


def capture_active_monitor_jpeg(max_width: int = 1280, quality: int = 72) -> tuple[bytes, tuple[int, int, int, int], tuple[int, int]]:
    return get_backend().capture_monitor_jpeg(monitor=None, max_width=max_width, quality=quality)


def _parse_command_line(line: str) -> tuple[str, dict[str, Any]] | None:
    s = _XML_BLOCK_RE.sub("", line).strip()
    if not s or s.startswith("```") or s.startswith("#"):
        return None
    s = re.sub(r"^\d+[.)]\s*", "", s).strip()
    if not s:
        return None

    parts = s.split(None, 1)
    verb = parts[0].lower().rstrip(":")
    rest = parts[1].strip() if len(parts) > 1 else ""

    if verb in ("click", "double", "double_click", "right", "right_click"):
        nums = re.findall(r"-?\d+(?:\.\d+)?", rest)
        if len(nums) >= 2:
            op = "click" if verb == "click" else ("double_click" if "double" in verb else "right_click")
            return ("action", {"op": op, "x": int(round(float(nums[0]))), "y": int(round(float(nums[1])))})
        return None

    if verb == "drag":
        nums = re.findall(r"-?\d+(?:\.\d+)?", rest)
        if len(nums) >= 4:
            return (
                "action",
                {
                    "op": "drag",
                    "x1": int(round(float(nums[0]))),
                    "y1": int(round(float(nums[1]))),
                    "x2": int(round(float(nums[2]))),
                    "y2": int(round(float(nums[3]))),
                },
            )
        return None

    if verb in ("key", "hotkey", "press") and rest:
        return ("action", {"op": "key", "combo": rest})

    if verb == "type" and rest:
        txt = rest
        if len(txt) >= 2 and txt[0] == txt[-1] and txt[0] in ('"', "'", "“"):
            txt = txt[1:-1]
        return ("action", {"op": "type", "text": txt})

    if verb == "scroll":
        tokens = rest.lower().split()
        direction_hint = tokens[0] if (tokens and tokens[0] in ("down", "up", "left", "right")) else ""
        rest_nums = " ".join(tokens[1:]) if direction_hint else rest
        nums = re.findall(r"-?\d+", rest_nums)
        if nums:
            n0 = int(nums[0])
            if direction_hint:
                act: dict[str, Any] = {"op": "scroll", "direction": direction_hint, "steps": max(1, abs(n0))}
            else:
                act = {"op": "scroll", "direction": "down" if n0 >= 0 else "up", "steps": max(1, abs(n0))}
            if len(nums) >= 3:
                act["x"] = int(nums[1])
                act["y"] = int(nums[2])
            return ("action", act)
        return None

    if verb == "url" and rest:
        m_url = re.search(r"https?://\S+", rest)
        if m_url:
            return ("action", {"op": "url", "url": m_url.group(0).rstrip(".,;\"')")})
        return None

    if verb == "wait":
        nums = re.findall(r"\d+", rest)
        ms = int(nums[0]) if nums else 300
        return ("action", {"op": "wait", "ms": ms})

    if verb == "ignore" or s.lower().rstrip(".") == "ignore":
        return ("ignore", {})

    if verb == "confirm":
        return ("confirm", {"reason": _clean_say(rest) or "高危操作"})

    if verb == "delegate":
        return ("delegate", {})

    if verb == "say" and rest:
        return ("say", {"text": _clean_say(rest)})

    return None


def _execute_one(
    act: dict[str, Any],
    geo: tuple[int, int, int, int],
    img_size: tuple[int, int],
) -> bool:
    backend = get_backend()
    gx, gy, gw, gh = geo
    iw, ih = img_size

    def map_pair(x_val: Any, y_val: Any) -> tuple[int, int]:
        x = max(0, min(iw, int(x_val)))
        y = max(0, min(ih, int(y_val)))
        sx = int(round(gx + x * (gw / float(iw))))
        sy = int(round(gy + y * (gh / float(ih))))
        return sx, sy

    op = str(act.get("op", "")).lower().strip()
    if op == "click":
        sx, sy = map_pair(act.get("x", iw // 2), act.get("y", ih // 2))
        backend.click(sx, sy, "left")
        time.sleep(0.14)
        return True
    if op == "double_click":
        sx, sy = map_pair(act.get("x", iw // 2), act.get("y", ih // 2))
        backend.click(sx, sy, "double")
        time.sleep(0.14)
        return True
    if op == "right_click":
        sx, sy = map_pair(act.get("x", iw // 2), act.get("y", ih // 2))
        backend.click(sx, sy, "right")
        time.sleep(0.12)
        return True
    if op == "drag":
        sx1, sy1 = map_pair(act.get("x1", iw // 2), act.get("y1", ih // 2))
        sx2, sy2 = map_pair(act.get("x2", iw // 2), act.get("y2", ih // 2))
        backend.drag(sx1, sy1, sx2, sy2, button="left", duration_ms=320, steps=24)
        time.sleep(0.12)
        return True
    if op == "type":
        txt = str(act.get("text", ""))
        if txt:
            backend.type_text(txt, mode="auto")
            time.sleep(0.05)
            return True
    elif op == "key":
        combo = _normalize_key_combo(act)
        if combo:
            backend.ensure_target_window_focused()
            backend.send_key(combo)
            time.sleep(0.05)
            return True
    elif op == "scroll":
        direction = str(act.get("direction", "down"))
        reps = max(1, min(15, int(act.get("steps", abs(int(act.get("dy", 5)))))))
        if "x" in act and "y" in act:
            sx, sy = map_pair(act["x"], act["y"])
            backend.scroll(direction, steps=reps, x=sx, y=sy)
        else:
            backend.scroll(direction, steps=reps)
        time.sleep(0.05)
        return True
    elif op == "url":
        url = str(act.get("url", "")).strip()
        if url.startswith(("http://", "https://")):
            backend.open_url(url)
            time.sleep(0.08)
            return True
    elif op == "wait":
        ms = max(50, min(3000, int(act.get("ms", 200))))
        time.sleep(ms / 1000.0)
    return False


def execute_actions(plan: VisionPlan, cancel_check: Callable[[], bool]) -> int:
    done = 0
    for act in plan.actions:
        if cancel_check():
            break
        if _execute_one(act, plan.capture_geo, plan.image_size):
            done += 1
    return done


def stream_and_execute_visual(
    task: str,
    jpg_bytes: bytes,
    geo: tuple[int, int, int, int],
    *,
    profile: str = "fast",
    history: list[tuple[str, str]] | None = None,
    allow_ignore: bool = True,
    in_active_window: bool = False,
    cancel_check: Callable[[], bool] = lambda: False,
    on_action: Callable[[dict[str, Any]], None] | None = None,
    on_say: Callable[[str], None] | None = None,
    on_confirm: Callable[[VisionPlan], None] | None = None,
    on_delegate: Callable[[], None] | None = None,
    on_ignore: Callable[[], None] | None = None,
) -> tuple[str, int, str]:
    """Stream commands line-by-line from an OpenAI-compatible Vision API (with /v1/models auto-discovery)."""
    api_url = os.environ.get("SKYDIVE_API_URL", MAGPIE_CHAT_URL)
    api_key = os.environ.get("SKYDIVE_API_KEY", "").strip()
    model_override = os.environ.get("SKYDIVE_VISION_MODEL", "").strip()

    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    cached_models = _DISCOVERED_MODEL_CACHE.get(api_url) or []
    model = model_override or (cached_models[0] if cached_models else VISION_MODELS.get(profile, VISION_MODELS["fast"]))
    b64 = base64.b64encode(jpg_bytes).decode("ascii")

    if not allow_ignore:
        filter_block = ""
    elif in_active_window:
        filter_block = (
            "【对话状态：活跃连续对话中】：\n"
            "用户刚和你完成上一轮交互。只有当语音明显是在喊别人名字或跟旁边人聊与当前电脑/屏幕完全无关的生活闲聊时，才只输出一行 `ignore`；"
            "任何可能针对当前屏幕、应用、视频、网页的操作、推荐或提问，一律立刻执行，绝不误判为 `ignore`！\n\n"
        )
    else:
        filter_block = (
            "【首要判断 — 智能过滤旁白】：\n"
            "结合【当前屏幕画面】和【最近对话上下文】，判断刚听到的语音是不是对电脑助手说的：\n"
            "- 如果是跟旁边人聊天、接电话、背景音、无意义口头禅（与当前屏幕操作和助手任务无关），**只输出一行 `ignore`**。\n"
            "- 如果是给电脑助手的任务、屏幕提问、追问或对助手刚才操作的反馈，立刻逐行输出指令。\n\n"
        )

    sys_prompt = (
        f"你是极速桌面操控引擎 SkyDive（当前系统：{get_backend().platform_name}）。"
        "截图坐标系为归一化 0~1000（x: 0左到1000右, y: 0上到1000下）。\n"
        "忽略右下角 SkyDive 自身悬浮窗。严禁输出 JSON、XML、代码块或多余解释。\n"
        + filter_block
        + "每行只输出一条极简指令：\n"
        "click X Y\n"
        "double X Y\n"
        "right X Y\n"
        "drag X1 Y1 X2 Y2          (平滑拖拽：画图、滑块、框选、拖放)\n"
        "key COMBO                 (如 ctrl+a, ctrl+=, ctrl+-, Return, Escape, alt+Left)\n"
        "type 文本                 (直接写文本，不加引号)\n"
        "scroll down|up|left|right N [X Y]\n"
        "url https://...           (需要打开网址或站内搜索时优先用 url)\n"
        "wait MS\n"
        "say 简短中文回复           (放最后一行，<=20字)\n"
        "规则：\n"
        "1. 若只需回答屏幕内容，只输出一行 say 回复。\n"
        "2. 点击输入框后若里面可能已有旧内容，先写 key ctrl+a 再写 type 新文本，最后 key Return。\n"
        "3. 若涉及删除/付款/转账/发送重要消息等不可逆高危操作，第一行必须写 confirm 原因。\n"
        "4. 若任务需要超过4步循环探索，只输出 delegate。"
    )

    user_prompt = f"刚听到语音：{task}" if allow_ignore else f"当前指令：{task}"
    if history:
        ctx_lines = [f"用户：{u} -> 助手：{a}" for u, a in history[-4:]]
        user_prompt = "最近对话上下文：\n" + "\n".join(ctx_lines) + "\n\n" + user_prompt

    def _build_payload(model_name: str) -> bytes:
        p: dict[str, Any] = {
            "model": model_name,
            "stream": True,
            "messages": [
                {"role": "system", "content": sys_prompt},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": user_prompt},
                        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                    ],
                },
            ],
            "max_tokens": 1536,
            "temperature": 0,
        }
        if "gemini" in model_name.lower() and not model_override:
            p["reasoning_effort"] = "none"
        return json.dumps(p).encode("utf-8")

    dangerous_task = any(h in task for h in _DANGEROUS_HINTS)
    confirm_mode = dangerous_task
    confirm_reason = ""
    buffered_actions: list[dict[str, Any]] = []
    say_parts: list[str] = []
    raw_fallback: list[str] = []
    acted = 0
    delegated = False
    ignored = False

    def handle_line(raw_line: str) -> bool:
        nonlocal confirm_mode, confirm_reason, acted, delegated, ignored
        parsed = _parse_command_line(raw_line)
        if parsed is None:
            cleaned = _clean_say(raw_line)
            if cleaned and not cleaned.startswith("{"):
                raw_fallback.append(cleaned)
            return True

        kind, data = parsed
        if kind == "ignore":
            if allow_ignore and acted == 0 and not say_parts and not buffered_actions:
                ignored = True
                if on_ignore:
                    on_ignore()
                return False
            return True

        if kind == "delegate":
            delegated = True
            if on_delegate:
                on_delegate()
            return False

        if kind == "confirm":
            confirm_mode = True
            confirm_reason = data.get("reason", "")
            return True

        if kind == "say":
            txt = data.get("text", "")
            if txt:
                say_parts.append(txt)
                if not confirm_mode and on_say:
                    on_say(txt)
            return True

        if kind == "action":
            if confirm_mode:
                buffered_actions.append(data)
            else:
                if on_action:
                    on_action(data)
                if _execute_one(data, geo, (1000, 1000)):
                    acted += 1
        return True

    last_err: Exception | None = None
    tried_models: set[str] = set()
    discovered_queue: list[str] = list(cached_models[1:]) if (cached_models and not model_override) else []

    for attempt in range(4):
        buf = ""
        last_err = None
        tried_models.add(model)
        req = urllib.request.Request(api_url, data=_build_payload(model), headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=16) as resp:
                for raw in resp:
                    if cancel_check():
                        break
                    s = raw.decode("utf-8", "ignore").strip()
                    if not s.startswith("data:") or s == "data: [DONE]":
                        continue
                    try:
                        chunk = json.loads(s[5:].strip())
                    except json.JSONDecodeError:
                        continue
                    delta = ((chunk.get("choices") or [{}])[0].get("delta") or {}).get("content") or ""
                    if not delta:
                        continue
                    buf += delta
                    while "\n" in buf:
                        ln, buf = buf.split("\n", 1)
                        if not handle_line(ln):
                            break
                    if delegated or ignored or cancel_check():
                        break

            if buf.strip() and not delegated and not ignored and not cancel_check():
                handle_line(buf)
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError) as exc:
            last_err = exc
            if not model_override:
                if not discovered_queue:
                    discovered_queue = [m for m in _discover_vision_models(api_url, headers) if m not in tried_models]
                next_model = next((m for m in discovered_queue if m not in tried_models), None)
                if next_model:
                    model = next_model
                    continue

        if cancel_check() or delegated or ignored or acted > 0 or say_parts or buffered_actions:
            break
        if attempt == 0 and (last_err is not None or not raw_fallback):
            time.sleep(0.15)
            continue
        break

    if last_err is not None and acted == 0 and not say_parts and not buffered_actions and not ignored and not delegated:
        raise RuntimeError(f"模型服务连接超时或不可用 ({api_url}, model={model}): {last_err}")

    if ignored:
        return ("", 0, "ignored")

    if delegated:
        return ("", 0, "deferred")

    final_say = " ".join(say_parts).strip()
    if not final_say and raw_fallback and acted == 0 and not buffered_actions:
        final_say = raw_fallback[-1][:80]
        if not confirm_mode and on_say:
            on_say(final_say)

    if confirm_mode and buffered_actions:
        plan = VisionPlan(
            say=final_say or confirm_reason or "高危操作确认",
            actions=buffered_actions,
            confirm=True,
            capture_geo=geo,
            image_size=(1000, 1000),
        )
        if on_confirm:
            on_confirm(plan)
        return (plan.say, 0, "deferred")

    if acted == 0 and not final_say:
        return ("未生成可执行动作，请再说一次", 0, "ok")

    return (final_say or (f"已执行 {acted} 步操作" if acted else "已完成"), acted, "ok")
