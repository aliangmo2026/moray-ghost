"""探针：virtual_click 的 WM 消息能否触发 Tk 的 <Button-1> 绑定？

最小复现：1 个 _v19_concurrent_target 靶窗 + 2 次 virtual 投递 →
看状态文件是否落盘 / 投递 meta 返回什么。
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ["GHOST_READ_ONLY_MODE"] = "false"  # 比赛姿态解除（config 导入前钉住）

from app.core import dpi_awareness  # noqa: F401,E402
from app.core import config, controller  # noqa: E402

FIXTURE = ROOT / "scripts" / "_v19_concurrent_target.py"
STATE = ROOT / "data" / "tmp_probe_conc_state.json"


def main() -> int:
    STATE.unlink(missing_ok=True)
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    proc = subprocess.Popen(
        [sys.executable, str(FIXTURE),
         "--title", "探针靶窗 probe", "--course", "探针",
         "--subtitle", "零信任架构是网络安全的核心防线",
         "--state-file", str(STATE),
         "--geometry", "560x360+80+80"],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        encoding="utf-8", errors="replace", env=env, cwd=str(ROOT))
    fixture_lines: list = []
    import threading
    threading.Thread(
        target=lambda: [fixture_lines.append(ln.rstrip()) for ln in
                        (proc.stdout or []) if ln.strip()],
        name="probe-fixture", daemon=True).start()
    hwnd = btn = None
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline and (hwnd is None or btn is None):
        for ln in fixture_lines:
            if ln.startswith("READY ") and hwnd is None:
                hwnd = int(ln.split()[1])
            elif ln.startswith("BTN ") and btn is None:
                xs, ys = ln[4:].strip().split(",")
                btn = (int(xs), int(ys))
        time.sleep(0.1)
    print("hwnd={} btn={}".format(hwnd, btn), flush=True)
    if not hwnd or not btn:
        proc.kill()
        return 1
    time.sleep(0.5)
    for k in range(2):
        try:
            out = controller.run_action({
                "action": "click", "x": btn[0], "y": btn[1], "hwnd": hwnd,
                "channel": "virtual", "verify": False,
                "virtual_fallback": False,
                "capabilities": {"allowed_windows": ["python.exe"]},
                "trace_id": "tr-probe-conc"})
            print("click{} -> ok virtual={}".format(
                k, str(out.get("virtual"))[:200]), flush=True)
        except Exception as exc:  # noqa: BLE001
            print("click{} -> {} {}".format(k, type(exc).__name__,
                                            str(exc)[:150]), flush=True)
        time.sleep(0.3)
    time.sleep(0.8)
    print("fixture events A (controller):", [ln for ln in fixture_lines
                                             if "CLICK-EVENT" in ln
                                             or "STATE-WRITE" in ln])
    # 实验 B：直接向根 hwnd PostMessage（root 客户区坐标）
    import win32api
    import win32con
    import win32gui
    root_client = win32gui.ScreenToClient(hwnd, btn)
    lp = (int(root_client[1]) << 16) | (int(root_client[0]) & 0xFFFF)
    win32api.PostMessage(hwnd, win32con.WM_MOUSEMOVE, 0, lp)
    win32api.PostMessage(hwnd, win32con.WM_LBUTTONDOWN,
                         win32con.MK_LBUTTON, lp)
    win32api.PostMessage(hwnd, win32con.WM_LBUTTONUP, 0, lp)
    time.sleep(0.6)
    print("fixture events B (post root):", [ln for ln in fixture_lines
                                            if "CLICK-EVENT" in ln
                                            or "STATE-WRITE" in ln])
    # 实验 C：SendMessage 到根 hwnd（同步派发 wndproc）
    win32api.SendMessage(hwnd, win32con.WM_LBUTTONDOWN,
                         win32con.MK_LBUTTON, lp)
    win32api.SendMessage(hwnd, win32con.WM_LBUTTONUP, 0, lp)
    time.sleep(0.6)
    print("fixture events C (send root):", [ln for ln in fixture_lines
                                            if "CLICK-EVENT" in ln
                                            or "STATE-WRITE" in ln])
    print("state exists=", STATE.exists())
    if STATE.exists():
        print("state=", STATE.read_text(encoding="utf-8"))
    proc.terminate()
    proc.wait(timeout=5)
    STATE.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
