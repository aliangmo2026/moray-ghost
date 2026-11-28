"""诊断 windows-capture (WGC) 的 WinRT 初始化失败。"""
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

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except OSError:
    pass

ROOT = Path(__file__).resolve().parents[1]


def start_target():
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    p = subprocess.Popen(
        [sys.executable, "-u", str(ROOT / "scripts" / "_v20_gl_target.py"),
         "wgc"], cwd=str(ROOT), stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True, encoding="utf-8",
        errors="replace", env=env)
    q = queue.Queue()
    threading.Thread(target=lambda: [q.put(x.rstrip()) for x in p.stdout],
                     daemon=True).start()
    deadline = time.time() + 20
    while time.time() < deadline:
        try:
            line = q.get(timeout=0.25)
        except queue.Empty:
            continue
        if line.startswith("READY "):
            return p, json.loads(line[6:])
    raise RuntimeError("no ready")


def main() -> int:
    proc, info = start_target()
    hwnd = int(info["hwnd"])
    print("hwnd", hwnd, "client", info["client"])
    try:
        from app.core import virtual_input
        virtual_input.activate_window(hwnd, timeout=1.5)
    except Exception as exc:  # noqa: BLE001
        print("activate failed", repr(exc))
    time.sleep(0.5)

    hr = ctypes.windll.combase.RoInitialize(0)  # STA (combase.dll)
    print("RoInitialize(MTA) hr=0x%08X" % (hr & 0xFFFFFFFF))

    try:
        import pythoncom
        pythoncom.CoInitialize()
        print("pythoncom.CoInitialize ok")
    except Exception as exc:  # noqa: BLE001
        print("pythoncom init failed", repr(exc))

    from windows_capture import WindowsCapture
    frames = []
    done = threading.Event()

    def attempt(label: str, free_threaded: bool) -> None:
        cap = WindowsCapture(window_hwnd=hwnd, cursor_capture=False,
                             draw_border=False)

        @cap.event
        def on_frame_arrived(frame, control):
            try:
                bgr = frame.convert_to_bgr()
                arr = __import__("numpy").asarray(bgr.frame_buffer).copy()
                frames.append(arr)
                print(label, "frame", arr.shape)
            finally:
                done.set()
                control.stop()

        @cap.event
        def on_closed():
            print(label, "closed")

        try:
            if free_threaded:
                control = cap.start_free_threaded()
                if not done.wait(4):
                    print(label, "timeout waiting frame")
                control.stop()
                control.wait()
            else:
                cap.start()
        except Exception as exc:  # noqa: BLE001
            print(label, "FAILED:", repr(exc))

    attempt("start_free_threaded", True)
    if not frames:
        attempt("start", False)
    print("frames:", len(frames))
    if frames:
        import numpy as np
        from PIL import Image
        arr = np.asarray(frames[0])[:, :, :3][:, :, ::-1]
        Image.fromarray(arr).save(ROOT / "data" / "_v20_wgc_frame.png")
        print("saved data/_v20_wgc_frame.png", arr.shape)
    try:
        ctypes.windll.user32.PostMessageW(hwnd, 0x0010, 0, 0)
    except Exception:  # noqa: BLE001
        pass
    time.sleep(0.3)
    if proc.poll() is None:
        proc.terminate()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
