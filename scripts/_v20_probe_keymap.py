"""v0.20 键盘注入原语对照：为什么 3D 快捷键不能用 keyboard.write。

背景：在 Tk 3D 靶窗上，``keyboard.write("g")`` 产生了两个 KeyPress
（一个 keysym='??' + char='g'，一个 keysym='??' + char=''），而
``pyautogui.hotkey("g")`` 产生单个 keysym='g'。3D 软件（Blender）按
VK/键位匹配快捷键，VK 丢失的 Unicode 注入不会触发 G/S/R。

本探针在同一 Tk 窗口中逐一注入，记录 Tk 实际看到的
(keysym, keycode, char, state)，给出可复现对照表。

跑法：.venv\\Scripts\\python.exe scripts\\_v20_probe_keymap.py
"""
from __future__ import annotations

import ctypes
import json
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List

if sys.platform == "win32":
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except OSError:
        pass

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import keyboard  # noqa: E402
import pyautogui  # noqa: E402
import tkinter as tk  # noqa: E402

from app.core import backend, virtual_input  # noqa: E402

pyautogui.PAUSE = 0.0

records: List[Dict[str, Any]] = []
phase = {"name": "warmup"}
ready = threading.Event()
done = threading.Event()


def on_key(event) -> None:
    if phase["name"] == "warmup":
        return
    records.append({
        "phase": phase["name"],
        "keysym": str(event.keysym),
        "keycode": int(event.keycode),
        "char": (event.char or ""),
        "state": int(event.state),
    })


root = tk.Tk()
root.title("moray-v20-keymap-probe")
root.geometry("420x180+240+160")
root.configure(bg="#10141c")
label = tk.Label(root, text="keymap injection probe", bg="#10141c",
                 fg="#c9d6e8", font=("Consolas", 12))
label.pack(expand=True)
root.bind_all("<KeyPress>", on_key)
root.after(300, lambda: (root.focus_force(), ready.set()))
root.after(9000, root.quit)


def snapshot(name: str, fn) -> Dict[str, Any]:
    phase["name"] = name
    records.clear()
    time.sleep(0.08)
    t0 = time.perf_counter()
    fn()
    elapsed = (time.perf_counter() - t0) * 1000.0
    time.sleep(0.22)
    rows = list(records)
    summary = {
        "method": name,
        "events": len(rows),
        "elapsed_ms": round(elapsed, 1),
        "keysyms": [r["keysym"] for r in rows],
        "keycodes": [r["keycode"] for r in rows],
        "chars": [r["char"] for r in rows],
    }
    print(json.dumps(summary, ensure_ascii=False), flush=True)
    return summary


def inject_all() -> None:
    if not ready.wait(3):
        done.set()
        return
    root.update_idletasks()
    hwnd = ctypes.windll.user32.GetAncestor(root.winfo_id(), 2)  # GA_ROOT
    print("probe hwnd=%s activate=%s fg=%s"
          % (hwnd, virtual_input.activate_window(hwnd, timeout=1.5),
             ctypes.windll.user32.GetForegroundWindow()), flush=True)
    root.focus_force()
    time.sleep(0.4)
    results: List[Dict[str, Any]] = []

    results.append(snapshot("keyboard.write('g')", lambda: keyboard.write("g")))
    results.append(snapshot("keyboard.send('g')", lambda: keyboard.send("g")))
    results.append(snapshot("pyautogui.press('g')", lambda: pyautogui.press("g")))
    results.append(snapshot("pyautogui.hotkey('g')", lambda: pyautogui.hotkey("g")))
    results.append(snapshot(
        "pyautogui down/hold50/up",
        lambda: (pyautogui.keyDown("g"), time.sleep(0.05),
                 pyautogui.keyUp("g"))))
    results.append(snapshot("backend.write_text('g')",
                            lambda: backend.write_text("g")))
    results.append(snapshot("backend.hotkey('g')",
                            lambda: backend.hotkey("g")))

    # 连续 4 键：哪种注入在 Tk 里是 1 事件/键（无重复、无丢失）
    for name, fn in (
        ("keyboard.write('gx12')", lambda: keyboard.write("gx12", delay=0.02)),
        ("press loop gx12", lambda: [pyautogui.press(c) for c in "gx12"]),
        ("hotkey loop gx12", lambda: [backend.hotkey(c) for c in "gx12"]),
    ):
        results.append(snapshot(name, fn))

    # 中文 IME 是否影响 VK 注入（当前输入法状态）
    results.append(snapshot("hotkey ctrl+s", lambda: backend.hotkey("ctrl", "s")))

    out = ROOT / "data" / "_v20_keymap_probe.json"
    out.write_text(json.dumps(results, ensure_ascii=False, indent=2),
                   encoding="utf-8")
    print("saved " + str(out), flush=True)
    done.set()
    try:
        root.after(0, root.quit)
    except Exception:  # noqa: BLE001
        pass


threading.Thread(target=inject_all, daemon=True).start()
root.mainloop()
print("keymap probe finished", flush=True)
