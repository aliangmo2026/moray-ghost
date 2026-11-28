"""v0.20 3D 视口空间感知原语 · 技术验证探针。

验证四件事（全部用自建 Tk 3D 靶窗，零真实账号/零 Blender 依赖）：

A. 中键拖拽旋转 + Shift+中键平移：
   - 用 Ghost 平台层 backend.mouse_down/move_to/release_pointer_buttons
     实现 60Hz「按住中键拖拽」原型（这正是 controller 未来要加的 button 原语）；
   - 目标窗口按 Blender 语义累计 yaw/pitch/pan；
   - 拖拽结束后用 before/after 截图做像素差验证（同时统计事件数/最大帧间隔）。

B. 模态快捷键（Blender G/S/R）：
   - 悬停视口 → 按 G/R → 移动鼠标（不按键）→ 左键/Enter 确认；
   - 数字输入（G X 1 0 Enter）与 Ctrl+S；
   - 指针移到面板后按键必须被忽略（上下文焦点）；
   - 通过 controller.run_action 再跑一遍 hotkey+move+hotkey，验证全安全管道。

C. 连续键盘节奏：20ms 间隔连发 14 键，统计丢键与事件间隔。

D. 拖拽「无变化」对照：在非视口区域中键拖拽，yaw 不变且像素差接近 0，
   证明「截图验证视图是否变化」的判据可区分真旋转与假动作。

跑法：.venv\\Scripts\\python.exe scripts\\_v20_probe_viewport.py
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

os.environ["GHOST_READ_ONLY_MODE"] = "false"  # 必须在 import app.core.config 之前

try:
    if sys.platform == "win32":
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
except OSError:
    pass

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import keyboard  # noqa: E402
import numpy as np  # noqa: E402
import pyautogui  # noqa: E402
import win32con  # noqa: E402
import win32gui  # noqa: E402
from PIL import Image  # noqa: E402

from app.core import backend, config, controller, screen_mss, virtual_input  # noqa: E402

TARGET = ROOT / "scripts" / "_v20_3d_target.py"
DATA = ROOT / "data"
RESULTS: List[Tuple[str, bool, str]] = []
PROCS: List[subprocess.Popen] = []

pyautogui.PAUSE = 0.0
pyautogui.FAILSAFE = True


def check(name: str, ok: bool, detail: str = "") -> bool:
    RESULTS.append((name, bool(ok), detail))
    print("[%s] %s%s" % ("PASS" if ok else "FAIL", name,
                        ("  | " + detail) if detail else ""), flush=True)
    return bool(ok)


class LineReader(threading.Thread):
    def __init__(self, pipe, sink: "queue.Queue[str]", err: bool = False):
        super().__init__(daemon=True)
        self.pipe = pipe
        self.sink = sink
        self.err = err
        self.all: List[str] = []

    def run(self) -> None:
        try:
            for line in self.pipe:
                self.all.append(line.rstrip("\n"))
                if self.err:
                    continue
                self.sink.put(line.rstrip("\n"))
        except Exception:  # noqa: BLE001
            pass


def start_target(stem: str) -> Tuple[subprocess.Popen, Dict[str, Any], Path, LineReader]:
    DATA.mkdir(exist_ok=True)
    log = DATA / ("_v20_%s.jsonl" % stem)
    try:
        log.unlink()
    except FileNotFoundError:
        pass
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["GHOST_READ_ONLY_MODE"] = "false"
    proc = subprocess.Popen(
        [sys.executable, "-u", str(TARGET), stem, str(log)],
        cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace", env=env)
    PROCS.append(proc)
    q: "queue.Queue[str]" = queue.Queue()
    out = LineReader(proc.stdout, q)
    err = LineReader(proc.stderr, q, err=True)
    out.start()
    err.start()
    deadline = time.time() + 20.0
    while time.time() < deadline:
        try:
            line = q.get(timeout=0.25)
        except queue.Empty:
            if proc.poll() is not None:
                break
            continue
        if line.startswith("READY "):
            info = json.loads(line[len("READY "):])
            return proc, info, log, err
    detail = "\n".join(err.all[-12:]) or "no output"
    raise RuntimeError("target failed to become ready: " + detail)


def stop_target(info: Dict[str, Any]) -> None:
    hwnd = int(info.get("hwnd") or 0)
    if hwnd and win32gui.IsWindow(hwnd):
        try:
            win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
        except Exception:  # noqa: BLE001
            pass
    time.sleep(0.4)


def close_procs() -> None:
    for proc in PROCS:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()


def get_title(hwnd: int) -> str:
    try:
        return win32gui.GetWindowText(hwnd)
    except Exception:  # noqa: BLE001
        return ""


def parse_title(hwnd: int) -> Dict[str, Any]:
    title = get_title(hwnd)
    fields: Dict[str, Any] = {"_title": title}
    for part in title.split("|")[1:]:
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
        x, y = str(fields.get("X", "0,0")).split(",")
        fields["PANX"], fields["PANY"] = float(x), float(y)
    except ValueError:
        fields["PANX"] = fields["PANY"] = 0.0
    return fields


def ensure_foreground(hwnd: int, timeout: float = 2.0) -> bool:
    if win32gui.GetForegroundWindow() == hwnd:
        return True
    virtual_input.activate_window(hwnd, timeout=timeout)
    deadline = time.time() + timeout
    while time.time() < deadline:
        if win32gui.GetForegroundWindow() == hwnd:
            return True
        time.sleep(0.05)
    return False


def grab_crop(box: List[int]) -> Tuple[Image.Image, Dict[str, int]]:
    img, origin = screen_mss.grab(1)
    left = int(box[0]) - int(origin["left"])
    top = int(box[1]) - int(origin["top"])
    crop = img.crop((left, top, left + int(box[2]), top + int(box[3])))
    return crop.convert("RGB"), origin


def diff_metrics(before: Image.Image, after: Image.Image,
                 masks: Optional[List[Tuple[int, int, int, int]]] = None
                 ) -> Dict[str, float]:
    if after.size != before.size:
        after = after.resize(before.size)
    a = np.asarray(before, dtype=np.int16)
    b = np.asarray(after, dtype=np.int16)
    delta = np.abs(a - b)
    maxd = delta.max(axis=2)
    if masks:
        for (x, y, w, h) in masks:
            x0 = max(0, int(x))
            y0 = max(0, int(y))
            x1 = min(maxd.shape[1], x0 + int(w))
            y1 = min(maxd.shape[0], y0 + int(h))
            if x1 > x0 and y1 > y0:
                maxd[y0:y1, x0:x1] = 0
                delta[y0:y1, x0:x1, :] = 0
    changed = maxd > 12
    return {
        "ratio": float(changed.mean()),
        "changed_px": int(changed.sum()),
        "mean": float(delta.mean()),
        "max": int(maxd.max()),
        "total_px": int(changed.size),
    }


def middle_drag(x0: int, y0: int, x1: int, y1: int, steps: int = 48,
                duration: float = 0.8, shift: bool = False) -> Dict[str, Any]:
    """按住中键拖拽原型：与 controller 现有 drag 循环同构，只是换 button。"""
    backend.move_to(x0, y0)
    time.sleep(0.08)
    if shift:
        backend.pyautogui.keyDown("shift")
        time.sleep(0.03)
    t0 = time.perf_counter()
    backend.mouse_down("middle")
    try:
        for i in range(1, steps + 1):
            f = i / float(steps)
            px = int(round(x0 + (x1 - x0) * f))
            py = int(round(y0 + (y1 - y0) * f))
            backend.move_to(px, py)
            ahead = t0 + duration * f - time.perf_counter()
            if ahead > 0:
                time.sleep(min(ahead, 0.05))
    finally:
        backend.release_pointer_buttons()
        if shift:
            backend.pyautogui.keyUp("shift")
    return {"elapsed_ms": int((time.perf_counter() - t0) * 1000),
            "steps": steps, "duration_ms": int(duration * 1000)}


def key_write(text: str, delay: float = 0.03) -> None:
    keyboard.write(text, delay=delay)


# 3D 快捷键必须走真实 VK：PostMessage 直投（实测绕开中文 IME 的
# VK_PROCESSKEY(229)）。char -> (VK, scan code)。
VK_SCAN = {
    "g": (0x47, 0x22), "s": (0x53, 0x1F), "r": (0x52, 0x13),
    "x": (0x58, 0x2D), "y": (0x59, 0x15), "z": (0x5A, 0x2C),
    "0": (0x30, 0x0B), "1": (0x31, 0x02), "2": (0x32, 0x03),
    "3": (0x33, 0x04), "4": (0x34, 0x05), "5": (0x35, 0x06),
    "6": (0x36, 0x07), "7": (0x37, 0x08), "8": (0x38, 0x09),
    "9": (0x39, 0x0A), "enter": (0x0D, 0x1C),
    "escape": (0x1B, 0x01),
}


def post_key(hwnd: int, vk: int, scan: int, down: bool) -> None:
    import win32con
    lparam = 1 | (scan << 16)
    if not down:
        lparam |= (1 << 30) | (1 << 31)
    win32gui.PostMessage(hwnd, win32con.WM_KEYDOWN if down
                         else win32con.WM_KEYUP, vk, lparam)


def tap_key(hwnd: int, name: str, hold: float = 0.02) -> None:
    vk, scan = VK_SCAN[name]
    post_key(hwnd, vk, scan, True)
    time.sleep(hold)
    post_key(hwnd, vk, scan, False)


def load_log(path: Path) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                rows.append(json.loads(line))
    except OSError:
        pass
    return rows


def log_kind(rows: List[Dict[str, Any]], kind: str) -> List[Dict[str, Any]]:
    return [r for r in rows if r.get("kind") == kind]


def part_a_mouse(hwnd: int, canvas: List[int], panel: List[int],
                 log: Path) -> Dict[str, float]:
    print("\n-- A 中键拖拽 / Shift+中键平移 / 截图验证 --")
    cx = int(canvas[0] + canvas[2] * 0.5)
    cy = int(canvas[1] + canvas[3] * 0.5)
    before_state = parse_title(hwnd)

    # 先把光标停进视口再拍 before（光标位置在 before/after 里会变化，蒙掉）
    backend.move_to(cx, cy)
    time.sleep(0.15)
    before, origin = grab_crop(canvas)

    drag = middle_drag(cx, cy, cx + 240, cy + 90, steps=54, duration=0.9)
    time.sleep(0.55)
    after, _ = grab_crop(canvas)
    after_state = parse_title(hwnd)

    end_x = int(origin["left"] + (cx + 240) - canvas[0])
    end_y = int(origin["top"] + (cy + 90) - canvas[1])
    start_x = int(origin["left"] + cx - canvas[0])
    start_y = int(origin["top"] + cy - canvas[1])
    masks = [(start_x - 22, start_y - 22, 44, 44),
             (end_x - 22, end_y - 22, 44, 44)]
    metrics = diff_metrics(before, after, masks)
    dyaw = after_state["Y"] - before_state["Y"]
    dpitch = after_state["P"] - before_state["P"]

    check("A1 中键拖拽被执行（mouse_down/move/up 全链路）",
          drag["steps"] == 54 and after_state["MN"] >= 10,
          "steps=%d target_moves=%d elapsed=%dms"
          % (drag["steps"], after_state["MN"], drag["elapsed_ms"]))
    check("A2 视图角度确实变化（yaw/pitch）",
          abs(dyaw) >= 20 and abs(dpitch) >= 5,
          "dyaw=%+d dpitch=%+d" % (dyaw, dpitch))
    check("A3 拖拽节奏平滑（最大相邻事件间隔 <= 120ms）",
          0 < after_state["GN"] <= 120,
          "max_gap=%dms duration=%dms" % (after_state["GN"], drag["elapsed_ms"]))
    check("A4 截图差异验证判定视图变化（changed ratio >= 0.5%）",
          metrics["ratio"] >= 0.005,
          "ratio=%.4f mean=%.2f changed_px=%d"
          % (metrics["ratio"], metrics["mean"], metrics["changed_px"]))
    check("A5 事件流水完整（moves >= 20）",
          len(log_kind(load_log(log), "middle_move")) >= 20,
          "moves=%d" % len(log_kind(load_log(log), "middle_move")))

    # Shift+中键平移
    before_state = parse_title(hwnd)
    backend.move_to(cx - 100, cy)
    time.sleep(0.1)
    before, origin = grab_crop(canvas)
    drag2 = middle_drag(cx - 100, cy, cx + 80, cy - 60, steps=32,
                        duration=0.55, shift=True)
    time.sleep(0.45)
    after, _ = grab_crop(canvas)
    after_state = parse_title(hwnd)
    dpanx = after_state["PANX"] - before_state["PANX"]
    dpany = after_state["PANY"] - before_state["PANY"]
    dyaw2 = after_state["Y"] - before_state["Y"]
    check("A6 Shift+中键 → 平移而非旋转",
          abs(dpanx) >= 100 and abs(dpany) >= 30 and abs(dyaw2) <= 2,
          "dpan=(%+.0f,%+.0f) dyaw=%+d" % (dpanx, dpany, dyaw2))
    check("A7 平移后截图差异可观测",
          diff_metrics(before, after)["ratio"] >= 0.002,
          "ratio=%.4f" % diff_metrics(before, after)["ratio"])

    # 无变化对照：面板上中键拖拽
    before_state = parse_title(hwnd)
    px = int(panel[0] + panel[2] * 0.5)
    py = int(panel[1] + panel[3] * 0.5)
    backend.move_to(px, py)
    time.sleep(0.12)
    before, _ = grab_crop(canvas)
    middle_drag(px, py, px + 90, py + 70, steps=24, duration=0.4)
    time.sleep(0.35)
    after, _ = grab_crop(canvas)
    after_state = parse_title(hwnd)
    control = diff_metrics(before, after)
    check("A8 非视口中键拖拽 → yaw 不变（上下文隔离）",
          after_state["Y"] == before_state["Y"],
          "yaw=%d" % after_state["Y"])
    check("A9 非视口拖拽截图差异接近 0（验证判据不误报）",
          control["ratio"] <= 0.001,
          "ratio=%.5f changed_px=%d"
          % (control["ratio"], control["changed_px"]))
    return {"drag": drag, "drag2": drag2, "metrics": metrics,
            "control": control}


def part_b_modal(hwnd: int, canvas: List[int], panel: List[int],
                 log: Path) -> Dict[str, Any]:
    print("\n-- B 模态快捷键 G/S/R / 数字输入 / 上下文 --")
    cx = int(canvas[0] + canvas[2] * 0.5)
    cy = int(canvas[1] + canvas[3] * 0.5)
    backend.move_to(cx, cy)
    pyautogui.click()  # 视口左键聚焦（不改变几何）
    time.sleep(0.15)
    before_state = parse_title(hwnd)
    before, _ = grab_crop(canvas)

    tap_key(hwnd, "g", 0.03)
    time.sleep(0.08)
    for i in range(1, 7):
        backend.move_to(cx + i * 20, cy)
        time.sleep(0.025)
    pyautogui.click()
    time.sleep(0.35)
    after, _ = grab_crop(canvas)
    after_state = parse_title(hwnd)
    metrics = diff_metrics(before, after)
    check("B1 G 模态 → 移动 → 左键确认",
          after_state["M"] == "idle" and abs(after_state["XF"]) > 1.0
          and after_state["CM"] > before_state["CM"],
          "mode=%s XF=%.2f commits=%d"
          % (after_state["M"], after_state["XF"], after_state["CM"]))
    check("B2 模态几何变化可被截图验证",
          metrics["ratio"] >= 0.002,
          "ratio=%.4f" % metrics["ratio"])

    # R 模态 + 数字输入（R X 45 Enter）
    before_state = parse_title(hwnd)
    tap_key(hwnd, "r")
    time.sleep(0.08)
    tap_key(hwnd, "x")
    tap_key(hwnd, "4")
    tap_key(hwnd, "5")
    tap_key(hwnd, "enter")
    time.sleep(0.35)
    after_state = parse_title(hwnd)
    check("B3 R 模态 + 轴 + 数字 + Enter 提交",
          after_state["M"] == "idle" and abs(after_state["XF"] - 45.0) < 0.01
          and after_state["CM"] > before_state["CM"],
          "mode=%s XF=%.2f (axis 已在提交时复位)"
          % (after_state["M"], after_state["XF"]))

    # 上下文：指针移到面板后按 R 必须被忽略
    px = int(panel[0] + panel[2] * 0.5)
    py = int(panel[1] + panel[3] * 0.5)
    backend.move_to(px, py)
    time.sleep(0.12)
    before_state = parse_title(hwnd)
    tap_key(hwnd, "r")
    time.sleep(0.15)
    after_state = parse_title(hwnd)
    check("B4 指针在面板 → 快捷键被忽略（Blender 区域上下文）",
          after_state["IG"] > before_state["IG"]
          and after_state["M"] == "idle"
          and after_state["XF"] == before_state["XF"],
          "ignored=%d mode=%s XF=%.2f"
          % (after_state["IG"], after_state["M"], after_state["XF"]))

    # Ctrl+S 全局快捷键
    backend.move_to(cx, cy)
    time.sleep(0.1)
    before_state = parse_title(hwnd)
    pyautogui.hotkey("ctrl", "s")
    time.sleep(0.2)
    after_state = parse_title(hwnd)
    check("B5 Ctrl+S 全局快捷键送达",
          after_state["SV"] > before_state["SV"],
          "saves=%d" % after_state["SV"])

    # 连续按键节奏：20ms 间隔 14 键，检查丢键
    backend.move_to(cx, cy)
    time.sleep(0.1)
    before_state = parse_title(hwnd)
    for ch in "gx123456789012":
        tap_key(hwnd, ch, 0.01)
        time.sleep(0.01)
    time.sleep(0.15)
    after_state = parse_title(hwnd)
    keyboard.send("escape")
    time.sleep(0.1)
    key_delta = after_state["K"] - before_state["K"]
    rows = [r for r in load_log(log) if r.get("kind") == "key"
            and r.get("action") in ("numeric", "axis", "modal_start")][-14:]
    gaps: List[float] = []
    for prev, cur in zip(rows, rows[1:]):
        gaps.append((cur["t"] - prev["t"]) * 1000.0)
    max_gap = max(gaps) if gaps else 0.0
    check("B6 20ms 连发 14 键无丢失",
          key_delta == 14,
          "received=%d sent=14 max_key_gap=%.1fms" % (key_delta, max_gap))
    check("B7 连续按键间隔稳定（最大 <= 120ms）",
          max_gap <= 120.0, "max_key_gap=%.1fms" % max_gap)

    # controller 安全管道 + 虚拟键直投：move → G → move → Enter
    backend.move_to(cx, cy)
    time.sleep(0.1)
    ensure_foreground(hwnd)
    before_state = parse_title(hwnd)
    caps = {"allowed_windows": ["python.exe"]}
    r1 = controller.run_action({"action": "move", "x": cx, "y": cy})
    tap_key(hwnd, "g")
    time.sleep(0.12)
    r3 = controller.run_action({"action": "move", "x": cx + 120, "y": cy})
    tap_key(hwnd, "enter")
    time.sleep(0.35)
    after_state = parse_title(hwnd)
    check("B8 controller move + 虚拟键直投跑通 G 模态",
          r1.get("ok") is not False and r3.get("ok") is not False
          and after_state["CM"] > before_state["CM"]
          and abs(after_state["XF"]) > 0.5,
          "commits=%d XF=%.2f elapsed=%sms"
          % (after_state["CM"], after_state["XF"],
             sum(int(r.get("elapsed_ms") or 0) for r in (r1, r3))))
    # controller 的物理 hotkey 管道对非字母键仍可用；字母键在中文 IME 下
    # 会被 229 拦截，必须走虚拟通道（v0.20 结论）。
    r_esc = controller.run_action({
        "action": "hotkey", "text": "escape", "hwnd": hwnd,
        "capabilities": caps, "settle_seconds": 0.1,
        "include_after_b64": False})
    check("B9 controller 物理 hotkey 管道（Escape）可用",
          r_esc.get("ok") is not False, "elapsed=%sms"
          % r_esc.get("elapsed_ms"))
    return {"after_state": after_state}


def main() -> int:
    print("v0.20 3D viewport probe | python=" + sys.executable)
    print("read_only=%s dpi=%s screen=%s"
          % (config.READ_ONLY_MODE,
             ctypes.windll.user32.GetSystemMetrics(0),
             ctypes.windll.user32.GetSystemMetrics(1)))
    info: Optional[Dict[str, Any]] = None
    try:
        proc, info, log, err = start_target("probe")
        hwnd = int(info["hwnd"])
        canvas = list(info["canvas"])
        panel = list(info["panel"])
        print("target hwnd=%s canvas=%s panel=%s"
              % (hwnd, canvas, panel))
        check("0 靶窗启动并给出 DPI 物理坐标 bbox",
              hwnd > 0 and canvas[2] > 600 and canvas[3] > 500,
              "canvas=%s" % canvas)
        check("0b 靶窗进入前台", ensure_foreground(hwnd),
              "fg=%s title=%r" % (win32gui.GetForegroundWindow(),
                                  get_title(hwnd)[:80]))

        part_a_mouse(hwnd, canvas, panel, log)
        part_b_modal(hwnd, canvas, panel, log)

        rows = load_log(log)
        print("\n事件统计: " + json.dumps({
            "middle_down": len(log_kind(rows, "middle_down")),
            "middle_move": len(log_kind(rows, "middle_move")),
            "middle_up": len(log_kind(rows, "middle_up")),
            "modal_motion": len(log_kind(rows, "modal_motion")),
            "commit": len(log_kind(rows, "commit")),
            "key": len(log_kind(rows, "key")),
        }, ensure_ascii=False))
        final = parse_title(hwnd)
        print("final title fields: " + json.dumps(final, ensure_ascii=False))
        check("Z 靶窗全程存活（无崩溃/无卡死）", proc.poll() is None,
              "exitcode=%r" % proc.poll())
    except Exception as exc:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        check("Z 探针无异常完成", False, repr(exc))
    finally:
        if info:
            stop_target(info)
        close_procs()

    failed = [r for r in RESULTS if not r[1]]
    print("\n==== %d/%d PASS ====" % (len(RESULTS) - len(failed), len(RESULTS)))
    for name, _ok, detail in failed:
        print("FAILED: %s | %s" % (name, detail))
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
