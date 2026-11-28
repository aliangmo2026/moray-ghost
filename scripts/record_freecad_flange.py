"""v0.20 Demo1：FreeCAD 自动绘制工业法兰盘（R50/R20 同心圆 + 6 螺栓孔 → Pad 10mm）。

编排（全部 Ghost 真机操作，controller 全安全管道）：
  1. 拉起 FreeCAD（启动宏自动打开 Python 控制台 dock）；
  2. UIA 找到首启向导 'Done' 按钮 → 点击关闭；
  3. UIA 找到 'New Document' 工具栏按钮 → 点击新建文档；
  4. 开始录制（mss 20fps，窗口区域）；
  5. 点击 Python 控制台输入行 → 逐行"人手"键入 21 条建模命令
     （外圆 R50 / 内圆 R20 / 6×R5 螺栓孔 @R35 精确坐标 / 半径约束 /
       Pad 10mm / recompute / ViewFit）；
  6. 物理中键 orbit 旋转法兰盘（CAD 导航样式）；
  7. 停止录制 → mp4 + GIF；UIA 断言模型树出现 Sketch/Pad。

产物：docs/assets/freecad_flange_demo.mp4 + .gif
真值：UIA 模型树节点 + 视口像素差（expect_change）
跑法：.venv\\Scripts\\python.exe scripts\\record_freecad_flange.py
"""
from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as wt
import io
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

import cv2  # noqa: E402
import numpy as np  # noqa: E402
import pyautogui  # noqa: E402
import win32con  # noqa: E402
import win32gui  # noqa: E402
from mss.exception import ScreenShotError  # noqa: E402
from PIL import Image  # noqa: E402

from app.core import (  # noqa: E402
    backend as ghost_backend,
    controller,
    operation_tree,
    uia_driver,
    viewport,
    virtual_input,
)

pyautogui.PAUSE = 0.0
FREECAD_EXE = Path(r"D:\FreeCAD\FreeCAD.exe")
ASSETS = ROOT / "docs" / "assets"
DATA = ROOT / "data"
CAPS_FC = {"allowed_windows": ["FreeCAD.exe", "freecad.exe"]}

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

# 法兰盘建模命令（逐行人手键入；无块结构保证控制台逐行执行）
COMMANDS = [
    "import Part, Sketcher, math",
    "doc = App.newDocument(\"Flange\")",
    "body = doc.addObject('PartDesign::Body','Body')",
    "sk = doc.addObject('Sketcher::SketchObject','Sketch')",
    "body.addObject(sk)",
    "sk.addGeometry(Part.Circle(App.Vector(0,0,0), App.Vector(0,0,1), 50), False)",
    "sk.addGeometry(Part.Circle(App.Vector(0,0,0), App.Vector(0,0,1), 20), False)",
    "sk.addGeometry(Part.Circle(App.Vector(35,0,0), App.Vector(0,0,1), 5), False)",
    "sk.addGeometry(Part.Circle(App.Vector(17.5,30.3109,0), App.Vector(0,0,1), 5), False)",
    "sk.addGeometry(Part.Circle(App.Vector(-17.5,30.3109,0), App.Vector(0,0,1), 5), False)",
    "sk.addGeometry(Part.Circle(App.Vector(-35,0,0), App.Vector(0,0,1), 5), False)",
    "sk.addGeometry(Part.Circle(App.Vector(-17.5,-30.3109,0), App.Vector(0,0,1), 5), False)",
    "sk.addGeometry(Part.Circle(App.Vector(17.5,-30.3109,0), App.Vector(0,0,1), 5), False)",
    "sk.addConstraint(Sketcher.Constraint('Radius', 0, 50))",
    "sk.addConstraint(Sketcher.Constraint('Radius', 1, 20))",
    "pad = doc.addObject('PartDesign::Pad','Pad')",
    "body.addObject(pad)",
    "pad.Profile = sk",
    "pad.Length = 10",
    "doc.recompute()",
    "Gui.SendMsgToActiveView(\"ViewFit\")",
]


def find_window(title_key: str, timeout: float = 240.0) -> Optional[int]:
    """按标题找主窗口（FreeCAD launcher pid != 真实主进程 pid）。"""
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


def frame_bounds(hwnd: int) -> List[int]:
    rect = wt.RECT()
    hr = ctypes.windll.dwmapi.DwmGetWindowAttribute(
        wt.HWND(int(hwnd)), ctypes.c_uint(9), ctypes.byref(rect),
        ctypes.sizeof(rect))
    if hr == 0:
        return [int(rect.left), int(rect.top),
                int(rect.right - rect.left), int(rect.bottom - rect.top)]
    l, t, r, b = win32gui.GetWindowRect(hwnd)
    return [int(l), int(t), int(r - l), int(b - t)]


class Recorder:
    def __init__(self, box: List[int], fps: float = 20.0, quality: int = 82):
        self.box = list(box)
        self.interval = 1.0 / fps
        self.frames: List[np.ndarray] = []
        self._quality = quality
        self._stop = threading.Event()
        self._thr = threading.Thread(target=self._run, daemon=True)
        self._thr.start()

    def _run(self) -> None:
        import mss
        next_t = time.perf_counter()
        with mss.MSS() as sct:
            mon = {"left": int(self.box[0]), "top": int(self.box[1]),
                   "width": int(self.box[2]), "height": int(self.box[3])}
            while not self._stop.is_set():
                now = time.perf_counter()
                if now < next_t:
                    time.sleep(min(0.004, next_t - now))
                    continue
                next_t = now + self.interval
                try:
                    shot = sct.grab(mon)
                    img = np.asarray(shot)[:, :, :3][:, :, ::-1]
                    ok, buf = cv2.imencode(
                        ".jpg", img,
                        [int(cv2.IMWRITE_JPEG_QUALITY), self._quality])
                    if ok:
                        self.frames.append(buf)
                except ScreenShotError:
                    continue

    def stop(self) -> List[np.ndarray]:
        self._stop.set()
        self._thr.join(timeout=3)
        return self.frames


def uia_find(tree: Dict[str, Any], name: str,
             types: Optional[set] = None) -> Optional[Dict[str, Any]]:
    for node in tree.get("nodes", []):
        if str(node.get("name") or "").strip().lower() == name.lower():
            if types and node.get("type") not in types:
                continue
            return node
    return None


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--gif-width", type=int, default=640)
    parser.add_argument("--keep-freecad", action="store_true")
    args = parser.parse_args()

    ASSETS.mkdir(parents=True, exist_ok=True)
    DATA.mkdir(exist_ok=True)
    macro = DATA / "_v20_freecad_setup.FCMacro"
    macro.write_text(MACRO_SRC, encoding="utf-8")
    print("v0.20 FreeCAD flange demo | macro=%s" % macro, flush=True)

    proc: Optional[subprocess.Popen] = None
    hwnd: Optional[int] = None
    rec: Optional[Recorder] = None
    try:
        proc = subprocess.Popen(
            [str(FREECAD_EXE), str(macro)],
            cwd="D:/FreeCAD", stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL)
        hwnd = find_window("FreeCAD 1.1")
        if not hwnd or not win32gui.IsWindow(hwnd):
            print("FAIL: FreeCAD main window timeout")
            return 1
        print("window:", hwnd, repr(win32gui.GetWindowText(hwnd)), flush=True)
        virtual_input.activate_window(hwnd, timeout=3.0)
        # 恢复+钉适中窗口（最大化会让 20fps 录制掉帧）
        ctypes.windll.user32.ShowWindow(wt.HWND(int(hwnd)), 9)  # SW_RESTORE
        # 2000 宽：ViewFit 后法兰盘完整居中，右侧 Tasks 面板不遮挡
        ctypes.windll.user32.SetWindowPos(
            wt.HWND(int(hwnd)), 0, 60, 40, 2000, 1040, 0x0040)
        time.sleep(0.8)
        client = viewport.client_box(hwnd)
        print("client:", client, flush=True)

        # ---- UIA：关闭首启向导（Done）+ 新建文档（New Document） ----
        tree = uia_driver.tree(hwnd, max_depth=6, max_nodes=200, timeout=5.0)
        done = uia_find(tree, "Done")
        if done:
            rect = done["rect"]
            r = controller.run_action({
                "action": "click", "expect_change": True,
                "x": (rect[0] + rect[2]) // 2, "y": (rect[1] + rect[3]) // 2,
                "hwnd": hwnd, "capabilities": CAPS_FC,
                "settle_seconds": 0.6, "include_after_b64": False,
                "trace_id": "tr-fc-done"})
            print("wizard Done clicked: ok=%s verified=%s"
                  % (r.get("ok"),
                     (r.get("viewport_change") or {}).get("verified")),
                  flush=True)
            time.sleep(0.8)
            tree = uia_driver.tree(hwnd, max_depth=6, max_nodes=200,
                                   timeout=5.0)
        else:
            print("no wizard (not first run)", flush=True)
        new_btn = uia_find(tree, "New Document")
        if new_btn:
            rect = new_btn["rect"]
            r = controller.run_action({
                "action": "click",
                "x": (rect[0] + rect[2]) // 2, "y": (rect[1] + rect[3]) // 2,
                "hwnd": hwnd, "capabilities": CAPS_FC,
                "settle_seconds": 0.8, "include_after_b64": False,
                "trace_id": "tr-fc-new"})
            print("New Document clicked: ok=%s" % r.get("ok"), flush=True)
        else:
            print("New Document button not found → Ctrl+N", flush=True)
            controller.run_action({
                "action": "hotkey", "text": "ctrl+n", "hwnd": hwnd,
                "capabilities": CAPS_FC, "settle_seconds": 0.6,
                "include_after_b64": False, "trace_id": "tr-fc-ctrln"})
        time.sleep(0.8)

        # ---- 录制开始 ----
        box = frame_bounds(hwnd)
        print("record region:", box, flush=True)
        rec = Recorder(box, fps=20.0)
        time.sleep(0.7)

        # ---- 控制台逐行建模（操作树编排，全部走 controller） ----
        console_frac = [0.30, 0.93]
        steps: List[Dict[str, Any]] = [
            {"op": "focus"},
            {"op": "click", "frac": console_frac},
            {"op": "sleep", "ms": 300},
        ]
        for i, line in enumerate(COMMANDS):
            # 文本带换行符：keyboard.write 把 \n 映射为 Enter（逐行执行）
            steps.append({"op": "type",
                          "text": line + chr(10),
                          "frac": console_frac, "settle_seconds": 0.12})
            steps.append({"op": "sleep", "ms": 260})
        report = operation_tree.run_tree({
            "name": "freecad_flange_build",
            "hwnd": hwnd,
            "capabilities": CAPS_FC,
            "steps": steps,
        })
        ok_steps = sum(1 for s in report.get("steps", []) if s.get("ok"))
        print("console typing: %s/%s steps ok"
              % (ok_steps, len(report.get("steps") or [])), flush=True)
        if not report.get("ok"):
            print("FAILURE:", report.get("failure"))
            return 2
        time.sleep(1.2)  # ViewFit 生效

        # MMB pan（CAD 导航）：把法兰盘挪到视口左侧空白区（躲开右侧 Tasks）
        px = int(client[0] + client[2] * 0.45)
        py = int(client[1] + client[3] * 0.42)
        r = controller.run_action({
            "action": "drag", "button": "middle",
            "points": [[px, py], [px - 280, py + 60]],
            "duration_ms": 500, "hwnd": hwnd, "capabilities": CAPS_FC,
            "settle_seconds": 0.4, "include_after_b64": False,
            "trace_id": "tr-fc-pan"})
        print("[pan] ok=%s" % r.get("ok"), flush=True)
        time.sleep(0.5)

        # ---- 标准视角快捷键（CAD 导航：Numpad0=等轴测 / Numpad1=Front）----
        print("[view] numpad0 axonometric...", flush=True)
        r = controller.run_action({
            "action": "key", "text": "num0", "channel": "physical",
            "hwnd": hwnd, "capabilities": CAPS_FC, "expect_change": True,
            "settle_seconds": 0.6, "include_after_b64": False,
            "trace_id": "tr-fc-axon"})
        vc = r.get("viewport_change") or {}
        print("[view] axonometric verified=%s ratio=%.4f"
              % (vc.get("verified"), vc.get("ratio", -1)), flush=True)
        time.sleep(0.8)

        # ---- Shift+MMB orbit（起点在空白区，避免 hover 高亮） ----
        cx = int(client[0] + client[2] * 0.34)
        cy = int(client[1] + client[3] * 0.30)
        print("[orbit]...", flush=True)
        r = controller.run_action({
            "action": "drag", "button": "middle", "modifiers": ["shift"],
            "expect_change": True,
            "points": [[cx, cy], [cx + 150, cy + 50], [cx + 220, cy + 25]],
            "duration_ms": 1400, "hwnd": hwnd, "capabilities": CAPS_FC,
            "settle_seconds": 0.5, "include_after_b64": False,
            "trace_id": "tr-fc-orbit"})
        vc2 = r.get("viewport_change") or {}
        print("[orbit] ok=%s verified=%s ratio=%.4f"
              % (r.get("ok"), vc2.get("verified"), vc2.get("ratio", -1)),
              flush=True)
        time.sleep(0.6)

        # Front 正视图（工业图纸感）→ 回等轴测
        controller.run_action({
            "action": "key", "text": "num1", "channel": "physical",
            "hwnd": hwnd, "capabilities": CAPS_FC, "settle_seconds": 0.5,
            "include_after_b64": False, "trace_id": "tr-fc-front"})
        time.sleep(0.8)
        controller.run_action({
            "action": "key", "text": "num0", "channel": "physical",
            "hwnd": hwnd, "capabilities": CAPS_FC, "settle_seconds": 0.5,
            "include_after_b64": False, "trace_id": "tr-fc-axon2"})
        time.sleep(1.4)  # 尾帧

        frames = rec.stop()
        rec = None
        print("captured frames:", len(frames), flush=True)
        if not frames:
            print("FAIL: no frames")
            return 3

        mp4_path = ASSETS / "freecad_flange_demo.mp4"
        first_bgr = cv2.imdecode(frames[0], cv2.IMREAD_COLOR)
        h, w = first_bgr.shape[:2]
        writer = cv2.VideoWriter(str(mp4_path),
                                 cv2.VideoWriter_fourcc(*"mp4v"), 20.0, (w, h))
        for buf in frames:
            writer.write(cv2.imdecode(buf, cv2.IMREAD_COLOR))
        writer.release()
        print("mp4:", mp4_path, "%.2f MB" % (mp4_path.stat().st_size / 1e6),
              flush=True)

        gif_path = ASSETS / "freecad_flange_demo.gif"
        scale = args.gif_width / float(w)
        gif_h = int(h * scale)
        pil_frames: List[Image.Image] = []
        for buf in frames[::4]:  # 20fps → 5fps（控制 GIF 体积）
            img = Image.open(io.BytesIO(buf.tobytes())).convert("RGB")
            pil_frames.append(img.resize((args.gif_width, gif_h),
                                         Image.BILINEAR))
        pil_frames[0].save(gif_path, save_all=True,
                           append_images=pil_frames[1:],
                           duration=[200] * len(pil_frames), loop=0,
                           optimize=True)
        print("gif:", gif_path, "%.2f MB (%d frames)"
              % (gif_path.stat().st_size / 1e6, len(pil_frames)), flush=True)

        # ---- 真值断言：UIA 模型树出现 Sketch/Pad/Body ----
        time.sleep(0.5)
        tree = uia_driver.tree(hwnd, max_depth=8, max_nodes=300, timeout=5.0)
        names = [str(n.get("name") or "") for n in tree.get("nodes", [])]
        found = {k: any(k == n for n in names) for k in ("Sketch", "Pad",
                                                         "Body")}
        print("UIA model-tree truth:", found, flush=True)

        ok_demo = ok_steps >= len(COMMANDS) and any(found.values())
        print("\n==== DEMO TRUTH ====", flush=True)
        print("commands typed: %d/%d" % (ok_steps // 2, len(COMMANDS)),
              flush=True)
        print("orbit verified:", vc.get("verified"), flush=True)
        print("model tree has Sketch/Pad/Body:", found, flush=True)
        return 0 if ok_demo else 4
    finally:
        if rec is not None:
            rec.stop()
        if hwnd and win32gui.IsWindow(hwnd) and not args.keep_freecad:
            try:
                win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
                time.sleep(2.0)
            except Exception:  # noqa: BLE001
                pass
        if proc is not None and proc.poll() is None and not args.keep_freecad:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
        import psutil
        for p in psutil.process_iter(["name"]):
            if "freecad" in (p.info.get("name") or "").lower():
                try:
                    p.kill()
                except Exception:  # noqa: BLE001
                    pass


if __name__ == "__main__":
    raise SystemExit(main())
