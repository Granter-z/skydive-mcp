# SkyDive MCP

Native Linux (X11 + GTK3 + AT-SPI2) desktop control MCP server & hands-free voice/screen desktop assistant.

Exposes SkyDive's two-tier desktop control engine over **MCP stdio (JSON-RPC 2.0)** so AI agents can inspect screens, switch windows, click UI elements or coordinates, type UTF-8 text, scroll, send hotkeys, and execute natural-language desktop commands.

## Features

- **Tier 1 (`<30ms`)**: Local X11 / OS fast path (`fast_actions.py`) — launch/focus apps, open URLs & site searches, scroll, keyboard shortcuts, UTF-8 clipboard paste, and AT-SPI2 accessible element clicking.
- **Tier 2 (`~2s`)**: Streaming screen-aware AI control (`fast_vision.py`) — GdkPixbuf active-monitor capture with normalized `0..1000` coordinates and destructive-action safety confirmation.
- **Desktop Voice Assistant (`app.py`)**: Optional GTK3 live voice & screen agent with acoustic SNR + intent gating (`intent_gate.py`), ASR (`asr_engine.py`), and streaming TTS (`tts_engine.py`).

## MCP Tools

| Tool | Description |
| :--- | :--- |
| `desktop_command` | Natural-language desktop instruction via two-tier engine (local fast path with optional vision AI fallback). |
| `desktop_screenshot` | Capture live JPEG screenshot (~50ms) with monitor geometry (`0..1000` normalized coordinates) and active window metadata. |
| `desktop_click` | Mouse click (`left`, `double`, `right`) at normalized `0..1000` or raw X11 pixel coordinates. |
| `desktop_click_element` | Click a visible UI control by AT-SPI2 accessible name without coordinates (~40ms). |
| `desktop_type` | Paste/type UTF-8 text (Chinese/English/symbols) into the focused window, with optional `press_enter`. |
| `desktop_key` | Send key or hotkey combinations (e.g. `Return`, `Escape`, `ctrl+t`, `ctrl+w`). |
| `desktop_scroll` | Vertical scrolling (`up` / `down`, `1..20` steps) in the target window or at a coordinate. |
| `desktop_windows` | List open windows & monitors, focus a window by ID/title/class, or open a URL in the browser. |

## Requirements

- Linux X11 desktop session (`DISPLAY=:0`)
- Python 3.10+ with `PyGObject` (`gi` / GTK 3 / Gdk 3)
- System utilities: `xdotool`, `wmctrl`, `xclip` (or `xsel`), `python3-pyatspi` (optional for `desktop_click_element`)

## Quick Start

### 1. Run MCP Server directly

```bash
chmod +x mcp_server.py
DISPLAY=:0 python3 /path/to/skydive-mcp/mcp_server.py
```

### 2. Configure in an MCP Client

Add to your `mcp_config.json`:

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
