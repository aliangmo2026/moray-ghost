"""v0.20 Demo2 校准探针：Blender 快捷键 + Array 修改器全链路步进验证。

逐步执行并截图（供人工核对）：
  S1 启动（1280x800 钉窗）+ Shift 切英文 IME + 关启动页
  S2 A → X → Enter 删除默认立方体（遥测对象数）
  S3 Shift+A 弹出 Add 菜单 → 截图
  S4 F3 搜索 "uv sphere" → 截图 → Enter → 遥测对象
  S5 F3 搜索 "add modifier" → 截图 → Enter → 弹出修改器菜单 → 截图
  S6 菜单内 type-ahead "array" → Enter → 遥测修改器 count
  S7 截图 redo 面板（Count/X offset 字段坐标人工校准用）
跑法：.venv\\Scripts\\python.exe scripts\\_v20_probe_blender_array.py
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import os as _os
_os.environ["GHOST_READ_ONLY_MODE"] = "false"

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
import win32process  # noqa: E402

from app.core import backend as ghost_backend  # noqa: E402
from app.core import controller, viewport, virtual_input  # noqa: E402

pyautogui.PAUSE = 0.0
BLENDER_EXE = Path(r"D:\Blender\blender.exe")
DATA = ROOT / "data"
CAPS_BLENDER = {"allowed_windows": ["blender.exe"]}
PREF = "V20STATE "

BLENDER_EXPR = (
    "import bpy, json, time\n"
    "def _tick():\n"
    "    try:\n"
    "        objs = bpy.data.objects\n"
    "        info = []\n"
    "        for o in objs:\n"
    "            mods = []\n"
    "            for m in o.modifiers:\n"
    "                item = {'name': m.name, 'type': m.type}\n"
    "                if m.type == 'ARRAY':\n"
    "                    item['count'] = m.count\n"
    "                    item['ox'] = round(m.relative_offset_x, 4)\n"
    "                mods.append(item)\n"
    "        # noqa\n"
    "            info.append({'name': o.name, 'type': o.type,\n"
    "                         'mods': mods})\n"
    "        print('V20STATE ' + json.dumps({'t': time.time(),\n"
    "             'objects': info}), flush=True)\n"
    "    except Exception:\n"
    "        pass\n"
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

    def wait_new(self, after_ts: float, timeout: float = 5.0
                 ) -> Optional[Dict[str, Any]]:
        deadline = time.time() + timeout
        while time.time() < deadline:
            st = self.latest()
            if st and st.get("t", 0) > after_ts:
                return st
            time.sleep(0.15)
        return self.latest()


def find_window(title_key: str, timeout: float = 150.0) -> Optional[int]:
    deadline = time.time() + timeout
    while time.time() < deadline:
        found: List[int] = []

        def cb(h, _a):  # noqa: ANN001
            if win32gui.IsWindowVisible(h) and title_key.lower() \
                    in win32gui.GetWindowText(h).lower():
                found.append(h)
            return True

        try:
            win32gui.EnumWindows(cb, None)
        except Exception:  # noqa: BLE001
            pass
        for h in found:
            try:
                if win32gui.GetWindow(h, 4) == 0:
                    return h
            except Exception:  # noqa: BLE001
                continue
        time.sleep(0.5)
    return None


def shot(hwnd: int, name: str) -> None:
    snap = viewport.snapshot(hwnd, backend="wgc")
    if snap.get("ok"):
        snap["image"].save(DATA / ("_v20_arr_%s.png" % name))
        print("  [shot] %s" % name, flush=True)


def pkey(key: str, hold: float = 0.22) -> None:
    pyautogui.press(key)
    time.sleep(hold)


def main() -> int:
    proc: Optional[subprocess.Popen] = None
    hwnd: Optional[int] = None
    try:
        proc = subprocess.Popen(
            [str(BLENDER_EXE), "--factory-startup", "--python-expr",
             BLENDER_EXPR],
            cwd="D:/", stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding="utf-8", errors="replace")
        tele = Telemetry(proc)
        hwnd = find_window("Blender")
        if not hwnd:
            print("FAIL: no window")
            return 1
        print("window:", hwnd, repr(win32gui.GetWindowText(hwnd)), flush=True)
        virtual_input.activate_window(hwnd, timeout=3.0)
        ctypes.windll.user32.ShowWindow(wt.HWND(int(hwnd)), 9)
        ctypes.windll.user32.SetWindowPos(
            wt.HWND(int(hwnd)), 0, 140, 80, 1280, 800, 0x0040)
        time.sleep(0.8)
        ghost_backend.hotkey("escape")  # 关启动页
        time.sleep(0.5)
        stable = viewport.wait_stable(hwnd, timeout=15.0)
        print("wait_stable:", stable.get("ok"), flush=True)
        deadline = time.time() + 12
        while time.time() < deadline and tele.latest() is None:
            time.sleep(0.25)

        # 鼠标进视口（Shift+A/F3 的菜单都在光标处弹出）
        client = viewport.client_box(hwnd)
        cx = int(client[0] + client[2] * 0.45)
        cy = int(client[1] + client[3] * 0.5)
        pyautogui.moveTo(cx, cy)
        pyautogui.click()
        time.sleep(0.3)

        # IME → 英文
        pyautogui.press("shift")
        time.sleep(0.5)

        st0 = tele.latest()
        # S2: A, X, Enter 删除立方体
        pkey("a")
        pkey("x")
        shot(hwnd, "s2_xmenu")
        pkey("enter")
        st2 = tele.wait_new(st0["t"] if st0 else 0)
        print("S2 after delete:", json.dumps((st2 or {}).get("objects")),
              flush=True)

        # S3: Shift+A Add 菜单
        pyautogui.hotkey("shift", "a")
        time.sleep(0.5)
        shot(hwnd, "s3_addmenu")
        pkey("escape")
        time.sleep(0.3)

        # S4: F3 搜索 uv sphere（等搜索框就绪再逐字输入）
        pkey("f3", hold=0.5)
        ghost_backend.write_text("uv sphere", interval=0.06)
        time.sleep(0.7)
        shot(hwnd, "s4_search")
        pkey("enter")
        st4 = tele.wait_new(st2["t"] if st2 else 0)
        print("S4 after sphere:", json.dumps((st4 or {}).get("objects")),
              flush=True)
        time.sleep(0.4)

        # S5: F3 搜索 add modifier
        pkey("f3", hold=0.5)
        ghost_backend.write_text("add modifier", interval=0.06)
        time.sleep(0.7)
        shot(hwnd, "s5_search")
        pkey("enter")
        time.sleep(0.6)
        shot(hwnd, "s5_modmenu")

        # S6: 菜单 type-ahead "array"
        ghost_backend.write_text("array", interval=0.05)
        time.sleep(0.5)
        shot(hwnd, "s6_typeahead")
        pkey("enter")
        st6 = tele.wait_new(st4["t"] if st4 else 0)
        print("S6 after array:", json.dumps((st6 or {}).get("objects")),
              flush=True)
        time.sleep(0.8)
        shot(hwnd, "s7_redo")

        print("final telemetry:", json.dumps(tele.latest(),
                                             ensure_ascii=False)[:400],
              flush=True)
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
