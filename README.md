# SkyDive MCP v3.1 (Turbo)

**Zero-API-Key, OpenAI-SDK-speed cross-platform (Windows / Linux X11 / macOS) desktop "Eyes & Hands" MCP server for ANY AI Agent.**

Give **any Agent** (Claude Code, Codex, Antigravity, Cursor, Gemini CLI, Pi, OpenCode, Windsurf, WorkBuddy, Magpie) instant, OS-native desktop perception and **batched sub-second execution** over standard **MCP stdio (JSON-RPC 2.0)** — powered directly by **the Agent's own default model**, with **zero extra API key, zero model config, and zero cloud round-trips**.

## Clean Two-Layer Architecture

1. **MCP Server (`mcp_server.py` + `backends/` + `fast_actions.py`) — Zero API Key**:
   - Pure local **"Eyes & Hands"** for whatever AI Agent calls it — **no API key, no model config, zero external HTTP calls**.
   - **Atomic `desktop_batch`**: Executes entire multi-step pipelines (`launch -> wait -> resize -> drag -> click -> type -> scroll -> screenshot`) in **ONE single MCP call** at native OS speed, cutting 5–10 LLM round-trips down to 1!
   - **Set-of-Mark (`desktop_screenshot(annotate=true)`)**: Overlays crisp numbered `[e1..eN]` bounding boxes directly onto screenshots and returns the exact ref map in 1 turn — zero blind pixel guessing.
   - **Smart Visual Waits (`screen_change` / `screen_stable`)**: 10Hz pixel-diff polling returns the instant a page renders or settles instead of blind multi-second sleeps.
   - **Sub-25ms Native Hot Paths**: Thread-local persistent `mss`, O(1) Win32 HWND focus check (`0ms` when already focused), single-syscall batched `KEYEVENTF_UNICODE` typing (`<3ms`), and lazy UIA pattern lookup.
2. **Standalone Companion Desktop App (BYOK — `app.py` / `fast_vision.py`)**:
   - Only when building/running standalone desktop chat/voice software outside an MCP host do you configure `SKYDIVE_API_URL`, `SKYDIVE_API_KEY`, and `SKYDIVE_VISION_MODEL`.

## All 13 MCP Tools (Zero API Key)

| Tool | Description |
| :--- | :--- |
| `desktop_batch` | **Fastest tool**: Execute 1–40 ordered actions (`click`, `drag`, `type`, `key`, `scroll`, `click_element`, `window`, `wait`, `clipboard`, `command`) in ONE call with `window_id` auto-binding + optional `screenshot_after` / Set-of-Mark `annotate`. |
| `desktop_screenshot` | Capture monitor or `window_id`-cropped JPEG (~30–45ms) with optional Set-of-Mark `annotate=true` (`[e1..eN]` boxes + ref map) and `draw_cursor`. |
| `desktop_inspect` | Inspect live semantic UI Accessibility tree (`ref` IDs `e1..eN`, roles, localized names, optional patterns/values, normalized centers). |
| `desktop_click` | Click or hover (`left`/`double`/`right`/`middle`/`hover`), optional `modifiers`, `coord_space` (`monitor`/`window`), `window_id` lock, optional `screenshot_after`. |
| `desktop_drag` | Smooth hardware-level interpolated drag `(x1, y1) -> (x2, y2)` (Win32 `SendInput` `MOUSEEVENTF_MOVE\|ABSOLUTE\|VIRTUALDESK`, zero-pixel error across multi-monitor DPI), `window_id` lock. |
| `desktop_click_element` | Interact with a UI control by `ref` or `name` (+ optional `role`/`index`), supporting `click`/`double`/`right`/`hover`/`focus`/`set_value`. |
| `desktop_type` | Ultra-fast dual-mode UTF-8 typing (`mode="auto" \| "keystroke" \| "clipboard"`): single-syscall batched `KEYEVENTF_UNICODE` (Emoji/CJK/newlines, works in apps blocking `Ctrl+V`) + clipboard-preserving paste. |
| `desktop_key` | Send key or hotkey combination (`Return`, `ctrl+l`, `ctrl+c`, `super+r`, `z`, `c`, `Down`, `Up`, etc.) with `repeat` and `window_id` lock. |
| `desktop_scroll` | Fast 4-way scroll (`down`/`up`/`left`/`right`), `steps`, optional `(x, y)`, `window_id` lock. |
| `desktop_windows` | `list` (with `is_minimized`/`is_maximized`/`pid`), `focus`, `launch` (any app/exe/CLI/URI), `open_url`, `minimize`, `maximize`, `restore`, `close`, `move_resize`. |
| `desktop_clipboard` | Read (`get`) or write (`set`) UTF-8 system clipboard text. |
| `desktop_wait` | Smart synchronization: `screen_change`, `screen_stable`, `window`, `element`, or fixed `delay`. |
| `desktop_command` | `<15ms` local OS fast macros (open apps/URLs/site searches, scroll, shortcuts, media). Unmatched tasks return immediately to the calling Agent's own model. |

## Example: Single-Call `desktop_batch` Pipeline

```json
{
  "coord_space": "window",
  "screenshot_after": true,
  "annotate": true,
  "actions": [
    {"op": "window", "action": "launch", "target": "chrome --new-window https://www.bilibili.com"},
    {"op": "wait", "wait_for": "window", "target": "哔哩哔哩", "timeout_ms": 8000},
    {"op": "wait", "wait_for": "screen_stable", "timeout_ms": 2500},
    {"op": "click", "x": 420, "y": 155},
    {"op": "type", "text": "MCP Server", "mode": "keystroke", "press_enter": true},
    {"op": "wait", "wait_for": "screen_change", "timeout_ms": 4000}
  ]
}
```

## Platform Support

| OS | Backend Stack | Extra Requirements |
| :--- | :--- | :--- |
| **Windows** | Native Win32 `ctypes` (Per-Monitor DPI-Aware V2, `SendInput` virtual-desk absolute + batched `KEYEVENTF_UNICODE`) + persistent `mss`/`Pillow` + Windows UI Automation (`uiautomation`) | None — `uv sync` installs everything automatically |
| **Linux (X11)** | `GTK3/Gdk` (or persistent `mss`/`Pillow`) + `xdotool` + `wmctrl` + `xprop` + `xclip`/`xsel` + `AT-SPI2` | `xdotool wmctrl xclip` (+ optional `python3-gi` / `python3-pyatspi`) |
| **macOS** | `Quartz` (`pyobjc-framework-Quartz`) + persistent `mss`/`Pillow` + `pbcopy`/`pbpaste` + AppleScript AX | Grant **Accessibility** & **Screen Recording** permissions in System Settings |

## Quick Start

```bash
uv sync
```

### Windows MCP Config (Direct `.venv` Python — Zero API Key)

```json
{
  "mcpServers": {
    "skydive": {
      "command": "C:/path/to/skydive-mcp/.venv/Scripts/python.exe",
      "args": ["C:/path/to/skydive-mcp/mcp_server.py"]
    }
  }
}
```

### Magpie Library (Share Across ALL Agents in One Command)

```bash
magpie library mcp add skydive \
  /path/to/skydive-mcp/.venv/Scripts/python.exe \
  /path/to/skydive-mcp/mcp_server.py \
  timeout=30 call-timeout=60
magpie library mcp agents skydive claude,codex,antigravity
```
