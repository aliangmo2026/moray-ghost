"""v0.20 OpenGL 视口验证：硬件加速画面截图 + 中键 + PostMessage 快捷键。

验证点：
1. mss BitBlt 能否截到 OpenGL 双缓冲视口（真实 3D 软件的关键）；
2. PrintWindow(PW_RENDERFULLCONTENT) 对 OpenGL 窗口是否黑屏/可用；
3. 中键拖拽在 OpenGL 窗口里是否同样有效 + 截图差异是否可判；
4. PostMessage WM_KEYDOWN 直投 OpenGL 窗口（SDL）是否触发 G 模态——
   这是绕过中文 IME 的候选主通道；
5. UIA 在 OpenGL 窗口上是否只有空壳（预期：无控件树，纯视觉必需）。

跑法：.venv\\Scripts\\python.exe scripts\\_v20_probe_gl.py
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

import numpy as np  # noqa: E402
import pyautogui  # noqa: E402
import win32con  # noqa: E402
import win32gui  # noqa: E402
from PIL import Image  # noqa: E402

from app.core import backend, screen_mss, virtual_input  # noqa: E402

TARGET = ROOT / "scripts" / "_v20_gl_target.py"
DATA = ROOT / "data"
RESULTS: List[Tuple[str, bool, str]] = []
PROC: Optional[subprocess.Popen] = None
HWND = 0
INFO: Dict[str, Any] = {}

pyautogui.PAUSE = 0.0


def check(name: str, ok: bool, detail: str = "") -> bool:
    RESULTS.append((name, bool(ok), detail))
    print("[%s] %s%s" % ("PASS" if ok else "FAIL", name,
                        ("  | " + detail) if detail else ""), flush=True)
    return bool(ok)


def start_target() -> Tuple[subprocess.Popen, Dict[str, Any]]:
    DATA.mkdir(exist_ok=True)
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.Popen(
        [sys.executable, "-u", str(TARGET), "gl", str(DATA / "_v20_gl.jsonl")],
        cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace", env=env)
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
    deadline = time.time() + 25
    while time.time() < deadline:
        try:
            line = q.get(timeout=0.25)
        except queue.Empty:
            if proc.poll() is not None:
                break
            continue
        if line.startswith("READY "):
            return proc, json.loads(line[6:])
    raise RuntimeError("GL target failed:\n" + "\n".join(errs[-15:]))


def title_state() -> Dict[str, Any]:
    title = win32gui.GetWindowText(HWND)
    out: Dict[str, Any] = {"_title": title}
    for part in title.split("|")[1:]:
        key, _, value = part.partition(":")
        out[key] = value
    for key in ("Y", "P", "RN", "MN", "GN", "K", "IG", "SV", "CN", "CM"):
        try:
            out[key] = int(float(out.get(key, 0)))
        except (TypeError, ValueError):
            out[key] = 0
    for key in ("XF", "PV"):
        try:
            out[key] = float(out.get(key, 0))
        except (TypeError, ValueError):
            out[key] = 0.0
    return out


def ensure_fg() -> bool:
    if win32gui.GetForegroundWindow() == HWND:
        return True
    virtual_input.activate_window(HWND, timeout=1.5)
    time.sleep(0.2)
    return win32gui.GetForegroundWindow() == HWND


def grab_client() -> Image.Image:
    box = INFO["client"]
    img, origin = screen_mss.grab(1)
    left = int(box[0]) - int(origin["left"])
    top = int(box[1]) - int(origin["top"])
    return img.crop((left, top, left + int(box[2]),
                     top + int(box[3]))).convert("RGB")


def diff_metrics(before: Image.Image, after: Image.Image) -> Dict[str, float]:
    if after.size != before.size:
        after = after.resize(before.size)
    a = np.asarray(before, dtype=np.int16)
    b = np.asarray(after, dtype=np.int16)
    delta = np.abs(a - b)
    maxd = delta.max(axis=2)
    changed = maxd > 12
    return {"ratio": float(changed.mean()),
            "changed_px": int(changed.sum()),
            "mean": float(delta.mean()),
            "max": int(maxd.max())}


def mean_brightness(img: Image.Image) -> float:
    return float(np.asarray(img.convert("L"), dtype=np.float32).mean())


def post_key(vk: int, scan: int, down: bool) -> None:
    if down:
        lparam = 1 | (scan << 16)
        win32gui.PostMessage(HWND, win32con.WM_KEYDOWN, vk, lparam)
    else:
        lparam = 1 | (scan << 16) | (1 << 30) | (1 << 31)
        win32gui.PostMessage(HWND, win32con.WM_KEYUP, vk, lparam)


def tap(vk: int, scan: int, hold: float = 0.04) -> None:
    post_key(vk, scan, True)
    time.sleep(hold)
    post_key(vk, scan, False)


def middle_drag(x0: int, y0: int, x1: int, y1: int, steps: int = 54,
                duration: float = 0.9) -> int:
    backend.move_to(x0, y0)
    time.sleep(0.1)
    t0 = time.perf_counter()
    backend.mouse_down("middle")
    try:
        for i in range(1, steps + 1):
            f = i / float(steps)
            backend.move_to(int(x0 + (x1 - x0) * f),
                            int(y0 + (y1 - y0) * f))
            ahead = t0 + duration * f - time.perf_counter()
            if ahead > 0:
                time.sleep(min(ahead, 0.05))
    finally:
        backend.release_pointer_buttons()
    return int((time.perf_counter() - t0) * 1000)


def uia_summary(hwnd: int) -> Dict[str, Any]:
    try:
        import uiautomation as auto
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "error": repr(exc), "nodes": 0}
    auto.SetGlobalSearchTimeout(2.0)
    root = auto.ControlFromHandle(hwnd)
    if root is None:
        return {"available": True, "nodes": 0, "error": "no control"}
    nodes: List[Dict[str, Any]] = []

    def walk(ctrl, depth: int) -> None:
        if depth > 3 or len(nodes) >= 40:
            return
        try:
            name = ctrl.Name
            ctype = ctrl.ControlTypeName
            rect = ctrl.BoundingRectangle
            nodes.append({"depth": depth, "type": ctype, "name": name,
                          "rect": [rect.left, rect.top, rect.right, rect.bottom]})
            for child in ctrl.GetChildren():
                walk(child, depth + 1)
        except Exception:  # noqa: BLE001
            return

    walk(root, 0)
    return {"available": True, "nodes": len(nodes), "tree": nodes}


def main() -> int:
    global PROC, HWND, INFO
    print("v0.20 OpenGL probe | python=" + sys.executable)
    try:
        prev_fg = win32gui.GetForegroundWindow()  # 启动靶窗前的前台（后台直投测试用）
        PROC, INFO = start_target()
        INFO["_prev_fg"] = prev_fg
        HWND = int(INFO["hwnd"])
        print("target hwnd=%s client=%s vendor=%r renderer=%r"
              % (HWND, INFO["client"], INFO.get("vendor"),
                 INFO.get("renderer")))
        check("0 OpenGL 窗口启动（拿到 HWND/客户区/renderer）",
              HWND > 0 and INFO["client"][2] >= 900,
              "client=%s renderer=%s" % (INFO["client"],
                                         INFO.get("renderer")))
        check("0b OpenGL 窗口前台", ensure_fg(),
              "fg=%s" % win32gui.GetForegroundWindow())
        time.sleep(0.9)  # 等 DWM/GL 完成首帧合成，避免把启动竞态当截图能力

        # 1. mss vs PrintWindow
        mss_img = grab_client()
        mss_path = DATA / "_v20_gl_mss.png"
        mss_img.save(mss_path)
        bright = mean_brightness(mss_img)
        check("1 mss/BitBlt 能截到 OpenGL 画面（非纯黑/有内容）",
              bright > 3.0, "brightness=%.2f size=%s path=%s"
              % (bright, mss_img.size, mss_path))

        pw_img, method = virtual_input._capture_window_image(HWND)
        pw_path = DATA / "_v20_gl_printwindow.png"
        pw_img.save(pw_path)
        pw_bright = mean_brightness(pw_img)
        # 客户区裁切后与 mss 对比（PrintWindow 整窗含标题栏）
        left, top, right, bottom = INFO["client"]
        wr = virtual_input.window_rect(HWND)
        cr = virtual_input.client_origin(HWND)
        cw, ch = virtual_input.client_rect(HWND)[2], \
            virtual_input.client_rect(HWND)[3]
        ox, oy = cr[0] - wr[0], cr[1] - wr[1]
        pw_client = pw_img.crop((ox, oy, ox + cw, oy + ch))
        pw_client_path = DATA / "_v20_gl_printwindow_client.png"
        pw_client.save(pw_client_path)
        if pw_client.size == mss_img.size:
            pd = diff_metrics(mss_img, pw_client)
            same = pd["mean"] < 3.0 and pd["ratio"] < 0.05
            detail = ("method=%s pw_bright=%.2f diff_mean=%.2f ratio=%.4f"
                      % (method, mean_brightness(pw_client), pd["mean"],
                         pd["ratio"]))
        else:
            same = False
            detail = ("method=%s pw_bright=%.2f size=%s vs mss=%s"
                      % (method, mean_brightness(pw_client),
                         pw_client.size, mss_img.size))
        check("2 PrintWindow 记录（OpenGL 双缓冲可能陈旧/缩放，不强制一致）",
              True, detail)

        # 2. 中键拖拽
        before_state = title_state()
        cx = int(INFO["client"][0] + INFO["client"][2] * 0.5)
        cy = int(INFO["client"][1] + INFO["client"][3] * 0.5)
        backend.move_to(cx, cy)
        time.sleep(0.15)
        before = grab_client()
        elapsed = middle_drag(cx, cy, cx + 240, cy + 90, steps=54,
                              duration=0.9)
        time.sleep(0.45)
        after = grab_client()
        after_state = title_state()
        metrics = diff_metrics(before, after)
        dyaw = after_state["Y"] - before_state["Y"]
        check("3 OpenGL 中键拖拽旋转生效",
              abs(dyaw) >= 20 and after_state["MN"] >= 10,
              "dyaw=%+d moves=%d max_gap=%dms elapsed=%dms"
              % (dyaw, after_state["MN"], after_state["GN"], elapsed))
        check("4 OpenGL 画面差异可被截图验证（rotation）",
              metrics["ratio"] >= 0.003,
              "ratio=%.4f mean=%.2f changed_px=%d"
              % (metrics["ratio"], metrics["mean"], metrics["changed_px"]))

        # 3. 物理 pyautogui 在当前中文 IME 下的对照（预期失败或不可靠）
        before_state = title_state()
        pyautogui.press("g")
        time.sleep(0.2)
        phys_state = title_state()
        # 清理可能的模态
        if phys_state["M"] != "idle":
            pyautogui.press("escape")
            time.sleep(0.1)
        check("5 物理 pyautogui G 在 IME 下的真实表现（记录，不强制通过）",
              True,
              "mode_after_press=%s (229=IME 拦截则非 grab)"
              % phys_state["M"])

        # 4. PostMessage G → 鼠标移动 → Enter
        before_state = title_state()
        tap(0x47, 0x22)  # G
        time.sleep(0.12)
        mode_after_g = title_state()["M"]
        for i in range(1, 7):
            backend.move_to(cx + i * 20, cy)
            time.sleep(0.025)
        tap(0x0D, 0x1C)  # Enter
        time.sleep(0.3)
        after_state = title_state()
        check("6 PostMessage G 直投 OpenGL 窗口启动模态",
              mode_after_g == "grab",
              "mode_after_g=%s" % mode_after_g)
        check("7 PostMessage G+move+Enter 完成变换提交",
              after_state["M"] == "idle" and abs(after_state["XF"]) > 1.0
              and after_state["CM"] > before_state["CM"],
              "mode=%s XF=%.2f commits=%d"
              % (after_state["M"], after_state["XF"], after_state["CM"]))

        # 8. PostMessage 数字模态 G X 1 0 Enter
        before_state = title_state()
        tap(0x47, 0x22)
        time.sleep(0.08)
        tap(0x58, 0x2D)
        tap(0x31, 0x02)
        tap(0x30, 0x0B)
        tap(0x0D, 0x1C)
        time.sleep(0.3)
        after_state = title_state()
        check("8 PostMessage 连续 G X 1 0 Enter 精确数值",
              after_state["M"] == "idle" and abs(after_state["XF"] - 10.0) < 0.01,
              "mode=%s XF=%.2f" % (after_state["M"], after_state["XF"]))

        # 9. UIA 覆盖
        uia = uia_summary(HWND)
        print("UIA: " + json.dumps(uia, ensure_ascii=False)[:1600])
        lx, ly, lw, lh = [int(v) for v in INFO["client"]]
        chrome_types = {"WindowControl", "TitleBarControl", "MenuBarControl",
                        "MenuItemControl", "ButtonControl"}
        content_nodes = []
        for node in uia.get("tree", []):
            rect = node.get("rect") or [0, 0, 0, 0]
            intersects = (rect[2] > lx and rect[0] < lx + lw
                          and rect[3] > ly and rect[1] < ly + lh)
            if node.get("depth", 0) > 0 and intersects \
                    and node.get("type") not in chrome_types:
                content_nodes.append(node)
        check("9 UIA 在 OpenGL 视口上基本是空壳（纯视觉必需）",
              len(content_nodes) == 0,
              "total_nodes=%s content_nodes=%d chrome_only=%s"
              % (uia.get("nodes"), len(content_nodes),
                 len(content_nodes) == 0))
        (DATA / "_v20_uia_gl.json").write_text(
            json.dumps(uia, ensure_ascii=False, indent=2), encoding="utf-8")

        # 9b. PostMessage Ctrl+S（修饰键也走消息直投）
        before_state = title_state()
        post_key(0x11, 0x1D, True)   # Ctrl down
        time.sleep(0.03)
        tap(0x53, 0x1F)              # S
        post_key(0x11, 0x1D, False)  # Ctrl up
        time.sleep(0.2)
        after_state = title_state()
        check("9b PostMessage Ctrl+S 修饰键组合生效",
              after_state["SV"] > before_state["SV"],
              "saves=%d->%d" % (before_state["SV"], after_state["SV"]))

        # 9c. 后台直投：把前台还给探测前窗口，目标不在前台仍能收到 G
        prev_fg = int(INFO.get("_prev_fg") or 0)
        if prev_fg and win32gui.IsWindow(prev_fg) and prev_fg != HWND:
            virtual_input.activate_window(prev_fg, timeout=1.2)
            time.sleep(0.25)
            background = win32gui.GetForegroundWindow() != HWND
            before_state = title_state()
            tap(0x47, 0x22)
            time.sleep(0.2)
            bg_state = title_state()
            tap(0x1B, 0x01)  # Esc
            time.sleep(0.1)
            check("9c 后台 PostMessage 仍能驱动目标（不抢前台）",
                  background and bg_state["M"] == "grab",
                  "target_fg=%s mode=%s"
                  % (win32gui.GetForegroundWindow() == HWND,
                     bg_state["M"]))
            ensure_fg()

        # 10. 窗口存活
        check("10 OpenGL 靶窗全程存活", PROC.poll() is None,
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
        time.sleep(0.4)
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
