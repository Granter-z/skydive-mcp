# SkyDive MCP v4.0

**A11y-First, Revision-Guarded, Anti-Self-Sight Cross-Platform Desktop Control MCP Server (Windows / Linux X11 / macOS).**

Built to solve the true root cause of slow desktop Agents ("Coordinate Roulette" — taking full screenshots and guessing pixels every turn):
- **Zero API Key / Zero External LLM Calls**: Acts purely as the ultra-fast local **"Eyes & Hands"** for ANY AI Agent (Claude Code, Codex, Antigravity, Cursor, Gemini CLI, Pi, WorkBuddy, Magpie) using the Agent's own default model.
- **30ms Text-First A11y Diff (`desktop_observe`)**: Uses native single-IPC Win32 **`IUIAutomation::FindAllBuildCache`** (~32ms) to stream compact Spotlighting-delimited semantic UI trees and incremental diffs (~200–400 tokens instead of 100KB images), with automatic password field redaction.
- **Anti-Race + Pre-Delivery Occlusion Guard (`desktop_act`)**: Monotonic `revision_id` prevents Pending Click Race Conditions; Win32 `WindowFromPoint` blocks occluded clicks before delivery; atomic batches execute at native OS speed with automatic post-action `a11y_diff` or `pixel` verification in the same turn; deterministic safety gate returns `resultType: "input_required"` on destructive commands or protected apps.
- **Anti-Self-Sight Transparent Overlay (`desktop_overlay`)**: Draws Skydive-style click-through circles, rects, arrows, and Chinese/English guide toasts (or highlights any control directly by `ref`) excluded from screen capture via Win32 **`WDA_EXCLUDEFROMCAPTURE`** (`0.00000` capture leak!).
- **Clean Two-Layer Design**: MCP mode (`mcp_server.py`) needs **zero API key**; standalone desktop chat/voice software (`app.py` / `fast_vision.py`) configures its own BYOK model separately.

## Compact 5-Tool Contract

| Tool | Role | Key Features |
| :--- | :--- | :--- |
| `desktop_observe` | Hybrid perception + `revision_id` | `mode="a11y_diff"` (default ~32ms, zero image tokens), `"hybrid"` (A11y + JPEG + Set-of-Mark `[e1..eN]`), `"vision_zoom"` (local region crop); Spotlighting delimiters + password redaction |
| `desktop_act` | Atomic revision-guarded execution | Single or batched `click_element`/`click`/`drag`/`type`/`key`/`scroll`/`wait`/`clipboard`/`command`; `revision_id` guard, `WindowFromPoint` occlusion check, `verify_after="a11y_diff" \| "pixel" \| "hybrid" \| "none"`, `input_required` safety gate |
| `desktop_overlay` | Skydive-style visual guidance | Non-activating click-through `circle`/`rect`/`arrow`/`toast` (by coords or `ref`), auto-TTL, excluded from screenshots via `WDA_EXCLUDEFROMCAPTURE` |
| `desktop_app_control` | Window & security policy manager | `list` (`is_minimized`/`is_maximized`/`pid`), `launch`, `focus`, `minimize`, `maximize`, `restore`, `close`, `move_resize`, `open_url`, `policy` (`allow_apps`/`block_apps`/`click_only_apps`) |
| `desktop_emergency_stop` | Highest-priority kill switch | Cancels in-flight batches, invalidates prior `revision_id`s, releases stuck keys/mouse buttons, clears all overlays |

## Quick Start

```bash
uv sync
```

### MCP Client Config (Windows — Zero API Key)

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

### Magpie Library (Share Across All Agents)

```bash
magpie library mcp add skydive \
  /path/to/skydive-mcp/.venv/Scripts/python.exe \
  /path/to/skydive-mcp/mcp_server.py \
  timeout=30 call-timeout=60
magpie library mcp agents skydive claude,codex,antigravity
```

## Platform Support

| OS | Backend Stack |
| :--- | :--- |
| **Windows** | Native Win32 `ctypes` (Per-Monitor DPI-Aware V2, `SendInput` virtual-desk absolute + batched `KEYEVENTF_UNICODE`, `WindowFromPoint` occlusion check, `WDA_EXCLUDEFROMCAPTURE` overlay) + single-IPC `UIAutomationCore.dll` (`FindAllBuildCache`) + persistent `mss`/`Pillow` |
| **Linux (X11)** | `GTK3/Gdk` (or persistent `mss`/`Pillow`) + `xdotool` + `wmctrl` + `xprop` + `xclip`/`xsel` + `AT-SPI2` |
| **macOS** | `Quartz` (`pyobjc-framework-Quartz`) + persistent `mss`/`Pillow` + `pbcopy`/`pbpaste` + AppleScript AX |
