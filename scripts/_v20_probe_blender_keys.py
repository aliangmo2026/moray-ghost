"""v0.20 P1 探案：Blender 虚拟键 G 直投「action ok 但像素零变化」定性。

判据设计（比像素硬得多的真值）：
- 默认场景 Cube 在 (0,0,0)；`G X 1 0 Enter` 成功 = Cube.location.x → 10；
- 遥测定时器每 0.4s 打印 V20STATE {mode, loc, rot}（bpy.context.mode 在
  模态变换期间不变，物体坐标才是决定性证据）；
- 状态栏像素差（低阈值、只看底部 6% 区域）作为旁证：模态启动时状态栏
  文字会变（"Move: ..."）。

实验：
  A 物理中键 orbit（已知好）→ 基线验证遥测/输入链路；
  B PostMessage G → 观测；PostMessage X 1 0 Enter → Cube.loc.x 是否 +10；
  C 物理 Shift 单击（把中文 IME 切到英文）→ pyautogui 物理键 g/x/1/0/enter
    → Cube.loc.x 是否 +10（物理路由对照）；
  D 结论打印。

跑法：.venv\\Scripts\\python.exe scripts\\_v20_probe_blender_keys.py
"""
from __future__ import annotations

import ctypes
import json
import math
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

os.environ["GHOST_READ_ONLY_MODE"] = "false"

try:
    if sys.platform == "win32":
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
except OSError:
    pass

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402
import pyautogui  # noqa: E402
import win32con  # noqa: E402
import win32gui  # noqa: E402
import win32process  # noqa: E402

from app.core import backend as ghost_backend  # noqa: E402
from app.core import config, controller, viewport, virtual_input  # noqa: E402

pyautogui.PAUSE = 0.0
BLENDER_EXE = Path(r"D:\Blender\blender.exe")
CAPS_BLENDER = {"allowed_windows": ["blender.exe"]}
PREF = "V20STATE "

BLENDER_EXPR = (
    "import bpy, json, time, traceback\n"
    "print('V20STATE ' + json.dumps({'t': time.time(), 'boot': True}),"
    " flush=True)\n"
    "def _obj():\n"
    "    return bpy.data.objects.get('Cube')\n"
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
    "    try:\n"
    "        o = _obj()\n"
    "        r = _r3d()\n"
    "        q = r.view_rotation if r else None\n"
    "        d = {'t': time.time(),\n"
    "             'mode': str(bpy.context.mode),\n"
    "             'loc': [round(v, 4) for v in"
    " (o.location if o else [])],\n"
    "             'rot': ([q.w, q.x, q.y, q.z] if q is not None"
    " else None)}\n"
    "        print('V20STATE ' + json.dumps(d), flush=True)\n"
    "    except Exception:\n"
    "        print('V20STATE ' + json.dumps({'t': time.time(),"
    " 'err': traceback.format_exc()[-200:]}), flush=True)\n"
    "    return 0.4\n"
    "bpy.app.timers.register(_tick, first_interval=1.0)\n"
)


class Telemetry:
    def __init__(self, proc: subprocess.Popen):
        self.lines: List[Dict[str, Any]] = []
        threading.Thread(target=self._run, args=(proc,), daemon=True).start()

    def _run(self, proc: subprocess.Popen) -> None:
        try:
            for raw in proc.stdout:
                line = raw.rstrip()
                if line.startswith(PREF):
                    try:
                        self.lines.append(json.loads(line[len(PREF):]))
                    except json.JSONDecodeError:
                        pass
        except Exception:  # noqa: BLE001
            pass

    def latest(self) -> Optional[Dict[str, Any]]:
        return self.lines[-1] if self.lines else None

    def wait_new(self, after_ts: float, timeout: float = 6.0
                 ) -> Optional[Dict[str, Any]]:
        deadline = time.time() + timeout
        while time.time() < deadline:
            st = self.latest()
            if st and st.get("t", 0) > after_ts:
                return st
            time.sleep(0.15)
        return self.latest()


def find_window(pid: int, timeout: float = 150.0) -> Optional[int]:
    deadline = time.time() + timeout
    while time.time() < deadline:
        found: List[int] = []

        def cb(h, _a):  # noqa: ANN001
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


def statusbar_diff(before: Dict[str, Any], after: Dict[str, Any]
                   ) -> Optional[Dict[str, Any]]:
    """只看窗口底部 6% 的像素差（模态状态栏文字区）。"""
    if not (before.get("ok") and after.get("ok")):
        return None
    b = before["image"]
    a = after["image"]
    w, h = b.size
    bar = (0, int(h * 0.94), w, h)
    bb = np.asarray(b.crop(bar), dtype=np.int16)
    aa = np.asarray(a.crop(bar), dtype=np.int16)
    delta = np.abs(bb - aa).max(axis=2)
    changed = int((delta > 8).sum())
    return {"changed_px": changed, "total": int(delta.size),
            "ratio": changed / float(max(1, delta.size))}


def main() -> int:
    print("v0.20 Blender modal-key probe | python=", sys.executable, flush=True)
    proc: Optional[subprocess.Popen] = None
    hwnd: Optional[int] = None
    try:
        proc = subprocess.Popen(
            [str(BLENDER_EXE), "--factory-startup", "--python-expr",
             BLENDER_EXPR],
            cwd="D:/", stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding="utf-8", errors="replace")
        tele = Telemetry(proc)
        hwnd = find_window(proc.pid)
        if not hwnd:
            print("FAIL: blender window timeout")
            return 1
        print("window:", hwnd, repr(win32gui.GetWindowText(hwnd)), flush=True)
        virtual_input.activate_window(hwnd, timeout=3.0)
        time.sleep(1.2)
        ghost_backend.hotkey("escape")  # 关启动页
        time.sleep(0.4)
        stable = viewport.wait_stable(hwnd, timeout=15.0)
        print("wait_stable:", stable.get("ok"), "backend=",
              stable.get("backend"), flush=True)
        deadline = time.time() + 10
        while time.time() < deadline and tele.latest() is None:
            time.sleep(0.3)
        st0 = tele.latest()
        print("telemetry:", json.dumps(st0, ensure_ascii=False), flush=True)
        if not st0:
            print("FAIL: no telemetry")
            return 1

        client = viewport.client_box(hwnd)
        cx = int(client[0] + client[2] * 0.5)
        cy = int(client[1] + client[3] * 0.55)

        # ---- Exp A：物理中键 orbit（链路基线） ----
        snap_a = viewport.snapshot(hwnd, backend="wgc")
        r = controller.run_action({
            "action": "drag", "button": "middle",
            "points": [[cx, cy], [cx + 220, cy + 80]],
            "duration_ms": 700, "hwnd": hwnd, "capabilities": CAPS_BLENDER,
            "settle_seconds": 0.5, "include_after_b64": False,
            "trace_id": "tr-probe-orbit"})
        st1 = tele.wait_new(st0["t"])
        ang = 0.0
        if st0.get("rot") and st1 and st1.get("rot"):
            dot = sum(a * b for a, b in zip(st0["rot"], st1["rot"]))
            ang = math.degrees(2 * math.acos(max(-1.0, min(1.0, abs(dot)))))
        snap_a2 = viewport.snapshot(hwnd, backend="wgc")
        orbit_diff = statusbar_diff(snap_a, snap_a2)
        print("[A] orbit ok=%s quat_angle=%.1f deg" % (r.get("ok"), ang),
              flush=True)

        # ---- Exp B：PostMessage 全虚拟 G X 1 0 Enter ----
        st_base = tele.latest()
        loc_before = list((st_base or {}).get("loc") or [])
        for key in ("g", "x", "1", "0", "enter"):
            virtual_input.virtual_key(hwnd, key, hold_ms=40)
            time.sleep(0.18)
        st_b = tele.wait_new(st_base["t"] if st_base else 0, timeout=5.0)
        loc_b = list((st_b or {}).get("loc") or [])
        moved_b = bool(loc_b and loc_before
                       and abs((loc_b[0] or 0) - (loc_before[0] or 0)) > 1.0)
        snap_b = viewport.snapshot(hwnd, backend="wgc")
        sb = statusbar_diff(snap_a2, snap_b)
        print("[B] PostMessage GX10Enter -> loc %s -> %s moved=%s "
              "statusbar_diff=%s"
              % (loc_before, loc_b, moved_b, sb), flush=True)

        # 复位：撤销可能发生的位移（物理 Ctrl+Z，非字母，IME 免疫）
        ghost_backend.hotkey("ctrl", "z")
        time.sleep(0.5)

        # ---- Exp C：物理 Shift 切 IME→英文 + 物理键序列 ----
        pyautogui.press("shift")
        time.sleep(0.35)
        st_base2 = tele.latest()
        loc_c0 = list((st_base2 or {}).get("loc") or [])
        for key in ("g", "x", "1", "0", "enter"):
            pyautogui.press(key)
            time.sleep(0.18)
        st_c = tele.wait_new(st_base2["t"] if st_base2 else 0, timeout=5.0)
        loc_c = list((st_c or {}).get("loc") or [])
        moved_c = bool(loc_c and loc_c0
                       and abs((loc_c[0] or 0) - (loc_c0[0] or 0)) > 1.0)
        snap_c = viewport.snapshot(hwnd, backend="wgc")
        sc = statusbar_diff(snap_b, snap_c)
        print("[C] physical(after Shift-tap) GX10Enter -> loc %s -> %s "
              "moved=%s statusbar_diff=%s" % (loc_c0, loc_c, moved_c, sc),
              flush=True)

        # 恢复 IME 中文（再切一次）
        pyautogui.press("shift")
        time.sleep(0.3)

        # ---- 结论 ----
        print("\n==== VERDICT ====", flush=True)
        print("B PostMessage 模态位移: %s" % ("YES" if moved_b else "NO"),
              flush=True)
        print("C 物理(Shift切英) 模态位移: %s" % ("YES" if moved_c else "NO"),
              flush=True)
        if moved_b:
            print("=> PostMessage 直投能启动 Blender 模态；此前像素零变化是"
                  "「G 后无鼠标位移、仅状态栏微变」的测量问题。", flush=True)
        elif moved_c:
            print("=> Blender 模态需要物理键（IME 切英文后物理键可用）；"
                  "PostMessage 键未进键路。", flush=True)
        else:
            print("=> 两条路由都没触发模态位移——需进一步检查 Blender 键位"
                  "配置/窗口焦点。", flush=True)
        ghost_backend.hotkey("escape")
        return 0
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


if __name__ == "__main__":
    raise SystemExit(main())
