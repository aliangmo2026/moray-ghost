"""v0.19 安全三层防护自建靶窗（与真实账号完全无关）。

由 ``scripts/test_v19_security_layers.py`` 用 Popen 启动。标题由 --title 传入：
- 受保护标题（微信/银行等字样）：验证物理级黑名单对**真实窗口标题**（win32
  GetWindowText）的门禁——门禁必须在任何输入发生前 403 拒绝；
- 中性标题：验证只读模式解除后虚拟通道可正常投递（verify=false，零物理输入）。

红线：全程零鼠标/键盘输入（测试方只允许被门禁拒绝或走 virtual 投递）。
"""
from __future__ import annotations

import argparse
import sys
import tkinter as tk

import win32con
import win32gui

BG = "#0b1220"
FG = "#f8fafc"
MUTED = "#93c5fd"
ACCENT = "#60a5fa"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="v0.19 安全靶窗")
    parser.add_argument("--title", required=True)
    parser.add_argument("--geometry", default="560x240+120+120")
    args = parser.parse_args(argv)

    root = tk.Tk()
    root.title(args.title)
    root.configure(bg=BG)
    root.geometry(args.geometry)
    root.attributes("-topmost", True)
    root.protocol("WM_DELETE_WINDOW", root.destroy)
    tk.Label(root, text="自建安全靶窗（与真实账号无关）",
             font=("Microsoft YaHei UI", 14, "bold"), fg=FG, bg=BG).pack(
        pady=(28, 4))
    tk.Label(root, text="本窗口只接受被门禁拒绝或 virtual 投递，零物理输入",
             font=("Microsoft YaHei UI", 10), fg=MUTED, bg=BG).pack(pady=(0, 16))
    tk.Frame(root, bg=ACCENT, height=2).pack(fill="x", side="bottom")

    def _ready() -> None:
        root.update_idletasks()
        root.update()
        child = int(root.winfo_id())
        root_hwnd = int(win32gui.GetAncestor(child, win32con.GA_ROOT) or child)
        print("READY {}".format(root_hwnd), flush=True)
        print("TITLE {}".format(args.title), flush=True)

    root.after(300, _ready)
    root.after(15000, lambda: None)  # 保活到测试结束（测试方负责杀进程树）
    root.mainloop()
    print("BYE", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
