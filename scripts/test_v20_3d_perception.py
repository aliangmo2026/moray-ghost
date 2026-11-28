"""v0.20 3D 视口空间感知原语验收。

覆盖：
  A 单元：VK 表 / viewport.diff / verify_change / masks / 后端探测。
  B 虚拟键直投（Tk 3D 靶窗）：virtual_key 序列、后台直投、组合键、controller
    全管道 action=key channel=virtual（绕过中文 IME 的 229 拦截）。
  C 中键拖拽：Win32 靶窗虚拟中键、controller drag button=middle 双通道、
    物理 Shift+中键混合、虚拟无效果自动降级 physical、fallback=false 诚实 409。
  D OpenGL 实弹：WGC 截图、wait_stable、物理 orbit + expect_change 断言、
    虚拟键模态 G X 1 0 Enter、后台键、UIA 空壳、require 409。
  E 安全门禁（monkeypatch，零输入）。
  F Blender 4.5 LTS 实弹（可选）：真机 orbit + bpy 定时器 stdout 四元数遥测。

诚实边界：F 部分虚拟键（G/S/R）在 Blender GHOST 窗口上的效果只记录不硬断言
（Blender 不经 UIA 暴露内部状态）；物理 orbit 是硬断言。

跑法：.venv\\Scripts\\python.exe scripts\\test_v20_3d_perception.py
"""
from __future__ import annotations

import ctypes
import json
import math
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

os.environ["GHOST_READ_ONLY_MODE"] = "false"  # 必须在 import app.core.config 之前

try:
    if sys.platform == "win32":
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
except OSError:
    pass

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402,F401  diff 单元测试对比基准
import pyautogui  # noqa: E402
import win32con  # noqa: E402
import win32gui  # noqa: E402
import win32process  # noqa: E402
from PIL import Image  # noqa: E402

from app.core import (  # noqa: E402
    backend as ghost_backend,
    config,
    controller,
    privacy as privacy_mod,
    safety_gate,
    viewport,
    virtual_input,
    window_locator,
)
from app.core.virtual_input import VirtualInputError  # noqa: E402

DATA = ROOT / "data"
RESULTS: List[Tuple[str, bool, str]] = []
PROCS: List[subprocess.Popen] = []
PY = sys.executable

pyautogui.PAUSE = 0.0

CAPS_PY = {"allowed_windows": ["python.exe", "blender.exe"]}
CAPS_BLENDER = {"allowed_windows": ["blender.exe"]}
TK_TARGET = ROOT / "scripts" / "_v20_3d_target.py"
GL_TARGET = ROOT / "scripts" / "_v20_gl_target.py"
WIN_TARGET = ROOT / "scripts" / "_v20_uia_target.py"
BLENDER_EXE = Path(os.getenv("GHOST_BLENDER_EXE", r"D:\Blender\blender.exe"))

V20_STATE_PREFIX = "V20STATE "


def check(name: str, ok: bool, detail: str = "") -> bool:
    RESULTS.append((name, bool(ok), detail))
    print("[%s] %s%s" % ("PASS" if ok else "FAIL", name,
                        ("  | " + detail) if detail else ""), flush=True)
    return bool(ok)


# ---------------------------------------------------------------------------
# 夹具
# ---------------------------------------------------------------------------

def start_fixture(script: Path, stem: str,
                  extra: Optional[List[str]] = None
                  ) -> Tuple[subprocess.Popen, Dict[str, Any], Path]:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["GHOST_READ_ONLY_MODE"] = "false"
    log = DATA / ("_v20_%s.jsonl" % stem)
    try:
        log.unlink()
    except FileNotFoundError:
        pass
    args = [PY, "-u", str(script), stem, str(log)] + (extra or [])
    proc = subprocess.Popen(args, cwd=str(ROOT), stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True,
                            encoding="utf-8", errors="replace", env=env)
    PROCS.append(proc)
    q: "queue.Queue[str]" = queue.Queue()
    errs: List[str] = []

    def reader(pipe, is_err=False):  # noqa: ANN001
        for line in pipe:
            if is_err:
                errs.append(line.rstrip())
            else:
                q.put(line.rstrip())

    threading.Thread(target=reader, args=(proc.stdout,), daemon=True).start()
    threading.Thread(target=reader, args=(proc.stderr, True), daemon=True).start()
    deadline = time.time() + 30
    while time.time() < deadline:
        try:
            line = q.get(timeout=0.25)
        except queue.Empty:
            if proc.poll() is not None:
                break
            continue
        if line.startswith("READY "):
            return proc, json.loads(line[6:]), log
    raise RuntimeError("%s fixture failed:\n%s"
                       % (script.name, "\n".join(errs[-15:])))


def stop_target(info: Optional[Dict[str, Any]]) -> None:
    if not info:
        return
    hwnd = int(info.get("hwnd") or 0)
    if hwnd and win32gui.IsWindow(hwnd):
        try:
            win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
        except Exception:  # noqa: BLE001
            pass
    time.sleep(0.35)


def close_procs() -> None:
    for proc in PROCS:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()


def ensure_fg(hwnd: int, timeout: float = 2.0) -> bool:
    if win32gui.GetForegroundWindow() == hwnd:
        return True
    virtual_input.activate_window(hwnd, timeout=timeout)
    deadline = time.time() + timeout
    while time.time() < deadline:
        if win32gui.GetForegroundWindow() == hwnd:
            return True
        time.sleep(0.05)
    return False


def parse_title(hwnd: int) -> Dict[str, Any]:
    fields: Dict[str, Any] = {"_title": win32gui.GetWindowText(hwnd)}
    for part in fields["_title"].split("|")[1:]:
        key, _, value = part.partition(":")
        fields[key] = value
    for key in ("Y", "P", "RN", "MN", "GN", "F", "K", "IG", "SV", "CN", "CM"):
        try:
            fields[key] = int(float(fields.get(key, 0)))
        except (TypeError, ValueError):
            fields[key] = 0
    for key in ("XF", "PV"):
        try:
            fields[key] = float(fields.get(key, 0))
        except (TypeError, ValueError):
            fields[key] = 0.0
    try:
        fields["PANX"] = float(str(fields.get("X", "0,0")).split(",")[0])
    except (TypeError, ValueError):
        fields["PANX"] = 0.0
    return fields


def viewport_center(client: List[int]) -> Tuple[int, int]:
    return (int(client[0] + client[2] * 0.5), int(client[1] + client[3] * 0.5))


def quat_angle_deg(q1: List[float], q2: List[float]) -> float:
    """两个 [w,x,y,z] 四元数之间的旋转角（度）。"""
    dot = sum(a * b for a, b in zip(q1, q2))
    dot = max(-1.0, min(1.0, abs(dot)))
    return math.degrees(2.0 * math.acos(dot))


class monkeypatch_window_info:
    """临时替换 safety_gate.window_info（controller 锁前/锁内两处都读它）。"""

    def __init__(self, info: Optional[Dict[str, Any]]):
        self._info = info
        self._orig: Any = None

    def __enter__(self):
        self._orig = safety_gate.window_info
        safety_gate.window_info = (
            lambda hwnd, _info=self._info: dict(_info, hwnd=int(hwnd))
            if _info else None)
        return self

    def __exit__(self, *_a):
        safety_gate.window_info = self._orig
        return False


def expect_error(fn, exc_type) -> Tuple[bool, str]:
    try:
        fn()
        return False, "no error raised"
    except exc_type as exc:
        return True, type(exc).__name__ + ": " + str(exc)[:110]
    except Exception as exc:  # noqa: BLE001
        return False, "wrong error: " + type(exc).__name__ + ": " + str(exc)[:110]


# ---------------------------------------------------------------------------
# A 单元：VK 表 / diff / verify / 后端
# ---------------------------------------------------------------------------

def part_a() -> None:
    print("\n-- A 单元：VK 表 / diff / verify_change / 后端探测 --")
    vk = virtual_input.VK_SCAN
    letters_ok = all(c in vk for c in "abcdefghijklmnopqrstuvwxyz")
    digits_ok = all(str(d) in vk for d in range(10))
    meta_ok = all(k in vk for k in ("enter", "escape", "tab", "space",
                                    "backspace", "shift", "ctrl", "alt"))
    check("A1 VK 表覆盖字母/数字/元键", letters_ok and digits_ok and meta_ok,
          "entries=%d" % len(vk))
    check("A2 VK 表规模 >= 80", len(vk) >= 80, "entries=%d" % len(vk))
    try:
        virtual_input.validate_key_name("nope")
        check("A3 未知键名诚实拒绝", False, "no error")
    except VirtualInputError as exc:
        check("A3 未知键名诚实拒绝", exc.code == "VIRTUAL_UNKNOWN_KEY",
              exc.code)

    base = Image.new("RGB", (120, 90), (30, 34, 40))
    d0 = viewport.diff_images(base, base.copy())
    check("A4 diff：相同图 ratio=0", d0["ratio"] == 0.0,
          "ratio=%.5f" % d0["ratio"])

    changed = base.copy()
    for x in range(40, 80):
        for y in range(30, 60):
            changed.putpixel((x, y), (200, 210, 220))
    d1 = viewport.diff_images(base, changed)
    check("A5 diff：块变化被检出", d1["ratio"] > 0.08 and d1["changed_px"] > 800,
          "ratio=%.4f changed=%d" % (d1["ratio"], d1["changed_px"]))
    v1 = viewport.verify_change({"ok": True, "image": base, "backend": "unit"},
                                {"ok": True, "image": changed,
                                 "backend": "unit"})
    check("A6 verify_change 判定 verified", v1["available"] and v1["verified"],
          "verified=%s ratio=%.4f" % (v1["verified"], v1["ratio"]))

    tiny = base.copy()
    for x in range(10, 13):
        for y in range(10, 13):
            tiny.putpixel((x, y), (200, 210, 220))
    v2 = viewport.verify_change(
        {"ok": True, "image": base, "backend": "unit"},
        {"ok": True, "image": tiny, "backend": "unit"},
        min_changed_px=800, min_ratio=0.05)
    check("A7 verify_change：低于阈值不 verified",
          v2["available"] and not v2["verified"],
          "ratio=%.5f" % v2["ratio"])

    masked = viewport.diff_images(base, changed, masks=[(35, 25, 50, 40)])
    check("A8 masks 区域被忽略", masked["ratio"] == 0.0,
          "ratio=%.5f" % masked["ratio"])

    v3 = viewport.verify_change(
        {"ok": False, "error": "WGC_NO_FRAME", "backend": "wgc"},
        {"ok": True, "image": changed, "backend": "wgc"})
    check("A9 verify_change：抓不到帧如实 available=False",
          not v3["available"] and not v3["verified"],
          "error=%s" % v3.get("error"))

    status = viewport.backend_status()
    check("A10 后端探测：wgc 可用", status["wgc"]["available"],
          json.dumps({k: v["available"] for k, v in status.items()}))

    bad = viewport.snapshot(0)
    check("A11 snapshot：非法 hwnd 诚实报错",
          not bad["ok"] and bad["error"] == "VIEWPORT_BAD_HWND", bad["error"])
    bad2 = viewport.snapshot(123456, backend="nope")
    check("A12 snapshot：非法后端/窗口诚实报错",
          not bad2["ok"] and bad2["error"] in ("VIEWPORT_BAD_BACKEND",
                                               "VIEWPORT_WINDOW_GONE"),
          bad2["error"])


# ---------------------------------------------------------------------------
# B 虚拟键直投（Tk 靶窗）
# ---------------------------------------------------------------------------

def part_b(hwnd: int, client: List[int], bg_hwnd: Optional[int] = None) -> None:
    print("\n-- B 虚拟键直投（Tk 3D 靶窗，绕过 IME） --")
    ensure_fg(hwnd)
    cx, cy = viewport_center(client)
    pyautogui.moveTo(cx, cy)
    pyautogui.click()
    time.sleep(0.15)

    before = parse_title(hwnd)
    meta = virtual_input.virtual_key(hwnd, "g", hold_ms=30)
    time.sleep(0.2)
    after = parse_title(hwnd)
    check("B1 virtual_key g → 模态启动",
          meta["vk"] == 0x47 and after["M"] == "grab"
          and after["K"] > before["K"],
          "vk=0x%X mode=%s" % (meta["vk"], after["M"]))
    virtual_input.virtual_key(hwnd, "escape")
    time.sleep(0.12)

    before = parse_title(hwnd)
    m_seq = virtual_input.virtual_key_sequence(
        hwnd, ["r", "x", "4", "5", "enter"], interval_ms=25, hold_ms=25)
    time.sleep(0.3)
    after = parse_title(hwnd)
    check("B2 键序列 R X 4 5 Enter 精确提交",
          m_seq["sent"] == ["r", "x", "4", "5", "enter"]
          and abs(after["XF"] - 45.0) < 0.01
          and after["CM"] > before["CM"],
          "XF=%.2f sent=%s" % (after["XF"], m_seq["sent"]))

    before = parse_title(hwnd)
    virtual_input.virtual_key(hwnd, "g")
    time.sleep(0.12)
    virtual_input.virtual_key(hwnd, "escape")
    time.sleep(0.15)
    after = parse_title(hwnd)
    check("B3 Escape 取消模态", after["CN"] > before["CN"]
          and after["M"] == "idle", "cancels=%d" % after["CN"])

    # 后台直投：Tk 持前台，把键投给非前台的伙伴靶窗（经典 Win32 直投
    # wndproc，不经过焦点门）。Tk 8.6 失焦时会忽略投递键（本轮实证），
    # SDL/Blender 类直消费 wndproc 的应用不受影响——目标侧差异如实区分。
    if bg_hwnd and win32gui.IsWindow(int(bg_hwnd)):
        ensure_fg(hwnd)  # Tk 保持前台；伙伴窗口处于后台
        time.sleep(0.1)
        bg = win32gui.GetForegroundWindow() != int(bg_hwnd)
        before = parse_title(int(bg_hwnd))
        virtual_input.virtual_key(bg_hwnd, "g")
        time.sleep(0.2)
        after = parse_title(int(bg_hwnd))
        virtual_input.virtual_key(bg_hwnd, "escape")
        time.sleep(0.1)
        check("B4 后台直投（目标非前台）→ 经典 Win32 响应",
              bg and after["M"] == "grab" and after["K"] > before["K"],
              "partner_fg=%s mode=%s"
              % (win32gui.GetForegroundWindow() == int(bg_hwnd),
                 after["M"]))
        # Tk 失焦差异：目标在前台时收投递键、失焦时忽略（Tk 焦点门，
        # 诚实记录，不算通道失败——D9 已证 SDL 类后台可用）
        virtual_input.activate_window(int(bg_hwnd), timeout=1.5)
        time.sleep(0.25)
        tk_bg = win32gui.GetForegroundWindow() != hwnd
        before = parse_title(hwnd)
        virtual_input.virtual_key(hwnd, "g")
        time.sleep(0.2)
        after = parse_title(hwnd)
        virtual_input.virtual_key(hwnd, "escape")
        time.sleep(0.1)
        check("B4b Tk 失焦忽略投递键（目标侧差异，如实记录）",
              tk_bg and after["M"] != "grab",
              "tk_fg=%s mode=%s (Tk 8.6 焦点门)"
              % (win32gui.GetForegroundWindow() == hwnd, after["M"]))
        ensure_fg(hwnd)
    else:
        check("B4 后台直投（跳过：无伙伴靶窗）", True, "")
        check("B4b Tk 失焦差异（跳过）", True, "")

    # 混合修饰键：物理按住 Ctrl（PostMessage 不改 GetKeyState——Tk 读物理
    # 键状态补 state 掩码）+ 虚拟 's' 直投。
    before = parse_title(hwnd)
    pyautogui.keyDown("ctrl")
    time.sleep(0.08)
    try:
        m_combo = virtual_input.virtual_key(hwnd, "s", hold_ms=40)
    finally:
        pyautogui.keyUp("ctrl")
    time.sleep(0.2)
    after = parse_title(hwnd)
    check("B5 物理 Ctrl + 虚拟 s → Ctrl+S（混合修饰键）",
          m_combo["key"] == "s" and after["SV"] > before["SV"],
          "saves=%d" % after["SV"])

    before = parse_title(hwnd)
    m_many = virtual_input.virtual_key_sequence(
        hwnd, list("gx123456789012"), interval_ms=12, hold_ms=10)
    time.sleep(0.2)
    after = parse_title(hwnd)
    delta = after["K"] - before["K"]
    check("B6 12ms 连发 14 键无丢失", delta == 14,
          "received=%d" % delta)
    virtual_input.virtual_key(hwnd, "escape")
    time.sleep(0.1)

    ok, detail = expect_error(lambda: virtual_input.virtual_key(hwnd, "nope"),
                              VirtualInputError)
    check("B7 unknown key → VIRTUAL_UNKNOWN_KEY", ok, detail)
    ok, detail = expect_error(
        lambda: virtual_input.virtual_hotkey(hwnd, "ctrl+win+x"),
        VirtualInputError)
    check("B8 组合键含未知键名诚实拒绝", ok, detail)

    # controller 全管道：action=key channel=virtual
    caps = dict(CAPS_PY)
    before = parse_title(hwnd)
    r1 = controller.run_action({
        "action": "key", "text": "g", "channel": "virtual", "hwnd": hwnd,
        "capabilities": caps, "settle_seconds": 0.15,
        "include_after_b64": False, "trace_id": "tr-v20-key1"})
    time.sleep(0.15)
    after = parse_title(hwnd)
    check("B9 controller key(virtual) g → 模态启动",
          r1.get("ok") and r1.get("channel") == "virtual"
          and after["M"] == "grab"
          and (r1.get("virtual") or {}).get("op") == "key",
          "mode=%s channel=%s" % (after["M"], r1.get("channel")))
    for k in ("escape", "r", "x", "4", "5", "enter"):
        controller.run_action({
            "action": "key", "text": k, "channel": "virtual", "hwnd": hwnd,
            "capabilities": caps, "settle_seconds": 0.12,
            "include_after_b64": False, "trace_id": "tr-v20-key2"})
    time.sleep(0.25)
    after = parse_title(hwnd)
    check("B10 controller key 序列 R X 4 5 Enter → XF=45",
          abs(after["XF"] - 45.0) < 0.01, "XF=%.2f" % after["XF"])
    check("B11 key 不触发虚拟降级（IME 保护）",
          "fallback_from_virtual" not in r1
          and (r1.get("virtual") or {}).get("fallback") is False,
          json.dumps(r1.get("virtual") or {}, ensure_ascii=False)[:120])


# ---------------------------------------------------------------------------
# C 中键拖拽（Win32 靶窗 + Tk 靶窗）
# ---------------------------------------------------------------------------

def part_c(tk: Tuple[int, List[int]], win: Tuple[int, List[int]]) -> None:
    print("\n-- C 中键拖拽（虚拟/物理/混合/降级） --")
    tk_hwnd, tk_client = tk
    win_hwnd, win_client = win
    caps = dict(CAPS_PY)

    # C1 虚拟中键拖拽（经典 Win32 wndproc）
    ensure_fg(win_hwnd)
    wcx, wcy = viewport_center(win_client)
    before = parse_title(win_hwnd)
    m = virtual_input.virtual_middle_drag(
        win_hwnd, [[wcx, wcy], [wcx + 180, wcy + 60], [wcx + 220, wcy + 80]],
        duration_ms=350)
    time.sleep(0.25)
    after = parse_title(win_hwnd)
    check("C1 虚拟中键拖拽旋转（经典 Win32）",
          abs(after["Y"] - before["Y"]) >= 20 and m["button"] == "middle"
          and m["messages_posted"] >= 5,
          "dyaw=%+d posted=%d" % (after["Y"] - before["Y"],
                                  m["messages_posted"]))

    # C2 controller drag(virtual, button=middle)
    before = parse_title(win_hwnd)
    r = controller.run_action({
        "action": "drag", "channel": "virtual", "button": "middle",
        "points": [[wcx, wcy], [wcx + 160, wcy + 50]],
        "duration_ms": 300, "hwnd": win_hwnd, "capabilities": caps,
        "settle_seconds": 0.2, "include_after_b64": False,
        "trace_id": "tr-v20-vmid"})
    time.sleep(0.2)
    after = parse_title(win_hwnd)
    check("C2 controller 虚拟中键拖拽（drag button=middle）",
          r.get("ok") and abs(after["Y"] - before["Y"]) >= 15
          and (r.get("channel") == "virtual"
               or r.get("fallback_from_virtual") is True),
          "channel=%s dyaw=%+d"
          % (r.get("channel"), after["Y"] - before["Y"]))

    # C3 混合：物理 Shift 按住 + 虚拟中键 → pan（不旋转）
    ensure_fg(win_hwnd)
    before = parse_title(win_hwnd)
    pyautogui.keyDown("shift")
    time.sleep(0.08)
    try:
        m = virtual_input.virtual_middle_drag(
            win_hwnd, [[wcx, wcy], [wcx + 120, wcy - 40]],
            duration_ms=250)
    finally:
        pyautogui.keyUp("shift")
    time.sleep(0.25)
    after = parse_title(win_hwnd)
    check("C3 物理 Shift + 虚拟中键 = pan（yaw 不动）",
          abs(after["Y"] - before["Y"]) <= 2
          and abs(after["P"] - before["P"]) <= 2
          and m["messages_posted"] >= 4,
          "dyaw=%+d dpitch=%+d"
          % (after["Y"] - before["Y"], after["P"] - before["P"]))

    # C4 物理中键拖拽（Tk 靶窗）
    ensure_fg(tk_hwnd)
    tcx, tcy = viewport_center(tk_client)
    before = parse_title(tk_hwnd)
    r = controller.run_action({
        "action": "drag", "button": "middle",
        "points": [[tcx, tcy], [tcx + 200, tcy + 70]],
        "duration_ms": 500, "hwnd": tk_hwnd, "capabilities": caps,
        "settle_seconds": 0.25, "include_after_b64": False,
        "trace_id": "tr-v20-pmid"})
    time.sleep(0.2)
    after = parse_title(tk_hwnd)
    check("C4 controller 物理中键拖拽 orbit",
          r.get("ok") and abs(after["Y"] - before["Y"]) >= 20,
          "dyaw=%+d" % (after["Y"] - before["Y"]))

    # C5 物理 Shift+中键 → Tk pan（标题 X 变化）
    before = parse_title(tk_hwnd)
    r = controller.run_action({
        "action": "drag", "button": "middle", "modifiers": ["shift"],
        "points": [[tcx, tcy], [tcx + 140, tcy - 50]],
        "duration_ms": 400, "hwnd": tk_hwnd, "capabilities": caps,
        "settle_seconds": 0.25, "include_after_b64": False,
        "trace_id": "tr-v20-pshift"})
    time.sleep(0.2)
    after = parse_title(tk_hwnd)
    dx = after.get("PANX") or 0
    check("C5 controller 物理 Shift+中键 = pan",
          r.get("ok") and abs(dx) >= 60
          and abs(after["Y"] - before["Y"]) <= 2,
          "dpanx=%.0f dyaw=%+d" % (dx, after["Y"] - before["Y"]))

    # C6/C7 参数校验
    ok, detail = expect_error(lambda: controller.run_action({
        "action": "drag", "button": "nope",
        "points": [[tcx, tcy], [tcx + 40, tcy]],
        "hwnd": tk_hwnd, "capabilities": caps}), controller.SafetyError)
    check("C6 非法 drag button → 400", ok, detail)
    ok, detail = expect_error(lambda: controller.run_action({
        "action": "drag", "modifiers": ["shift", "meta"],
        "points": [[tcx, tcy], [tcx + 40, tcy]],
        "hwnd": tk_hwnd, "capabilities": caps}), controller.SafetyError)
    check("C7 非法修饰键 → 400", ok, detail)

    # C8 left 拖拽回归（v0.16 语义不回归）
    r = controller.run_action({
        "action": "drag", "points": [[tcx, tcy], [tcx + 60, tcy]],
        "duration_ms": 200, "hwnd": tk_hwnd, "capabilities": caps,
        "settle_seconds": 0.15, "include_after_b64": False,
        "trace_id": "tr-v20-left"})
    check("C8 默认 left 拖拽回归（ok + trajectory 回显）",
          r.get("ok") and isinstance(r.get("trajectory"), list)
          and len(r["trajectory"]) >= 2,
          "points=%s" % (len(r.get("trajectory") or [])))

    # C9 虚拟中键在 Tk（忽略投递消息）→ 自动降级 physical 成功
    ensure_fg(tk_hwnd)
    before = parse_title(tk_hwnd)
    r = controller.run_action({
        "action": "drag", "channel": "virtual", "button": "middle",
        "points": [[tcx, tcy], [tcx + 180, tcy + 60]],
        "duration_ms": 350, "hwnd": tk_hwnd, "capabilities": caps,
        "settle_seconds": 0.3, "include_after_b64": False,
        "trace_id": "tr-v20-fb"})
    time.sleep(0.2)
    after = parse_title(tk_hwnd)
    check("C9 Tk 虚拟中键无效果 → 自动降级 physical 成功",
          r.get("ok") and r.get("channel") == "physical"
          and r.get("fallback_from_virtual") is True
          and abs(after["Y"] - before["Y"]) >= 20,
          "channel=%s fallback=%s dyaw=%+d"
          % (r.get("channel"), r.get("fallback_from_virtual"),
             after["Y"] - before["Y"]))

    # C10 fallback=false → 诚实 409（绝不假装成功）
    ok, detail = expect_error(lambda: controller.run_action({
        "action": "drag", "channel": "virtual", "button": "middle",
        "points": [[tcx, tcy], [tcx + 120, tcy + 40]],
        "duration_ms": 250, "hwnd": tk_hwnd, "capabilities": caps,
        "settle_seconds": 0.2, "include_after_b64": False,
        "virtual_fallback": False, "trace_id": "tr-v20-nofb"}),
        controller.VirtualInputUnverifiedError)
    check("C10 fallback=false 虚拟无效果 → 409 诚实拒绝", ok, detail)


# ---------------------------------------------------------------------------
# D OpenGL 实弹
# ---------------------------------------------------------------------------

def uia_content_count(hwnd: int) -> Tuple[int, float]:
    import uiautomation as auto
    auto.SetGlobalSearchTimeout(2.0)
    started = time.perf_counter()
    root = auto.ControlFromHandle(hwnd)
    if root is None:
        return 0, (time.perf_counter() - started) * 1000
    chrome = {"WindowControl", "TitleBarControl", "MenuBarControl",
              "MenuItemControl", "ButtonControl"}
    count = 0

    def walk(ctrl, depth):  # noqa: ANN001
        nonlocal count
        if depth > 3:
            return
        try:
            for child in ctrl.GetChildren():
                if child.ControlTypeName not in chrome:
                    count += 1
                walk(child, depth + 1)
        except Exception:  # noqa: BLE001
            return

    walk(root, 0)
    return count, (time.perf_counter() - started) * 1000


def part_d(bg_hwnd: Optional[int] = None) -> None:
    print("\n-- D OpenGL 实弹（pygame+PyOpenGL 硬件视口） --")
    proc, info, _log = start_fixture(GL_TARGET, "suite-gl")
    hwnd = int(info["hwnd"])
    client = list(info["client"])
    try:
        check("D1 OpenGL 靶窗启动", hwnd > 0 and client[2] >= 900,
              "client=%s renderer=%s" % (client, info.get("renderer")))
        check("D2 靶窗前台", ensure_fg(hwnd),
              "fg=%s" % win32gui.GetForegroundWindow())
        time.sleep(0.8)  # GL/DWM 首帧合成窗口期（v0.20 探针实证）

        snap = viewport.snapshot(hwnd, backend="wgc")
        ok = snap["ok"] and snap["image"].size[0] == client[2] \
            and snap["image"].size[1] == client[3]
        bright = (viewport.diff_images(snap["image"], snap["image"])
                  ["brightness_before"]) if snap["ok"] else -1.0
        check("D3 WGC 抓到 GL 客户区（尺寸/非黑）",
              ok and bright > 3.0,
              "backend=%s size=%s brightness=%.2f"
              % (snap.get("backend"),
                 snap.get("image") and snap["image"].size, bright))

        stable = viewport.wait_stable(hwnd, timeout=8.0)
        check("D4 wait_stable 在 GL 视口收敛", stable["ok"],
              "polls=%s" % stable.get("polls"))

        cx, cy = viewport_center(client)
        before = parse_title(hwnd)
        r = controller.run_action({
            "action": "drag", "button": "middle", "expect_change": True,
            "points": [[cx, cy], [cx + 220, cy + 80]],
            "duration_ms": 700, "hwnd": hwnd, "capabilities": CAPS_PY,
            "settle_seconds": 0.45, "include_after_b64": False,
            "trace_id": "tr-v20-glorbit"})
        time.sleep(0.2)
        after = parse_title(hwnd)
        vc = r.get("viewport_change") or {}
        check("D5 物理 orbit（title 真值）",
              r.get("ok") and abs(after["Y"] - before["Y"]) >= 20,
              "dyaw=%+d" % (after["Y"] - before["Y"]))
        check("D6 expect_change → WGC 差异断言 verified",
              r.get("ok") and vc.get("available") and vc.get("verified"),
              "backend=%s ratio=%.4f changed=%d"
              % (vc.get("backend"), vc.get("ratio", -1),
                 vc.get("changed_px", -1)))

        before = parse_title(hwnd)
        rk = controller.run_action({
            "action": "key", "text": "g", "channel": "virtual", "hwnd": hwnd,
            "capabilities": CAPS_PY, "settle_seconds": 0.2,
            "include_after_b64": False, "trace_id": "tr-v20-glg"})
        time.sleep(0.15)
        mid = parse_title(hwnd)
        check("D7 controller key(virtual) g 在 GL 启动模态",
              rk.get("ok") and mid["M"] == "grab", "mode=%s" % mid["M"])
        for k in ("x", "1", "0", "enter"):
            controller.run_action({
                "action": "key", "text": k, "channel": "virtual",
                "hwnd": hwnd, "capabilities": CAPS_PY, "settle_seconds": 0.12,
                "include_after_b64": False, "trace_id": "tr-v20-glnum"})
        time.sleep(0.3)
        after = parse_title(hwnd)
        check("D8 虚拟键 G X 1 0 Enter 精确提交 XF=10",
              abs(after["XF"] - 10.0) < 0.01 and after["CM"] > before["CM"],
              "XF=%.2f" % after["XF"])

        # 后台键：GL 非前台时虚拟键仍生效（把前台交给 Tk 伙伴靶窗）
        if bg_hwnd and win32gui.IsWindow(int(bg_hwnd)):
            virtual_input.activate_window(int(bg_hwnd), timeout=1.5)
            time.sleep(0.25)
            bg = win32gui.GetForegroundWindow() != hwnd
            before = parse_title(hwnd)
            rk = controller.run_action({
                "action": "key", "text": "g", "channel": "virtual",
                "hwnd": hwnd, "capabilities": CAPS_PY,
                "settle_seconds": 0.15, "include_after_b64": False,
                "trace_id": "tr-v20-gbg"})
            time.sleep(0.15)
            after = parse_title(hwnd)
            controller.run_action({
                "action": "key", "text": "escape", "channel": "virtual",
                "hwnd": hwnd, "capabilities": CAPS_PY,
                "settle_seconds": 0.1, "include_after_b64": False,
                "trace_id": "tr-v20-gbgesc"})
            check("D9 后台虚拟键仍生效（不抢前台）",
                  bg and rk.get("ok")
                  and after["M"] == "grab" and after["K"] > before["K"],
                  "target_fg=%s mode=%s"
                  % (win32gui.GetForegroundWindow() == hwnd, after["M"]))
            ensure_fg(hwnd)
        else:
            check("D9 后台虚拟键仍生效（跳过：无伙伴靶窗）", True, "")

        # require 模式：无变化动作 → 409
        old_mode = config.VIEWPORT_VERIFY_MODE
        try:
            config.VIEWPORT_VERIFY_MODE = "require"
            ok, detail = expect_error(lambda: controller.run_action({
                "action": "key", "text": "escape", "channel": "virtual",
                "hwnd": hwnd, "capabilities": CAPS_PY, "expect_change": True,
                "settle_seconds": 0.2, "include_after_b64": False,
                "trace_id": "tr-v20-glreq"}),
                controller.ViewportVerifyError)
            check("D10 require 模式无变化 → 409 VIEWPORT_UNVERIFIED",
                  ok, detail)
        finally:
            config.VIEWPORT_VERIFY_MODE = old_mode

        count, latency = uia_content_count(hwnd)
        check("D11 UIA 在 GL 视口无内容控件（纯视觉）", count == 0,
              "content=%d latency=%.0fms" % (count, latency))
        check("D12 UIA 枚举带超时可控（<3000ms）", latency < 3000.0,
              "latency=%.0fms" % latency)

        mss_snap = viewport.snapshot(hwnd, backend="mss")
        check("D13 mss 对照记录（不强制通过）", True,
              "ok=%s backend=%s" % (mss_snap.get("ok"),
                                    mss_snap.get("backend")))

        check("D14 OpenGL 靶窗全程存活", proc.poll() is None,
              "exitcode=%r" % proc.poll())
    finally:
        stop_target(info)
        if proc.poll() is None:
            proc.terminate()


# ---------------------------------------------------------------------------
# E 安全门禁（monkeypatch，零真实输入）
# ---------------------------------------------------------------------------

def part_e(tk_hwnd: int, tk_client: List[int]) -> None:
    print("\n-- E 安全门禁（monkeypatch，零输入） --")
    tcx, tcy = viewport_center(tk_client)
    caps = dict(CAPS_PY)
    key_payload = {"action": "key", "text": "g", "channel": "virtual",
                   "hwnd": tk_hwnd, "capabilities": caps,
                   "settle_seconds": 0.05, "include_after_b64": False}
    drag_payload = {"action": "drag", "button": "middle", "channel": "virtual",
                    "points": [[tcx, tcy], [tcx + 80, tcy]],
                    "duration_ms": 200, "hwnd": tk_hwnd,
                    "capabilities": caps, "settle_seconds": 0.05,
                    "include_after_b64": False}

    old_ro = config.READ_ONLY_MODE
    try:
        config.READ_ONLY_MODE = True
        ok, detail = expect_error(
            lambda: controller.run_action(dict(key_payload)),
            controller.ReadOnlyModeError)
        check("E1 READ_ONLY_MODE 拦截 key(virtual)", ok, detail)
        ok, detail = expect_error(
            lambda: controller.run_action(dict(drag_payload)),
            controller.ReadOnlyModeError)
        check("E2 READ_ONLY_MODE 拦截 drag(middle,virtual)", ok, detail)
    finally:
        config.READ_ONLY_MODE = old_ro

    protected = {"hwnd": tk_hwnd, "pid": 0, "process": "python.exe",
                 "title": "微信支付 - 自建演示靶窗"}
    with monkeypatch_window_info(protected):
        ok, detail = expect_error(
            lambda: controller.run_action(dict(drag_payload)),
            controller.ProtectedWindowError)
        check("E3 受保护标题 → 403 PROTECTED_WINDOW（drag middle）", ok, detail)
        ok, detail = expect_error(
            lambda: controller.run_action(dict(key_payload)),
            controller.ProtectedWindowError)
        check("E4 受保护标题 → 403 PROTECTED_WINDOW（key virtual）", ok, detail)

    private = {"hwnd": tk_hwnd, "pid": 0, "process": "python.exe",
               "title": "肖悦-网课自建靶窗"}
    with monkeypatch_window_info(private):
        ok, detail = expect_error(
            lambda: controller.run_action(dict(key_payload)),
            controller.PrivateWindowForbiddenError)
        check("E5 隐私账号标题 → 403 PRIVATE_WINDOW_FORBIDDEN", ok, detail)

    uac_info = {"hwnd": tk_hwnd, "pid": 0, "process": "consent.exe",
                "title": "用户账户控制"}
    with monkeypatch_window_info(uac_info):
        ok, detail = expect_error(
            lambda: controller.run_action(dict(key_payload)),
            controller.FatalUACError)
        check("E6 UAC 提权弹窗 → FATAL（零输入）", ok, detail)

    ok, detail = expect_error(lambda: controller.run_action({
        "action": "key", "text": "g", "channel": "virtual", "hwnd": tk_hwnd,
        "settle_seconds": 0.05}), controller.CapabilityDeniedError)
    check("E7 无能力令牌 → 403 CAPABILITY_DENIED", ok, detail)

    ok, detail = expect_error(lambda: controller.run_action({
        "action": "key", "text": "g", "channel": "virtual",
        "capabilities": caps}), controller.SafetyError)
    check("E8 virtual 无 hwnd → 400", ok, detail)

    ok, detail = expect_error(lambda: controller.run_action({
        "action": "key", "text": "ctrl+s", "channel": "virtual",
        "hwnd": tk_hwnd, "capabilities": caps}), controller.SafetyError)
    check("E9 key 不接受组合键（走 hotkey）", ok, detail)

    ok, detail = expect_error(lambda: controller.run_action({
        "action": "key", "text": "g", "expect_change": True,
        "capabilities": caps}), controller.SafetyError)
    check("E10 expect_change 无 hwnd → 400", ok, detail)


# ---------------------------------------------------------------------------
# F Blender 4.5 LTS 实弹
# ---------------------------------------------------------------------------

BLENDER_EXPR = (
    "import bpy, json, time\n"
    "def _r3d():\n"
    "    for w in bpy.context.window_manager.windows:\n"
    "        for area in w.screen.areas:\n"
    "            if area.type == 'VIEW_3D':\n"
    "                sp = area.spaces.active\n"
    "                r = getattr(sp, 'region_3d', None)\n"
    "                if r is not None:\n"
    "                    return r\n"
    "    return None\n"
    "def _tick():\n"
    "    r = _r3d()\n"
    "    if r is not None:\n"
    "        q = r.view_rotation\n"
    "        v = r.view_location\n"
    "        d = {'t': time.time(),\n"
    "             'rot': [q.w, q.x, q.y, q.z],\n"
    "             'loc': [v.x, v.y, v.z],\n"
    "             'dist': getattr(r, 'view_distance', None)}\n"
    "        print('V20STATE ' + json.dumps(d), flush=True)\n"
    "    return 0.4\n"
    "bpy.app.timers.register(_tick, first_interval=1.0)\n"
)


class BlenderTelemetry:
    """从 blender.exe stdout 收 V20STATE 行（bpy 定时器在 GUI 主循环打印）。"""

    def __init__(self, proc: subprocess.Popen):
        self.lines: List[Dict[str, Any]] = []
        self._thr = threading.Thread(target=self._run, args=(proc,),
                                     daemon=True)
        self._thr.start()

    def _run(self, proc: subprocess.Popen) -> None:
        try:
            for raw in proc.stdout:
                line = raw.rstrip()
                if line.startswith(V20_STATE_PREFIX):
                    try:
                        self.lines.append(
                            json.loads(line[len(V20_STATE_PREFIX):]))
                    except json.JSONDecodeError:
                        pass
        except Exception:  # noqa: BLE001
            pass

    def latest(self) -> Optional[Dict[str, Any]]:
        return self.lines[-1] if self.lines else None


def find_blender_window(pid: int, timeout: float = 150.0) -> Optional[int]:
    deadline = time.time() + timeout
    while time.time() < deadline:
        found: List[int] = []

        def cb(h, _acc):  # noqa: ANN001
            try:
                _, wpid = win32process.GetWindowThreadProcessId(h)
            except Exception:  # noqa: BLE001
                return True
            if wpid == pid and win32gui.IsWindowVisible(h) \
                    and win32gui.GetWindowText(h):
                found.append(h)
            return True

        try:
            win32gui.EnumWindows(cb, None)
        except Exception:  # noqa: BLE001
            pass
        for h in found:
            try:
                if win32gui.GetWindow(h, 4) == 0:  # GW_OWNER
                    return h
            except Exception:  # noqa: BLE001
                continue
        time.sleep(0.5)
    return None


def part_f() -> None:
    print("\n-- F Blender 4.5 LTS 实弹（真机 3D 视口） --")
    if not BLENDER_EXE.exists():
        check("F0 Blender portable 存在", False, "not found: %s" % BLENDER_EXE)
        return
    check("F0 Blender portable 存在", True, str(BLENDER_EXE))

    proc: Optional[subprocess.Popen] = None
    hwnd: Optional[int] = None
    tele: Optional[BlenderTelemetry] = None
    try:
        proc = subprocess.Popen(
            [str(BLENDER_EXE), "--factory-startup",
             "--python-expr", BLENDER_EXPR],
            cwd="D:/", stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding="utf-8", errors="replace")
        PROCS.append(proc)
        tele = BlenderTelemetry(proc)
        hwnd = find_blender_window(proc.pid, timeout=150.0)
        if not hwnd:
            check("F1 Blender 主窗口出现", False, "timeout 150s")
            return
        check("F1 Blender 主窗口出现",
              "Blender" in win32gui.GetWindowText(hwnd),
              "hwnd=%s title=%r" % (hwnd,
                                    win32gui.GetWindowText(hwnd)[:80]))
        check("F2 Blender 前台", ensure_fg(hwnd, timeout=3.0),
              "fg=%s" % win32gui.GetForegroundWindow())
        time.sleep(1.2)
        ghost_backend.hotkey("escape")  # 关快速启动页（物理 Esc，非字母键）
        time.sleep(0.4)

        stable = viewport.wait_stable(hwnd, timeout=15.0)
        check("F3 Blender 视口 wait_stable 收敛", stable["ok"],
              "polls=%s backend=%s" % (stable.get("polls"),
                                       stable.get("backend")))
        if not stable["ok"]:
            return

        deadline = time.time() + 10.0
        while time.time() < deadline and tele.latest() is None:
            time.sleep(0.3)
        state0 = tele.latest()
        check("F4 bpy 定时器四元数遥测到达",
              bool(state0) and isinstance(state0.get("rot"), list)
              and len(state0["rot"]) == 4,
              json.dumps(state0 or {}, ensure_ascii=False)[:120])
        if not state0:
            return

        client = viewport.client_box(hwnd)
        cx = int(client[0] + client[2] * 0.5)
        cy = int(client[1] + client[3] * 0.55)
        r = controller.run_action({
            "action": "drag", "button": "middle", "expect_change": True,
            "points": [[cx, cy], [cx + 240, cy + 90]],
            "duration_ms": 900, "hwnd": hwnd, "capabilities": CAPS_BLENDER,
            "settle_seconds": 0.6, "include_after_b64": False,
            "trace_id": "tr-v20-blender-orbit"})
        vc = r.get("viewport_change") or {}
        check("F5 Ghost 物理 orbit 拖拽执行成功",
              r.get("ok") and r.get("channel") == "physical",
              "channel=%s elapsed=%sms" % (r.get("channel"),
                                           r.get("elapsed_ms")))
        check("F6 WGC 视口差异断言 verified（真机 GL）",
              vc.get("available") and vc.get("verified"),
              "backend=%s ratio=%.4f changed=%d"
              % (vc.get("backend"), vc.get("ratio", -1),
                 vc.get("changed_px", -1)))
        time.sleep(1.2)
        state1 = tele.latest()
        if state1 and state1.get("rot"):
            ang = quat_angle_deg(state0["rot"], state1["rot"])
            check("F7 Blender view_rotation 四元数真实变化",
                  ang >= 5.0, "angle=%.1f deg" % ang)
            print("    rot_before=%s" % [round(v, 4) for v in state0["rot"]])
            print("    rot_after =%s" % [round(v, 4) for v in state1["rot"]])
        else:
            check("F7 Blender view_rotation 四元数真实变化", False,
                  "telemetry missing after drag")

        # 虚拟键实验（诚实记录，不硬断言——效果取决于 Blender GHOST 事件后端）
        before_snap = viewport.snapshot(hwnd, backend="wgc")
        rk = controller.run_action({
            "action": "key", "text": "g", "channel": "virtual", "hwnd": hwnd,
            "capabilities": CAPS_BLENDER, "settle_seconds": 0.3,
            "include_after_b64": False, "trace_id": "tr-v20-blender-key"})
        time.sleep(0.4)
        after_snap = viewport.snapshot(hwnd, backend="wgc")
        vk = viewport.verify_change(before_snap, after_snap)
        controller.run_action({
            "action": "key", "text": "escape", "channel": "virtual",
            "hwnd": hwnd, "capabilities": CAPS_BLENDER, "settle_seconds": 0.2,
            "include_after_b64": False, "trace_id": "tr-v20-blender-esc"})
        check("F8 虚拟键 G 直投 Blender（诚实记录）", rk.get("ok"),
              "action_ok=%s pixel_change=%s ratio=%.4f"
              % (rk.get("ok"), vk.get("available"), vk.get("ratio", -1)))
        check("F9 Blender 全程存活", proc.poll() is None,
              "exitcode=%r" % proc.poll())
    finally:
        if hwnd and win32gui.IsWindow(hwnd):
            try:
                win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
            except Exception:  # noqa: BLE001
                pass
        time.sleep(1.5)
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

def main() -> int:
    print("v0.20 3D perception suite | python=%s" % PY)
    print("read_only=%s viewport_backend=%s verify_mode=%s"
          % (config.READ_ONLY_MODE, config.VIEWPORT_BACKEND,
             config.VIEWPORT_VERIFY_MODE))
    tk_proc: Optional[subprocess.Popen] = None
    tk_info: Optional[Dict[str, Any]] = None
    win_proc: Optional[subprocess.Popen] = None
    win_info: Optional[Dict[str, Any]] = None
    try:
        tk_proc, tk_info, _tklog = start_fixture(TK_TARGET, "suite-tk")
        tk_hwnd = int(tk_info["hwnd"])
        tk_client = list(tk_info["canvas"])
        check("0 Tk 3D 靶窗启动", tk_hwnd > 0 and tk_client[2] >= 600,
              "hwnd=%s canvas=%s" % (tk_hwnd, tk_client))
        check("0b Tk 靶窗前台", ensure_fg(tk_hwnd),
              "fg=%s" % win32gui.GetForegroundWindow())

        part_a()

        win_proc, win_info, _wlog = start_fixture(WIN_TARGET, "suite-win")
        win_hwnd = int(win_info["hwnd"])
        win_client = list(win_info["client"])
        check("0c 经典 Win32 靶窗启动", win_hwnd > 0,
              "hwnd=%s client=%s" % (win_hwnd, win_client))
        ensure_fg(win_hwnd)

        part_b(tk_hwnd, tk_client, bg_hwnd=win_hwnd)

        part_c((tk_hwnd, tk_client), (win_hwnd, win_client))
        part_d(bg_hwnd=tk_hwnd)
        part_e(tk_hwnd, tk_client)
        part_f()

        check("Z 全程无靶窗崩溃",
              tk_proc.poll() is None
              and (win_proc is None or win_proc.poll() is None),
              "tk=%r win=%r" % (tk_proc.poll(),
                                win_proc and win_proc.poll()))
    except Exception as exc:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        check("Z 套件无异常完成", False, repr(exc))
    finally:
        if tk_info:
            stop_target(tk_info)
        if win_info:
            stop_target(win_info)
        close_procs()

    failed = [r for r in RESULTS if not r[1]]
    print("\n==== %d/%d PASS ====" % (len(RESULTS) - len(failed), len(RESULTS)))
    for name, _ok, detail in failed:
        print("FAILED: %s | %s" % (name, detail))
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
