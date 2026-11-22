"""v0.19 自建字幕靶窗（与真实账号完全无关）：本地 Tk 网课播放器模拟器。

由 ``scripts/test_v19_subtitle_chain.py`` 用 Popen 启动，用于完整链路验证：
窗口就绪 → 像素稳定 → 字幕换行（pixel_change）→ OCR → 导出 → GhostTutor 反读。

红线：
- 窗口标题只含随机 token，绝不含任何真实账号名；
- 全程自播，不需要任何鼠标/键盘输入（测试方也不得输入）；
- 字幕保持单行大字（避免 OCR 断行噪声），进度条/课程标题在字幕带之外。
"""
from __future__ import annotations

import argparse
import sys
import tkinter as tk

import win32con
import win32gui

BG = "#0b1220"
HEADER_BG = "#111c33"
SUB_BG = "#1e293b"
FG = "#f8fafc"
MUTED = "#93c5fd"
ACCENT = "#60a5fa"

COURSE = "军事理论"
CHAPTER = "信息化战争与装备"

# 单行字幕（每行 12~20 字），按顺序循环；句句不同，便于校验去重与换行检测。
SUBTITLES = (
    "信息化装备是现代战争的重要物质基础",
    "信息主导已经成为现代战争的核心特征",
    "体系对抗要求各作战单元保持高度协同",
    "精确打击依赖实时准确的情报支持",
    "军事理论创新必须紧跟技术发展步伐",
    "战场态势感知决定指挥决策的速度",
)


def _mix(a: str, b: str, t: float) -> str:
    ax, ay, az = int(a[1:3], 16), int(a[3:5], 16), int(a[5:7], 16)
    bx, by, bz = int(b[1:3], 16), int(b[3:5], 16), int(b[5:7], 16)
    return "#{:02x}{:02x}{:02x}".format(
        round(ax + (bx - ax) * t), round(ay + (by - ay) * t),
        round(az + (bz - az) * t))


class SubtitlePlayer:
    def __init__(self, token: str, interval_ms: int, geometry: str):
        self.token = token
        self.interval_ms = max(600, int(interval_ms))
        self.root = tk.Tk()
        self.root.title("Ghost v19 字幕靶窗 · {}".format(token))
        self.root.configure(bg=BG)
        self.root.geometry(geometry)
        self.root.minsize(900, 560)
        self.root.attributes("-topmost", True)
        self.root.protocol("WM_DELETE_WINDOW", self.root.destroy)

        self._idx = 0
        self._progress = 0.0
        self.subtitle_var = tk.StringVar(value=SUBTITLES[0])

        header = tk.Frame(self.root, bg=HEADER_BG, padx=32, pady=14)
        header.pack(side="top", fill="x")
        tk.Label(header, text="{} · 第三章".format(COURSE),
                 font=("Microsoft YaHei UI", 13), fg=MUTED,
                 bg=HEADER_BG, anchor="w").pack(fill="x")
        tk.Label(header, text=CHAPTER,
                 font=("Microsoft YaHei UI", 22, "bold"), fg=FG,
                 bg=HEADER_BG, anchor="w").pack(fill="x", pady=(4, 0))
        tk.Frame(self.root, bg=ACCENT, height=2).pack(side="top", fill="x")

        # 字幕带（底部固定高度）：只放这一行字幕，禁止其它文字混入。
        band = tk.Frame(self.root, bg=SUB_BG, padx=36, pady=22)
        band.pack(side="bottom", fill="x")
        self.band = band
        tk.Label(band, textvariable=self.subtitle_var,
                 font=("Microsoft YaHei", 26, "bold"), fg=FG, bg=SUB_BG,
                 anchor="center", justify="center").pack(fill="x")

        self.canvas = tk.Canvas(self.root, bg=BG, highlightthickness=0)
        self.canvas.pack(side="top", fill="both", expand=True)
        self.canvas.bind("<Configure>", lambda _e: self._draw())
        self.root.after(350, self._ready)
        self.root.after(self.interval_ms, self._tick)
        self.root.after(120, self._animate)

    def _ready(self) -> None:
        self.root.update_idletasks()
        self.root.update()
        child = int(self.root.winfo_id())
        root_hwnd = int(win32gui.GetAncestor(child, win32con.GA_ROOT) or child)
        print("READY {}".format(root_hwnd), flush=True)
        # 字幕带的客户区比例（分子分母同为 Tk 逻辑像素，DPI 无关），
        # 供测试方精确裁 OCR 区域，避免读进进度条/标题。
        cw = max(1, self.root.winfo_width())
        ch = max(1, self.root.winfo_height())
        bx = self.band.winfo_rootx() - self.root.winfo_rootx()
        by = self.band.winfo_rooty() - self.root.winfo_rooty()
        bw = max(1, self.band.winfo_width())
        bh = max(1, self.band.winfo_height())
        print("BAND {:.4f},{:.4f},{:.4f},{:.4f}".format(
            bx / cw, by / ch, bw / cw, bh / ch), flush=True)

    def _tick(self) -> None:
        self._idx = (self._idx + 1) % len(SUBTITLES)
        self.subtitle_var.set(SUBTITLES[self._idx])
        self.root.after(self.interval_ms, self._tick)

    def _animate(self) -> None:
        self._progress = (self._progress + 0.004) % 0.96
        self._draw()
        self.root.after(120, self._animate)

    def _draw(self) -> None:
        c = self.canvas
        w = int(c.winfo_width())
        h = int(c.winfo_height())
        if w < 8 or h < 8:
            return
        c.delete("all")
        bands = 40
        for i in range(bands):
            c.create_rectangle(0, h * i / bands, w, h * (i + 1) / bands + 1,
                               fill=_mix("#1e3a8a", BG, i / (bands - 1)),
                               outline="")
        cx, cy = w // 2, h // 2
        c.create_oval(cx - 38, cy - 38, cx + 38, cy + 38,
                      fill="#111c33", outline=ACCENT, width=3)
        c.create_polygon(cx - 10, cy - 17, cx - 10, cy + 17, cx + 20, cy,
                         fill=FG, outline="")
        y = h - 16
        c.create_rectangle(32, y, w - 32, y + 4, fill="#1e293b", outline="")
        c.create_rectangle(32, y, 32 + (w - 64) * self._progress, y + 4,
                           fill=ACCENT, outline="")

    def run(self) -> None:
        self.root.mainloop()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="v0.19 自建字幕靶窗")
    parser.add_argument("--token", required=True)
    parser.add_argument("--interval", type=int, default=1600,
                        help="字幕切换间隔（毫秒）")
    parser.add_argument("--geometry", default="1100x640+80+80")
    args = parser.parse_args(argv)
    SubtitlePlayer(args.token, args.interval, args.geometry).run()
    print("BYE", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
