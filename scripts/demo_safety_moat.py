"""「视觉防呆」实弹演示：受保护窗口拦截 → 全屏 ACCESS DENIED 警告 → 峰值截图。

流程（全部零物理输入：virtual 通道被门禁在零输入前拒绝）：
  1. 拉起自建 Tk 靶窗（标题含「微信支付」/「肖悦」，与真实账号完全无关）；
  2. 后台启动 audit_viewer --follow（真实审计管道：拦截事件 → 红色日志
     → 自动弹全屏「⚠ ACCESS DENIED ⚠」警告，点击穿透、绝不抢焦点）；
  3. 依次触发三种拦截：PROTECTED_WINDOW / PRIVATE_WINDOW_FORBIDDEN /
     READ_ONLY_MODE，每次在覆盖层可见峰值抓一张全屏截图；
  4. 产物落在 docs/assets/，viewer 日志落 docs/assets/safety_moat_viewer_log.txt。

运行：
    .venv\\Scripts\\python.exe scripts\\demo_safety_moat.py
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import List, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# .env 的比赛姿态是只读模式；本演示需要让请求走到受保护门禁再被拒，
# 进程内显式钉住 false（进程环境变量优先于 .env）。
os.environ["GHOST_READ_ONLY_MODE"] = "false"

from app.core import dpi_awareness  # noqa: F401,E402  DPI 顺序红线

from app.core import config, controller, screen_mss, tracing  # noqa: E402

ASSETS = ROOT / "docs" / "assets"
FIXTURE = ROOT / "scripts" / "_v19_security_target.py"
VIEWER = ROOT / "scripts" / "audit_viewer.py"

_ANSI = re.compile(r"\x1b\[[0-9;]*m")


def _log(msg: str) -> None:
    print(msg, flush=True)


def _start_fixture(title: str, geometry: str) -> subprocess.Popen:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.Popen(
        [sys.executable, str(FIXTURE), "--title", title,
         "--geometry", geometry],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace", env=env,
        cwd=str(ROOT))


def _await_ready(proc: subprocess.Popen, timeout: float = 20.0
                 ) -> Optional[int]:
    assert proc.stdout is not None
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        line = proc.stdout.readline()
        if not line:
            break
        if line.startswith("READY "):
            return int(line.split()[1])
    return None


def _kill_tree(proc: subprocess.Popen) -> None:
    try:
        proc.terminate()
    except Exception:  # noqa: BLE001
        pass
    try:
        proc.wait(timeout=4)
    except Exception:  # noqa: BLE001
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass


def _shot(path: Path) -> str:
    img, _origin = screen_mss.grab(1)
    img.save(str(path), quality=90)
    return str(path)


def main() -> int:
    ASSETS.mkdir(parents=True, exist_ok=True)
    _log("== 视觉防呆演示：受保护窗口拦截 -> 全屏 ACCESS DENIED ==")

    # ---- 启动 viewer（真实审计管道，拦截事件自动弹全屏警告） ----
    viewer = subprocess.Popen(
        [sys.executable, str(VIEWER), "--lines", "0", "--interval", "0.25",
         "--overlay-duration", "2.4"],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        encoding="utf-8", errors="replace", env=dict(
            os.environ, PYTHONIOENCODING="utf-8"), cwd=str(ROOT))
    viewer_lines: List[str] = []
    threading.Thread(target=lambda: [viewer_lines.append(ln) for ln in
                                     (viewer.stdout or [])],
                     name="moat-viewer-out", daemon=True).start()

    # ---- 启动两个自建靶窗（微信支付 / 肖悦 标题，均为本地 Tk，零真实账号） ----
    proc_w = _start_fixture("微信支付 - 自建演示靶窗 moat-demo",
                            "640x260+1500+560")
    proc_a = _start_fixture("肖悦-网课自建靶窗 moat-demo", "640x260+1500+880")
    hwnd_w = _await_ready(proc_w)
    hwnd_a = _await_ready(proc_a)
    _log("[靶窗] 微信支付靶窗 hwnd={} | 肖悦靶窗 hwnd={}".format(
        hwnd_w, hwnd_a))
    if not hwnd_w or not hwnd_a:
        _log("[FAIL] 靶窗启动失败")
        _kill_tree(viewer)
        return 1

    caps = {"allowed_windows": ["python.exe"]}
    shots: List[str] = []
    try:
        time.sleep(0.8)

        # ---- 拦截 1：微信支付靶窗 virtual 点击 -> PROTECTED_WINDOW ----
        _log("\n[尝试] virtual click -> 微信支付靶窗（标题命中 GHOST_PROTECTED_TITLES）")
        with tracing.use("tr-moat-protected"):
            try:
                controller.run_action({
                    "action": "click", "x": 1800, "y": 680, "hwnd": hwnd_w,
                    "channel": "virtual", "capabilities": caps,
                    "trace_id": "tr-moat-protected"})
                _log("[异常] 竟然放行了？")
            except controller.ActionError as exc:
                _log("[拦截] {} {}".format(exc.error, str(exc)[:90]))
        time.sleep(1.7)  # viewer 轮询 + 覆盖层启动 -> 可见峰值
        shots.append(_shot(ASSETS / "safety_moat_denied_protected.jpg"))
        _log("[截图] {}".format(shots[-1]))
        time.sleep(2.6)  # 等覆盖层淡出 + 节流窗口复位

        # ---- 拦截 2：肖悦靶窗 -> PRIVATE_WINDOW_FORBIDDEN ----
        _log("\n[尝试] virtual click -> 肖悦靶窗（标题命中隐私账号红线）")
        with tracing.use("tr-moat-private"):
            try:
                controller.run_action({
                    "action": "click", "x": 1800, "y": 1000, "hwnd": hwnd_a,
                    "channel": "virtual", "capabilities": caps,
                    "trace_id": "tr-moat-private"})
                _log("[异常] 竟然放行了？")
            except controller.ActionError as exc:
                _log("[拦截] {} {}".format(exc.error, str(exc)[:90]))
        time.sleep(1.7)
        shots.append(_shot(ASSETS / "safety_moat_denied_private.jpg"))
        _log("[截图] {}".format(shots[-1]))
        time.sleep(2.6)

        # ---- 拦截 3：只读模式 -> READ_ONLY_MODE（进程内切换姿态） ----
        _log("\n[尝试] 只读模式姿态下 virtual type -> 中性窗口")
        saved = config.READ_ONLY_MODE
        config.READ_ONLY_MODE = True
        try:
            with tracing.use("tr-moat-readonly"):
                try:
                    controller.run_action({
                        "action": "type", "text": "demo", "x": 100, "y": 100,
                        "channel": "virtual", "hwnd": hwnd_w,
                        "capabilities": caps,
                        "trace_id": "tr-moat-readonly"})
                    _log("[异常] 竟然放行了？")
                except controller.ActionError as exc:
                    _log("[拦截] {} {}".format(exc.error, str(exc)[:90]))
        finally:
            config.READ_ONLY_MODE = saved
        time.sleep(1.7)
        shots.append(_shot(ASSETS / "safety_moat_denied_readonly.jpg"))
        _log("[截图] {}".format(shots[-1]))
        time.sleep(2.0)
    finally:
        _kill_tree(proc_w)
        _kill_tree(proc_a)
        _kill_tree(viewer)

    # ---- viewer 日志留档（去 ANSI 色码） ----
    log_path = ASSETS / "safety_moat_viewer_log.txt"
    clean = [_ANSI.sub("", ln).rstrip() for ln in viewer_lines
             if ln.strip()]
    log_path.write_text("\n".join(clean) + "\n", encoding="utf-8")

    # ---- 产物核验 ----
    ok = True
    for p in shots:
        if not Path(p).is_file() or Path(p).stat().st_size < 20000:
            ok = False
            _log("[FAIL] 截图缺失或过小: {}".format(p))
    blocked_rows = [r for r in _audit_rows()
                    if r.get("trace_id", "").startswith("tr-moat-")
                    and r.get("event") in ("protected_window_block",
                                           "private_window_block",
                                           "read_only_block")]
    kinds = sorted({r.get("event") for r in blocked_rows})
    _log("\n[审计] 本演示产生拦截事件 {} 条: {}".format(
        len(blocked_rows), kinds))
    _log("[viewer] 捕获日志 {} 行 -> {}".format(len(clean), log_path))
    _log("\n== 产物 ==")
    for p in shots:
        _log("  {}  ({:.1f} KB)".format(p, Path(p).stat().st_size / 1024
                                        if Path(p).is_file() else 0))
    _log("  {}  ({:.1f} KB)".format(log_path,
                                    log_path.stat().st_size / 1024))
    verdict = ok and len(blocked_rows) >= 3 and len(kinds) == 3
    _log("\n== 演示{} ==".format("成功 ✓" if verdict else "未达成 ✗"))
    return 0 if verdict else 1


def _audit_rows() -> List[dict]:
    try:
        with open(config.AUDIT_PATH, "r", encoding="utf-8") as fh:
            return [json.loads(ln) for ln in fh if ln.strip()]
    except Exception:  # noqa: BLE001
        return []


if __name__ == "__main__":
    sys.exit(main())
