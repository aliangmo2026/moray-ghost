"""v0.18 比赛 Demo 全自动录制：录屏 → 靶窗 OCR → 投递 → GhostTutor → 成片。

一条命令完成：
  1. 后台线程以 20fps 全屏抓屏，帧以 JPEG 压缩后存放在内存（原始 BGRA
     全屏几分钟会吃掉几十 GB，压缩后同画质体积降一个数量级）；
  2. 自动拉起 test_v18_e2e_demo.py（--no-wait，跳过人工回车），靶窗放到
     屏幕左侧，终端建议放右侧；
  3. 检测到 ghosttutor.chapter.v1 JSON 落盘后，自动执行
     `cd E:\\GhostTutor && python scripts\\demo_full.py --source ghost --offline`；
  4. Tutor 跑完停留 3 秒，再通过 release 文件关闭靶窗；
  5. 停止录屏，用 cv2.VideoWriter(mp4v) 合成 docs/assets/competition_demo.mp4；
     超过 --max-mb 自动降分辨率重编码，--gif 额外导出 GIF。

用法：
    .venv\\Scripts\\python.exe scripts\\record_competition_demo.py

彩排（写到临时目录，不碰真实 GhostTutor 数据）：
    .venv\\Scripts\\python.exe scripts\\record_competition_demo.py \\
        --inbox E:\\moray-ghost\\data\\tmp\\rec_probe\\inbox \\
        --tutor-data-dir E:\\moray-ghost\\data\\tmp\\rec_probe \\
        --output E:\\moray-ghost\\data\\tmp\\rec_test.mp4
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

import cv2
import mss
import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
DEMO_SCRIPT = ROOT / "scripts" / "test_v18_e2e_demo.py"
GHOSTTUTOR_ROOT = Path(r"E:\GhostTutor")
DEFAULT_OUTPUT = ROOT / "docs" / "assets" / "competition_demo.mp4"
DEMO_WINDOW_KEY = "Ghost 网课演示"


def _force_utf8_stdout() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def _screen_size(monitor: int = 1) -> tuple[int, int]:
    with mss.mss() as sct:
        index = monitor if 0 < monitor < len(sct.monitors) else 1
        m = sct.monitors[index]
        return int(m["width"]), int(m["height"])


def _demo_geometry(monitor: int = 1) -> str:
    """靶窗放左侧，右侧留给终端（1080p 及以上）。"""
    screen_w, screen_h = _screen_size(monitor)
    width = min(1100, max(860, screen_w - 620))
    height = min(640, max(560, screen_h - 260))
    x = 40
    y = max(60, (screen_h - height) // 4)
    return "{}x{}+{}+{}".format(width, height, x, y)


class ScreenRecorder:
    """20fps 全屏录制；内存里存 (相对时间, JPEG bytes)。"""

    def __init__(self, monitor: int = 1, fps: int = 20, width: int = 1920,
                 quality: int = 88, max_seconds: float = 300.0,
                 max_buffer_mb: int = 1200):
        self.monitor = monitor
        self.fps = max(1, int(fps))
        self.width = max(320, int(width))
        self.quality = min(100, max(30, int(quality)))
        self.max_frames = max(1, int(max_seconds * self.fps))
        self.max_bytes = max(64, int(max_buffer_mb)) * 1024 * 1024
        self.frames: list[tuple[float, bytes]] = []
        self.size: Optional[tuple[int, int]] = None
        self.stop_event = threading.Event()
        self.started = threading.Event()
        self.error: Optional[BaseException] = None
        self.thread = threading.Thread(
            target=self._loop, name="competition-screen-recorder", daemon=True)

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()
        self.thread.join(timeout=10.0)

    def _loop(self) -> None:
        try:
            with mss.mss() as sct:
                index = self.monitor if 0 < self.monitor < len(sct.monitors) else 1
                monitor = sct.monitors[index]
                scale = min(1.0, self.width / max(1, monitor["width"]))
                target_w = max(2, int(monitor["width"] * scale) // 2 * 2)
                target_h = max(2, int(monitor["height"] * scale) // 2 * 2)
                self.size = (target_w, target_h)
                interval = 1.0 / self.fps
                t0 = time.perf_counter()
                next_t = t0
                buffered = 0
                while not self.stop_event.is_set():
                    now = time.perf_counter()
                    if now < next_t:
                        time.sleep(min(next_t - now, 0.02))
                        continue
                    shot = sct.grab(monitor)
                    bgra = np.asarray(shot)
                    bgr = cv2.cvtColor(bgra, cv2.COLOR_BGRA2BGR)
                    if (bgr.shape[1], bgr.shape[0]) != self.size:
                        bgr = cv2.resize(bgr, self.size,
                                         interpolation=cv2.INTER_AREA)
                    ok, buf = cv2.imencode(
                        ".jpg", bgr,
                        [int(cv2.IMWRITE_JPEG_QUALITY), self.quality])
                    if ok:
                        data = buf.tobytes()
                        self.frames.append((time.perf_counter() - t0, data))
                        buffered += len(data)
                        self.started.set()
                        if (len(self.frames) >= self.max_frames
                                or buffered >= self.max_bytes):
                            print("[warn] 录屏缓冲达到上限，提前停止采集"
                                  "（视频会较短）", flush=True)
                            self.stop_event.set()
                            break
                    next_t += interval
                    if time.perf_counter() - next_t > interval:
                        next_t = time.perf_counter() + interval
        except BaseException as exc:  # noqa: BLE001  送到主线程判断
            self.error = exc
            self.started.set()


def _save_video(frames: list[tuple[float, bytes]], size: tuple[int, int],
                fps: int, output: Path) -> int:
    """按时间戳重排成固定 20fps，避免抓屏抖动导致视频变速。"""
    if not frames:
        raise RuntimeError("没有录到任何帧")
    width, height = size
    output.parent.mkdir(parents=True, exist_ok=True)
    part = output.with_name(output.stem + ".part.mp4")
    try:
        part.unlink()
    except OSError:
        pass
    writer = cv2.VideoWriter(str(part), cv2.VideoWriter_fourcc(*"mp4v"),
                             fps, (width, height))
    if not writer.isOpened():
        raise RuntimeError("cv2.VideoWriter 打开失败（mp4v 编码器不可用）")
    if hasattr(cv2, "VIDEOWRITER_PROP_QUALITY"):
        try:
            writer.set(cv2.VIDEOWRITER_PROP_QUALITY, 95)
        except Exception:  # noqa: BLE001  后端不支持时忽略
            pass

    t0 = frames[0][0]
    duration = max(frames[-1][0] - t0, 1.0 / fps)
    total = max(1, int(round(duration * fps)) + 1)
    index = 0
    last_index = -1
    current: Optional[np.ndarray] = None
    written = 0
    for i in range(total):
        target = i / fps
        while (index + 1 < len(frames)
               and frames[index + 1][0] - t0 <= target):
            index += 1
        if index != last_index:
            data = frames[index][1]
            current = cv2.imdecode(np.frombuffer(data, np.uint8),
                                   cv2.IMREAD_COLOR)
            last_index = index
        if current is not None:
            writer.write(current)
            written += 1
    writer.release()
    if written == 0:
        try:
            part.unlink()
        except OSError:
            pass
        raise RuntimeError("所有帧都解码失败")
    os.replace(str(part), str(output))
    return total


def _compress_mp4(src: Path, dst: Path, max_width: int = 1280) -> bool:
    """优先 ffmpeg H.264；没有就用 OpenCV 降分辨率重编码。"""
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg:
        cmd = [ffmpeg, "-y", "-i", str(src), "-an",
               "-vf", "scale=min({}\\,iw):-2".format(max_width),
               "-c:v", "libx264", "-preset", "veryfast", "-crf", "26",
               "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(dst)]
        if subprocess.run(cmd, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL).returncode == 0 \
                and dst.exists():
            return True
        try:
            dst.unlink()
        except OSError:
            pass

    cap = cv2.VideoCapture(str(src))
    if not cap.isOpened():
        return False
    fps = cap.get(cv2.CAP_PROP_FPS) or 20
    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    scale = min(1.0, max_width / max(1, width))
    new_w = max(2, int(width * scale) // 2 * 2)
    new_h = max(2, int(height * scale) // 2 * 2)
    try:
        dst.unlink()
    except OSError:
        pass
    writer = cv2.VideoWriter(str(dst), cv2.VideoWriter_fourcc(*"mp4v"),
                             fps, (new_w, new_h))
    if not writer.isOpened():
        cap.release()
        return False
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        if (new_w, new_h) != (width, height):
            frame = cv2.resize(frame, (new_w, new_h),
                               interpolation=cv2.INTER_AREA)
        writer.write(frame)
    writer.release()
    cap.release()
    return dst.exists()


def _write_gif(src: Path, dst: Path, max_width: int = 720,
               gif_fps: int = 10) -> int:
    """GIF 体积敏感：720px / 10fps / 128 色，适合 IM 预览而不是正片。"""
    cap = cv2.VideoCapture(str(src))
    if not cap.isOpened():
        raise RuntimeError("GIF 源视频无法读取：" + str(src))
    src_fps = cap.get(cv2.CAP_PROP_FPS) or 20
    step = max(1, int(round(src_fps / max(1, gif_fps))))
    actual_fps = src_fps / step  # 抽帧后的真实帧率，duration 必须按它算
    duration_ms = max(20, int(round(1000 / max(1.0, actual_fps))))
    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    scale = min(1.0, max_width / max(1, width))
    new_w = max(2, int(width * scale))
    new_h = max(2, int(height * scale))
    frames = []
    index = 0
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        if index % step == 0:
            frame = cv2.resize(frame, (new_w, new_h),
                               interpolation=cv2.INTER_AREA)
            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            frames.append(Image.fromarray(rgb).convert(
                "P", palette=Image.ADAPTIVE, colors=128))
        index += 1
    cap.release()
    if not frames:
        raise RuntimeError("GIF 没有可用帧")
    dst.parent.mkdir(parents=True, exist_ok=True)
    frames[0].save(str(dst), save_all=True, append_images=frames[1:],
                   duration=duration_ms, loop=0, optimize=True)
    return len(frames)


def _pick_tutor_python() -> Path:
    candidates = [
        GHOSTTUTOR_ROOT / ".venv" / "Scripts" / "python.exe",
        Path(sys.executable),
    ]
    for path in candidates:
        if path.exists():
            return path
    return Path(sys.executable)


def _stream_reader(stream: Any, on_line: Callable[[str], None],
                   suppress: Optional[Callable[[str], bool]] = None) -> None:
    try:
        for line in stream:
            if on_line:
                on_line(line)
            if suppress is not None and suppress(line):
                continue
            sys.stdout.write(line)
            sys.stdout.flush()
    except (ValueError, OSError):
        pass  # 收尾时主线程关闭管道属正常


def _wait_for_delivery(inbox: Path, not_before: float, timeout: float,
                       demo_proc: subprocess.Popen,
                       state: dict[str, Any]) -> Path:
    deadline = time.perf_counter() + timeout
    while time.perf_counter() < deadline:
        if state.get("failed"):
            raise RuntimeError("Demo 采集失败：" + state.get("fail_detail", ""))
        if demo_proc.poll() is not None and not state.get("delivered"):
            raise RuntimeError("Demo 进程提前退出 rc={}".format(
                demo_proc.returncode))
        if inbox.exists():
            for path in inbox.rglob("*.json"):
                if "done" in path.parts or path.name.startswith("."):
                    continue
                try:
                    if path.stat().st_mtime >= not_before - 1.0:
                        return path
                except OSError:
                    continue
        if state.get("delivered"):
            # 标志已到但文件系统时间戳还没刷新：再等一小会儿
            time.sleep(0.2)
        else:
            time.sleep(0.15)
    raise TimeoutError("等待投递 JSON 超时（{:.0f}s）".format(timeout))


def _close_demo(proc: Optional[subprocess.Popen],
                release_file: Path) -> None:
    if proc is None:
        return
    if proc.poll() is None:
        try:
            release_file.parent.mkdir(parents=True, exist_ok=True)
            release_file.write_text("close", encoding="utf-8")
        except OSError:
            pass
        try:
            proc.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
            proc.terminate()
            try:
                proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                proc.kill()
    try:
        if proc.stdout:
            proc.stdout.close()
    except Exception:  # noqa: BLE001
        pass
    try:
        release_file.unlink(missing_ok=True)
    except OSError:
        pass


def _report_video(output: Path, frames: int, fps: int,
                  max_mb: float, want_gif: bool) -> None:
    if not output.exists():
        print("[FAIL] 视频文件不存在：{}".format(output), flush=True)
        return
    size_mb = output.stat().st_size / (1024 * 1024)
    print("[done] 视频: {}".format(output), flush=True)
    print("       {:.1f}s | {} 帧 | {}fps | {:.2f} MB".format(
        frames / max(1, fps), frames, fps, size_mb), flush=True)

    if size_mb > max_mb:
        print("[compress] {:.2f} MB > {:.2f} MB，压缩中...".format(
            size_mb, max_mb), flush=True)
        compressed = output.with_name(output.stem + "_compressed.mp4")
        try:
            if _compress_mp4(output, compressed):
                new_mb = compressed.stat().st_size / (1024 * 1024)
                if new_mb < size_mb:
                    os.replace(str(compressed), str(output))
                    print("[compress] 完成：{:.2f} MB → {:.2f} MB".format(
                        size_mb, new_mb), flush=True)
                    size_mb = new_mb
                else:
                    compressed.unlink(missing_ok=True)
                    print("[compress] 压缩后没有变小，保留原片", flush=True)
            else:
                print("[compress] 压缩失败，保留原片", flush=True)
        except Exception as exc:  # noqa: BLE001
            print("[compress] 异常：{}: {}".format(
                type(exc).__name__, exc), flush=True)

    if want_gif:
        gif_path = output.with_suffix(".gif")
        print("[gif] 生成 {} ...".format(gif_path), flush=True)
        try:
            count = _write_gif(output, gif_path)
            print("[gif] 完成：{} 帧 | {:.2f} MB".format(
                count, gif_path.stat().st_size / (1024 * 1024)), flush=True)
        except Exception as exc:  # noqa: BLE001
            print("[gif] 失败：{}: {}".format(type(exc).__name__, exc),
                  flush=True)


def main(argv: list[str] | None = None) -> int:
    _force_utf8_stdout()
    parser = argparse.ArgumentParser(
        description="v0.18 比赛 Demo 全自动录制（Ghost → GhostTutor → MP4）")
    parser.add_argument("--course", default="军事理论")
    parser.add_argument("--chapter", default="03_现代战争与信息化装备")
    parser.add_argument("--duration-sec", type=int, default=2640)
    parser.add_argument("--inbox", default=str(
        Path(os.getenv("GHOSTTUTOR_INBOX", r"E:\GhostTutor\data\inbox"))))
    parser.add_argument("--tutor-root", default=str(GHOSTTUTOR_ROOT))
    parser.add_argument("--tutor-data-dir", default=None,
                        help="给 Tutor 设置 GHOSTTUTOR_DATA_DIR（彩排隔离用）")
    parser.add_argument("--tutor-timeout", type=float, default=300.0)
    parser.add_argument("--demo-timeout", type=float, default=60.0)
    parser.add_argument("--post-tutor-hold", type=float, default=3.0)
    parser.add_argument("--lead-in", type=float, default=2.0)
    parser.add_argument("--monitor", type=int, default=1)
    parser.add_argument("--fps", type=int, default=20)
    parser.add_argument("--width", type=int, default=1920)
    parser.add_argument("--quality", type=int, default=88)
    parser.add_argument("--geometry", default=None,
                        help="靶窗几何（默认左侧自动布局）")
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT))
    parser.add_argument("--max-mb", type=float, default=40.0)
    parser.add_argument("--gif", action="store_true",
                        help="额外导出同目录 GIF（720px / 10fps / 128 色）")
    parser.add_argument("--verbose", action="store_true",
                        help="打印解释器回退等技术细节")
    args = parser.parse_args(argv)

    output = Path(args.output).resolve()
    inbox = Path(args.inbox).resolve()
    tutor_root = Path(args.tutor_root).resolve()
    if args.tutor_data_dir:
        tutor_inbox = (Path(args.tutor_data_dir).resolve() / "inbox")
        if os.path.normcase(str(tutor_inbox)) != os.path.normcase(str(inbox)):
            print("[warn] --tutor-data-dir 的 inbox（{}）与 --inbox（{}）"
                  "不一致，Tutor 可能扫不到刚投递的文件".format(
                      tutor_inbox, inbox), flush=True)
    if not DEMO_SCRIPT.exists():
        print("[FAIL] 找不到靶窗脚本：{}".format(DEMO_SCRIPT), flush=True)
        return 1
    if not (tutor_root / "scripts" / "demo_full.py").exists():
        print("[FAIL] 找不到 GhostTutor demo_full.py：{}".format(tutor_root),
              flush=True)
        return 1

    geometry = args.geometry or _demo_geometry(args.monitor)
    release_file = ROOT / "data" / "tmp" / (
        "competition_demo_release_{}.txt".format(os.getpid()))
    release_file.parent.mkdir(parents=True, exist_ok=True)
    release_file.unlink(missing_ok=True)

    print("=" * 68, flush=True)
    print(" 比赛演示自动录制 | Ghost OCR → ghosttutor.chapter.v1 → GhostTutor",
          flush=True)
    print(" 录屏: {}x? @{}fps | 输出: {}".format(
        args.width, args.fps, output), flush=True)
    print(" 提示: 请把终端放在屏幕右侧；网课靶窗会自动放到左侧。", flush=True)
    print("=" * 68, flush=True)

    recorder = ScreenRecorder(
        monitor=args.monitor, fps=args.fps, width=args.width,
        quality=args.quality, max_seconds=300.0, max_buffer_mb=1200)
    demo: Optional[subprocess.Popen] = None
    state: dict[str, Any] = {
        "delivered": False, "failed": False, "fail_detail": ""}
    error: Optional[BaseException] = None

    def on_demo_line(line: str) -> None:
        if "投递成功" in line:
            state["delivered"] = True
        if "[FAIL]" in line:
            state["failed"] = True
            state["fail_detail"] = line.strip()

    try:
        print("[1/5] 启动全屏录屏 ...", flush=True)
        recorder.start()
        if not recorder.started.wait(8.0):
            raise RuntimeError("录屏线程未启动（{}）".format(recorder.error))
        if recorder.error:
            raise RuntimeError("录屏启动失败：{}: {}".format(
                type(recorder.error).__name__, recorder.error))
        time.sleep(max(0.0, args.lead_in))

        print("[2/5] 启动网课靶窗（自动 OCR，跳过人工等待）...", flush=True)
        demo_cmd = [
            sys.executable, str(DEMO_SCRIPT),
            "--no-wait",
            "--course", args.course,
            "--chapter", args.chapter,
            "--duration-sec", str(args.duration_sec),
            "--inbox", str(inbox),
            "--geometry", geometry,
            "--release-file", str(release_file),
            "--monitor", str(args.monitor),
        ]
        demo_env = os.environ.copy()
        demo_env["PYTHONUNBUFFERED"] = "1"
        demo = subprocess.Popen(
            demo_cmd, cwd=str(ROOT),
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL, text=True,
            encoding="utf-8", errors="replace", bufsize=1, env=demo_env)
        threading.Thread(
            target=_stream_reader,
            args=(demo.stdout, on_demo_line,
                  lambda line: "录屏完成：在窗口内按 Enter" in line),
            name="demo-output", daemon=True).start()

        launched_at = time.time()
        delivered = _wait_for_delivery(
            inbox, launched_at, args.demo_timeout, demo, state)
        print("[3/5] 已投递：{}".format(delivered), flush=True)
        time.sleep(0.8)  # 让靶窗切到「已投递」成功画面

        print("[4/5] 触发 GhostTutor 全链路: demo_full.py --source ghost "
              "--offline", flush=True)
        tutor_python = _pick_tutor_python()
        if (args.verbose
                and not (tutor_root / ".venv" / "Scripts" / "python.exe").exists()):
            print("      [info] GhostTutor 无 .venv，回退解释器：{}".format(
                tutor_python), flush=True)
        tutor_env = os.environ.copy()
        tutor_env["PYTHONUNBUFFERED"] = "1"
        if args.tutor_data_dir:
            tutor_env["GHOSTTUTOR_DATA_DIR"] = str(
                Path(args.tutor_data_dir).resolve())
        tutor_cmd = [str(tutor_python), "scripts/demo_full.py",
                     "--source", "ghost", "--offline"]
        try:
            result = subprocess.run(
                tutor_cmd, cwd=str(tutor_root), env=tutor_env,
                timeout=args.tutor_timeout)
            if result.returncode != 0:
                print("[warn] GhostTutor 退出码 {}（视频仍会保留）".format(
                    result.returncode), flush=True)
                error = RuntimeError("GhostTutor rc={}".format(
                    result.returncode))
        except subprocess.TimeoutExpired:
            print("[warn] GhostTutor 超时（{}s），继续收尾".format(
                args.tutor_timeout), flush=True)
            error = TimeoutError("GhostTutor timeout")

        print("[5/5] 保持结果画面 {:.1f}s ...".format(
            args.post_tutor_hold), flush=True)
        time.sleep(max(0.0, args.post_tutor_hold))
    except KeyboardInterrupt:
        error = KeyboardInterrupt()
        print("\n[abort] 收到 Ctrl+C，保存已录制片段 ...", flush=True)
    except BaseException as exc:  # noqa: BLE001
        error = exc
        print("\n[FAIL] {}: {}".format(type(exc).__name__, exc), flush=True)
        try:
            time.sleep(3.0)  # 让失败画面留在视频里
        except KeyboardInterrupt:
            pass
    finally:
        _close_demo(demo, release_file)
        time.sleep(0.6)  # 录下靶窗关闭后的终端最终画面
        recorder.stop()

    if recorder.error and error is None:
        error = RuntimeError("录屏异常：{}".format(recorder.error))
    if not recorder.frames or recorder.size is None:
        print("[FAIL] 没有可合成的帧", flush=True)
        return 1
    try:
        count = _save_video(recorder.frames, recorder.size, args.fps, output)
    except Exception as exc:  # noqa: BLE001
        print("[FAIL] 合成视频失败：{}: {}".format(
            type(exc).__name__, exc), flush=True)
        return 1
    _report_video(output, count, args.fps, args.max_mb, args.gif)
    if error is not None:
        print("[FAIL] 流程异常：{}: {}".format(
            type(error).__name__, error), flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
