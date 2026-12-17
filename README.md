# SkyDive MCP

Cross-platform (**Windows** / **Linux X11** / **macOS**) desktop control MCP server & hands-free voice/screen desktop assistant.

Exposes SkyDive's two-tier desktop control engine over **MCP stdio (JSON-RPC 2.0)** so AI agents can inspect screens, switch windows, click UI elements or coordinates, type UTF-8 text, scroll, send hotkeys, and execute natural-language desktop commands.

## Features

- **Cross-Platform Backend (`backends/`)**:
  - **Windows**: Native Win32 API (`ctypes`, Per-Monitor DPI-Aware V2) + `mss`/`Pillow` screenshot + Win32 Clipboard UTF-8 paste + Windows UI Automation (`uiautomation`). Zero external binary dependencies.
  - **Linux (X11)**: Native X11 (`xdotool`, `wmctrl`, `xprop`, `xclip`/`xsel`) + `GTK3/Gdk` (with `mss`/`Pillow` fallback) + `AT-SPI2` (`pyatspi`).
  - **macOS**: `Quartz` (`pyobjc-framework-Quartz`) + `mss`/`Pillow` + `pbcopy` + AppleScript Accessibility (`System Events`).
- **Tier 1 (`<30ms`)**: Local OS fast path (`fast_actions.py`) — launch/focus apps, open URLs & site searches, scroll, keyboard shortcuts, UTF-8 clipboard paste, and accessibility element clicking.
- **Tier 2 (`~2s`)**: Streaming screen-aware AI control (`fast_vision.py`) — active-monitor capture with normalized `0..1000` coordinates, destructive-action safety confirmation, and configurable OpenAI-compatible Vision API (`SKYDIVE_API_URL`, `SKYDIVE_API_KEY`, `SKYDIVE_VISION_MODEL`).
- **Desktop Voice Assistant (`app.py`)**: Optional Linux GTK3 live voice & screen agent (`intent_gate.py`, `asr_engine.py`, `tts_engine.py`).

## MCP Tools

| Tool | Description |
| :--- | :--- |
| `desktop_command` | Natural-language desktop instruction via two-tier engine (local fast path with optional vision AI fallback). |
| `desktop_screenshot` | Capture live JPEG screenshot (~50ms) with monitor geometry (`0..1000` normalized coordinates), OS platform, and active window metadata. |
| `desktop_click` | Mouse click (`left`, `double`, `right`) at normalized `0..1000` or raw desktop pixel coordinates. |
| `desktop_click_element` | Click a visible UI control by accessible name (Windows UIA / Linux AT-SPI2 / macOS AX) without coordinates. |
| `desktop_type` | Paste/type UTF-8 text (Chinese/English/symbols) into the focused window, with optional `press_enter`. |
| `desktop_key` | Send key or hotkey combinations (e.g. `Return`, `Escape`, `ctrl+t`, `ctrl+w`, `alt+Left`). |
| `desktop_scroll` | Vertical scrolling (`up` / `down`, `1..20` steps) in the target window or at a coordinate. |
| `desktop_windows` | List open windows & monitors, focus a window by ID/title/app, or open a URL in the browser. |

## Requirements

- Python 3.10+ (recommended: `uv`)
- **Windows**: `uv sync` installs `mss`, `pillow`, `uiautomation` automatically.
- **macOS**: `uv sync` installs `mss`, `pillow`, `pyobjc-framework-Quartz`. Grant **Accessibility** and **Screen Recording** permissions in System Settings.
- **Linux X11**: `xdotool`, `wmctrl`, `xclip` (or `xsel`), plus `PyGObject` (`gi`/GTK3) or `mss`/`pillow`, and optionally `python3-pyatspi`.

## Quick Start

### 1. Install Dependencies

```bash
uv sync
```

Or with pip:

```bash
pip install -e .
```

### 2. Run MCP Server directly

```bash
uv run python mcp_server.py
```

### 3. Configure in an MCP Client (`mcp_config.json`)

#### Windows (with `uv`)

```json
{
  "mcpServers": {
    "skydive": {
      "command": "uv",
      "args": ["run", "--directory", "C:/path/to/skydive-mcp", "python", "mcp_server.py"],
      "env": {
        "SKYDIVE_API_URL": "http://127.0.0.1:3425/v1/chat/completions"
      }
    }
  }
}
```

Or directly using the `.venv` Python executable on Windows (faster startup):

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

#### Linux (X11)

```json
{
  "mcpServers": {
    "skydive": {
      "command": "/usr/bin/python3",
      "args": ["/path/to/skydive-mcp/mcp_server.py"],
      "env": {
        "DISPLAY": ":0"
      }
    }
  }
}
```

#### macOS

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

### Optional Vision API Environment Variables (Tier 2)

| Variable | Description |
| :--- | :--- |
| `SKYDIVE_API_URL` | OpenAI-compatible `/v1/chat/completions` endpoint (default: `http://127.0.0.1:3425/v1/chat/completions`) |
| `SKYDIVE_API_KEY` | Optional Bearer API key |
| `SKYDIVE_VISION_MODEL` | Optional vision model name override (e.g. `gpt-4o`, `gemini-2.5-flash`) |
