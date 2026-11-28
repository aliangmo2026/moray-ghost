"""诊断 Win32 UIA 靶窗的 EDIT 为何未出现在 UIA 树中。"""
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

import win32gui  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.Popen(
        [sys.executable, "-u", str(ROOT / "scripts" / "_v20_uia_target.py"),
         "diag"], cwd=str(ROOT), stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True, encoding="utf-8",
        errors="replace", env=env)
    q: "queue.Queue[str]" = queue.Queue()
    threading.Thread(target=lambda: [q.put(x.rstrip()) for x in proc.stdout],
                     daemon=True).start()
    info = None
    deadline = time.time() + 15
    while time.time() < deadline:
        try:
            line = q.get(timeout=0.25)
        except queue.Empty:
            continue
        if line.startswith("READY "):
            info = json.loads(line[6:])
            break
    if not info:
        print("no ready")
        return 1
    hwnd = int(info["hwnd"])
    edit = int(info["edit"])
    print("main", hwnd, "edit", edit)
    children = []
    win32gui.EnumChildWindows(
        hwnd, lambda h, _: children.append((h, win32gui.GetClassName(h),
                                           win32gui.GetWindowText(h),
                                           win32gui.GetWindowRect(h),
                                           win32gui.IsWindowVisible(h))), None)
    print("children:")
    for row in children:
        print("  ", row)
    print("edit visible=%s enabled=%s rect=%s class=%r text=%r"
          % (win32gui.IsWindowVisible(edit), win32gui.IsWindowEnabled(edit),
             win32gui.GetWindowRect(edit), win32gui.GetClassName(edit),
             win32gui.GetWindowText(edit)))
    import uiautomation as auto
    auto.SetGlobalSearchTimeout(2.0)
    for label, h in (("main", hwnd), ("edit", edit)):
        c = auto.ControlFromHandle(h)
        print(label, "control=", c)
        if c is not None:
            print("  type=", c.ControlTypeName, "name=", repr(c.Name),
                  "class=", c.ClassName, "rect=", c.BoundingRectangle,
                  "children=", len(c.GetChildren()))
    r = win32gui.GetWindowRect(edit)
    x, y = (r[0] + r[2]) // 2, (r[1] + r[3]) // 2
    c = auto.ControlFromPoint(x, y)
    print("point(%d,%d)=" % (x, y), c,
          None if c is None else (c.ControlTypeName, c.Name, c.ClassName))
    win32gui.PostMessage(hwnd, 0x0010, 0, 0)
    time.sleep(0.3)
    if proc.poll() is None:
        proc.terminate()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
