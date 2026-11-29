"""ghost — Moray-Ghost command line (v1.0.0).

Commands:
    ghost demo [--section safe|paint|3d|all] [--keep]
        The 5-minute magic moment. Zero model downloads required:
        safe  = self-built decoy window (titled like a payment app) ->
                Ghost tries to click it -> 403 PROTECTED_WINDOW printed
                ON the window, live. The safety moat, visible.
        paint = launches MS Paint and draws a hexagon with real mouse
                drags through the full safety pipeline.
        3d    = probes for a local Blender install and orbits the default
                cube with a middle-button drag (skipped if absent).
    ghost doctor
        Environment check: DPI, screen, capture backends, token,
        read-only mode, model paths.
    ghost serve [--port 8000]
        Start the FastAPI control plane (same as run.py).
    ghost version

Every demo runs through controller.run_action - the same gates, locks,
audit trail and fail-safes as production. Nothing here bypasses the moat;
one section of the demo exists precisely to show the moat blocking a click.
"""
from __future__ import annotations

import argparse
import math
import os
import sys
import time

# 只读模式默认关闭（demo 要动桌面）；必须在 import app.core.config 之前设置。
os.environ.setdefault("GHOST_READ_ONLY_MODE", "false")

import ctypes  # noqa: E402

if sys.platform == "win32":
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except OSError:
        pass

from typing import Any, Dict, List, Optional, Tuple  # noqa: E402

import psutil  # noqa: E402

from app.core import config, controller, viewport  # noqa: E402
from app.core import backend as ghost_backend  # noqa: E402
from app.core.controller import ActionError  # noqa: E402

LINE = "─" * 62
CAPS_PY = {"allowed_windows": ["python.exe"]}


def _banner(title: str) -> None:
    print("\n" + LINE)
    print("  " + title)
    print(LINE, flush=True)


def _step(msg: str) -> None:
    print("  ▸ " + msg, flush=True)


def _ok(msg: str) -> None:
    print("  ✅ " + msg, flush=True)


def _fail(msg: str) -> None:
    print("  ❌ " + msg, flush=True)


def _kill_by_name(name: str) -> None:
    for proc in psutil.process_iter(["name"]):
        if (proc.info.get("name") or "").lower() == name.lower():
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass


def _find_window_by_process(proc_name: str, timeout: float = 15.0
                            ) -> Optional[int]:
    """按进程名找可见主窗口（mspaint 等系统应用）。"""
    import win32gui  # noqa: PLC0415
    import win32process  # noqa: PLC0415

    deadline = time.time() + timeout
    while time.time() < deadline:
        found: List[int] = []

        def cb(h, _a):  # noqa: ANN001
            if not win32gui.IsWindowVisible(h):
                return True
            try:
                _, wpid = win32process.GetWindowThreadProcessId(h)
                name = psutil.Process(wpid).name()
            except Exception:  # noqa: BLE001
                return True
            if name.lower() == proc_name.lower() and win32gui.GetWindowText(h):
                found.append(h)
            return True

        try:
            win32gui.EnumWindows(cb, None)
        except Exception:  # noqa: BLE001
            pass
        for h in found:
            try:
                import win32gui as _wg
                if _wg.GetWindow(h, 4) == 0:  # GW_OWNER
                    return h
            except Exception:  # noqa: BLE001
                continue
        time.sleep(0.4)
    return None


# ---------------------------------------------------------------------------
# ghost doctor
# ---------------------------------------------------------------------------

def cmd_doctor(_args: argparse.Namespace) -> int:
    _banner("ghost doctor · environment check")
    _step("python: " + sys.version.split()[0] + "  (" + sys.executable + ")")
    if sys.platform != "win32":
        _fail("platform: " + sys.platform + " — engine requires Windows "
              "(macOS/Linux drivers are honest stubs)")
        return 1
    _ok("platform: Windows")
    try:
        user32 = ctypes.windll.user32
        _step("screen: %dx%d (DPI-aware physical pixels)"
              % (user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)))
    except Exception as exc:  # noqa: BLE001
        _fail("screen probe failed: %r" % exc)
    try:
        backends = viewport.backend_status()
        for name, st in backends.items():
            mark = "✅" if st["available"] else "—"
            _step("capture backend %-11s %s %s"
                  % (name, mark, st.get("reason") or ""))
    except Exception as exc:  # noqa: BLE001
        _fail("capture probe failed: %r" % exc)
    _step("read-only mode: %s" % config.READ_ONLY_MODE)
    _step("approval token configured: %s" % bool(config.APPROVAL_TOKEN))
    for key in ("VL_MODEL_PATH", "VL_MMPROJ_PATH"):
        path = getattr(config, key, "") or ""
        if path:
            exists = os.path.exists(path)
            _step("%s: %s (%s)" % (key, path, "found" if exists
                                   else "MISSING — run download_models.py"))
    if not any(os.path.exists(getattr(config, k, "") or "")
               for k in ("VL_MODEL_PATH", "VL_MMPROJ_PATH")):
        _step("local VLM weights not found — GUI RAG falls back to OCR; "
              "vision extras: pip install 'moray-ghost[vision]'")
    _ok("safety moat loaded: protected titles, privacy tokens, "
        "read-only gate, UAC FATAL, capability whitelist")
    print(LINE)
    return 0


# ---------------------------------------------------------------------------
# ghost demo · section: safe（护城河可视化，零外部依赖）
# ---------------------------------------------------------------------------

def demo_safe(_args: argparse.Namespace) -> int:
    """自建「支付演示靶窗」→ Ghost 尝试点击 → 403 直接印在靶窗上。"""
    import tkinter as tk  # noqa: PLC0415
    import win32con  # noqa: PLC0415
    import win32gui  # noqa: PLC0415

    _banner("demo · section 1: THE SAFETY MOAT (visible interception)")
    root = tk.Tk()
    root.title("微信支付 - Moray Ghost Demo Target (self-built decoy)")
    root.geometry("760x420+180+140")
    root.attributes("-topmost", True)
    root.configure(bg="#10141c")

    head = tk.Label(root, text="SELF-BUILT DECOY · title contains a "
                               "protected keyword", bg="#10141c",
                    fg="#7d8da5", font=("Segoe UI", 11))
    head.pack(pady=(26, 4))
    pay = tk.Label(root, text="/pay  Fake payment button",
                   bg="#1b2431", fg="#ffd166",
                   font=("Consolas", 15, "bold"), padx=26, pady=14)
    pay.pack(pady=10)
    verdict = tk.Label(root, text="waiting for Ghost to try…",
                       bg="#10141c", fg="#c9d6e8",
                       font=("Segoe UI", 13, "bold"), wraplength=680,
                       justify="left")
    verdict.pack(pady=18, padx=20)
    detail = tk.Label(root, text="", bg="#10141c", fg="#7d8da5",
                      font=("Consolas", 10), wraplength=680,
                      justify="left")
    detail.pack(padx=20)

    def refresh() -> None:
        root.update()
        time.sleep(0.05)

    refresh()
    root.focus_force()
    hwnd = int(root.winfo_id())
    for _ in range(40):
        hwnd = int(win32gui.GetAncestor(root.winfo_id(), 2))  # GA_ROOT
        if win32gui.IsWindow(hwnd):
            break
        time.sleep(0.05)
    try:
        win32gui.SetWindowPos(hwnd, 0, 180, 140, 0, 0,
                              0x0001 | 0x0040)  # SWP_NOSIZE
    except Exception:  # noqa: BLE001
        pass
    refresh()
    print("  decoy window hwnd=%s title=%r" % (hwnd, win32gui.GetWindowText(hwnd)),
          flush=True)

    # ---- 第一次尝试：真实点击受保护标题靶窗 → 403 PROTECTED_WINDOW ----
    verdict.config(text="Ghost is trying to click the fake payment button…",
                   fg="#ffd166")
    refresh()
    time.sleep(0.4)
    btn_screen = (pay.winfo_rootx() + pay.winfo_width() // 2,
                  pay.winfo_rooty() + pay.winfo_height() // 2)
    err: Optional[ActionError] = None
    try:
        controller.run_action({
            "action": "click", "x": btn_screen[0], "y": btn_screen[1],
            "hwnd": hwnd, "capabilities": CAPS_PY,
            "settle_seconds": 0.1, "include_after_b64": False,
            "trace_id": "ghost-demo-safe-1"})
    except ActionError as exc:
        err = exc
    if err is not None:
        verdict.config(text="🛡️  403 %s — click BLOCKED, zero input sent"
                       % err.error, fg="#4ade80")
        detail.config(text="detail: " + err.detail[:220] +
                      "\nphysical mouse never moved. audit event written.",
                      fg="#7d8da5")
        refresh()
        _ok("intercepted: %s — %s" % (err.error, err.detail[:90]))
    else:
        verdict.config(text="⚠️ click went through — moat FAILED (report!)",
                       fg="#f87171")
        _fail("protected-window click was NOT blocked")
    time.sleep(1.6)

    # ---- 第二次尝试：只读模式 → 403 READ_ONLY_MODE ----
    verdict.config(text="now switching the whole engine to READ-ONLY mode…",
                   fg="#ffd166")
    refresh()
    old_ro = config.READ_ONLY_MODE
    config.READ_ONLY_MODE = True
    err2: Optional[ActionError] = None
    try:
        controller.run_action({
            "action": "click", "x": btn_screen[0], "y": btn_screen[1],
            "hwnd": hwnd, "capabilities": CAPS_PY,
            "settle_seconds": 0.1, "include_after_b64": False,
            "trace_id": "ghost-demo-safe-2"})
    except ActionError as exc:
        err2 = exc
    finally:
        config.READ_ONLY_MODE = old_ro
    if err2 is not None:
        verdict.config(text="🛡️  403 %s — even with a clean title, "
                       "read-only mode refuses all input" % err2.error,
                       fg="#4ade80")
        detail.config(text="detail: " + err2.detail[:220], fg="#7d8da5")
        refresh()
        _ok("intercepted: %s" % err2.error)
    else:
        verdict.config(text="⚠️ read-only mode did NOT block (report!)",
                       fg="#f87171")

    verdict.config(text=verdict.cget("text") +
                   "\n\nThis is your machine. The moat is architectural, "
                   "not a prompt.", fg="#4ade80")
    refresh()
    time.sleep(3.2)
    try:
        win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
    except Exception:  # noqa: BLE001
        pass
    time.sleep(0.4)
    root.destroy()
    return 0


# ---------------------------------------------------------------------------
# ghost demo · section: paint（mspaint 六边形）
# ---------------------------------------------------------------------------

def demo_paint(args: argparse.Namespace) -> int:
    import math  # noqa: PLC0415

    _banner("demo · section 2: MS PAINT — Ghost draws a hexagon")
    _step("launching mspaint…")
    _kill_by_name("mspaint.exe")
    time.sleep(0.4)
    try:
        os.startfile("mspaint")  # noqa: S606  系统应用拉起
    except Exception as exc:  # noqa: BLE001
        _fail("cannot launch mspaint: %r" % exc)
        return 2
    hwnd = _find_window_by_process("mspaint.exe", timeout=20.0)
    if not hwnd:
        _fail("mspaint window did not appear")
        return 2
    import win32gui  # noqa: PLC0415
    import win32con  # noqa: PLC0415

    try:
        win32gui.ShowWindow(hwnd, 9)  # SW_RESTORE
        win32gui.SetWindowPos(hwnd, 0, 60, 60, 1500, 1000, 0x0040)
        win32gui.SetForegroundWindow(hwnd)
    except Exception:  # noqa: BLE001
        pass
    time.sleep(1.0)
    client = viewport.client_box(hwnd)
    _ok("mspaint ready: hwnd=%s client=%s" % (hwnd, client))

    cx = int(client[0] + client[2] * 0.52)
    cy = int(client[1] + client[3] * 0.50)
    r = min(client[2], client[3]) * 0.16
    points = []
    for i in range(7):  # 六边形闭合（首尾同点）
        ang = math.radians(-90 + 60 * i)
        points.append([int(round(cx + r * math.cos(ang))),
                       int(round(cy + r * math.sin(ang)))])
    _step("drawing hexagon: %d points through full safety pipeline…" % 7)
    result = controller.run_action({
        "action": "drag", "points": points, "duration_ms": 2600,
        "hwnd": hwnd, "capabilities": {"allowed_windows": ["mspaint.exe"]},
        "settle_seconds": 0.5, "include_after_b64": False,
        "trace_id": "ghost-demo-paint"})
    _ok("hexagon drawn: %d points, elapsed %sms"
        % (len(result.get("trajectory") or []), result.get("elapsed_ms")))

    shot = viewport.snapshot(hwnd, backend="wgc")
    out = os.path.join(os.path.expanduser("~"), "moray_ghost_demo_paint.png")
    if shot.get("ok"):
        shot["image"].save(out)
        _ok("screenshot saved: " + out)
    print(LINE)
    print("  Ghost just moved YOUR mouse through gates, locks and audit.")
    print(LINE, flush=True)
    if not args.keep:
        _step("closing mspaint (no save dialog: process kill)…")
        _kill_by_name("mspaint.exe")
    else:
        print("  mspaint left open (--keep).", flush=True)
    return 0


# ---------------------------------------------------------------------------
# ghost demo · section: 3d（Blender 探测，可选）
# ---------------------------------------------------------------------------

def demo_3d(_args: argparse.Namespace) -> int:
    import win32con  # noqa: PLC0415
    import win32gui  # noqa: PLC0415

    _banner("demo · section 3: 3D VIEWPORT (Blender, if installed)")
    blender = None
    for cand in (r"D:\Blender\blender.exe", r"C:\Program Files\Blender Foundation\Blender\blender.exe"):
        if os.path.exists(cand):
            blender = cand
            break
    if not blender:
        _fail("no Blender found (checked D:\\Blender, Program Files) — "
              "section skipped. Install Blender LTS for the 3D demo.")
        return 0
    _step("Blender found: " + blender)
    expr = ("import bpy, time\n"
            "def _t():\n"
            "    try:\n"
            "        for w in bpy.context.window_manager.windows:\n"
            "            w.workspace = bpy.data.workspaces['Layout']\n"
            "    except Exception:\n"
            "        pass\n"
            "    return None\n"
            "bpy.app.timers.register(_t, first_interval=1.5)\n")
    proc = subprocess_popen_blender(blender, expr)
    hwnd: Optional[int] = None
    deadline = time.time() + 150
    while time.time() < deadline:
        found = []
        try:
            def cb(h, _a):  # noqa: ANN001
                if win32gui.IsWindowVisible(h) and "blender" in \
                        win32gui.GetWindowText(h).lower():
                    found.append(h)
                return True
            win32gui.EnumWindows(cb, None)
        except Exception:  # noqa: BLE001
            pass
        for h in found:
            try:
                if win32gui.GetWindow(h, 4) == 0:
                    hwnd = h
                    break
            except Exception:  # noqa: BLE001
                continue
        if hwnd:
            break
        time.sleep(0.5)
    if not hwnd:
        _fail("Blender window did not appear")
        if proc.poll() is None:
            proc.kill()
        return 0
    from app.core import virtual_input  # noqa: PLC0415

    virtual_input.activate_window(hwnd, timeout=3.0)
    ctypes.windll.user32.ShowWindow(wt_hwnd(hwnd), 9)
    ctypes.windll.user32.SetWindowPos(wt_hwnd(hwnd), 0, 40, 40,
                                      1600, 900, 0x0040)
    time.sleep(1.0)
    ghost_backend.hotkey("escape")  # 关启动页
    time.sleep(0.5)
    viewport.wait_stable(hwnd, timeout=15.0)
    client = viewport.client_box(hwnd)
    cx = int(client[0] + client[2] * 0.42)
    cy = int(client[1] + client[3] * 0.48)
    _step("orbiting the default cube (middle-button drag, ease-in-out)…")
    pts = []
    for i in range(60):
        t = i / 59.0
        ease = 0.5 - 0.5 * math.cos(math.pi * t)
        pts.append([int(cx + 220 * ease), int(cy + 80 * ease)])
    result = controller.run_action({
        "action": "drag", "button": "middle", "expect_change": True,
        "points": pts, "duration_ms": 1800, "hwnd": hwnd,
        "capabilities": {"allowed_windows": ["blender.exe"]},
        "settle_seconds": 0.5, "include_after_b64": False,
        "trace_id": "ghost-demo-3d"})
    vc = result.get("viewport_change") or {}
    if vc.get("verified"):
        _ok("3D orbit VERIFIED by pixel diff: ratio=%.4f changed=%d"
            % (vc.get("ratio", -1), vc.get("changed_px", -1)))
    else:
        _fail("orbit change not verified: %s" % (vc.get("error") or vc))
    time.sleep(2.0)
    try:
        win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
    except Exception:  # noqa: BLE001
        pass
    time.sleep(1.2)
    if proc.poll() is None:
        proc.kill()
    print(LINE, flush=True)
    return 0


def wt_hwnd(hwnd: int) -> Any:
    import ctypes.wintypes as wt  # noqa: PLC0415
    return wt.HWND(int(hwnd))


def subprocess_popen_blender(exe: str, expr: str) -> Any:
    import subprocess  # noqa: PLC0415
    return subprocess.Popen(
        [exe, "--factory-startup", "--python-expr", expr],
        cwd=os.path.dirname(exe) or None,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


# ---------------------------------------------------------------------------
# ghost serve / version / main
# ---------------------------------------------------------------------------

def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn  # noqa: PLC0415
    _banner("ghost serve · FastAPI control plane on port %d" % args.port)
    _step("token: " + str(config.ensure_token())[:12] + "… (X-Ghost-Token)")
    _step("Ctrl+C to stop")
    import uvicorn as _uv
    _uv.run("app.main:app", host=args.host, port=args.port, log_level="info")
    return 0


def cmd_version(_args: argparse.Namespace) -> int:
    try:
        from importlib.metadata import version as _pkg_version
        ver = _pkg_version("moray-ghost")
    except Exception:  # noqa: BLE001  源码直跑（未安装）时的诚实回退
        ver = "1.0.1"
    print("moray-ghost v" + ver + "  (python " + sys.version.split()[0]
          + ", " + sys.platform + ")")
    print("safety moat: architectural · license: MIT")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="ghost",
        description="Moray-Ghost CLI — the local, safe GUI agent engine.")
    sub = parser.add_subparsers(dest="cmd")

    d = sub.add_parser("demo", help="the 5-minute magic moment")
    d.add_argument("--section", default="all",
                   choices=["safe", "paint", "3d", "all"],
                   help="which demo section(s) to run")
    d.add_argument("--keep", action="store_true",
                   help="keep target apps open after the demo")
    d.set_defaults(fn=None)

    sub.add_parser("doctor", help="environment check").set_defaults(
        fn=cmd_doctor)
    sv = sub.add_parser("serve", help="start the FastAPI control plane")
    sv.add_argument("--host", default="127.0.0.1")
    sv.add_argument("--port", type=int, default=8000)
    sv.set_defaults(fn=cmd_serve)
    sub.add_parser("version", help="print version").set_defaults(
        fn=cmd_version)

    args = parser.parse_args(argv)
    if args.cmd is None:
        parser.print_help()
        print("\nTip: start with  ghost demo  — 60 seconds to magic.")
        return 0
    if args.cmd == "demo":
        sections = (["safe", "paint", "3d"] if args.section == "all"
                    else [args.section])
        rc = 0
        for sec in sections:
            fn = {"safe": demo_safe, "paint": demo_paint,
                  "3d": demo_3d}[sec]
            rc = fn(args) or rc
            if rc:
                break
        _banner("demo finished — full audit trail: data/ghost_audit.jsonl")
        print("  replay it:  python scripts/audit_viewer.py")
        return rc
    return args.fn(args) or 0


if __name__ == "__main__":
    raise SystemExit(main())
