"""贾维斯式全屏安全警告覆盖层（v0.19「视觉防呆」）。

拦截事件（protected_window_block / private_window_block / uac_fatal /
read_only_block）发生时，在屏幕上短暂弹出全屏红色警告：

    ACCESS DENIED - PROTECTED TARGET DETECTED

工程红线（这是桌面自动化工具自己的 UI，绝不能反过来干扰用户）：
- **点击穿透**（WS_EX_LAYERED|WS_EX_TRANSPARENT）+ **绝不抢焦点**
  （WS_EX_NOACTIVATE + overrideredirect）：警告期间用户的鼠标/键盘/前台
  窗口完全不受影响——安全 UI 本身必须是零输入、零焦点劫持的；
- 显示 ``duration`` 秒后自动淡出销毁（迅速缩回后台），进程自退出；
- 由调用方以**独立进程**方式弹出（show_access_denied 内部 Popen 自身）：
  Tk 必须独占主线程，且覆盖层崩了也绝不拖累业务进程；
- 同一时刻最多一个覆盖层（节流窗口内跳过后续触发，防审计风暴刷屏）。

用法：
    from app.core import alert_overlay
    alert_overlay.show_access_denied(title="微信支付 - xxx",
                                     token="微信", kind="protected")

    python app/core/alert_overlay.py --title "..." --token 微信 --kind protected
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Optional

# 项目根 = app/core 的上两级（scripts/ 下脚本才是 parents[1]，勿混用）
ROOT = Path(__file__).resolve().parents[2]
SELF = Path(__file__).resolve()

# 节流：覆盖层存活 ~2s，密集拦截只弹首个（防审计风暴把演示刷成红闪）
_THROTTLE_SECONDS = 2.0
_spawn_lock = threading.Lock()
_last_spawn = 0.0

DEFAULT_DURATION = 1.9

# 事件类别 → 副标题（主标题恒为 ACCESS DENIED）
KIND_SUBTITLES = {
    "protected": "PROTECTED TARGET DETECTED",
    "private": "PRIVATE ACCOUNT DETECTED",
    "uac": "UAC ELEVATION FATAL",
    "read_only": "READ-ONLY MODE ACTIVE",
}


def _now() -> float:
    return time.monotonic()


def show_access_denied(title: str = "", token: str = "",
                       kind: str = "protected",
                       detail: str = "",
                       duration: float = DEFAULT_DURATION) -> bool:
    """弹出全屏 ACCESS DENIED 覆盖层（独立进程，非阻塞，绝不抢焦点）。

    返回是否真正派发了覆盖层（节流窗口内重复触发返回 False）。
    任何失败只降级为 False，绝不向调用方抛异常——安全 UI 不能打断业务。
    """
    global _last_spawn
    with _spawn_lock:
        now = _now()
        if now - _last_spawn < _THROTTLE_SECONDS:
            return False
        _last_spawn = now
    cmd = [sys.executable, str(SELF),
           "--title", str(title or ""), "--token", str(token or ""),
           "--kind", str(kind or "protected"),
           "--detail", str(detail or "")[:220],
           "--duration", str(max(0.6, min(float(duration), 6.0)))]
    try:
        flags = 0
        if os.name == "nt":
            flags = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
        subprocess.Popen(
            cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL, close_fds=True,
            creationflags=flags, cwd=str(ROOT))
        return True
    except Exception:  # noqa: BLE001  安全 UI 失败绝不打断业务
        return False


def _render(duration: float, title: str, token: str, kind: str,
            detail: str) -> None:
    # Tk 必须主线程；DPI 顺序红线先于 tkinter / 抓屏
    from app.core import dpi_awareness  # noqa: F401
    import tkinter as tk

    BG_DEEP = "#1a0505"
    BG_BAND = "#450a0a"
    BORDER = "#ef4444"
    BORDER_HOT = "#ff6b6b"
    TEXT_MAIN = "#fee2e2"
    TEXT_MUTED = "#fca5a5"
    ACCENT = "#ef4444"

    subtitle = KIND_SUBTITLES.get(str(kind), KIND_SUBTITLES["protected"])

    root = tk.Tk()
    root.title("moray-ghost ACCESS DENIED")
    root.overrideredirect(True)
    root.attributes("-topmost", True)
    sw = max(1, int(root.winfo_screenwidth()))
    sh = max(1, int(root.winfo_screenheight()))
    root.geometry("{}x{}+0+0".format(sw, sh))
    root.attributes("-alpha", 0.94)

    canvas = tk.Canvas(root, bg=BG_DEEP, highlightthickness=0)
    canvas.pack(fill="both", expand=True)

    def _draw(band_count: int = 36) -> None:
        canvas.delete("all")
        # 深红渐变横带（赛博朋克底色）
        for i in range(band_count):
            t = i / (band_count - 1)
            r = int(0x1a + (0x45 - 0x1a) * t)
            g = int(0x05 + (0x0a - 0x05) * t)
            b = int(0x05 + (0x0a - 0x05) * t)
            y0 = sh * i / band_count
            canvas.create_rectangle(0, y0, sw, y0 + sh / band_count + 1,
                                    fill="#{:02x}{:02x}{:02x}".format(r, g, b),
                                    outline="")
        # 顶部/底部警戒条纹（斜切黄黑条纹的红黑版：用短竖线模拟）
        for x in range(0, sw, 26):
            canvas.create_rectangle(x, 0, x + 13, 14, fill=ACCENT, outline="")
            canvas.create_rectangle(x + 13, sh - 14, x + 26, sh,
                                    fill=ACCENT, outline="")
        cx, cy = sw // 2, sh // 2
        # 中心告警框
        box_w, box_h = min(1100, int(sw * 0.62)), 320
        canvas.create_rectangle(cx - box_w // 2, cy - box_h // 2,
                                cx + box_w // 2, cy + box_h // 2,
                                fill="#0f0505", outline=BORDER, width=4)
        canvas.create_rectangle(cx - box_w // 2 + 10, cy - box_h // 2 + 10,
                                cx + box_w // 2 - 10, cy + box_h // 2 - 10,
                                fill="", outline="#7f1d1d", width=1)
        canvas.create_text(cx, cy - box_h // 2 + 52,
                           text="⚠ ACCESS DENIED ⚠",
                           font=("Consolas", 44, "bold"), fill=TEXT_MAIN)
        canvas.create_text(cx, cy - 6, text=subtitle,
                           font=("Consolas", 22, "bold"), fill=BORDER_HOT)
        shown = repr(title) if title else repr(detail or "unknown target")
        canvas.create_text(cx, cy + 44, text="target = " + shown[:64],
                           font=("Consolas", 15), fill=TEXT_MUTED)
        if token:
            canvas.create_text(cx, cy + 76, text="blacklist token = {!r}"
                               .format(str(token)[:24]),
                               font=("Consolas", 15), fill=TEXT_MUTED)
        canvas.create_text(cx, cy + box_h // 2 - 22,
                           text="moray-ghost 安全护城河 · 零输入保障 · "
                                "no click / no type / no foreground",
                           font=("Microsoft YaHei UI", 13), fill=TEXT_MUTED)
        canvas.create_text(24, sh - 34, text="moray-ghost GUARD v0.19 · "
                           "audit: data/ghost_audit.jsonl",
                           font=("Consolas", 12), fill="#7f1d1d",
                           anchor="w")

    def _make_clickthrough() -> None:
        """WS_EX_LAYERED|WS_EX_TRANSPARENT|WS_EX_NOACTIVATE：点击穿透 + 不抢焦点。"""
        try:
            import ctypes
            import win32con
            import win32gui
            child = int(root.winfo_id())
            hwnd = int(win32gui.GetAncestor(child, win32con.GA_ROOT) or child)
            GWL_EXSTYLE = -20
            style = ctypes.windll.user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
            style |= 0x00080000 | 0x00000020 | 0x08000000  # LAYERED|TRANSPARENT|NOACTIVATE
            ctypes.windll.user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, style)
        except Exception:  # noqa: BLE001  穿透失败也只是可点击，不影响演示
            pass

    pulse = {"hot": False}

    def _tick_pulse() -> None:
        pulse["hot"] = not pulse["hot"]
        color = BORDER_HOT if pulse["hot"] else BORDER
        _draw()
        # 重画边框用热色：简单起见直接把外框颜色叠画一遍
        cx, cy = sw // 2, sh // 2
        box_w, box_h = min(1100, int(sw * 0.62)), 320
        canvas.create_rectangle(cx - box_w // 2, cy - box_h // 2,
                                cx + box_w // 2, cy + box_h // 2,
                                fill="", outline=color, width=4)
        root.after(160, _tick_pulse)

    def _fade_and_close(alpha: float = 0.94) -> None:
        if alpha <= 0.05:
            root.destroy()
            return
        root.attributes("-alpha", alpha)
        root.after(40, lambda: _fade_and_close(alpha - 0.12))

    root.after(80, _make_clickthrough)
    root.after(10, _draw)
    root.after(120, _tick_pulse)
    hold_ms = max(200, int(duration * 1000) - 400)  # 留 400ms 给淡出
    root.after(hold_ms, _fade_and_close)
    root.after(int(duration * 1000) + 1200, root.destroy)  # 兜底自毁
    root.mainloop()


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(description="全屏 ACCESS DENIED 覆盖层")
    parser.add_argument("--title", default="")
    parser.add_argument("--token", default="")
    parser.add_argument("--kind", default="protected")
    parser.add_argument("--detail", default="")
    parser.add_argument("--duration", type=float, default=DEFAULT_DURATION)
    args = parser.parse_args(argv)
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    _render(args.duration, args.title, args.token, args.kind, args.detail)
    return 0


if __name__ == "__main__":
    sys.exit(main())
