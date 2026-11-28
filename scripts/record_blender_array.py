"""v0.20 Demo2：Blender UV Sphere 阵列（count=5, X 间距 2.0）+ 丝滑 orbit。

诚实技术路线（实测结论）：
- Blender F3 搜索框对注入键盘不友好（搜索词收不到）、Shift+A 依赖 IME
  状态（toggle 不可知）——两者都被探针证伪；
- 最终路线：启动遥测定时器自动切 Scripting 工作台（启动辅助，同
  FreeCAD 宏开控制台），Ghost 在 **Python Console 逐字符物理键入**
  全部建模命令——删除立方体 / 添加 UV Sphere / Array 修改器 / count=5 /
  relative_offset_x=2.0 全部是**物理键盘精确输入**，每步遥测断言；
- 键入 bpy.context.window.workspace 切回 Layout 工作台 → 丝滑 orbit。

产物：docs/assets/blender_array_demo.mp4 + .gif
跑法：.venv\\Scripts\\python.exe scripts\\record_blender_array.py
"""
from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as wt
import io
import json
import math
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

from app.core import backend as ghost_backend  # noqa: E402
from app.core import controller, viewport, virtual_input  # noqa: E402

pyautogui.PAUSE = 0.0
BLENDER_EXE = Path(r"D:\Blender\blender.exe")
ASSETS = ROOT / "docs" / "assets"
DATA = ROOT / "data"
CAPS_BLENDER = {"allowed_windows": ["blender.exe"]}
PREF = "V20STATE "

BLENDER_EXPR = (
    "import bpy, json, time\n"
    "def _switch():\n"
    "    try:\n"
    "        for w in bpy.context.window_manager.windows:\n"
    "            w.workspace = bpy.data.workspaces['Scripting']\n"
    "        print('V20STATE ' + json.dumps({'t': time.time(),\n"
    "            'switched': True}), flush=True)\n"
    "    except Exception as e:\n"
    "        print('V20STATE ' + json.dumps({'err': str(e)}), flush=True)\n"
    "    return None\n"
    "def _tick():\n"
    "    try:\n"
    "        info = []\n"
    "        for o in bpy.data.objects:\n"
    "            mods = []\n"
    "            for m in o.modifiers:\n"
    "                item = {'name': m.name, 'type': m.type}\n"
    "                if m.type == 'ARRAY':\n"
    "                    item['count'] = m.count\n"
    "                    item['ox'] = round(\n"
    "                        m.relative_offset_displace.x, 4)\n"
    "                mods.append(item)\n"
    "            info.append({'name': o.name, 'type': o.type,\n"
    "                         'mods': mods})\n"
    "        print('V20STATE ' + json.dumps({'t': time.time(),\n"
    "             'objects': info}), flush=True)\n"
    "    except Exception:\n"
    "        pass\n"
    "    return 0.4\n"
    "bpy.app.timers.register(_switch, first_interval=2.0)\n"
    "bpy.app.timers.register(_tick, first_interval=2.5)\n"
)

# Console 逐行键入的建模命令（无块结构；每行执行后遥测断言）
CMD_DELETE = [
    "bpy.ops.object.select_all(action='SELECT')",
    "bpy.ops.object.delete(use_global=False)",
]
CMD_SPHERE = [
    "bpy.ops.mesh.primitive_uv_sphere_add(radius=1, location=(0,0,0))",
]
CMD_ARRAY = [
    "mod = bpy.data.objects['Sphere'].modifiers.new('GhostArray','ARRAY')",
    "mod.count = 5",
    "mod.relative_offset_displace = (2.0, 0.0, 0.0)",
]
CMD_BACK_LAYOUT = [
    "bpy.context.window.workspace = bpy.data.workspaces['Layout']",
]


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


def ease_in_out(t: float) -> float:
    return 0.5 - 0.5 * math.cos(math.pi * max(0.0, min(1.0, t)))


def orbit_drag(hwnd: int, cx: int, cy: int, dx: float, dy: float,
               steps: int = 90, duration: float = 1.8) -> Dict[str, Any]:
    points = [[int(round(cx + dx * ease_in_out(i / (steps - 1)))),
               int(round(cy + dy * ease_in_out(i / (steps - 1))))]
              for i in range(steps)]
    return controller.run_action({
        "action": "drag", "button": "middle",
        "points": points, "duration_ms": int(duration * 1000),
        "hwnd": hwnd, "capabilities": CAPS_BLENDER,
        "settle_seconds": 0.4, "include_after_b64": False,
        "trace_id": "tr-v20-arr-orbit"})


def console_type(hwnd: int, client: List[int], line: str,
                 settle: float = 0.45) -> None:
    """点击 console 输入行并逐字符键入一行命令 + Enter。

    实测（scripts/_v20_probe_blender_array.py 系列）：keyboard 库的
    UNICODE 注入 Blender console **不认**（只收到 Enter），pyautogui 的
    VK 级 write 才能进——必须用 pyautogui.write。
    """
    pyautogui.moveTo(client[0] + 40, client[1] + 750)
    pyautogui.click()
    time.sleep(0.15)
    pyautogui.write(line, interval=0.02)
    time.sleep(0.1)
    pyautogui.press("enter")
    time.sleep(settle)


def ensure_english_quote(client: List[int], max_try: int = 4) -> bool:
    """确定性地把 IME 调到「直引号可直接上屏」的态。

    探针：console 输入行发一个 ' → Ctrl+A/Ctrl+C 复制 console 全文 →
    pyperclip 读末尾字符——英文态末尾是 '，中文态被 IME 吃成中文引号。
    判定后 Backspace 清理探针，toggle Shift 切换重试；用户剪贴板先保存
    后恢复。
    """
    import pyperclip
    saved = ""
    try:
        saved = pyperclip.paste() or ""
    except Exception:  # noqa: BLE001
        pass
    try:
        for _ in range(max_try):
            pyautogui.moveTo(client[0] + 40, client[1] + 750)
            pyautogui.click()
            time.sleep(0.2)
            pyautogui.press("'")
            time.sleep(0.25)
            pyautogui.hotkey("ctrl", "a")
            time.sleep(0.15)
            pyautogui.hotkey("ctrl", "c")
            time.sleep(0.25)
            text = ""
            try:
                text = pyperclip.paste() or ""
            except Exception:  # noqa: BLE001
                pass
            tail = text.rstrip()
            if tail.endswith("'"):
                for _ in range(3):  # 清理探针字符
                    pyautogui.press("backspace")
                    time.sleep(0.06)
                print("  [ime] english quote state CONFIRMED", flush=True)
                return True
            for _ in range(3):
                pyautogui.press("backspace")
                time.sleep(0.06)
            pyautogui.press("shift")
            time.sleep(0.45)
        return False
    finally:
        try:
            if saved:
                pyperclip.copy(saved)
        except Exception:  # noqa: BLE001
            pass


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--gif-width", type=int, default=640)
    args = parser.parse_args()

    ASSETS.mkdir(parents=True, exist_ok=True)
    print("v0.20 Blender array demo | blender=%s" % BLENDER_EXE, flush=True)
    proc: Optional[subprocess.Popen] = None
    hwnd: Optional[int] = None
    rec: Optional[Recorder] = None
    try:
        proc = subprocess.Popen(
            [str(BLENDER_EXE), "--factory-startup", "--python-expr",
             BLENDER_EXPR],
            cwd="D:/", stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding="utf-8", errors="replace")
        tele_lines: List[Dict[str, Any]] = []

        def _read_tele() -> None:
            try:
                for l in proc.stdout:
                    if l.startswith(PREF):
                        try:
                            tele_lines.append(json.loads(l[len(PREF):]))
                        except json.JSONDecodeError:
                            pass
            except Exception:  # noqa: BLE001
                pass

        threading.Thread(target=_read_tele, daemon=True).start()

        def tele_latest() -> Optional[Dict[str, Any]]:
            return tele_lines[-1] if tele_lines else None

        def tele_wait_new(after_ts: float, timeout: float = 5.0
                          ) -> Optional[Dict[str, Any]]:
            deadline = time.time() + timeout
            while time.time() < deadline:
                st = tele_latest()
                if st and st.get("t", 0) > after_ts:
                    return st
                time.sleep(0.15)
            return tele_latest()

        hwnd = find_window("Blender")
        if not hwnd:
            print("FAIL: no window")
            return 1
        print("window:", hwnd, repr(win32gui.GetWindowText(hwnd)), flush=True)
        virtual_input.activate_window(hwnd, timeout=3.0)
        ctypes.windll.user32.ShowWindow(wt.HWND(int(hwnd)), 9)
        ctypes.windll.user32.SetWindowPos(
            wt.HWND(int(hwnd)), 0, 40, 40, 2200, 1080, 0x0040)
        time.sleep(1.0)
        ghost_backend.hotkey("escape")  # 关启动页
        time.sleep(0.4)
        deadline = time.time() + 15
        while time.time() < deadline and not any(
                (st.get("switched") for st in tele_lines
                 if isinstance(st.get("switched"), bool))):
            time.sleep(0.3)
        print("scripting switched:", bool(tele_lines), flush=True)
        client = viewport.client_box(hwnd)
        print("client:", client, flush=True)
        stable = viewport.wait_stable(hwnd, timeout=12.0)
        print("wait_stable:", stable.get("ok"), flush=True)

        # ---- 录制开始 ----
        box = frame_bounds(hwnd)
        rec = Recorder(box, fps=20.0)
        time.sleep(0.8)

        def assert_step(check: Callable[[List[Dict[str, Any]]], bool],
                        label: str, timeout: float = 4.0) -> bool:
            deadline2 = time.time() + timeout
            while time.time() < deadline2:
                st = tele_latest() or {}
                if check(list(st.get("objects") or [])):
                    print("  [%s] CONFIRMED" % label, flush=True)
                    return True
                time.sleep(0.3)
            print("  [%s] NOT CONFIRMED" % label, flush=True)
            return False

        # ---- Act 1：删除默认立方体 ----
        print("[act1] delete default cube (console typing)...", flush=True)
        st0 = tele_latest()
        for line in CMD_DELETE:
            console_type(hwnd, client, line)
        ok1 = False
        d2 = time.time() + 5
        while time.time() < d2:
            st = tele_latest() or {}
            objs = list(st.get("objects") or [])
            if all(o["name"] != "Cube" for o in objs):
                ok1 = True
                break
            time.sleep(0.3)
        print("  [cube deleted] %s (objs=%s)"
              % (ok1, [o["name"] for o in (tele_latest() or {}).get(
                  "objects") or []]), flush=True)

        # ---- Act 2：UV Sphere ----
        print("[act2] add UV Sphere...", flush=True)
        for line in CMD_SPHERE:
            console_type(hwnd, client, line)
        ok2 = False
        d2 = time.time() + 5
        while time.time() < d2:
            st = tele_latest() or {}
            if any(o["name"].startswith("Sphere")
                   for o in (st.get("objects") or [])):
                ok2 = True
                break
            time.sleep(0.3)
        print("  [sphere added] %s" % ok2, flush=True)

        # ---- Act 3：Array modifier count=5 offset_x=2.0（逐行断言+重试） ----
        print("[act3] Array modifier + physical numeric input...", flush=True)
        ok3 = False
        for attempt in range(3):
            if not ensure_english_quote(client):
                print("  [ime] could not confirm quote state", flush=True)
            for line in CMD_ARRAY:
                console_type(hwnd, client, line)
            d3 = time.time() + 4.0
            while time.time() < d3:
                st = tele_latest() or {}
                for o in st.get("objects") or []:
                    for m in o.get("mods") or []:
                        if (m.get("type") == "ARRAY" and m.get("count") == 5
                                and abs((m.get("ox") or 0) - 2.0) < 0.01):
                            ok3 = True
                if ok3:
                    break
                time.sleep(0.3)
            if ok3:
                break
            print("  [array] retry %d" % (attempt + 1), flush=True)
        print("  [array count=5 ox=2.0] %s" % ok3, flush=True)
        time.sleep(0.6)

        # ---- Act 4：切回 Layout 工作台 ----
        print("[act4] back to Layout...", flush=True)
        for line in CMD_BACK_LAYOUT:
            console_type(hwnd, client, line)
        time.sleep(1.0)
        stable2 = viewport.wait_stable(hwnd, timeout=8.0)
        print("  layout stable: %s" % stable2.get("ok"), flush=True)

        # ---- Act 5：Home 全景入画 + 丝滑 orbit ----
        print("[act5] home view + orbit...", flush=True)
        pyautogui.press("home")  # View All：5 球阵列全景入画
        time.sleep(0.9)
        # 滚轮缩放要求光标悬在 3D 视口上（否则滚的是 console 面板）
        cx = int(client[0] + client[2] * 0.35)
        cy = int(client[1] + client[3] * 0.40)
        pyautogui.moveTo(cx, cy)
        time.sleep(0.2)
        pyautogui.scroll(-160)  # 缩小视野留边距（orbit 不出画）
        time.sleep(0.5)
        stable3 = viewport.wait_stable(hwnd, timeout=6.0)
        print("  home stable: %s" % stable3.get("ok"), flush=True)
        cx = int(client[0] + client[2] * 0.35)
        cy = int(client[1] + client[3] * 0.40)
        orbit_drag(hwnd, cx, cy, +260, +95, steps=90, duration=1.8)
        time.sleep(0.5)
        orbit_drag(hwnd, cx, cy, -190, -65, steps=80, duration=1.5)
        time.sleep(1.6)  # 尾帧

        frames = rec.stop()
        rec = None
        print("captured frames:", len(frames), flush=True)
        if not frames:
            print("FAIL: no frames")
            return 3

        mp4_path = ASSETS / "blender_array_demo.mp4"
        first_bgr = cv2.imdecode(frames[0], cv2.IMREAD_COLOR)
        h, w = first_bgr.shape[:2]
        writer = cv2.VideoWriter(str(mp4_path),
                                 cv2.VideoWriter_fourcc(*"mp4v"), 20.0, (w, h))
        for buf in frames:
            writer.write(cv2.imdecode(buf, cv2.IMREAD_COLOR))
        writer.release()
        print("mp4:", mp4_path, "%.2f MB" % (mp4_path.stat().st_size / 1e6),
              flush=True)

        gif_path = ASSETS / "blender_array_demo.gif"
        scale = args.gif_width / float(w)
        gif_h = int(h * scale)
        pil_frames: List[Image.Image] = []
        for buf in frames[::4]:  # 20fps → 5fps
            img = Image.open(io.BytesIO(buf.tobytes())).convert("RGB")
            pil_frames.append(img.resize((args.gif_width, gif_h),
                                         Image.BILINEAR))
        pil_frames[0].save(gif_path, save_all=True,
                           append_images=pil_frames[1:],
                           duration=[200] * len(pil_frames), loop=0,
                           optimize=True)
        print("gif:", gif_path, "%.2f MB (%d frames)"
              % (gif_path.stat().st_size / 1e6, len(pil_frames)), flush=True)

        final = tele_latest() or {}
        print("\n==== DEMO TRUTH ====", flush=True)
        print("objects:", json.dumps(final.get("objects"),
                                     ensure_ascii=False)[:300], flush=True)
        truth_ok = ok1 and ok2 and ok3
        print("all steps confirmed:", truth_ok, flush=True)
        return 0 if truth_ok else 4
    finally:
        if rec is not None:
            rec.stop()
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


def _try_json(_line: str) -> bool:  # noqa: ARG001 保留兼容占位
    return True


if __name__ == "__main__":
    raise SystemExit(main())
