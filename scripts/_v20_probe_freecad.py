"""v0.20 Demo1 探针：FreeCAD 控制台自动化可行性校准。

验证：
  1. FreeCAD.exe + 启动宏（显示 Python 控制台 dock）能否正常启动；
  2. UIA 能否枚举 Qt 窗口（菜单/控制台 dock）；
  3. 控制台打字 + Enter 是否逐行执行（完成度标记走 stdout 还是只有面板）；
  4. 截图供人工校准控制台输入点坐标。

产物：data/_v20_freecad_probe.png、data/_v20_freecad_uia.json
跑法：.venv\\Scripts\\python.exe scripts\\_v20_probe_freecad.py
"""
from __future__ import annotations

import ctypes
import json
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

import pyautogui  # noqa: E402
import win32con  # noqa: E402
import win32gui  # noqa: E402
import win32process  # noqa: E402

from app.core import backend as ghost_backend  # noqa: E402
from app.core import controller, uia_driver, viewport, virtual_input  # noqa: E402

pyautogui.PAUSE = 0.0
FREECAD_EXE = Path(r"D:\FreeCAD\FreeCAD.exe")
DATA = ROOT / "data"
MACRO = DATA / "_v20_freecad_setup.FCMacro"

MACRO_SRC = """# v0.20 Demo1 启动辅助：显示 Python 控制台 dock（Ghost 打字目标）
import FreeCADGui as Gui
try:
    from PySide6 import QtWidgets
except ImportError:
    from PySide import QtWidgets
mw = Gui.getMainWindow()
shown = False
for d in mw.findChildren(QtWidgets.QDockWidget):
    t = d.windowTitle().lower()
    if "python" in t:
        d.show()
        shown = True
        break
print("CONSOLE_SHOWN", shown)
"""


def find_window(title_key: str = "FreeCAD", timeout: float = 180.0
                ) -> Optional[int]:
    """按标题找主窗口（launcher pid != 真实主进程 pid，按 pid 必失）。"""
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
                if win32gui.GetWindow(h, 4) == 0:  # GW_OWNER
                    return h
            except Exception:  # noqa: BLE001
                continue
        time.sleep(0.5)
    return None


def main() -> int:
    DATA.mkdir(exist_ok=True)
    MACRO.write_text(MACRO_SRC, encoding="utf-8")
    print("macro:", MACRO, flush=True)
    proc = subprocess.Popen(
        [str(FREECAD_EXE), str(MACRO)],
        cwd="D:/FreeCAD", stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace")
    lines: List[str] = []

    def reader() -> None:
        for raw in proc.stdout:
            lines.append(raw.rstrip())

    threading.Thread(target=reader, daemon=True).start()
    hwnd = find_window("FreeCAD 1.1")
    # 瞬态启动窗防护：连续 1.5s 仍存在才认
    time.sleep(1.5)
    if not (hwnd and win32gui.IsWindow(hwnd)):
        hwnd = find_window("FreeCAD 1.1", timeout=60)
    if not hwnd:
        print("FAIL: no window")
        return 1
    print("window:", hwnd, repr(win32gui.GetWindowText(hwnd)), flush=True)
    virtual_input.activate_window(hwnd, timeout=3.0)
    time.sleep(2.0)
    deadline = time.time() + 8
    while time.time() < deadline and not any("CONSOLE_SHOWN" in ln
                                             for ln in lines):
        time.sleep(0.4)
    console_shown = [ln for ln in lines if "CONSOLE_SHOWN" in ln]
    print("macro stdout marker:", console_shown or "NOT CAPTURED", flush=True)

    # UIA 枚举
    tree = uia_driver.tree(hwnd, max_depth=5, max_nodes=150, timeout=5.0)
    (DATA / "_v20_freecad_uia.json").write_text(
        json.dumps(tree, ensure_ascii=False, indent=1), encoding="utf-8")
    names = [n.get("name") for n in tree.get("nodes", [])
             if n.get("name")]
    print("uia ok=%s nodes=%s latency=%sms"
          % (tree.get("ok"), tree.get("count"), tree.get("elapsed_ms")),
          flush=True)
    print("uia names sample:", names[:30], flush=True)

    # 全窗截图（人工校准控制台位置）
    snap = viewport.snapshot(hwnd, backend="wgc")
    if snap.get("ok"):
        snap["image"].save(DATA / "_v20_freecad_probe.png")
        print("saved screenshot:", DATA / "_v20_freecad_probe.png", flush=True)

    # 控制台打字测试：点窗口底部偏左（宏显示的 console 默认在底部）
    client = viewport.client_box(hwnd)
    cx = int(client[0] + client[2] * 0.30)
    cy = int(client[1] + client[3] * 0.93)
    r = controller.run_action({
        "action": "click", "x": cx, "y": cy, "hwnd": hwnd,
        "capabilities": {"allowed_windows": ["FreeCAD.exe"]},
        "settle_seconds": 0.3, "include_after_b64": False,
        "trace_id": "tr-fc-probe-click"})
    print("click ok=%s" % r.get("ok"), flush=True)
    ghost_backend.write_text("print('MARKER_ABC_1234')", interval=0.02)
    ghost_backend.hotkey("enter")
    time.sleep(1.2)
    marker = [ln for ln in lines if "MARKER_ABC" in ln]
    print("stdout marker:", marker or "NOT IN STDOUT (只进 GUI 面板)",
          flush=True)

    snap2 = viewport.snapshot(hwnd, backend="wgc")
    if snap2.get("ok"):
        snap2["image"].save(DATA / "_v20_freecad_probe2.png")
        print("saved screenshot2", flush=True)

    # 清理
    win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
    time.sleep(1.5)
    if proc.poll() is None:
        proc.terminate()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
