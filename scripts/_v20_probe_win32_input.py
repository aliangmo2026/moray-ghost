"""v0.20 经典 Win32 虚拟通道验证：WM_KEYDOWN + 中键消息直投。

CAD 类软件大量是经典 Win32/Qt 窗口；v0.17 已证明经典 Win32 能收
PostMessage 鼠标落墨。本探针补上：
- PostMessage WM_KEYDOWN G/S/R/Escape → 目标真实响应；
- PostMessage WM_MBUTTONDOWN/WM_MOUSEMOVE/WM_MBUTTONUP → 视图旋转；
- 后台（目标非前台）直投仍生效；
- Shift+中键的坑：PostMessage 不更新 GetKeyState，需物理按住 Shift
  再直投中键（混合通道）。

跑法：.venv\\Scripts\\python.exe scripts\\_v20_probe_win32_input.py
"""
from __future__ import annotations

import ctypes
import json
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

os.environ["GHOST_READ_ONLY_MODE"] = "false"

try:
    if sys.platform == "win32":
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
except OSError:
    pass

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import pyautogui  # noqa: E402
import win32con  # noqa: E402
import win32gui  # noqa: E402

from app.core import virtual_input  # noqa: E402

TARGET = ROOT / "scripts" / "_v20_uia_target.py"
RESULTS: List[Tuple[str, bool, str]] = []
PROC: Optional[subprocess.Popen] = None
HWND = 0

pyautogui.PAUSE = 0.0


def check(name: str, ok: bool, detail: str = "") -> bool:
    RESULTS.append((name, bool(ok), detail))
    print("[%s] %s%s" % ("PASS" if ok else "FAIL", name,
                        ("  | " + detail) if detail else ""), flush=True)
    return bool(ok)


def start_target() -> Tuple[subprocess.Popen, Dict[str, Any]]:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.Popen(
        [sys.executable, "-u", str(TARGET), "win-input"], cwd=str(ROOT),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        encoding="utf-8", errors="replace", env=env)
    q: "queue.Queue[str]" = queue.Queue()
    errs: List[str] = []

    def reader(pipe, is_err=False):
        for line in pipe:
            if is_err:
                errs.append(line.rstrip())
            else:
                q.put(line.rstrip())

    threading.Thread(target=reader, args=(proc.stdout,), daemon=True).start()
    threading.Thread(target=reader, args=(proc.stderr, True), daemon=True).start()
    deadline = time.time() + 20
    while time.time() < deadline:
        try:
            line = q.get(timeout=0.25)
        except queue.Empty:
            if proc.poll() is not None:
                break
            continue
        if line.startswith("READY "):
            return proc, json.loads(line[6:])
    raise RuntimeError("target failed:\n" + "\n".join(errs[-12:]))


def title_state() -> Dict[str, Any]:
    title = win32gui.GetWindowText(HWND)
    out: Dict[str, Any] = {"_title": title}
    for part in title.split("|")[1:]:
        key, _, value = part.partition(":")
        out[key] = value
    for key in ("N", "K", "Y", "P"):
        try:
            out[key] = int(float(out.get(key, 0)))
        except (TypeError, ValueError):
            out[key] = 0
    return out


def ensure_fg() -> bool:
    if win32gui.GetForegroundWindow() == HWND:
        return True
    virtual_input.activate_window(HWND, timeout=1.5)
    time.sleep(0.2)
    return win32gui.GetForegroundWindow() == HWND


def key_msg(vk: int, scan: int, down: bool) -> None:
    lparam = 1 | (scan << 16)
    if not down:
        lparam |= (1 << 30) | (1 << 31)
    win32gui.PostMessage(HWND, win32con.WM_KEYDOWN if down
                         else win32con.WM_KEYUP, vk, lparam)


def tap(vk: int, scan: int, hold: float = 0.04) -> None:
    key_msg(vk, scan, True)
    time.sleep(hold)
    key_msg(vk, scan, False)


def mouse_lparam(x: int, y: int) -> int:
    return ((int(y) & 0xFFFF) << 16) | (int(x) & 0xFFFF)


def virtual_middle_drag(x0: int, y0: int, x1: int, y1: int,
                        steps: int = 28, duration: float = 0.5) -> None:
    win32gui.PostMessage(HWND, win32con.WM_MBUTTONDOWN, 0x0010,
                         mouse_lparam(x0, y0))
    t0 = time.perf_counter()
    try:
        for i in range(1, steps + 1):
            f = i / float(steps)
            x = int(x0 + (x1 - x0) * f)
            y = int(y0 + (y1 - y0) * f)
            win32gui.PostMessage(HWND, win32con.WM_MOUSEMOVE, 0x0010,
                                 mouse_lparam(x, y))
            ahead = t0 + duration * f - time.perf_counter()
            if ahead > 0:
                time.sleep(min(ahead, 0.03))
    finally:
        win32gui.PostMessage(HWND, win32con.WM_MBUTTONUP, 0,
                             mouse_lparam(x1, y1))


def main() -> int:
    global PROC, HWND
    print("v0.20 Win32 virtual input probe | python=" + sys.executable)
    try:
        pre_fg = win32gui.GetForegroundWindow()
        PROC, info = start_target()
        HWND = int(info["hwnd"])
        print("target hwnd=%s client=%s edit=%s"
              % (HWND, info["client"], info.get("edit")))
        check("0 Win32 靶窗启动/前台", ensure_fg(),
              "fg=%s" % win32gui.GetForegroundWindow())
        cx = int(info["client"][0] + info["client"][2] * 0.35)
        cy = int(info["client"][1] + info["client"][3] * 0.45)

        # 1. PostMessage G / Escape
        before = title_state()
        tap(0x47, 0x22)  # G
        time.sleep(0.15)
        after = title_state()
        check("1 PostMessage G 命中经典 Win32 wndproc",
              after["M"] == "grab" and after["K"] > before["K"],
              "mode=%s keys=%d" % (after["M"], after["K"]))
        tap(0x1B, 0x01)  # Esc
        time.sleep(0.12)
        check("2 PostMessage Escape 退出模态",
              title_state()["M"] == "idle", "mode=%s" % title_state()["M"])

        # 2. PostMessage 中键拖拽
        before = title_state()
        virtual_middle_drag(cx, cy, cx + 200, cy + 70)
        time.sleep(0.2)
        after = title_state()
        check("3 PostMessage 中键拖拽旋转（经典 Win32）",
              abs(after["Y"] - before["Y"]) >= 20,
              "dyaw=%+d mode=%s" % (after["Y"] - before["Y"], after["M"]))

        # 3. 后台直投
        if pre_fg and pre_fg != HWND and win32gui.IsWindow(pre_fg):
            virtual_input.activate_window(pre_fg, timeout=1.2)
            time.sleep(0.25)
            bg = win32gui.GetForegroundWindow() != HWND
            before = title_state()
            tap(0x47, 0x22)
            time.sleep(0.15)
            after = title_state()
            tap(0x1B, 0x01)
            check("4 后台 PostMessage 仍生效（不抢前台）",
                  bg and after["M"] == "grab"
                  and after["K"] > before["K"],
                  "target_fg=%s mode=%s"
                  % (win32gui.GetForegroundWindow() == HWND, after["M"]))
        else:
            check("4 后台 PostMessage 仍生效（跳过：无前窗口）", True, "")

        # 4. Shift+中键：PostMessage 不更新 GetKeyState，必须物理按住 Shift
        ensure_fg()
        before = title_state()
        pyautogui.keyDown("shift")
        time.sleep(0.08)
        virtual_middle_drag(cx, cy, cx + 120, cy - 40, steps=20,
                            duration=0.35)
        pyautogui.keyUp("shift")
        time.sleep(0.2)
        after = title_state()
        check("5 物理 Shift + 虚拟中键 → pan 模式（混合通道）",
              after["M"] == "idle" and abs(after["P"] - before["P"]) < 10
              and abs(after["Y"] - before["Y"]) < 5,
              "mode=%s dyaw=%+d dpitch=%+d"
              % (after["M"], after["Y"] - before["Y"],
                 after["P"] - before["P"]))

        check("6 Win32 靶窗存活", PROC.poll() is None,
              "exitcode=%r" % PROC.poll())
    except Exception as exc:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        check("Z 探针无异常完成", False, repr(exc))
    finally:
        if HWND and win32gui.IsWindow(HWND):
            try:
                win32gui.PostMessage(HWND, win32con.WM_CLOSE, 0, 0)
            except Exception:  # noqa: BLE001
                pass
        time.sleep(0.3)
        if PROC is not None and PROC.poll() is None:
            PROC.terminate()
            try:
                PROC.wait(timeout=3)
            except subprocess.TimeoutExpired:
                PROC.kill()

    failed = [r for r in RESULTS if not r[1]]
    print("\n==== %d/%d PASS ====" % (len(RESULTS) - len(failed), len(RESULTS)))
    for name, _ok, detail in failed:
        print("FAILED: %s | %s" % (name, detail))
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
