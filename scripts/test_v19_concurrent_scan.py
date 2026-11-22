"""v0.19 多账号并发扫描极限测试：三开互不干扰的本地网课页，Ghost 同时作业。

场景（评委之问：「如果有多个网课同时开呢？」）：
  - 3 个自建 Tk 靶窗（军事理论 / 信息安全 / 人工智能），句句不同字幕；
  - 3 个任务**同时**启动（barrier 对齐）：
      阶段一 并行 OCR 提取三窗文字（vl_driver.analyze，只读零输入）；
      阶段二 并行 virtual 投递各 3 次点击到「自己的」窗口（verify=false、
      virtual_fallback=false，零物理输入；不同 hwnd 由细粒度窗口锁天然并行）；
  - 验证三件事：① 3 个任务真的并行推进（点击阶段总耗时 < 串行和的 75%）；
    ② 提取文字互不覆盖（每窗只含自己的关键词）；③ 投递互不覆盖（每窗
    状态文件恰好 3 次、跨窗串扰 0，可见计数被 OCR 反读确认）；
  - --record（默认开）全程 10fps 录屏 -> docs/assets/safety_moat_concurrency.mp4，
    并抽 3 帧关键截图。

运行：
    .venv\\Scripts\\python.exe scripts\\test_v19_concurrent_scan.py
    .venv\\Scripts\\python.exe scripts\\test_v19_concurrent_scan.py --no-record
"""
from __future__ import annotations

import argparse
import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 只读模式的比赛姿态为 true；本测试要验证并行「投递」路径，进程内钉住 false
# （进程环境变量优先于 .env，config 导入时读取）。
os.environ["GHOST_READ_ONLY_MODE"] = "false"

from app.core import dpi_awareness  # noqa: F401,E402  DPI 顺序红线

import psutil  # noqa: E402

from app.core import audit_sink, config, controller, screen_mss  # noqa: E402
from app.core import tracing, vl_driver  # noqa: E402

RESULTS: List[bool] = []
FIXTURE = ROOT / "scripts" / "_v19_concurrent_target.py"
ASSETS = ROOT / "docs" / "assets"

# 三门互不相同的「网课」：标题唯一、字幕唯一（OCR 互不覆盖的判据）
COURSES = (
    ("军事理论", "信息化装备是现代战争的物质基础", "640x400+40+80"),
    ("信息安全", "零信任架构是网络安全的核心防线", "640x400+700+80"),
    ("人工智能", "大模型智能体正在改变软件形态", "640x400+1360+80"),
)
CLICKS_PER_WINDOW = 3


def check(name: str, ok: bool, detail: str = "") -> bool:
    RESULTS.append(bool(ok))
    print("[{}] {}{}".format("PASS" if ok else "FAIL", name,
                             ("  | " + detail) if detail else ""), flush=True)
    return bool(ok)


def _force_utf8() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


class Recorder:
    """10fps 全屏录屏（mss 单线程收口 -> JPEG 内存帧 -> cv2 mp4v 合成）。"""

    def __init__(self, fps: int = 10, width: int = 1280, quality: int = 80):
        self.fps = fps
        self.width = width
        self.quality = quality
        self.frames: List[bytes] = []
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.t0 = 0.0

    def start(self) -> None:
        self.t0 = time.monotonic()

        def _loop() -> None:
            interval = 1.0 / self.fps
            import io
            while not self._stop.is_set():
                t = time.monotonic()
                img, _origin = screen_mss.grab(1)
                w, h = img.size
                if w > self.width:
                    img = img.resize((self.width, int(h * self.width / w)))
                buf = io.BytesIO()
                img.save(buf, format="JPEG", quality=self.quality)
                self.frames.append(buf.getvalue())
                self._stop.wait(max(0.0, interval - (time.monotonic() - t)))

        self._thread = threading.Thread(target=_loop, name="v19c-recorder",
                                        daemon=True)
        self._thread.start()

    def stop(self, mp4_path: Path, frame_outs: List[Path]) -> Dict[str, Any]:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)
        duration = time.monotonic() - self.t0
        import cv2  # noqa: E402  仅录制时需要
        import numpy as np  # noqa: E402
        meta: Dict[str, Any] = {"frames": len(self.frames),
                                "duration_s": round(duration, 1)}
        if self.frames:
            arr0 = cv2.imdecode(np.frombuffer(self.frames[0], "uint8"),
                                cv2.IMREAD_COLOR)
            h, w = arr0.shape[:2]
            writer = cv2.VideoWriter(str(mp4_path),
                                     cv2.VideoWriter_fourcc(*"mp4v"),
                                     self.fps, (w, h))
            want = dict(zip(frame_idxs(len(self.frames), len(frame_outs)),
                            frame_outs))
            for i, raw in enumerate(self.frames):
                arr = cv2.imdecode(np.frombuffer(raw, "uint8"),
                                   cv2.IMREAD_COLOR)
                writer.write(arr)
                out = want.get(i)
                if out is not None:
                    cv2.imwrite(str(out), arr)
            writer.release()
            meta["mp4_mb"] = round(mp4_path.stat().st_size / 1048576, 2)
        return meta


def frame_idxs(total: int, want: int) -> List[int]:
    if total <= 0 or want <= 0:
        return []
    return sorted({min(total - 1, int(total * f))
                   for f in (0.35, 0.62, 0.9)[:want]})


def _start_fixture(course: str, subtitle: str, geometry: str,
                   state_file: Path, token: str) -> subprocess.Popen:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    title = "{} · Ghost并发扫描靶窗 {}".format(course, token)
    return subprocess.Popen(
        [sys.executable, str(FIXTURE), "--title", title, "--course", course,
         "--subtitle", subtitle, "--state-file", str(state_file),
         "--geometry", geometry],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace", env=env,
        cwd=str(ROOT))


def _kill_tree(proc: subprocess.Popen) -> None:
    try:
        parent = psutil.Process(proc.pid)
        for child in parent.children(recursive=True):
            try:
                child.kill()
            except Exception:  # noqa: BLE001
                pass
        parent.kill()
    except Exception:  # noqa: BLE001
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass
    try:
        proc.wait(timeout=5)
    except Exception:  # noqa: BLE001
        pass


def main(argv: Optional[List[str]] = None) -> int:
    _force_utf8()
    parser = argparse.ArgumentParser()
    parser.add_argument("--no-record", action="store_true")
    parser.add_argument("--fps", type=int, default=10)
    args = parser.parse_args(argv)
    print("== v0.19 三开并发扫描极限测试（零物理输入） ==")

    token = os.urandom(3).hex()
    tmpdir = tempfile.TemporaryDirectory(prefix="v19conc-")
    state_files = [Path(tmpdir.name) / "state_{}.json".format(i)
                   for i in range(3)]
    procs: List[subprocess.Popen] = []
    hwnds: List[Optional[int]] = []
    btns: List[Tuple[int, int]] = []
    recorder: Optional[Recorder] = None
    mp4_path = ASSETS / "safety_moat_concurrency.mp4"
    frames_dir_frames: List[Path] = [
        ASSETS / "safety_moat_concurrency_f1.png",
        ASSETS / "safety_moat_concurrency_f2.png",
        ASSETS / "safety_moat_concurrency_f3.png"]
    try:
        # ---- 启动三窗 ----
        for i, (course, _sub, geo) in enumerate(COURSES):
            procs.append(_start_fixture(course, _sub, geo, state_files[i],
                                        token))
        for i, proc in enumerate(procs):
            hwnd = btn = None
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                line = proc.stdout.readline() if proc.stdout else ""
                if not line:
                    break
                if line.startswith("READY "):
                    hwnd = int(line.split()[1])
                elif line.startswith("BTN "):
                    xs, ys = line[4:].strip().split(",")
                    btn = (int(xs), int(ys))
                    break
            hwnds.append(hwnd)
            btns.append(btn or (0, 0))
        check("C1 三靶窗全部启动并报告 hwnd/BTN",
              all(hwnds) and all(b != (0, 0) for b in btns),
              "hwnds={} btns={}".format(hwnds, btns))
        if not all(hwnds):
            return _finish(0)

        if not args.no_record:
            recorder = Recorder(fps=args.fps)
            recorder.start()
            print("[录屏] {}fps -> {}".format(args.fps, mp4_path.name),
                  flush=True)
        time.sleep(0.6)

        # ---- 阶段一 + 二：三任务同时启动（barrier 对齐） ----
        barrier = threading.Barrier(3)
        task_results: Dict[int, Dict[str, Any]] = {i: {} for i in range(3)}

        def _task(i: int) -> None:
            course, _sub, _geo = COURSES[i]
            hwnd = int(hwnds[i])
            caps = {"allowed_windows": ["python.exe"]}
            barrier.wait(timeout=15)
            t0 = time.monotonic()
            # 阶段一：并行 OCR 文字提取（只读；引擎内部锁串行推理，结果互不覆盖）
            try:
                res = vl_driver.analyze(hwnd=hwnd, backend="ocr",
                                        monitor=1)
                text = "".join(str(c.get("text") or "")
                               for c in res.get("controls", []))
                task_results[i]["ocr_text"] = text
                task_results[i]["ocr_ms"] = res.get("elapsed_ms")
            except Exception as exc:  # noqa: BLE001
                task_results[i]["ocr_error"] = type(exc).__name__ + \
                    ": " + str(exc)[:120]
            # 阶段二：并行 virtual 投递（不同 hwnd -> 细粒度窗口锁天然并行）
            c_start = time.monotonic()
            trace = "tr-conc-{}-{}".format(i, token)
            task_results[i]["trace"] = trace
            oks = 0
            with tracing.use(trace):
                for _k in range(CLICKS_PER_WINDOW):
                    try:
                        controller.run_action({
                            "action": "click", "x": btns[i][0],
                            "y": btns[i][1], "hwnd": hwnd,
                            "channel": "virtual", "verify": False,
                            "virtual_fallback": False,
                            "capabilities": caps, "trace_id": trace})
                        oks += 1
                    except Exception as exc:  # noqa: BLE001
                        task_results[i]["click_error"] = \
                            type(exc).__name__ + ": " + str(exc)[:120]
                        break
                    time.sleep(0.22)
            task_results[i]["clicks_ok"] = oks
            task_results[i]["click_span"] = (c_start, time.monotonic())

        threads = [threading.Thread(target=_task, args=(i,),
                                    name="v19c-task{}".format(i))
                   for i in range(3)]
        all_t0 = time.monotonic()
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=90)
        wall = time.monotonic() - all_t0

        for i in range(3):
            r = task_results[i]
            check("C2 任务{} 并行 OCR 提取成功".format(i + 1),
                  "ocr_error" not in r and bool(r.get("ocr_text")),
                  "ms={} text={!r}".format(r.get("ocr_ms"),
                                           (r.get("ocr_text") or "")[:40]))
            check("C3 任务{} 文本只含自己的关键词（互不覆盖）".format(i + 1),
                  COURSES[i][1][:4] in str(r.get("ocr_text") or "")
                  and all(COURSES[j][1][:4] not in str(r.get("ocr_text") or "")
                          for j in range(3) if j != i),
                  "text={!r}".format((r.get("ocr_text") or "")[:60]))

        # 并行性：点击阶段总耗时 < 串行和的 75%（完全串行则 wall == sum）
        spans = [task_results[i].get("click_span")
                 for i in range(3) if task_results[i].get("click_span")]
        sum_dur = sum(e - s for s, e in spans) if len(spans) == 3 else 0.0
        wall_clicks = (max(e for _s, e in spans) - min(s for s, _e in spans)
                       if len(spans) == 3 else 0.0)
        check("C4 三任务点击阶段并行推进（细粒度窗口锁不放互相阻塞）",
              len(spans) == 3 and sum_dur > 0
              and wall_clicks < sum_dur * 0.75,
              "wall={:.2f}s sum={:.2f}s ratio={:.2f}".format(
                  wall_clicks, sum_dur,
                  (wall_clicks / sum_dur) if sum_dur else 0))
        check("C5 每任务 3 次投递全部 ok（virtual 通道）",
              all(task_results[i].get("clicks_ok") == CLICKS_PER_WINDOW
                  for i in range(3)),
              str({i: task_results[i].get("clicks_ok") for i in range(3)}))
        check("C6 无投递异常",
              all("click_error" not in task_results[i] for i in range(3)),
              str([task_results[i].get("click_error")
                   for i in range(3) if "click_error" in task_results[i]]))

        # ---- 互不覆盖核对：每窗状态文件恰好 3 次、跨窗串扰 0 ----
        counts: List[int] = []
        for i in range(3):
            try:
                data = json.loads(state_files[i].read_text(encoding="utf-8"))
                counts.append(int(data.get("count")))
            except Exception:  # noqa: BLE001
                counts.append(-1)
        check("C7 各窗恰好收到自己的 {} 次投递".format(CLICKS_PER_WINDOW),
              all(c == CLICKS_PER_WINDOW for c in counts),
              "counts={}".format(counts))
        check("C8 跨窗串扰为零（状态文件无缺失/超收）",
              all(c >= 0 for c in counts)
              and sum(1 for c in counts if c == CLICKS_PER_WINDOW) == 3,
              "state={}".format([str(p.name) for p in state_files]))

        # ---- 审计链核对：三任务各自 3 条 ok 虚拟动作行 ----
        rows: List[Dict[str, Any]] = []
        try:
            with open(config.AUDIT_PATH, "r", encoding="utf-8") as fh:
                rows = [json.loads(ln) for ln in fh if ln.strip()]
        except OSError:
            pass
        per_trace = {i: [r for r in rows
                         if r.get("trace_id") == task_results[i].get("trace")
                         and r.get("event") == "action"
                         and r.get("status") == 200]
                     for i in range(3)}
        check("C9 每任务 3 条 ok 审计行（同 trace 链）",
              all(len(per_trace[i]) == CLICKS_PER_WINDOW for i in range(3)),
              str({i: len(per_trace[i]) for i in range(3)}))
        channels = {r.get("channel") for rs in per_trace.values()
                    for r in rs}
        check("C10 全部走 virtual 通道（零物理鼠标）",
              channels <= {"virtual"}, "channels={}".format(channels))

        # ---- 收尾证据：OCR 反读窗口可见计数「已接收 3 次投递」 ----
        time.sleep(0.4)
        counter_ok = False
        try:
            res = vl_driver.analyze(hwnd=int(hwnds[1]), backend="ocr",
                                    monitor=1)
            text = "".join(str(c.get("text") or "")
                           for c in res.get("controls", []))
            counter_ok = ("已接收" in text and "3" in text)
            detail = text[:80]
        except Exception as exc:  # noqa: BLE001
            detail = type(exc).__name__ + ": " + str(exc)[:80]
        check("C11 OCR 反读窗口可见计数（已接收 3 次投递）", counter_ok,
              str(detail))

        # ---- 收录屏 ----
        if recorder is not None:
            meta = recorder.stop(mp4_path, frames_dir_frames)
            check("C12 录屏产物落盘（mp4 + 3 帧）",
                  mp4_path.is_file() and meta.get("frames", 0) > 10
                  and all(p.is_file() for p in frames_dir_frames),
                  "frames={} duration={}s mp4={}MB".format(
                      meta.get("frames"), meta.get("duration_s"),
                      meta.get("mp4_mb")))
            for i, p in enumerate(frames_dir_frames):
                if p.is_file():
                    print("  [帧{}] {} ({:.0f} KB)".format(
                        i + 1, p, p.stat().st_size / 1024), flush=True)
        try:
            audit_sink.write("v19_concurrent_scan",
                             ok=bool(all(RESULTS)), wall_s=round(wall, 2))
        except Exception:  # noqa: BLE001
            pass
        return _finish(wall)
    finally:
        for proc in procs:
            _kill_tree(proc)
        tmpdir.cleanup()


def _finish(wall: float) -> int:
    total = len(RESULTS)
    passed = sum(1 for r in RESULTS if r)
    print("\n== 结果：{}/{} PASS（全程 wall={:.1f}s，零物理输入） ==".format(
        passed, total, wall))
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
