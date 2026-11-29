# Changelog

All notable changes to **Moray-Ghost** are documented in this file.

We follow [Semantic Versioning](https://semver.org/):

| Bump | Meaning |
| :--- | :--- |
| **MAJOR** | Breaking change to the public contract (HTTP API, MCP tools, SDK surface, safety semantics). Old callers must migrate. |
| **MINOR** | New capability, fully backward-compatible (new action, new channel, new tool). |
| **PATCH** | Bug fix / doc / test-only change. No contract change. |

Security-layer semantics are part of the **public contract**: tightening a
guardrail (new 403 class, new blacklist) is a **MINOR** bump, *never* a patch,
because callers must be able to detect the change.

---

## [1.0.1] — 2026-11-29 · "Don't break the host environment"

**Packaging-only patch.** No API, behavior, or safety-semantics change. Fixes a
real incident: a global `pip install moray-ghost` forced `pillow==13.0.0` and
`opencv-python-headless==5.0.0.93` onto the host environment and broke the
user's existing `gradio` / `paddleocr` installations.

### Fixed

- **Exact pins removed from library metadata.** Core dependencies now use
  compatible ranges (`fastapi>=0.110,<1.0`, `mss>=9,<11`,
  `pyautogui>=0.9.54,<1.0`, …). Exact versions remain in `requirements.txt`
  for reproducible development only.
- **Pillow is lower-bound only** (`pillow>=10.0.0`, no upper cap). An upper cap
  would force-downgrade environments that already have a newer working Pillow
  — the same class of breakage in reverse.
- **OpenCV removed from the core dependency graph.** `ghost demo`,
  `ghost doctor`, `ghost serve` and the core HTTP API now work in a venv with
  **no `cv2` at all**. Drawing / sketch / macro-anchor endpoints
  (`/draw_*`, `/macro/probe`, `/macro/{id}/heal`) are the only consumers and
  now live behind the optional `[draw]` extra; without it they return
  `503 DRAW_EXTRAS_MISSING` (honest degradation, no 500).
- **Heavy dependencies moved to extras**: `playwright` → `[browser]`,
  `rapidocr`/`onnxruntime`/`llama-cpp-python` → `[vision]`, `mcp` → `[mcp]`,
  `uiautomation`/`comtypes` → `[uia]`, `dxcam`/`windows-capture` →
  `[gpu-capture]`. `[all]` and `[dev]` bundles remain available.
- **README**: prominent venv warning at the top of Quick Start, with the exact
  `python -m venv venv` commands and recovery guidance.

### Added

- `ghost version` now reads the installed package version via
  `importlib.metadata` (falls back to `1.0.1` when run from source), so the CLI
  can no longer drift from `pyproject.toml`.

### Verified

- Import matrix with `cv2` blocked: `ghost_cli` OK, `app.main` OK,
  `/api/ghost/execute_action` + `/api/ghost/operation` present, `/draw_*`
  absent (expected).
- v1.0.0 suites unaffected: 72/72 3D perception, 25/25 P1 operation tree,
  55/55 v19 security layers.

---

## [1.0.0] — 2026-11-28 · "Hands and Eyes, Finally Steady"

**First stable public release.** The engine that can see, type, drag, orbit —
and *refuse* — across 2D desktops and 3D viewports, verified end-to-end by
two industrial demos recorded live on real applications.

### Highlights

- **3D viewport perception (v0.20 P0/P1)**
  - `app/core/viewport.py`: GPU-aware window capture with automatic backend
    selection (Windows Graphics Capture → DXGI Desktop Duplication → mss),
    pixel-diff assertions (`expect_change`), and `wait_stable` for
    GL/DWM first-frame races.
  - Virtual keyboard channel that bypasses IME interception
    (`WM_KEYDOWN/WM_KEYUP` direct posting; `VK_PROCESSKEY 229` bypass proven
    on Tk / Win32 / SDL-OpenGL / background windows).
  - `drag` gains `button=middle|right`, `modifiers=[shift,ctrl,alt]` —
    the 3D orbit/pan primitives.
  - New `key` action (single-key virtual channel; never auto-degrades to
    physical because of IME).
- **UIA sensor (read-only)**: dedicated STA worker + hard timeout + circuit
  breaker; protected/private windows are refused *before* any UIA call.
  Menu bars, native EDIT/BUTTON are enumerable; 3D viewports are honestly
  empty (pure-vision boundary, proven by probes).
- **Operation Tree executor**: JSON-orchestrated sequences
  (`focus → orbit → key → assert`) with per-step gatekeeping — every input op
  still goes through `controller.run_action` (zero bypass), failure cleanup
  stack (`on_failure`), honest partial-execution reports.
  `POST /api/ghost/operation` + self-describing schema endpoint.
- **Industrial demos (live, uncut)**:
  - FreeCAD 1.1.4: parametric flange — sketch R50/R20 + 6×R5 bolt holes,
    Pad 10 mm, typed line-by-line; model-tree truth asserted via UIA.
  - Blender 4.5 LTS: `A/X` delete → UV Sphere → Array modifier with
    `count=5, offset=(2,0,0)` typed on the physical keyboard; quaternion
    telemetry confirms the orbit (67.9°) and the five-sphere array.
- **Safety moat (v0.19, unchanged and enforced)**: protected-window
  blacklist (`403 PROTECTED_WINDOW`), privacy tokens
  (`403 PRIVATE_WINDOW_FORBIDDEN`), read-only mode
  (`403 READ_ONLY_MODE`), UAC elevation = FATAL — all verified zero-input.

### Verification

- `test_v20_3d_perception.py` — **72/72** (Tk / OpenGL / Win32 / Blender live)
- `test_v20_p1_operation.py` — **25/25** (UIA sensor + operation tree)
- Regression: `test_v19_security_layers.py` **55/55**
- Probes (honest-failure evidence): IME interception 3/13 — only PostMessage
  passes; WGC-vs-mss-vs-PrintWindow capture matrix 11/11; UIA coverage 11/11.

### Assets

`docs/assets/`: `blender_auto_orbit.*`, `blender_array_demo.*`,
`freecad_flange_demo.*` — recorded by `scripts/record_*.py`, reproducible.

---

## [0.20.0-alpha] — 2026-11-24 → folded into 1.0.0

Exploration release: 3D viewport probes (21/14/11/11/7 pass), IME
interception matrix (only PostMessage passes), WGC capture backend,
UIA coverage matrix. All findings folded into the 1.0.0 stable contract.

## [0.19.0] — 2026-11-22

- Safety moat: hard-coded protected-window blacklist, read-only mode,
  full-screen ACCESS DENIED alert, concurrent 3-window test (16/16).
- Whitepaper generator → `docs/whitepaper_architecture.md`.

## [0.18.0] — 2026-11-20

- Chapter export for GhostTutor (`POST /api/ghost/chapter/export`),
  atomic inbox writer, e2e demo script (42/42).

## [0.17.0] — 2026-11-06

- Fine-grained hwnd window locks + 4-worker task pool.
- Virtual input channel (`channel=virtual`, PostMessage; zero physical-mouse
  movement, zero foreground steal) with 128px pixel/WM_GETTEXT verification
  and honest 409 on `virtual_fallback=false`.

## [0.15.0] — 2026-10-28

- System1 reflex brain (safety-gate auto-dismiss), platform abstraction
  (`app/platforms/`), self-evolving skill library (pynput recording +
  SQLite + gated replay).

## [0.14.0] — 2026-10-27

- Per-Monitor V2 DPI awareness; absolute→relative `mouse_event` pixel
  correction; mixed-DPI correctness.

## [0.13.0] — 2026-10

- CAD command-flow acceptance (self-built mini-CAD target, DXF/pixel/VLM
  triple verification, 28/28).

## [0.12.0] — 2026-10

- GUI RAG (OCR+CV+win32 element table → VLM picks `target_id`, 0 coordinate
  hallucination), Ghost Guard dynamic OCR click gate (409 PENDING_APPROVAL).

## [0.8.0 – 0.11.0] — 2026-09/10

- MCP Stdio server + multimodal perception backends (native / OCR / local
  Qwen2-VL 2B/7B GGUF), pixel-precision painting, trajectory compression.

## [0.5.0] — 2026-09

- Multi-agent task queue, web dashboard, official Python SDK.

## [0.4.1-rc1] — 2026-09

- First tagged public snapshot: execute_action pipeline, window locks,
  fail-safe corners, JSONL audit.

---

[1.0.0]: https://github.com/aliangmo2026/moray-ghost/releases/tag/v1.0.0
[0.19.0]: https://github.com/aliangmo2026/moray-ghost/releases/tag/v0.19.0
[0.17.0]: https://github.com/aliangmo2026/moray-ghost/releases/tag/v0.17.0
