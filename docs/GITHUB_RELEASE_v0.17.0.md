# v0.17.0 — The Industrial GUI Agent Engine (Stable)

> **Give your AI hands and eyes.**
> Local-first, capability-gated, zero coordinate hallucination.
> 本地优先 · 能力白名单 · 零坐标幻觉。

![Watch Ghost physically draw a DeepSeek Whale Girl](https://github.com/aliangmo2026/moray-ghost/raw/v0.17.0/docs/assets/fat_fish_drawing_color.gif)

**Watch Ghost physically draw a DeepSeek Whale Girl using native mouse movements!**
120 outline strokes · 48 K-Means color regions · real bucket + dense-brush fills · 73-frame GIF (2.68 MiB).

---

## 🚀 Headline: concurrency without chaos

v0.17 turns the old global action lock into **fine-grained, per-root-hwnd window locks**:

- **Different windows run in parallel**; the same window stays strictly serialized.
- **4-worker task pool** by default (`GHOST_MAX_CONCURRENT_TASKS`); set it to `1` to restore
  the exact v0.16 FIFO behavior.
- **Physical input remains globally serialized** (`ACTION_LOCK`) because the OS has one cursor.
- New `/health` telemetry: `action_locks` (active / peak / timeouts / held-by-hwnd) and
  `task_workers`.

## ⚡ New: background virtual input (`channel="virtual"`)

- `PostMessageW` directly into a target `hwnd`: `WM_CHAR`, `WM_LBUTTON*`, `WM_MOUSEMOVE`,
  `WM_MOUSEWHEEL` — **no physical mouse movement, no foreground theft, no clipboard**.
- `type` no longer needs `x/y` or foreground; virtual actions require an explicit `hwnd`.
- Every virtual action is verified with **128px PrintWindow + WM_GETTEXT**; only observable
  change counts as success.
- If nothing changed: `virtual_fallback=true` (default) → audited physical fallback;
  `false` → **409 `VIRTUAL_INPUT_UNVERIFIED`** with zero physical input.
- UAC FATAL / window blacklist / capability allowlist / Ghost Guard / Fail-Safe / hard timeout /
  rate breaker apply to **both** channels.

Measured: 4 virtual typing actions + 4 virtual drawings in **4.33s**, **141/141** physical mouse samples
undisturbed, `max_concurrent=2`, zero lock leaks.

## 🎨 Color sketch engine

- Line art via `sketch_from_image` (Canny + Douglas-Peucker, `line_epsilon_scale=0.0025`).
- K-Means color regions → dominant-color mapping to the real Paint palette.
- Safe fill: bucket per region, screenshot verification, **Ctrl+Z on leaks**, 2px dense-brush
  fallback, final line-art touch-up.
- 48 regions → 34 bucket fills + 14 dense fallbacks (13 success; one 361px region left white,
  reported honestly).
- Final: 604×844 PNG; GIF 400×559 / 73 frames / 8.3s / **2.68 MiB**.

## 🧠 Local VLM + GUI RAG

- Qwen2-VL 2B/7B GGUF + llama.cpp; **GPU 2B targeted TTFT 0.68s**, fully offline.
- OCR + OpenCV + win32 element table → numbered candidates; the VLM returns **`target_id`,
  never coordinates**.
- Ambiguous target → 409, never guess. Element-level dangerous labels + human approval token.
- Draw responses carry **zero screenshots by default**; pull a 256px thumb only when needed.

## 🛡️ Zero-trust security

- Window/keyboard blacklists, UAC FATAL, capability process allowlist, Ghost Guard high-risk
  words, Fail-Safe corners, hard timeout, rate breaker.
- Denies happen **before any input**; JSONL audit stores token fingerprints, never raw tokens.
- Production mode requires actions to originate from an authenticated HTTP/task chain
  (`SOURCE_DENIED` for bypass calls).

## 🧪 Test ledger — 442/442 in the v0.17 matrix

| Suite | Result |
|---|---|
| `test_v17_concurrent_virtual.py` | **42/42** |
| `test_v16_industrial_draw.py` | **65/65** |
| `test_v12_gui_rag.py` | **44/44** |
| `test_v072_extreme.py` | **40/40** |
| `test_v071_security.py` | **37/37** |
| `test_v07_redline.py` | **40/40** |
| `test_v050_platform.py` (`GHOST_MAX_CONCURRENT_TASKS=1`) | **33/33** |
| `test_breaker_r3.py` (default 4 workers) | **16/16** |
| `test_v15_system1.py` | **47/47** |
| `test_v15_skills.py` | **28/28** |
| `test_v15_platforms.py` | **21/21** |
| `test_v14_dpi.py` | **20/20** |
| `test_v06_actionlog.py` | **9/9** |

**500+ checks across 20+ suites** in total. Redline security: **100%** UAC / blacklist /
capability intercepts with zero input. Long-run: 100 analyze + 100 draws → GDI Δ+2, USER Δ0,
RSS −417MB.

## 📦 Quick start

```powershell
git clone https://github.com/aliangmo2026/moray-ghost.git
cd moray-ghost
.\start.ps1
```

```python
from sdk import GhostClient

ghost = GhostClient(agent_id="my-agent", allowed_windows=["notepad.exe"])
ghost.environment.check()
ghost.action.type("Hello from Ghost", hwnd=notepad_hwnd, channel="virtual")
ghost.draw.sketch_from_image("path/to/image.png", mode="line", hwnd=paint_hwnd)
```

- Local-only: `127.0.0.1:8030`; no cloud keys, no telemetry.
- Cursor / Claude Desktop: `mcp_server.py` (7 tools + Resources).
- Full API: [README](README.md) · [SDK](sdk/README.md) · [MCP guide](docs/MCP_接入指南.md).

## ⚠️ Honest limits

- Win11 new Paint / some Electron/WinUI controls **ignore PostMessage**; virtual returns 409 or
  uses audited physical fallback. The synthetic-pen layer is experimental and off by default
  (4 strokes → 1 visible in our test).
- Macro recording/replay remains physical; virtual is for direct `/execute_action` and task
  `kind:"action"` steps.
- Physical fallback moves the real mouse; `virtual_fallback` audit records it.
- The colored whale is a stylized coloring-book rendition, not a pixel-perfect copy.

**Full release notes:** [docs/RELEASE_v0.17.0.md](docs/RELEASE_v0.17.0.md)
