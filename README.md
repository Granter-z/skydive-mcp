# SkyDive MCP v4.2

**A11y + Native-OCR Text-First, 4-in-1 Single-Turn Fused, Revision-Guarded, Anti-Self-Sight Cross-Platform Desktop Control & Live HUD MCP Server (Windows / Linux X11 / macOS).**

Engineered to push MCP desktop control to its **protocol speed limit** for **ANY AI Agent** (Claude Code, Codex, Antigravity, Cursor, Gemini CLI, Pi, WorkBuddy, Magpie):
- **Zero API Key / Zero External LLM Calls**: Acts purely as the ultra-fast local **"Eyes, Hands & HUD"** driven by the calling Agent's own default model. (Standalone desktop chat/voice software configures its own BYOK model separately.)
- **Text-First Perception — Zero Image Tokens & Zero Host Image Offload (`desktop_observe`)**:
  - `mode="a11y_diff"` *(default, ~32ms)*: Single-IPC native Win32 **`IUIAutomation::FindAllBuildCache`** streaming compact Spotlighting-delimited semantic UI trees & diffs (`[e1..eN]`), with automatic password redaction.
  - `mode="ocr"` *(~30–75ms region / ~140ms window)*: In-process **Windows Native `Windows.Media.Ocr`** (PyWinRT zero-copy BGRA, CJK spacing cleanup & horizontal button-gap clustering; Linux/macOS optional `tesseract`) returning clickable **`[o1..oN]`** text elements & semantic diffs — **completely bypassing host MCP image offload** on Canvas/web/video/game UIs!
  - `mode="vision_zoom"` *(~16ms)*: Ultra-fast local high-res crop (skips unnecessary UIA by default) for non-text pixel/tile views.
  - `mode="hybrid"`: A11y + JPEG + optional Set-of-Mark annotations.
- **4-in-1 Single-Turn Fusion (`desktop_act`)**:
  - Combine inline **`draw`** (screen brush) + inline **`subtitle`** + atomic batched **`actions`** (`click_element` supports A11y `[eN]`, OCR `[oN]`, and text fallback; `wait` accepts `timeout_ms`/`ms`/`delay_ms`) + post-action **`verify_after="a11y_diff" | "ocr" | "vision_zoom" | "pixel" | "hybrid" | "none"`** in **ONE single MCP call** (cutting LLM round trips by 50–67%!).
  - Protected by monotonic `revision_id`, Win32 `WindowFromPoint` occlusion checks, and deterministic `input_required` safety gates.
- **3-Layer Skydive Live HUD (32-bit Per-Pixel Alpha `UpdateLayeredWindow` + `WDA_EXCLUDEFROMCAPTURE`)**:
  1. **Execution Indicator (`desktop_indicator`)**: Whisper-thin `~15px` ambient rainbow aura along screen edges (4×24px strips, 24 silky frames, tranquil 5.3s flow) + top-center frosted **SkyDive** pill.
  2. **Expressive Screen Brush (`desktop_draw`)**: Anti-aliased neon `callout`, `spotlight`, `curve`, `path`, `heart`, `star`, `sparkle`, `arrow`, `circle`, `rect`, `check`, `cross`, `label` (`append`/`undo`/`clear`/`ref`).
  3. **Cinema Live Subtitles (`desktop_subtitle`)**: Frosted dark-glass floating subtitles with CJK+English word wrap, vector diamond speaker badge, and `subtext`.
  - All HUD layers are click-through, non-activating, and **100% invisible to AI screen captures** (`WDA_EXCLUDEFROMCAPTURE`).

## Compact 7-Tool Contract

| Tool | Role | Key Features |
| :--- | :--- | :--- |
| `desktop_observe` | Text-first perception + `revision_id` | `mode="a11y_diff"` (~32ms), `"ocr"` (~30–75ms clickable `[o1..oN]` + diff, zero image offload), `"vision_zoom"` (~16ms crop), `"hybrid"` |
| `desktop_act` | 4-in-1 fused atomic execution | Inline `draw` + `subtitle` + batched `actions` + `verify_after="a11y_diff"\|"ocr"\|"vision_zoom"\|"pixel"\|"hybrid"\|"none"` with `verify_region`; `revision_id` & occlusion guards |
| `desktop_draw` | Expressive Screen Brush HUD | Anti-aliased neon shapes & callouts (`ref`/`glow`/`fill`/`append`/`undo`/`clear`/`ttl_ms`) |
| `desktop_subtitle` | Live Cinema Subtitle Bar | Floating frosted-glass subtitles (`text`, `subtext`, `speaker`, `position`, `font_size`, `accent`, `ttl_ms`, `clear`) |
| `desktop_indicator` | Execution Glow Border & SkyDive Pill | Slim 5.3s ambient rainbow edge strips + top SkyDive pill (`style="both"\|"border"\|"badge"\|"off"`, `auto_on_tool`) |
| `desktop_app_control` | Window & security policy manager | `list`, `launch`, `focus`, `minimize`, `maximize`, `restore`, `close`, `move_resize`, `open_url`, `policy` |
| `desktop_emergency_stop` | Highest-priority kill switch | Cancels in-flight batches, invalidates revisions, releases stuck keys/mouse, clears all HUD layers |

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
| **Windows** | Native Win32 `ctypes` (Per-Monitor DPI-Aware V2, `SendInput` virtual-desk absolute + batched `KEYEVENTF_UNICODE`, `WindowFromPoint` occlusion check, 32-bit `UpdateLayeredWindow` + `WDA_EXCLUDEFROMCAPTURE` 3-layer HUD) + single-IPC `UIAutomationCore.dll` (`FindAllBuildCache`) + in-process `Windows.Media.Ocr` (PyWinRT) + persistent `mss`/`Pillow` |
| **Linux (X11)** | `GTK3/Gdk` (or persistent `mss`/`Pillow`) + `xdotool` + `wmctrl` + `xprop` + `xclip`/`xsel` + `AT-SPI2` + optional `tesseract` OCR |
| **macOS** | `Quartz` (`pyobjc-framework-Quartz`) + persistent `mss`/`Pillow` + `pbcopy`/`pbpaste` + AppleScript AX + optional `tesseract` OCR |
