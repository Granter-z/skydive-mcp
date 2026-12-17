# SkyDive MCP v4.1

**A11y-First, Revision-Guarded, Anti-Self-Sight Cross-Platform Desktop Control & Live HUD MCP Server (Windows / Linux X11 / macOS).**

Built to deliver OpenAI-Skydive-grade speed and human-facing polish for **ANY AI Agent** (Claude Code, Codex, Antigravity, Cursor, Gemini CLI, Pi, WorkBuddy, Magpie):
- **Zero API Key / Zero External LLM Calls**: Acts purely as the ultra-fast local **"Eyes, Hands & HUD"** using the calling Agent's own default model. (Standalone desktop chat/voice apps configure their own BYOK model separately.)
- **30ms Text-First A11y Diff (`desktop_observe`)**: Uses native single-IPC Win32 **`IUIAutomation::FindAllBuildCache`** (~32ms) to stream compact Spotlighting-delimited semantic UI trees and incremental diffs (zero image tokens), with automatic password field redaction.
- **Anti-Race + Pre-Delivery Occlusion Guard (`desktop_act`)**: Monotonic `revision_id` prevents Pending Click Race Conditions; Win32 `WindowFromPoint` blocks occluded clicks before delivery; atomic batches execute at native OS speed with automatic post-action `a11y_diff` or `pixel` verification in the same turn; deterministic safety gate returns `resultType: "input_required"` on destructive commands or protected apps.
- **3-Layer Skydive Live HUD (32-bit Per-Pixel Alpha `UpdateLayeredWindow` + `WDA_EXCLUDEFROMCAPTURE`)**:
  1. **Execution Indicator (`desktop_indicator`)**: Animated neon rainbow glow border around the screen edge AND/OR top-center frosted-glass **SkyDive** status pill — automatically lights up whenever MCP tools are operating.
  2. **Expressive Screen Brush (`desktop_draw`)**: Draw audience annotations (`callout` speech bubbles, `spotlight` cutout, `arrow`, `circle`, `rect`, `check`, `cross`, `label`) or neon artwork (`curve` Catmull-Rom splines, `path`, `heart`, `star`, `sparkle`) directly on screen, with `ref` element targeting, `append`, `undo`, `clear`, and auto-TTL.
  3. **Cinema Live Subtitles (`desktop_subtitle`)**: Frosted dark-glass floating subtitle bar with CJK + English word wrapping, speaker chip, optional `subtext`, and `bottom` / `top` / `center` placement — ready to answer visually now and pair with voice later.
  - All 3 HUD layers are click-through, non-activating, and **100% invisible to AI screen captures** via Win32 `WDA_EXCLUDEFROMCAPTURE`.

## Compact 7-Tool Contract

| Tool | Role | Key Features |
| :--- | :--- | :--- |
| `desktop_observe` | Hybrid perception + `revision_id` | `mode="a11y_diff"` (default, zero image tokens), `"hybrid"` (A11y + JPEG + Set-of-Mark `[e1..eN]`), `"vision_zoom"` (local crop); Spotlighting delimiters + password redaction |
| `desktop_act` | Atomic revision-guarded execution | Single or batched `click_element`/`click`/`drag`/`type`/`key`/`scroll`/`wait`/`clipboard`/`command`; `revision_id` guard, `WindowFromPoint` occlusion check, `verify_after`, `input_required` safety gate |
| `desktop_draw` | Expressive Screen Brush HUD | Anti-aliased neon `circle`/`rect`/`rounded_rect`/`arrow`/`line`/`path`/`curve`/`star`/`heart`/`sparkle`/`check`/`cross`/`callout`/`spotlight`/`label`; supports `ref`, `glow`, `fill`, `append`, `undo`, `clear`, `ttl_ms` |
| `desktop_subtitle` | Live Cinema Subtitle Bar | Floating frosted-glass subtitles (`text`, `subtext`, `speaker`, `position`, `font_size`, `accent`, `ttl_ms`, `clear`) for visual replies & narration |
| `desktop_indicator` | Execution Glow Border & SkyDive Pill | Animated rainbow border + top-center SkyDive badge (`style="both"\|"border"\|"badge"\|"off"`, `active`, `status`, `accent`, `auto_on_tool`, `ttl_ms`) |
| `desktop_app_control` | Window & security policy manager | `list` (`is_minimized`/`is_maximized`/`pid`), `launch`, `focus`, `minimize`, `maximize`, `restore`, `close`, `move_resize`, `open_url`, `policy` (`allow_apps`/`block_apps`/`click_only_apps`) |
| `desktop_emergency_stop` | Highest-priority kill switch | Cancels in-flight batches, invalidates prior `revision_id`s, releases stuck keys/mouse buttons, clears all HUD layers |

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
| **Windows** | Native Win32 `ctypes` (Per-Monitor DPI-Aware V2, `SendInput` virtual-desk absolute + batched `KEYEVENTF_UNICODE`, `WindowFromPoint` occlusion check, 32-bit `UpdateLayeredWindow` + `WDA_EXCLUDEFROMCAPTURE` 3-layer HUD) + single-IPC `UIAutomationCore.dll` (`FindAllBuildCache`) + persistent `mss`/`Pillow` |
| **Linux (X11)** | `GTK3/Gdk` (or persistent `mss`/`Pillow`) + `xdotool` + `wmctrl` + `xprop` + `xclip`/`xsel` + `AT-SPI2` |
| **macOS** | `Quartz` (`pyobjc-framework-Quartz`) + persistent `mss`/`Pillow` + `pbcopy`/`pbpaste` + AppleScript AX |
