"""v0.20 GPU 视口截图通道对比：mss / PrintWindow / DXGI / WGC。

在 OpenGL 双缓冲窗口上做「旋转前 vs 旋转后」差异检测，判定每种通道
是否真的抓到了当前 GPU 画面（而不是窗口后面的桌面，或陈旧的初始帧）：

- mss（GDI BitBlt 桌面）：实测可能抓到 GL 窗口后面的 ZCode 页面；
- PrintWindow(PW_RENDERFULLCONTENT)：实测可能抓到陈旧帧（标题仍 Y:32）；
- dxcam（DXGI Desktop Duplication）：抓合成后的桌面，应包含 GPU 视口；
- windows-capture（Windows Graphics Capture，按 hwnd）：抓窗口内容。

判据：旋转后 diff_ratio 显著（>0.003）且画面亮度接近深色视口；
若某通道 diff≈0，说明它没有看到旋转（陈旧/透明）。

跑法：.venv\\Scripts\\python.exe scripts\\_v20_probe_capture.py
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
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.Popen(
        [sys.executable, "-u", str(TARGET), "cap"], cwd=str(ROOT),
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
    raise RuntimeError("target failed:\n" + "\n".join(errs[-12:]))


def ensure_fg() -> bool:
    if win32gui.GetForegroundWindow() == HWND:
        return True
    virtual_input.activate_window(HWND, timeout=1.5)
    time.sleep(0.2)
    return win32gui.GetForegroundWindow() == HWND


def diff_metrics(before: Image.Image, after: Image.Image) -> Dict[str, float]:
    if after.size != before.size:
        after = after.resize(before.size)
    a = np.asarray(before.convert("RGB"), dtype=np.int16)
    b = np.asarray(after.convert("RGB"), dtype=np.int16)
    delta = np.abs(a - b)
    maxd = delta.max(axis=2)
    changed = maxd > 12
    return {"ratio": float(changed.mean()),
            "changed_px": int(changed.sum()),
            "mean": float(delta.mean()),
            "brightness": float(np.asarray(before.convert("L"),
                                           dtype=np.float32).mean())}


def mss_capture() -> Image.Image:
    box = INFO["client"]
    img, origin = screen_mss.grab(1)
    left = int(box[0]) - int(origin["left"])
    top = int(box[1]) - int(origin["top"])
    return img.crop((left, top, left + int(box[2]),
                     top + int(box[3]))).convert("RGB")


def printwindow_capture() -> Image.Image:
    img, _method = virtual_input._capture_window_image(HWND)
    left, top, right, bottom = INFO["client"]
    wr = virtual_input.window_rect(HWND)
    ox, oy = left - wr[0], top - wr[1]
    cw, ch = right - left, bottom - top
    return img.crop((ox, oy, ox + cw, oy + ch)).convert("RGB")


def dxcam_capture(camera) -> Optional[Image.Image]:
    box = INFO["client"]
    region = (int(box[0]), int(box[1]),
              int(box[0] + box[2]), int(box[1] + box[3]))
    for _ in range(10):
        frame = camera.grab(region=region)
        if frame is not None:
            return Image.fromarray(frame[:, :, :3]).convert("RGB")
        time.sleep(0.03)
    return None


def wgc_capture() -> Optional[Image.Image]:
    from windows_capture import WindowsCapture
    frames: List[np.ndarray] = []
    got = threading.Event()

    cap = WindowsCapture(window_hwnd=HWND, cursor_capture=False,
                         draw_border=False)

    @cap.event
    def on_frame_arrived(frame, capture_control):
        try:
            bgr = frame.convert_to_bgr()
            frames.append(np.asarray(bgr.frame_buffer).copy())
        finally:
            got.set()
            capture_control.stop()

    @cap.event
    def on_closed():
        return None

    try:
        control = cap.start_free_threaded()
        got.wait(4.0)
        control.stop()
        control.wait()
    except Exception as exc:  # noqa: BLE001
        print("WGC failed: " + repr(exc), flush=True)
        return None
    if not frames:
        return None
    arr = frames[0]
    if arr.ndim == 3 and arr.shape[2] >= 3:
        arr = arr[:, :, :3][:, :, ::-1]  # BGR -> RGB
    return Image.fromarray(arr).convert("RGB")


def middle_drag(x0: int, y0: int, x1: int, y1: int, steps: int = 54,
                duration: float = 0.9) -> None:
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


def title_state() -> Dict[str, Any]:
    title = win32gui.GetWindowText(HWND)
    out: Dict[str, Any] = {"_title": title}
    for part in title.split("|")[1:]:
        key, _, value = part.partition(":")
        out[key] = value
    return out


def main() -> int:
    global PROC, HWND, INFO
    print("v0.20 GPU capture probe | python=" + sys.executable)
    camera = None
    pre_fg = 0
    try:
        pre_fg = win32gui.GetForegroundWindow()
        PROC, INFO = start_target()
        HWND = int(INFO["hwnd"])
        print("target hwnd=%s client=%s renderer=%r"
              % (HWND, INFO["client"], INFO.get("renderer")))
        check("0 OpenGL 靶窗启动/前台", ensure_fg(),
              "fg=%s" % win32gui.GetForegroundWindow())
        # 窗口刚显示时 DWM/GL 可能尚未合成稳定：先等画面落地，避免把
        # 「透明期/陈旧帧」误判为截图通道能力。
        time.sleep(0.9)

        try:
            ctypes.windll.combase.RoInitialize(0)  # WGC 需要 WinRT（STA，
            # 与 comtypes/dxcam 的 CoInitializeEx 保持一致；MTA 会冲突）
        except Exception as exc:  # noqa: BLE001
            print("RoInitialize failed: " + repr(exc), flush=True)

        import dxcam
        try:
            camera = dxcam.create(output_idx=0, output_color="RGB")
        except Exception as exc:  # noqa: BLE001
            print("dxcam create failed: " + repr(exc), flush=True)
            camera = None
        check("1 dxcam 初始化", camera is not None,
              "camera=%r" % (type(camera).__name__ if camera else None))

        methods = {}
        before = {}
        methods["mss"] = mss_capture
        methods["printwindow"] = printwindow_capture
        if camera is not None:
            methods["dxcam"] = lambda: dxcam_capture(camera)
        methods["wgc"] = wgc_capture

        for name, fn in methods.items():
            img = fn()
            before[name] = img
            if img is not None:
                img.save(DATA / ("_v20_cap_before_%s.png" % name))
            print("before %-11s %s" % (name, None if img is None else img.size),
                  flush=True)

        # 旋转 132 度（中键拖拽）
        cx = int(INFO["client"][0] + INFO["client"][2] * 0.5)
        cy = int(INFO["client"][1] + INFO["client"][3] * 0.5)
        backend.move_to(cx, cy)
        time.sleep(0.15)
        middle_drag(cx, cy, cx + 240, cy + 90)
        time.sleep(0.5)
        print("target title after rotate: " + title_state()["_title"][:100],
              flush=True)

        after_imgs: Dict[str, Image.Image] = {}
        for name, fn in methods.items():
            img = fn()
            if img is None:
                print("after  %-11s None" % name, flush=True)
                continue
            after_imgs[name] = img
            img.save(DATA / ("_v20_cap_after_%s.png" % name))
            metrics = diff_metrics(before[name], img)
            print("after  %-11s size=%s brightness=%.2f ratio=%.4f "
                  "mean=%.2f changed=%d"
                  % (name, img.size, metrics["brightness"], metrics["ratio"],
                     metrics["mean"], metrics["changed_px"]), flush=True)
            if name == "wgc":
                check("2 WGC 按 hwnd 抓到当前 GPU 画面（旋转前后差异显著）",
                      metrics["ratio"] > 0.003,
                      "ratio=%.4f brightness=%.2f"
                      % (metrics["ratio"], metrics["brightness"]))
            elif name == "dxcam":
                check("3 DXGI Desktop Duplication 抓到当前画面",
                      metrics["ratio"] > 0.003,
                      "ratio=%.4f brightness=%.2f"
                      % (metrics["ratio"], metrics["brightness"]))
            elif name == "printwindow":
                check("4 PrintWindow 记录（可能陈旧，不强制通过）", True,
                      "ratio=%.4f brightness=%.2f"
                      % (metrics["ratio"], metrics["brightness"]))
            elif name == "mss":
                check("5 mss 记录（可能截到窗口背后，不强制通过）", True,
                      "ratio=%.4f brightness=%.2f"
                      % (metrics["ratio"], metrics["brightness"]))

        check("6 OpenGL 靶窗存活", PROC.poll() is None,
              "exitcode=%r" % PROC.poll())

        # 7. 后台/遮挡抓取：WGC 按 hwnd 仍应拿到 3D 画面；
        #    mss/dxcam 只能拿到前台窗口（这是 WGC 的核心价值）。
        if pre_fg and pre_fg != HWND and win32gui.IsWindow(pre_fg):
            from app.core import privacy, window_locator
            prev_title = win32gui.GetWindowText(pre_fg)
            blocked = (window_locator.protected_title_token(prev_title)
                       or privacy.match_token(prev_title))
            if blocked:
                check("7 后台 WGC 抓取（跳过：前窗口命中保护词）", True,
                      "prev_title=%r" % prev_title[:60])
            else:
                virtual_input.activate_window(pre_fg, timeout=1.2)
                time.sleep(0.35)
                foreground_now = win32gui.GetForegroundWindow()
                bg_wgc = wgc_capture()
                bg_mss = mss_capture()
                if bg_wgc is not None and "wgc" in after_imgs:
                    bg_metrics = diff_metrics(after_imgs["wgc"], bg_wgc)
                    check("7 WGC 在目标被遮挡/非前台时仍抓到 3D 画面",
                          bg_metrics["ratio"] < 0.01
                          and bg_metrics["brightness"] < 80,
                          "fg_is_target=%s ratio=%.4f brightness=%.2f"
                          % (foreground_now == HWND, bg_metrics["ratio"],
                             bg_metrics["brightness"]))
                else:
                    check("7 WGC 在目标被遮挡/非前台时仍抓到 3D 画面",
                          False, "no frame")
                if bg_mss is not None and "mss" in after_imgs:
                    mss_metrics = diff_metrics(after_imgs["mss"], bg_mss)
                    check("8 mss 在目标非前台时只能拍到前景（记录）", True,
                          "ratio=%.4f brightness=%.2f"
                          % (mss_metrics["ratio"],
                             mss_metrics["brightness"]))
                ensure_fg()
                time.sleep(0.2)
        else:
            check("7 后台 WGC 抓取（跳过：无有效前窗口）", True,
                  "pre_fg=%s" % pre_fg)

        # 9. 遮挡测试：自建品红置顶窗盖住视口。
        #    mss/dxcam 只能看到遮挡窗；WGC(按 hwnd) 应仍拿到 3D 画面。
        cover = None
        try:
            import tkinter as tk
            box = INFO["client"]
            cover = tk.Tk()
            cover.overrideredirect(True)
            cover.geometry("%dx%d+%d+%d" % (int(box[2]), int(box[3]),
                                            int(box[0]), int(box[1])))
            cover.configure(bg="#ff00ff")
            cover.attributes("-topmost", True)
            cover.update()
            time.sleep(0.3)
            cover_mss = mss_capture()
            cover_wgc = wgc_capture()
            if cover_mss is not None:
                px = cover_mss.getpixel((10, 10))
                check("9 mss 在视口被遮挡时只拍到遮挡窗（记录）", True,
                      "pixel=%s brightness=%.2f"
                      % (px, diff_metrics(cover_mss,
                                          cover_mss)["brightness"]))
            if cover_wgc is not None and "wgc" in after_imgs:
                cm = diff_metrics(after_imgs["wgc"], cover_wgc)
                check("10 WGC 在视口被遮挡时仍抓到 3D 画面",
                      cm["ratio"] < 0.01 and cm["brightness"] < 80,
                      "ratio=%.4f brightness=%.2f"
                      % (cm["ratio"], cm["brightness"]))
            else:
                check("10 WGC 在视口被遮挡时仍抓到 3D 画面", False,
                      "no frame")
        except Exception as exc:  # noqa: BLE001
            check("10 WGC 在视口被遮挡时仍抓到 3D 画面", False, repr(exc))
        finally:
            if cover is not None:
                try:
                    cover.destroy()
                except Exception:  # noqa: BLE001
                    pass
                time.sleep(0.2)
    except Exception as exc:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        check("Z 探针无异常完成", False, repr(exc))
    finally:
        try:
            if camera is not None and hasattr(camera, "release"):
                camera.release()
        except Exception:  # noqa: BLE001
            pass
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
