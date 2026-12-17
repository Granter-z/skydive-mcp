"""Ultra-fast (<30ms) local X11/OS desktop controller + AT-SPI2 named-button clicker.

Handles everyday desktop voice commands instantaneously with zero cloud round-trip:
- Emergency stop / resume (<5ms)
- Compound & contextual site search: "打开B站搜索XXX", "去GitHub上面找一找" (<25ms)
- Terminal + Claude Code launch: "打开终端叫Claude Code帮忙XXX" (<100ms)
- Window switch / launch / maximize / minimize / close / desktop (<20ms)
- Chinese UTF-8 typing via xclip + Ctrl+V (<30ms, stdout/stderr detached)
- Scroll / page / tabs / volume / media / shortcuts (<15ms)
- AT-SPI2 local accessibility button click ("点「发送」" -> ~40ms)
- Speculative act-while-speaking prefire (`try_prefire_action`)
"""

from __future__ import annotations

import os
import re
import shlex
import subprocess
import time
import urllib.parse
from dataclasses import dataclass

_TRIM = re.compile(
    r"^(?:[\s,，。！!？?、]+|(?:请|麻烦|帮我|给我|快|去|把|一下))+"
    r"|(?:[\s,，。！!？?、]+|(?:吧|啊|呀|呢|哦|一下))+$"
)

# Remember the latest search query for 180s so follow-ups like "去GitHub上面找一找" work immediately!
_LAST_SEARCH: tuple[str, float] = ("", 0.0)
_GENERIC_FIND_RE = re.compile(r"^(?:找一找|找找|搜一下|搜一搜|搜索|查一下|看看|看一看|找|搜|查)+$")


def _remember_query(q: str) -> None:
    global _LAST_SEARCH
    if q.strip():
        _LAST_SEARCH = (q.strip(), time.monotonic())


def _recent_query() -> str:
    q, ts = _LAST_SEARCH
    if q and (time.monotonic() - ts) <= 180.0:
        return q
    return ""


# Common apps: spoken aliases -> (wmctrl match keywords, launch command)
APP_CATALOG: list[tuple[tuple[str, ...], tuple[str, ...], list[str]]] = [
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

WEB_SHORTCUTS: dict[str, tuple[str, str]] = {
    "b站": ("https://www.bilibili.com", "已打开 B站"),
    "哔哩哔哩": ("https://www.bilibili.com", "已打开 B站"),
    "bilibili": ("https://www.bilibili.com", "已打开 B站"),
    "知乎": ("https://www.zhihu.com", "已打开知乎"),
    "github": ("https://github.com", "已打开 GitHub"),
    "百度": ("https://www.baidu.com", "已打开百度"),
    "youtube": ("https://www.youtube.com", "已打开 YouTube"),
    "油管": ("https://www.youtube.com", "已打开 YouTube"),
    "小红书": ("https://www.xiaohongshu.com", "已打开小红书"),
    "微博": ("https://weibo.com", "已打开微博"),
    "豆瓣": ("https://www.douban.com", "已打开豆瓣"),
    "淘宝": ("https://www.taobao.com", "已打开淘宝"),
    "京东": ("https://www.jd.com", "已打开京东"),
    "谷歌": ("https://www.google.com", "已打开 Google"),
}

FOLDER_SHORTCUTS: dict[str, tuple[str, str]] = {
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

# Compound site search templates: site aliases -> (search url template with {q}, label)
SITE_SEARCH_TEMPLATES: list[tuple[tuple[str, ...], str, str]] = [
    (("b站", "哔哩哔哩", "bilibili"), "https://search.bilibili.com/all?keyword={q}", "B站"),
    (("youtube", "油管"), "https://www.youtube.com/results?search_query={q}", "YouTube"),
    (("知乎",), "https://www.zhihu.com/search?type=content&q={q}", "知乎"),
    (("github",), "https://github.com/search?q={q}", "GitHub"),
    (("小红书",), "https://www.xiaohongshu.com/search_result?keyword={q}", "小红书"),
    (("谷歌", "google"), "https://www.google.com/search?q={q}", "Google"),
    (("百度", "浏览器", "网页", "chrome"), "https://www.baidu.com/s?wd={q}", "浏览器"),
]


@dataclass(frozen=True)
class FastResult:
    kind: str  # "stop" | "resume" | "action"
    feedback: str


def _run_bg(cmd: list[str]) -> None:
    subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def _run_xdotool(*args: str, timeout: float = 2.0) -> bool:
    """Run xdotool safely without raising timeout/process errors to the caller."""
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


def _xdotool(*args: str) -> None:
    _run_bg(["xdotool", *args])


_SKIP_CLASSES = ("budgie-panel", "plank", "nemo-desktop", "showtime_desktop")


def _is_skydive_window(wclass: str, title: str) -> bool:
    wl = wclass.lower()
    return title.strip() == "SkyDive" or "skydive" in wl or "app.py.app.py" in wl


def _get_window_rect(wid: str) -> tuple[int, int, int, int] | None:
    """Return accurate X11 (x, y, width, height) using xdotool getwindowgeometry --shell."""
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


def _wmctrl_window_map() -> dict[int, tuple[str, str, str]]:
    """Return {wid_int: (wid_hex, wclass_lower, title)} from wmctrl -lx."""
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


def get_skydive_rect() -> tuple[int, int, int, int] | None:
    """Return SkyDive floating window (x, y, w, h) if visible."""
    wmap = _wmctrl_window_map()
    for wid_hex, wclass, title in wmap.values():
        if _is_skydive_window(wclass, title):
            rect = _get_window_rect(wid_hex)
            if rect and rect[2] > 50 and rect[3] > 50:
                return rect
    return None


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


def get_top_target_window() -> tuple[str, int, int, int, int] | None:
    """Return topmost non-SkyDive target window as (wid_str, x, y, w, h)."""
    try:
        active_wid = subprocess.check_output(
            ["xdotool", "getactivewindow"], text=True, stderr=subprocess.DEVNULL, timeout=0.3
        ).strip()
        if active_wid:
            wclass, title = _window_class_and_title(active_wid)
            if not _is_skydive_window(wclass, title) and not any(sc in wclass for sc in _SKIP_CLASSES):
                rect = _get_window_rect(active_wid)
                if rect and rect[2] > 50 and rect[3] > 50:
                    return (active_wid, *rect)
    except Exception:
        pass

    wmap = _wmctrl_window_map()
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
                wclass, title = _window_class_and_title(wid_s)
            if _is_skydive_window(wclass, title) or any(sc in wclass for sc in _SKIP_CLASSES):
                continue
            rect = _get_window_rect(wid_s)
            if rect and rect[2] > 50 and rect[3] > 50:
                return (wid_s, *rect)
    except Exception:
        pass
    return None


def ensure_target_window_focused() -> tuple[str, int, int, int, int] | None:
    """If SkyDive itself is focused, focus the underlying target app window first."""
    try:
        active_wid = subprocess.check_output(
            ["xdotool", "getactivewindow"], text=True, stderr=subprocess.DEVNULL, timeout=0.3
        ).strip()
        if active_wid:
            wclass, title = _window_class_and_title(active_wid)
            if not _is_skydive_window(wclass, title) and not any(sc in wclass for sc in _SKIP_CLASSES):
                rect = _get_window_rect(active_wid)
                if rect and rect[2] > 50 and rect[3] > 50:
                    return (active_wid, *rect)
    except Exception:
        pass

    top = get_top_target_window()
    if top is not None:
        wid = top[0]
        try:
            subprocess.run(["wmctrl", "-ia", wid], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=0.5)
        except Exception:
            _run_xdotool("windowactivate", wid, timeout=0.5)
        time.sleep(0.06)
    return top


def _in_rect(x: int, y: int, rect: tuple[int, int, int, int]) -> bool:
    rx, ry, rw, rh = rect
    return rx <= x < rx + rw and ry <= y < ry + rh


def ensure_pointer_in_target_window() -> None:
    """Ensure the mouse cursor rests inside the target app window (never over SkyDive/desktop)."""
    target = get_top_target_window()
    if target is None:
        return
    _, tx, ty, tw, th = target
    t_rect = (tx, ty, tw, th)
    sky = get_skydive_rect()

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
            px, py = vals["X"], vals["Y"]
            if _in_rect(px, py, t_rect) and (sky is None or not _in_rect(px, py, sky)):
                return
    except Exception:
        pass

    candidates = [
        (tx + tw // 2, ty + th // 2),
        (tx + int(tw * 0.35), ty + th // 2),
        (tx + int(tw * 0.25), ty + int(th * 0.35)),
    ]
    ax, ay = candidates[0]
    for cx, cy in candidates:
        if sky is None or not _in_rect(cx, cy, sky):
            ax, ay = cx, cy
            break
    _run_xdotool("mousemove", str(ax), str(ay))
    time.sleep(0.015)


def _list_windows() -> list[tuple[str, str, str]]:
    """Return [(win_id, wm_class, title), ...] excluding desktop chrome and SkyDive itself."""
    try:
        out = subprocess.check_output(["wmctrl", "-lx"], text=True, stderr=subprocess.DEVNULL, timeout=0.6)
    except Exception:
        return []
    wins: list[tuple[str, str, str]] = []
    for line in out.splitlines():
        parts = line.split(None, 4)
        if len(parts) < 5:
            continue
        wid, _desk, wclass, _host, title = parts
        wl = wclass.lower()
        if _is_skydive_window(wl, title) or any(sc in wl for sc in _SKIP_CLASSES):
            continue
        wins.append((wid, wl, title))
    return wins


def _activate_window_matching(keywords: tuple[str, ...]) -> str | None:
    wins = _list_windows()
    for kw in keywords:
        kl = kw.lower()
        for wid, wclass, title in wins:
            if kl == wclass or (kl in wclass and not wclass.startswith("crx_")):
                _run_bg(["wmctrl", "-ia", wid])
                return title
    for kw in keywords:
        kl = kw.lower()
        for wid, wclass, title in wins:
            if kl in title.lower():
                _run_bg(["wmctrl", "-ia", wid])
                return title
    return None


def _open_url_and_raise_browser(url: str) -> None:
    _run_bg(["xdg-open", url])
    _activate_window_matching(("google-chrome.google-chrome", "firefox"))


def _active_window_class() -> str:
    try:
        wid = subprocess.check_output(["xdotool", "getactivewindow"], text=True, stderr=subprocess.DEVNULL, timeout=0.3).strip()
        out = subprocess.check_output(["xprop", "-id", wid, "WM_CLASS"], text=True, stderr=subprocess.DEVNULL, timeout=0.3)
        return out.lower()
    except Exception:
        return ""


def type_text_fast(text: str) -> None:
    """Instant UTF-8 Chinese/English typing via xclip clipboard paste (<30ms, never hangs)."""
    ensure_target_window_focused()
    proc = subprocess.Popen(
        ["xclip", "-selection", "clipboard"],
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        proc.communicate(input=text.encode("utf-8"), timeout=1.0)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
    wclass = _active_window_class()
    is_term = any(t in wclass for t in ("terminal", "tilix", "kitty", "alacritty", "konsole", "xterm", "wezterm"))
    combo = "ctrl+shift+v" if is_term else "ctrl+v"
    time.sleep(0.03)
    _run_xdotool("key", "--clearmodifiers", combo, timeout=1.0)


def _launch_terminal_command(shell_cmd: str) -> None:
    """Open a fresh interactive tilix window with ~/.local/bin on PATH, running `shell_cmd`."""
    inner = f'export PATH="$HOME/.local/bin:$PATH"; {shell_cmd}; exec bash'
    wrapped = f"bash -lc {shlex.quote(inner)}"
    _run_bg(["tilix", "-e", wrapped])


def _try_atspi_click(target_name: str) -> str | None:
    """Try clicking a named widget in the active app via AT-SPI2 (~40ms, zero cloud call)."""
    target = target_name.strip().lower()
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
        best = None
        while queue and visited < 260:
            node = queue.pop(0)
            visited += 1
            try:
                role = node.get_role()
                name = (node.get_name() or "").strip()
                if name and role in clickable_roles:
                    low = name.lower()
                    if low == target or target in low:
                        st = node.get_state_set()
                        if st and st.contains(Atspi.StateType.SHOWING) and st.contains(Atspi.StateType.VISIBLE):
                            comp = node.get_component_iface()
                            if comp:
                                ext = comp.get_extents(Atspi.CoordType.SCREEN)
                                if ext.width > 4 and ext.height > 4:
                                    cx = int(ext.x + ext.width / 2)
                                    cy = int(ext.y + ext.height / 2)
                                    best = (name, cx, cy)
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
            name, cx, cy = best
            _run_xdotool("mousemove", str(cx), str(cy))
            time.sleep(0.02)
            _run_xdotool("click", "1")
            return name
    except Exception:
        return None
    return None


def _clean_search_query(q: str, *, strip_video: bool = False) -> str:
    """Strip conversational search suffixes (including dangling '的') cleanly."""
    cleaned = q.strip().rstrip("。！？!?.,，")
    m_lead = re.match(r"^(?:关于|有关)(.+)$", cleaned)
    if m_lead and m_lead.group(1).strip():
        cleaned = m_lead.group(1).strip()

    if strip_video:
        stripped = re.sub(r"(?:相关的?|有关的?)?的?视频$", "", cleaned).strip()
        stripped = re.sub(r"(?:相关的?|有关的?)$", "", stripped).strip()
        if stripped != cleaned and stripped.endswith("的") and len(stripped) > 1:
            stripped = stripped[:-1].strip()
    else:
        stripped = re.sub(r"(?:相关的?|有关的?)?的?(?:项目|视频|网页|信息|内容)$", "", cleaned).strip()
        stripped = re.sub(r"(?:相关的?|有关的?)$", "", stripped).strip()
        if stripped != cleaned and stripped.endswith("的") and len(stripped) > 1:
            stripped = stripped[:-1].strip()

    return stripped or cleaned


_SCROLL_NON_SCROLL_HINTS = (
    "点击", "点开", "点进", "点一下", "看", "找", "选", "推荐", "打开", "然后", "进", "搜", "买",
    "关", "输", "发", "停", "删", "改", "画", "问", "说",
)


def _match_scroll(raw_text: str) -> tuple[str, int] | None:
    """Match natural Chinese/English vertical scroll utterances with repeat multiplier."""
    clean = re.sub(r"[，。！？、,.!?~\s]+", "", raw_text.strip())
    if not clean or len(clean) > 16:
        return None
    if any(h in clean for h in _SCROLL_NON_SCROLL_HINTS):
        return None

    low = clean.lower()
    if low == "scrolldown":
        return ("down", 6)
    if low == "scrollup":
        return ("up", 6)

    has_down = bool(re.search(r"(?:往下|向下|下滑|下翻|往下拉|向下拉)", clean))
    has_up = bool(re.search(r"(?:往上|向上|上滑|上翻|往上拉|向上拉)", clean))
    if has_down == has_up:
        return None

    direction = "down" if has_down else "up"
    dir_pat = r"(?:往下|向下|下滑|下翻)" if direction == "down" else r"(?:往上|向上|上滑|上翻)"
    full_pat = (
        rf"^(?:(?:请|帮我|给我|继续|再|多|稍微|用力|快|往|向|把页面|页面)*"
        rf"{dir_pat}(?:面)?(?:滚(?:动)?|翻(?:一翻|翻|一下|页)?|滑(?:一滑|动|一下)?|拉(?:一下|一点)?)?(?:一点|一下|一翻|翻|点|儿|些|多一点)?)+$"
    )
    if not re.match(full_pat, clean):
        return None

    count = len(re.findall(dir_pat, clean))
    reps = 12 if (count >= 2 or any(m in clean for m in ("多", "大", "猛", "用力"))) else 6
    return (direction, reps)


def try_fast_action(raw_text: str) -> FastResult | None:
    """Execute unambiguous desktop actions locally in <30ms; return None for visual/complex tasks."""
    text = raw_text.strip()
    s = _TRIM.sub("", text).lower()
    if not s:
        return None

    # ---- 1. Emergency stop & resume (always 0ms) ----
    if s in {"停", "停止", "停一下", "暂停", "别动", "停下", "取消", "stop", "pause"}:
        return FastResult("stop", "已停止")
    if s in {"继续", "恢复", "接着做", "继续执行", "resume", "continue"}:
        return FastResult("resume", "继续执行")

    # ---- 2. Terminal + Claude Code direct launch (<100ms) ----
    m_cc = re.match(
        r"^(?:请|帮我)?(?:(?:打开|启动|在)?终端(?:里面|里)?(?:并|然后|，|,|\s)*)?"
        r"(?:叫|让|启动|打开|用|运行)\s*claude(?:\s*code)?"
        r"(?:(?:去|来)?(?:帮我|帮忙))?[:：\s]*(.*)$",
        text,
        re.I,
    )
    if m_cc and "claude" in text.lower():
        task_prompt = m_cc.group(1).strip().rstrip("。！？!?")
        if task_prompt and task_prompt not in {"一下", "启动", "打开"}:
            _launch_terminal_command(f"claude {shlex.quote(task_prompt)}")
            return FastResult("action", f"已在终端启动 Claude Code：{task_prompt[:18]}")
        _launch_terminal_command("claude")
        return FastResult("action", "已在终端启动 Claude Code")

    # ---- 3. Compound & Contextual Site Search ("打开B站搜索XXX" / "去GitHub上面找一找") ----
    m_site_search = re.match(
        r"^(?:请|帮我)?(?:打开|去|到|在)?\s*(b站|哔哩哔哩|bilibili|youtube|油管|知乎|github|小红书|谷歌|google|百度|浏览器|chrome|网页)"
        r"\s*(?:里|里面|上面|上)?[\s,，、]*(?:然后|再|并|请|帮我|给我)*\s*(?:搜索|搜一下|搜一搜|搜|查一下|找一下|找一找|找找|看看|找)\s*(.*)$",
        text,
        re.I,
    )
    if m_site_search:
        site_raw = m_site_search.group(1).lower()
        query = m_site_search.group(2).strip().rstrip("。！？!?")
        if not query or _GENERIC_FIND_RE.match(query):
            ctx_q = _recent_query()
            if ctx_q:
                for aliases, tpl, label in SITE_SEARCH_TEMPLATES:
                    if site_raw in aliases:
                        url = tpl.format(q=urllib.parse.quote(ctx_q))
                        _open_url_and_raise_browser(url)
                        return FastResult("action", f"已在{label}搜索：{ctx_q[:16]}")
            if site_raw in WEB_SHORTCUTS:
                url, msg = WEB_SHORTCUTS[site_raw]
                _open_url_and_raise_browser(url)
                return FastResult("action", msg)
        else:
            query_clean = _clean_search_query(query)
            if query_clean:
                _remember_query(query_clean)
                for aliases, tpl, label in SITE_SEARCH_TEMPLATES:
                    if site_raw in aliases:
                        url = tpl.format(q=urllib.parse.quote(query_clean))
                        _open_url_and_raise_browser(url)
                        return FastResult("action", f"已在{label}搜索：{query_clean[:16]}")

    # Multi-step phrases ("点击X然后输入Y") -> let fast vision handle
    if any(w in text for w in ("然后", "并且", "之后再", "顺便")):
        return None

    # ---- 4. Instant Chinese/English typing ("输入 XXX" / "打字 XXX") ----
    m_type = re.match(r"^(?:请|帮我)?(?:输入|打字|打上|写上)[:：\s]*[\"“]?(.+?)[\"”]?$", text)
    if m_type and len(m_type.group(1).strip()) > 0:
        content = m_type.group(1).strip()
        type_text_fast(content)
        return FastResult("action", f"已输入：{content[:16]}")

    # ---- 5. Generic Web Search ("搜索 XXX" / "搜一下 XXX" / "找一下...视频") ----
    m_search = re.match(
        r"^(?:请|帮我)?(?:百度一下|百度搜索|谷歌搜索|谷歌一下|搜一下|搜一搜|搜索|查一下|找一下|找一找|找找)[:：\s]*(.+)$",
        text,
    )
    if m_search:
        raw_cmd = text
        q = m_search.group(1).strip().rstrip("。！？!?")
        is_explicit_find = any(w in raw_cmd for w in ("找一下", "找一找", "找找"))
        if is_explicit_find and "视频" not in q:
            pass
        elif q and not any(w in q for w in ("当前页面", "这个页面", "屏幕上", "这个窗口")):
            if "视频" in q and not any(w in raw_cmd for w in ("百度", "谷歌")):
                vq = _clean_search_query(q, strip_video=True)
                if vq:
                    _remember_query(vq)
                    url = "https://search.bilibili.com/all?keyword=" + urllib.parse.quote(vq)
                    _open_url_and_raise_browser(url)
                    return FastResult("action", f"已在B站搜索：{vq[:16]}")
            q_clean = _clean_search_query(q)
            if q_clean:
                _remember_query(q_clean)
                url = "https://www.baidu.com/s?wd=" + urllib.parse.quote(q_clean)
                if text.startswith(("谷歌", "帮我谷歌")):
                    url = "https://www.google.com/search?q=" + urllib.parse.quote(q_clean)
                _open_url_and_raise_browser(url)
                return FastResult("action", f"已搜索：{q_clean[:16]}")

    # ---- 6. Instant App / Folder / Website Open & Window Switch ----
    m_open = re.match(r"^(?:请|帮我)?(?:打开|启动|进入|前往|访问|切到|切换到|转到|回到|返回到)[:：\s]*(.+)$", text)
    if m_open:
        target = _TRIM.sub("", m_open.group(1)).lower()
        target = re.sub(r"^(?:我的|一下|这个|那个)+", "", target).strip()
        if target in FOLDER_SHORTCUTS:
            raw_dir, msg = FOLDER_SHORTCUTS[target]
            if target in ("主目录", "家目录", "home"):
                for wid, wclass, title in _list_windows():
                    if "nemo" in wclass and title.strip() in ("主目录", os.path.basename(os.path.expanduser("~"))):
                        _run_bg(["wmctrl", "-ia", wid])
                        return FastResult("action", msg)
            _run_bg(["nemo", os.path.expanduser(raw_dir)])
            _activate_window_matching(("nemo.nemo", "主目录"))
            return FastResult("action", msg)
        for site_key, (url, msg) in WEB_SHORTCUTS.items():
            if target == site_key:
                _open_url_and_raise_browser(url)
                return FastResult("action", msg)
        for aliases, wm_keys, launch_cmd in APP_CATALOG:
            if target in aliases:
                hit = _activate_window_matching(wm_keys)
                if hit:
                    return FastResult("action", f"已切到 {aliases[0]}")
                _run_bg(launch_cmd)
                return FastResult("action", f"已打开 {aliases[0]}")
        if 2 <= len(target) <= 12 and not any(w in target for w in ("这个", "那个", "上面", "下面", "左边", "右边", "第")):
            hit = _activate_window_matching((target,))
            if hit:
                return FastResult("action", f"已切到 {target}")

    # ---- 7. Window Management (<15ms) ----
    if s in {"最大化", "全屏窗口", "窗口最大化"}:
        top = ensure_target_window_focused()
        if top:
            _run_bg(["wmctrl", "-ir", top[0], "-b", "add,maximized_vert,maximized_horz"])
        return FastResult("action", "已最大化")
    if s in {"还原窗口", "取消最大化", "退出最大化"}:
        top = ensure_target_window_focused()
        if top:
            _run_bg(["wmctrl", "-ir", top[0], "-b", "remove,maximized_vert,maximized_horz"])
        return FastResult("action", "已还原窗口")
    if s in {"最小化", "最小化窗口", "最小化当前窗口"}:
        top = get_top_target_window()
        if top:
            _run_xdotool("windowminimize", top[0])
        return FastResult("action", "已最小化")
    if s in {"关闭窗口", "关掉窗口", "关闭当前窗口", "关掉这个窗口"}:
        ensure_target_window_focused()
        _run_xdotool("key", "--clearmodifiers", "alt+F4")
        return FastResult("action", "已关闭窗口")
    if s in {"回到桌面", "显示桌面", "返回桌面"}:
        _run_xdotool("key", "--clearmodifiers", "super+d")
        return FastResult("action", "已显示桌面")
    if s in {"左分屏", "靠左分屏", "移到左边"}:
        ensure_target_window_focused()
        _run_xdotool("key", "--clearmodifiers", "super+Left")
        return FastResult("action", "已左分屏")
    if s in {"右分屏", "靠右分屏", "移到右边"}:
        ensure_target_window_focused()
        _run_xdotool("key", "--clearmodifiers", "super+Right")
        return FastResult("action", "已右分屏")

    # ---- 8. Volume & Media (<15ms) ----
    if s in {"音量调大", "声音大一点", "大声一点", "音量加大", "调大音量"}:
        _run_bg(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "10%+"])
        return FastResult("action", "已调大音量")
    if s in {"音量调小", "声音小一点", "小声一点", "音量减小", "调小音量"}:
        _run_bg(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "10%-"])
        return FastResult("action", "已调小音量")
    if s in {"静音", "关闭声音", "取消静音", "打开声音"}:
        _run_bg(["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "toggle"])
        return FastResult("action", "已切换静音")
    if s in {"下一首", "切歌"}:
        _run_xdotool("key", "XF86AudioNext")
        return FastResult("action", "已切下一首")
    if s in {"上一首"}:
        _run_xdotool("key", "XF86AudioPrev")
        return FastResult("action", "已切上一首")
    if s in {"暂停播放", "继续播放", "播放暂停"}:
        _run_xdotool("key", "XF86AudioPlay")
        return FastResult("action", "已切换播放状态")

    # ---- 9. Scroll & Page (<15ms) ----
    scroll_match = _match_scroll(text)
    if scroll_match is not None:
        direction, reps = scroll_match
        ensure_pointer_in_target_window()
        btn = "5" if direction == "down" else "4"
        _run_xdotool("click", "--repeat", str(reps), "--delay", "18", btn)
        return FastResult("action", "已向下滚动" if direction == "down" else "已向上滚动")
    if s in {"滚到底", "到底部", "拉到底"}:
        ensure_target_window_focused()
        _run_xdotool("key", "--clearmodifiers", "End")
        return FastResult("action", "已滚到底部")
    if s in {"回到顶部", "回顶部", "到顶部", "拉到顶"}:
        ensure_target_window_focused()
        _run_xdotool("key", "--clearmodifiers", "Home")
        return FastResult("action", "已回到顶部")
    if s in {"下一页", "翻页", "向下翻页", "page down"}:
        ensure_target_window_focused()
        _run_xdotool("key", "--clearmodifiers", "Page_Down")
        return FastResult("action", "已向下翻页")
    if s in {"上一页", "向上翻页", "page up"}:
        ensure_target_window_focused()
        _run_xdotool("key", "--clearmodifiers", "Page_Up")
        return FastResult("action", "已向上翻页")

    # ---- 10. Instant Keyboard Shortcuts (<15ms) ----
    key_map: dict[str, tuple[str, str]] = {
        "回车": ("Return", "已按回车"),
        "确认": ("Return", "已按回车"),
        "换行": ("Return", "已按回车"),
        "返回": ("alt+Left", "已返回"),
        "后退": ("alt+Left", "已后退"),
        "前进": ("alt+Right", "已前进"),
        "刷新": ("ctrl+r", "已刷新"),
        "刷新页面": ("ctrl+r", "已刷新"),
        "复制": ("ctrl+c", "已复制"),
        "粘贴": ("ctrl+v", "已粘贴"),
        "剪切": ("ctrl+x", "已剪切"),
        "全选": ("ctrl+a", "已全选"),
        "撤销": ("ctrl+z", "已撤销"),
        "撤回": ("ctrl+z", "已撤销"),
        "重做": ("ctrl+shift+z", "已重做"),
        "保存": ("ctrl+s", "已保存"),
        "关闭标签页": ("ctrl+w", "已关闭标签页"),
        "关掉标签页": ("ctrl+w", "已关闭标签页"),
        "关闭当前标签页": ("ctrl+w", "已关闭标签页"),
        "新建标签页": ("ctrl+t", "已新建标签页"),
        "下一个标签页": ("ctrl+Tab", "已切换下一个标签页"),
        "上一个标签页": ("ctrl+shift+Tab", "已切换上一个标签页"),
        "切换窗口": ("alt+Tab", "已切换窗口"),
        "换个窗口": ("alt+Tab", "已切换窗口"),
        "放大": ("ctrl+plus", "已放大"),
        "缩小": ("ctrl+minus", "已缩小"),
        "恢复缩放": ("ctrl+0", "已恢复默认缩放"),
        "查找": ("ctrl+f", "已打开查找"),
        "全屏": ("F11", "已切换全屏"),
    }
    hit = key_map.get(s)
    if hit:
        combo, msg = hit
        ensure_target_window_focused()
        _run_xdotool("key", "--clearmodifiers", combo)
        return FastResult("action", msg)

    # ---- 11. AT-SPI2 Local Named-Button Click (~40ms, zero cloud latency!) ----
    m_click = re.match(r"^(?:请|帮我)?(?:点一下|点击|点|按一下|按下)\s*[\"「『]?([^\"」』]{1,10})[\"」』]?(?:按钮|菜单|标签)?$", text)
    if m_click:
        label = m_click.group(1).strip()
        if not any(pos in label for pos in ("左", "右", "上", "下", "蓝", "红", "绿", "黑", "白", "那", "这", "第", "里", "搜索框")):
            clicked = _try_atspi_click(label)
            if clicked:
                return FastResult("action", f"已点击「{clicked}」")

    return None


def try_prefire_action(partial_text: str) -> FastResult | None:
    """Conservative speculative action safe to fire *while the user is still speaking*.

    Only fires complete, unambiguous zero-risk commands (stop, scroll, page, tab,
    exact app/site open). Never fires unfinished '搜索...' or '输入...' phrases.
    """
    text = partial_text.strip()
    s = _TRIM.sub("", text).lower()
    if not s:
        return None

    safe_exact = {
        "停", "停止", "停一下", "暂停", "别动", "停下", "stop", "pause",
        "继续", "恢复", "resume",
        "往下滚", "向下滚", "向下滚动", "往下滑", "下滑", "往下翻", "再往下",
        "往上滚", "向上滚", "向上滚动", "往上滑", "上滑", "往上翻", "再往上",
        "滚到底", "回到顶部", "下一页", "上一页", "翻页",
        "返回", "后退", "前进", "刷新", "刷新页面",
        "关闭标签页", "关掉标签页", "新建标签页", "下一个标签页", "上一个标签页",
        "切换窗口", "放大", "缩小", "最大化", "最小化", "回到桌面",
        "音量调大", "音量调小", "静音", "下一首", "上一首",
    }
    if s in safe_exact:
        return try_fast_action(text)

    if not text.endswith(("，", ",")) and len(s) <= 8 and _match_scroll(text) is not None:
        return try_fast_action(text)

    m_open = re.match(r"^(?:请|帮我)?(?:打开|启动|进入|前往|访问|切到|切换到|转到|回到|返回到)[:：\s]*([^\s，,。.！!？?]+)$", text)
    if m_open:
        target = _TRIM.sub("", m_open.group(1)).lower()
        target = re.sub(r"^(?:我的|一下|这个|那个)+", "", target).strip()
        if target in FOLDER_SHORTCUTS or target in WEB_SHORTCUTS:
            return try_fast_action(text)
        for aliases, _, _ in APP_CATALOG:
            if target in aliases:
                return try_fast_action(text)

    return None
