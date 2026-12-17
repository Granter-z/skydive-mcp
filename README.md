# SkyDive MCP v3.0

**Zero-API-Key, Sky-class cross-platform (Windows / Linux X11 / macOS) desktop "Eyes & Hands" MCP server for ANY AI Agent.**

Give **any Agent** (Claude Code, Codex, Antigravity, Cursor, Gemini CLI, Pi, OpenCode, Windsurf, WorkBuddy, Magpie) instant, OS-native desktop perception and precision control over standard **MCP stdio (JSON-RPC 2.0)** — powered directly by **the Agent's own default model**, with **zero extra API key, zero model config, and zero cloud round-trips**.

## Clean Two-Layer Architecture

1. **MCP Server (`mcp_server.py` + `backends/` + `fast_actions.py`) — Zero API Key**:
   - Acts purely as the ultra-fast local **"Eyes & Hands"** of whatever AI Agent calls it.
   - Uses **zero external LLM calls** and **requires no API key** — your Agent's own default model handles all reasoning and planning.
   - `<30ms` local fast macros + `~45ms` screenshots + live semantic UI Accessibility tree + hardware-level drag & Unicode typing.
2. **Standalone Companion Desktop App (BYOK — `app.py` / `fast_vision.py`)**:
   - Only when you run the standalone desktop chat/voice software outside an MCP host do you configure an OpenAI-compatible API endpoint / API key (`SKYDIVE_API_URL`, `SKYDIVE_API_KEY`, `SKYDIVE_VISION_MODEL`).

## Highlights

- **Semantic OS Perception (`desktop_inspect` + `desktop_screenshot`)**:
  - Live Accessibility tree inspection (Windows **UI Automation**, Linux **AT-SPI2**, macOS **AX**) returns structured interactive controls with short `ref` IDs (`e1`, `e2`, ...), roles, localized names, values, supported patterns, and `0..1000` normalized centers.
  - Ultra-fast `~45ms` monitor capture **or** `window_id`-cropped high-res screenshot with optional cursor crosshair overlay (`draw_cursor=true`).
- **Complete Precision Input Primitives**:
  - **Smooth Hardware-Level Drag (`desktop_drag`)**: Ease-in-out interpolated `SendInput` (`MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK` on Windows, zero-pixel error across multi-monitor DPI setups), `xdotool` on Linux, `Quartz` on macOS — handles MS Paint/Figma drawing, sliders, drag-and-drop, text selection, and pane resizing.
  - **Dual-Mode UTF-8 Typing (`desktop_type`)**: Native Unicode keystroke synthesis (`KEYEVENTF_UNICODE` with full Emoji surrogate pairs, CJK, symbols, newlines — works even in apps that block or hijack `Ctrl+V` like Win11 Graphing Calculator & MS Paint Text!) + clipboard-preserving fast paste for large blocks.
  - **Full Mouse & Keyboard Control**: `left` / `double` / `right` / `middle` / `hover`, modifier clicks (`ctrl`/`shift`/`alt`), 4-way scroll (`down`/`up`/`left`/`right`), key chords with `repeat`, and direct UTF-8 clipboard `get`/`set`.
- **Window Focus-Lock Safety (`window_id`)**:
  - Every input tool accepts an optional `window_id` to verify and focus the exact target window before acting — cleanly rejecting stale/closed windows instead of clicking the wrong app on focus drift.
- **Universal App & Window Orchestration (`desktop_windows` + `desktop_wait`)**:
  - Full window lifecycle (`list` with `is_minimized`/`is_maximized`/`pid`, `focus`, `launch` any exe/app/URI, `open_url`, `minimize`, `maximize`, `restore`, `close`, `move_resize`) plus smart polling synchronization (`wait_for="window" | "element" | "delay"`).

## All 12 MCP Tools (Zero API Key)

| Tool | Description |
| :--- | :--- |
| `desktop_screenshot` | Capture monitor or `window_id`-cropped JPEG (~45ms) with `0..1000` normalized geometry & optional `draw_cursor`. |
| `desktop_inspect` | Inspect live semantic UI Accessibility tree (`ref` IDs `e1..eN`, roles, names, values, patterns, centers). |
| `desktop_click` | Click or hover (`left`/`double`/`right`/`middle`/`hover`), optional `modifiers`, `coord_space` (`monitor`/`window`), `window_id` lock. |
| `desktop_drag` | Smooth interpolated drag `(x1, y1) -> (x2, y2)` with `duration_ms`, `steps`, `coord_space`, `window_id` lock. |
| `desktop_click_element` | Interact with a UI control by `ref` or `name` (+ optional `role`/`index`), supporting `click`/`double`/`right`/`hover`/`focus`/`set_value`. |
| `desktop_type` | Dual-mode UTF-8 input (`mode="auto" \| "keystroke" \| "clipboard"`), `preserve_clipboard`, `press_enter`, `window_id` lock. |
| `desktop_key` | Send key or hotkey combination (`Return`, `ctrl+c`, `super+r`, `alt+Left`, etc.) with `repeat` and `window_id` lock. |
| `desktop_scroll` | 4-way scroll (`down`/`up`/`left`/`right`), `steps`, optional `(x, y)`, `window_id` lock. |
| `desktop_windows` | `list`, `focus`, `launch` (any app/exe/URI), `open_url`, `minimize`, `maximize`, `restore`, `close`, `move_resize`. |
| `desktop_clipboard` | Read (`get`) or write (`set`) UTF-8 system clipboard text. |
| `desktop_wait` | Smart wait for `delay`, `window` appearance, or `element` appearance with `timeout_ms`. |
| `desktop_command` | `<30ms` local OS fast macros (open apps/URLs/site searches, scroll, shortcuts, media). Unmatched complex tasks return immediately to the calling Agent's own model. |

## Platform Support

| OS | Backend Stack | Extra Requirements |
| :--- | :--- | :--- |
| **Windows** | Native Win32 `ctypes` (Per-Monitor DPI-Aware V2) + `mss`/`Pillow` + Windows UI Automation (`uiautomation`) | None — `uv sync` installs everything automatically |
| **Linux (X11)** | `GTK3/Gdk` (or `mss`/`Pillow`) + `xdotool` + `wmctrl` + `xprop` + `xclip`/`xsel` + `AT-SPI2` | `xdotool wmctrl xclip` (+ optional `python3-gi` / `python3-pyatspi`) |
| **macOS** | `Quartz` (`pyobjc-framework-Quartz`) + `mss`/`Pillow` + `pbcopy`/`pbpaste` + AppleScript AX | Grant **Accessibility** & **Screen Recording** permissions in System Settings |

## Quick Start

### 1. Install Dependencies

```bash
uv sync
```

### 2. Configure in Any MCP Client (No API Key Required)

#### Windows (Direct `.venv` Python — fastest startup)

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

#### Windows / macOS / Linux (via `uv run`)

```json
{
  "mcpServers": {
    "skydive": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/skydive-mcp", "python", "mcp_server.py"]
    }
  }
}
```

#### Magpie Library (Share Across ALL Agents in One Command)

```bash
magpie library mcp add skydive \
  /path/to/skydive-mcp/.venv/Scripts/python.exe \
  /path/to/skydive-mcp/mcp_server.py \
  timeout=30 call-timeout=60
magpie library mcp agents skydive claude,codex,antigravity
```

### Standalone Companion App Variables (Only Needed Outside MCP)

If you build or run standalone chat/voice software using `fast_vision.py` (outside an MCP host), configure:

| Variable | Description |
| :--- | :--- |
| `SKYDIVE_API_URL` | OpenAI-compatible `/v1/chat/completions` endpoint |
| `SKYDIVE_API_KEY` | Bearer API key |
| `SKYDIVE_VISION_MODEL` | Vision model name (auto-discovers from `/v1/models` if unset) |
