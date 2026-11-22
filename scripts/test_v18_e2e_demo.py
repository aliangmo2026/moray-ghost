"""v0.18 比赛 Demo：模拟网课页面 → Ghost OCR → GhostTutor 契约 JSON 投递。

演示链路（全程本机、不依赖外网）：
  1. 自建一个「网课播放器」Tk 窗口（课程标题 + 视频区 + 字幕）；
  2. Ghost 对指定窗口做 OCR（客户区，标题栏已自动排除）；
  3. 调 chapter_export.export_chapter_json() 拼装 ghosttutor.chapter.v1；
  4. 原子写入 E:\\GhostTutor\\data\\inbox\\<课程名>\\<章节名>.json；
  5. 停在「投递成功」画面——GhostTutor 后续蒸馏由 Trae 侧负责。

录屏用法（推荐）：
    .venv\\Scripts\\python.exe scripts\\test_v18_e2e_demo.py

彩排/无 OCR 用法（直接用页面文案，秒出结果）：
    .venv\\Scripts\\python.exe scripts\\test_v18_e2e_demo.py --fast --no-hold

可选：
    --inbox <目录>       改投递目录（默认 GhostTutor 的 data\\inbox）
    --monitor 1          抓屏屏号
    --no-topmost         不强制置顶（需要自己保证窗口不被遮挡）
    --verify             投递后仅用 ghost_bridge.collect_from_file 反读验证
"""
from __future__ import annotations

import argparse
import json
import queue
import re
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.core import chapter_export  # noqa: E402
from app.core import screen_mss  # noqa: E402,F401  DPI 感知必须先于 tkinter
from app.core.config import GHOSTTUTOR_INBOX  # noqa: E402

import tkinter as tk  # noqa: E402

DEMO_WINDOW_KEY = "Ghost 网课演示"
GHOSTTUTOR_ROOT = Path(r"E:\GhostTutor")

SUBTITLES = [
    "信息化装备是军队战斗力的重要物质基础。",
    "现代战争强调体系对抗、信息主导、精确打击。",
    "谁掌握了信息优势，谁就掌握了战场主动权。",
]

BG = "#0b1220"
HEADER_BG = "#0f1b33"
SUB_BG = "#0f172a"
FG = "#e2e8f0"
MUTED = "#94a3b8"
ACCENT = "#3b82f6"
GREEN = "#34d399"


def _force_utf8_stdout() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def _pretty_title(chapter: str) -> str:
    """03_现代战争与信息化装备 → 现代战争与信息化装备。"""
    text = re.sub(r"^\s*\d{1,4}\s*[_\-—.、\s]*", "", str(chapter)).strip()
    return text or str(chapter)


def _rgb(color: str) -> tuple[int, int, int]:
    return (int(color[1:3], 16), int(color[3:5], 16), int(color[5:7], 16))


def _mix(color_a: str, color_b: str, t: float) -> str:
    a, b = _rgb(color_a), _rgb(color_b)
    return "#{:02x}{:02x}{:02x}".format(
        *(round(x + (y - x) * t) for x, y in zip(a, b)))


class CourseDemoWindow:
    """模拟网课播放器：深色视频区 + 课程标题 + 大字幕。"""

    def __init__(self, course: str, chapter: str, topmost: bool = True,
                 geometry: str | None = None):
        self._course = course
        self.root = tk.Tk()
        self.root.configure(bg=BG)
        self.root.title("{} · {}".format(DEMO_WINDOW_KEY, course))
        self.root.minsize(860, 560)

        if geometry:
            self.root.geometry(geometry)
        else:
            screen_w = self.root.winfo_screenwidth()
            screen_h = self.root.winfo_screenheight()
            width = min(1100, max(860, screen_w - 120))
            height = min(640, max(560, screen_h - 180))
            x = max(20, (screen_w - width) // 2)
            y = max(20, (screen_h - height) // 3)
            self.root.geometry("{}x{}+{}+{}".format(width, height, x, y))
        if topmost:
            self.root.attributes("-topmost", True)

        self._build_header(course, chapter)
        self._build_footer()
        self._build_video()

    # ---- UI ---------------------------------------------------------------

    def _build_header(self, course: str, chapter: str) -> None:
        header = tk.Frame(self.root, bg=HEADER_BG, padx=36, pady=16)
        header.pack(side="top", fill="x")
        tk.Label(
            header, text="{} · 第三章".format(course),
            font=("Microsoft YaHei UI", 13), fg="#93c5fd",
            bg=HEADER_BG, anchor="w",
        ).pack(fill="x")
        tk.Label(
            header, text=_pretty_title(chapter),
            font=("Microsoft YaHei UI", 26, "bold"), fg="#f8fafc",
            bg=HEADER_BG, anchor="w",
        ).pack(fill="x", pady=(4, 0))
        tk.Frame(self.root, bg=ACCENT, height=2).pack(side="top", fill="x")

    def _build_footer(self) -> None:
        self.status = tk.Frame(self.root, bg=BG, padx=36, pady=10)
        self.status.pack(side="bottom", fill="x")
        self.status_line1 = tk.Label(
            self.status, text=" ", font=("Microsoft YaHei UI", 12, "bold"),
            fg=GREEN, bg=BG, anchor="w")
        self.status_line1.pack(fill="x")
        self.status_line2 = tk.Label(
            self.status, text=" ", font=("Microsoft YaHei UI", 10),
            fg=MUTED, bg=BG, anchor="w")
        self.status_line2.pack(fill="x", pady=(2, 0))

        self.subtitle = tk.Frame(self.root, bg=SUB_BG, padx=36, pady=20)
        self.subtitle.pack(side="bottom", fill="x")
        tk.Frame(self.subtitle, bg=ACCENT, width=4).pack(
            side="left", fill="y", padx=(0, 18))
        lines = tk.Frame(self.subtitle, bg=SUB_BG)
        lines.pack(side="left", fill="both", expand=True)
        self.subtitle_labels = []
        for text in SUBTITLES:
            label = tk.Label(
                lines, text=text, font=("Microsoft YaHei", 21),
                fg=FG, bg=SUB_BG, anchor="w", justify="left",
                wraplength=960)
            label.pack(fill="x", pady=4)
            self.subtitle_labels.append(label)
        self.subtitle.bind("<Configure>", self._wrap_subtitles)

    def _build_video(self) -> None:
        self.canvas = tk.Canvas(self.root, bg=BG, highlightthickness=0)
        self.canvas.pack(side="top", fill="both", expand=True)
        self.canvas.bind("<Configure>", self._draw_video)

    def _wrap_subtitles(self, event) -> None:
        wrap = max(420, int(event.width) - 100)
        for label in self.subtitle_labels:
            label.configure(wraplength=wrap)

    def _draw_video(self, event=None) -> None:
        canvas = self.canvas
        width = int(event.width) if event is not None else canvas.winfo_width()
        height = int(event.height) if event is not None else canvas.winfo_height()
        if width < 4 or height < 4:
            return
        canvas.delete("all")

        # 深蓝渐变，模拟视频画面
        bands = 48
        for i in range(bands):
            canvas.create_rectangle(
                0, height * i / bands, width, height * (i + 1) / bands + 1,
                fill=_mix("#1e3a8a", BG, i / max(1, bands - 1)), outline="")

        # 播放按钮
        cx, cy, radius = width // 2, height // 2 - 8, 46
        canvas.create_oval(
            cx - radius, cy - radius, cx + radius, cy + radius,
            fill="#111c33", outline="#60a5fa", width=3)
        canvas.create_polygon(
            cx - 13, cy - 21, cx - 13, cy + 21, cx + 24, cy,
            fill="#e2e8f0", outline="")

        # 右上角红点（正在播放），纯图形不产生 OCR 文本
        canvas.create_oval(
            width - 62, 22, width - 48, 36, fill="#ef4444", outline="")

        # 底部进度条
        y = height - 18
        canvas.create_rectangle(
            36, y, width - 36, y + 4, fill="#1e293b", outline="")
        progress = 0.42
        knob_x = 36 + (width - 72) * progress
        canvas.create_rectangle(
            36, y, knob_x, y + 4, fill=ACCENT, outline="")
        canvas.create_oval(
            knob_x - 5, y - 3, knob_x + 5, y + 7,
            fill="#93c5fd", outline="")

    # ---- 状态 -------------------------------------------------------------

    def set_title(self, suffix: str = "") -> None:
        self.root.title("{} · {}{}".format(
            DEMO_WINDOW_KEY, self._course, (" · " + suffix) if suffix else ""))

    def set_status(self, line1: str, line2: str = "", color: str = GREEN) -> None:
        self.status_line1.configure(text=line1 or " ", fg=color)
        self.status_line2.configure(text=line2 or " ")

    def show(self, settle: float = 0.45) -> None:
        self.root.update()
        time.sleep(settle)
        self.root.update()

    def hold(self, release_file: str | None = None) -> None:
        """保持窗口，直到窗口内 Enter/Esc、终端回车，或 release_file 出现。

        release_file 是给自动录制脚本的跨进程关窗信号：文件一出现就销毁窗口，
        比依赖 WM_CLOSE / 进程 terminate 更干净。
        """
        release = Path(release_file) if release_file else None
        self.root.bind("<Return>", lambda _e: self.root.destroy())
        self.root.bind("<Escape>", lambda _e: self.root.destroy())
        close_event = threading.Event()
        if sys.stdin is not None and sys.stdin.isatty():
            def _wait_enter() -> None:
                try:
                    sys.stdin.readline()
                except Exception:  # noqa: BLE001
                    pass
                close_event.set()
            threading.Thread(target=_wait_enter, daemon=True).start()

        def _poll() -> None:
            if close_event.is_set() or (release is not None and release.exists()):
                self.root.destroy()
                return
            self.root.after(120, _poll)

        self.root.after(120, _poll)
        self.root.mainloop()

    def close(self) -> None:
        try:
            self.root.destroy()
        except tk.TclError:
            pass


def _verify_with_ghosttutor(path: Path) -> None:
    bridge = GHOSTTUTOR_ROOT / "ghosttutor" / "collectors" / "ghost_bridge.py"
    if not bridge.exists():
        print("[skip] 找不到 GhostTutor ghost_bridge.py：{}".format(bridge))
        return
    if str(GHOSTTUTOR_ROOT) not in sys.path:
        sys.path.insert(0, str(GHOSTTUTOR_ROOT))
    from ghosttutor.collectors.ghost_bridge import collect_from_file  # noqa: E402

    chapter = collect_from_file(path)
    print("\n[verify] GhostTutor 反读：course={} chapter_id={} title={} "
          "source={} subtitles={} 行".format(
              chapter.course, chapter.chapter_id, chapter.title,
              chapter.source, len(chapter.subtitles)))
    print("[verify] capture_hash = {}".format(chapter.capture_hash))


def main(argv: list[str] | None = None) -> int:
    _force_utf8_stdout()
    parser = argparse.ArgumentParser(description="v0.18 网课采集端到端演示")
    parser.add_argument("--course", default="军事理论")
    parser.add_argument("--chapter", default="03_现代战争与信息化装备")
    parser.add_argument("--title", default=None, help="覆盖 title（默认自动推导）")
    parser.add_argument("--duration-sec", type=int, default=2640)
    parser.add_argument("--inbox", default=str(GHOSTTUTOR_INBOX))
    parser.add_argument("--monitor", type=int, default=1)
    parser.add_argument("--no-hold", action="store_true",
                        help="投递成功后自动关窗（录屏时不要加）")
    parser.add_argument("--no-wait", action="store_true",
                        help="窗口出现后不等待回车，立即采集")
    parser.add_argument("--no-topmost", action="store_true",
                        help="不强制窗口置顶")
    parser.add_argument("--geometry", default=None,
                        help="窗口几何，如 1100x640+40+120（默认自动居中）")
    parser.add_argument("--release-file", default=None,
                        help="出现该文件时自动关窗（自动录制脚本用）")
    parser.add_argument("--fast", action="store_true",
                        help="跳过 OCR，直接用页面文案（彩排用）")
    parser.add_argument("--verify", action="store_true",
                        help="投递后用 GhostTutor collect_from_file 只读反读")
    args = parser.parse_args(argv)

    print("=" * 64)
    print("  GhostTutor 章节采集演示  |  ghosttutor.chapter.v1")
    print("  课程: {}    章节: {}".format(args.course, args.chapter))
    print("  inbox: {}".format(args.inbox))
    print("=" * 64, flush=True)

    print("[1/3] 打开模拟网课页面 ...", flush=True)
    win = CourseDemoWindow(args.course, args.chapter,
                           topmost=not args.no_topmost,
                           geometry=args.geometry)
    win.show()

    # 录屏友好：窗口出现后先停住，让使用者摆窗口 / 开录制，再按 Enter 采集。
    if not args.no_wait and sys.stdin is not None and sys.stdin.isatty():
        try:
            input("\n[录屏准备] 窗口已就绪，按 Enter 开始采集 ...")
        except EOFError:
            pass

    results: queue.Queue = queue.Queue()

    def worker() -> None:
        started = time.perf_counter()
        try:
            if args.fast:
                meta = chapter_export.export_chapter_json(
                    args.course, args.chapter, "\n".join(SUBTITLES),
                    title=args.title, duration_sec=args.duration_sec,
                    inbox_dir=args.inbox, overwrite=True)
            else:
                meta = chapter_export.export_chapter_json(
                    args.course, args.chapter, window=DEMO_WINDOW_KEY,
                    title=args.title, duration_sec=args.duration_sec,
                    monitor=args.monitor, inbox_dir=args.inbox,
                    overwrite=True)
            results.put(("ok", meta, time.perf_counter() - started))
        except Exception as exc:  # noqa: BLE001  演示脚本：错误上屏，不吞
            results.put(("error", exc, time.perf_counter() - started))

    print("[2/3] Ghost {} ...".format(
        "读取页面文案（--fast）" if args.fast else "OCR 读取屏幕文本"),
        flush=True)
    win.set_title("正在采集…")
    threading.Thread(target=worker, name="ghost-demo-capture",
                     daemon=True).start()

    deadline = time.perf_counter() + 120
    kind = "error"
    payload: object = TimeoutError("采集超时（120s）")
    elapsed = 0.0
    while time.perf_counter() < deadline:
        win.root.update()
        try:
            kind, payload, elapsed = results.get_nowait()
            break
        except queue.Empty:
            time.sleep(0.05)

    if kind != "ok":
        print("\n[FAIL] 采集/投递失败：{}: {}".format(
            type(payload).__name__, payload), flush=True)
        win.set_title("投递失败")
        win.set_status("投递失败：{}".format(payload),
                       "按 Enter 关闭窗口", color="#f87171")
        if args.no_hold:
            time.sleep(2.0)
            win.close()
        else:
            win.hold(release_file=args.release_file)
        return 1

    meta = payload
    path = Path(meta["path"])
    body = json.loads(path.read_text(encoding="utf-8"))
    lines = [line for line in body["raw_text"].splitlines() if line.strip()]

    print("      识别 {} 行 / {} 字符，用时 {:.2f}s".format(
        len(lines), meta["raw_text_chars"], elapsed), flush=True)
    print("[3/3] 拼装契约并投递 GhostTutor inbox ...", flush=True)
    print("-" * 64)
    print("  ✅ 投递成功")
    print("  path         : {}".format(meta["path"]))
    print("  capture_hash : {} ({})".format(
        meta["capture_hash"], meta["hash_algo"]))
    print("  source       : {}（{} 个文本块）".format(
        meta["source"], meta.get("ocr_controls", 0)))
    print("  duration_sec : {}".format(meta["duration_sec"]))
    print("-" * 64)
    print("  raw_text 预览：")
    for line in lines[:6]:
        print("    " + line)
    print("-" * 64)
    print("  已停在投递成功处；GhostTutor 后续蒸馏由 Trae 侧负责。",
          flush=True)

    if args.verify:
        _verify_with_ghosttutor(path)

    win.set_title("已投递 GhostTutor ✓")
    win.set_status("✓ 已投递 GhostTutor inbox  ·  md5 {}".format(
        meta["capture_hash"]), meta["path"])

    if args.no_hold:
        win.root.update()
        time.sleep(2.0)
        win.close()
    else:
        print("\n录屏完成：在窗口内按 Enter（或终端回车）关闭。", flush=True)
        win.hold(release_file=args.release_file)
    return 0


if __name__ == "__main__":
    sys.exit(main())
