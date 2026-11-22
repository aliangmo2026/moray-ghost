"""v0.19 字幕全链路自测：自建 Tk 靶窗 → 状态等待 → OCR → GhostTutor 中转。

覆盖本次新增能力（全部**零物理输入**，靶窗是 Popen 启动的本地 Tk）：
  A 隐私账号红线：莫光良 / 肖悦 / URL 编码 命中即拒绝，正常标题放行
  B trace_id + wait_before：非法 hwnd 在零输入下 408 WAIT_TIMEOUT，
    审计 action_skipped / action 行带同一 trace_id
  C 状态驱动等待：window_ready + pixel_stable 在真实靶窗上生效
  D 字幕换行检测：pixel_change 轮询 + OCR 去重，至少读到 N 条不同字幕
  E 导出：ghosttutor.chapter.v1 落盘、capture_hash 一致、无临时文件残留
  F GhostTutor 反读：ghost_bridge.collect_from_file 还原课程/章节/字幕
  G 节流与退避：全局动作间隔排队、指数退避序列、非幂等步骤拒绝重试（审计可见）
  H 决策审计：private_window_block / step_retry_skipped / wait_state 均可按
    trace_id 检索

运行：
    .venv\\Scripts\\python.exe scripts\\test_v19_subtitle_chain.py
    .venv\\Scripts\\python.exe scripts\\test_v19_subtitle_chain.py --duration 30
"""
from __future__ import annotations

import argparse
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 本测试进程内直调 controller.run_action（含真实动作链路）。.env 的比赛保护
# 姿态是 GHOST_READ_ONLY_MODE=true（只读拦截一切输入），测试进程必须显式钉住
# false 才能验证投递路径——进程环境变量优先于 .env（config 导入时读取）。
os.environ["GHOST_READ_ONLY_MODE"] = "false"

# DPI 顺序红线（抓屏/窗口坐标之前）
from app.core import dpi_awareness  # noqa: F401,E402

import psutil  # noqa: E402
import win32gui  # noqa: E402

from app.core import (audit_sink, browser_driver, chapter_export as ce,  # noqa: E402
                      config, controller, pacing, privacy, safety_gate,
                      state_wait, task_runner, tracing, vl_driver)

RESULTS: List[bool] = []
GHOSTTUTOR_ROOT = Path(os.getenv("GHOSTTUTOR_ROOT", r"E:\GhostTutor"))
FIXTURE = ROOT / "scripts" / "_v19_subtitle_target.py"
EXPECTED_KEYWORDS = ("信息化装备", "信息主导", "体系对抗", "精确打击",
                     "军事理论", "战场态势")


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


# ---------------------------------------------------------------------------
# A 隐私账号红线（纯函数，无窗口操作）
# ---------------------------------------------------------------------------

def part_a_privacy() -> None:
    print("\n-- A 隐私账号红线 --")
    check("A1 标题含莫光良 → 拒绝",
          privacy.is_private_title("莫光良 - OCS桌面版"))
    check("A2 标题含肖悦 → 拒绝",
          privacy.is_private_title("肖悦 - 网课播放页面"))
    check("A3 正常靶窗标题放行",
          not privacy.is_private_title("Ghost v19 字幕靶窗 · abc123"))
    check("A4 URL percent 编码命中",
          privacy.is_private_url(
              "https://example.com/course?u=%E8%82%96%E6%82%A6"))
    gate = safety_gate.redline_window(
        {"title": "莫光良 - OCS桌面版", "process": "OCS Desktop.exe"})
    check("A5 输入门禁返回隐私拒绝理由",
          bool(gate) and "private-account" in str(gate), str(gate)[:80])
    check("A6 环境变量只能追加（默认令牌仍在）",
          "莫光良" in config.PRIVATE_WINDOW_TITLE_TOKENS
          and "肖悦" in config.PRIVATE_WINDOW_TITLE_TOKENS,
          str(config.PRIVATE_WINDOW_TITLE_TOKENS))


def part_b_trace_wait(audit_path: Path) -> None:
    print("\n-- B trace_id + wait_before 零输入拒绝 --")
    err: Optional[BaseException] = None
    try:
        controller.run_action({
            "action": "click", "x": 100, "y": 100,
            "capabilities": {"allowed_windows": ["definitely-missing.exe"]},
            "trace_id": "tr-v19-waittest",
            "wait_before": {"mode": "window_ready", "hwnd": 999999999,
                            "timeout": 0.25, "interval": 0.05,
                            "max_interval": 0.1},
        })
    except BaseException as exc:  # noqa: BLE001
        err = exc
    check("B1 wait_before 超时 → 408 WAIT_TIMEOUT（零输入）",
          isinstance(err, controller.StateWaitTimeoutError)
          and err.error == "WAIT_TIMEOUT" and getattr(err, "status", 0) == 408,
          type(err).__name__ + ": " + str(err)[:100])

    rows = _audit_rows(audit_path)
    skipped = [r for r in rows if r.get("event") == "action_skipped"
               and r.get("trace_id") == "tr-v19-waittest"]
    actions = [r for r in rows if r.get("event") == "action"
               and r.get("trace_id") == "tr-v19-waittest"]
    check("B2 跳过决策已审计（含 trace_id）", bool(skipped),
          str(skipped[:1])[:160])
    check("B3 动作失败行同一 trace_id", bool(actions) and not actions[-1].get("ok"),
          str(actions[-1:])[:160])


def part_b2_gates(audit_path: Path) -> None:
    print("\n-- B2 隐私门禁落地（物理/虚拟共用 + CDP tab） --")
    orig = safety_gate.window_info
    try:
        safety_gate.window_info = lambda hwnd: {
            "hwnd": int(hwnd), "pid": 4242,
            "process": "OCS Desktop.exe", "title": "莫光良 - OCS桌面版"}
        err: Optional[BaseException] = None
        with tracing.use("tr-v19-privacy"):
            try:
                controller._gate_target_window(
                    "click", {"allowed_windows": ["ocs desktop.exe"]},
                    424242, 1, "jpeg", 70, "", None)
            except BaseException as exc:  # noqa: BLE001
                err = exc
        check("B4 锁内隐私门禁 → PRIVATE_WINDOW_FORBIDDEN",
              isinstance(err, controller.PrivateWindowForbiddenError)
              and err.error == "PRIVATE_WINDOW_FORBIDDEN",
              type(err).__name__ + ": " + str(err)[:100])
    finally:
        safety_gate.window_info = orig
    blocked = [r for r in _audit_rows(audit_path)
               if r.get("event") == "private_window_block"
               and r.get("trace_id") == "tr-v19-privacy"]
    check("B5 private_window_block 审计可见", bool(blocked),
          str(blocked[:1])[:160])

    class _Page:
        url = "https://example.com/%E8%82%96%E6%82%A6/course"

        def title(self):
            return "肖悦 - 网课播放页面"

    class _Driver(browser_driver._Driver):
        def pick_page(self, tab):
            return _Page()

        def shot_b64(self, page):
            return "ZmFrZQ=="

    driver = _Driver()
    cdp_err: Optional[BaseException] = None
    try:
        driver._run_op_once("click", {})
    except BaseException as exc:  # noqa: BLE001
        cdp_err = exc
    check("B6 CDP 写操作对隐私 tab → 403",
          isinstance(cdp_err, browser_driver.BrowserError)
          and cdp_err.status == 403
          and cdp_err.error == "PRIVATE_WINDOW_FORBIDDEN",
          str(cdp_err)[:120])
    shot = driver._run_op_once("screenshot", {})
    check("B7 CDP 只读 screenshot 仍允许",
          shot.get("image_b64") == "ZmFrZQ==", str(shot)[:80])


# ---------------------------------------------------------------------------
# C/D 自建靶窗：就绪、稳定、字幕换行 + OCR
# ---------------------------------------------------------------------------

def _start_fixture(token: str, interval_ms: int) -> tuple:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.Popen(
        [sys.executable, str(FIXTURE), "--token", token,
         "--interval", str(interval_ms)],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace", env=env,
        cwd=str(ROOT))
    lines: "queue.Queue[str]" = queue.Queue()

    def _reader() -> None:
        try:
            for line in proc.stdout:  # type: ignore[union-attr]
                lines.put(line.rstrip("\r\n"))
        finally:
            lines.put("__EOF__")

    threading.Thread(target=_reader, name="v19-fixture-out",
                     daemon=True).start()
    return proc, lines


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


def _await_ready(lines: "queue.Queue[str]", timeout: float = 20.0
                 ) -> tuple:
    hwnd = None
    band = (0.0, 0.86, 1.0, 0.14)
    log: List[str] = []
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            line = lines.get(timeout=max(0.1, deadline - time.monotonic()))
        except queue.Empty:
            break
        log.append(line)
        if line.startswith("READY "):
            hwnd = int(line.split()[1])
        elif line.startswith("BAND "):
            try:
                vals = [float(v) for v in line.split()[1].split(",")]
                if len(vals) == 4 and vals[2] > 0 and vals[3] > 0:
                    band = tuple(vals)  # type: ignore[assignment]
            except ValueError:
                pass
        if hwnd and line.startswith("BAND "):
            break
    return hwnd, band, log


def _normalize_ocr(controls: List[Dict[str, Any]]) -> str:
    ordered = sorted(controls,
                     key=lambda c: (int((c.get("bbox") or [0, 0])[1]),
                                    int((c.get("bbox") or [0, 0])[0])))
    text = "".join(str(c.get("text") or "") for c in ordered)
    text = re.sub(r"\s+", "", text)
    if len(text) < 6:
        return ""
    if not any("\u4e00" <= ch <= "\u9fff" for ch in text):
        return ""
    return text


def part_cd_fixture(token: str, duration: float, min_lines: int
                    ) -> tuple:
    print("\n-- C/D 自建靶窗：状态等待 + 字幕 OCR --")
    proc: Optional[subprocess.Popen] = None
    hwnd: Optional[int] = None
    lines: List[str] = []
    try:
        proc, out_lines = _start_fixture(token, interval_ms=1500)
        hwnd, band, boot = _await_ready(out_lines, timeout=25.0)
        check("C1 Tk 靶窗启动并报告根 hwnd", bool(hwnd),
              "hwnd={} boot={}".format(hwnd, boot[-3:]))
        if not hwnd:
            return lines
        ready = state_wait.wait_state(
            {"mode": "window_ready", "timeout": 8.0},
            default_hwnd=hwnd, phase="fixture_ready")
        check("C2 window_ready 判定就绪", bool(ready.get("ok")),
              str(ready.get("reason")))

        stable = state_wait.wait_state(
            {"mode": "pixel_stable", "region_frac": list(band),
             "timeout": 6.0, "stable_frames": 2},
            default_hwnd=hwnd, phase="fixture_stable")
        check("C3 字幕区像素稳定", bool(stable.get("ok")),
              "{}ms {}".format(stable.get("elapsed_ms"), stable.get("reason")))

        spec = state_wait.parse_spec(
            {"mode": "pixel_change", "region_frac": list(band),
             "timeout": 4.0, "interval": 0.12, "audit": False},
            phase="subtitle_poll")
        region = state_wait.resolve_region(spec, default_hwnd=hwnd)
        deadline = time.monotonic() + duration
        last = ""
        while time.monotonic() < deadline and len(lines) < min_lines:
            poll = state_wait.wait_state(
                {"mode": "pixel_change", "region_frac": list(band),
                 "timeout": 4.0, "audit": False},
                default_hwnd=hwnd, phase="subtitle_poll")
            img = state_wait.capture_region(region)
            try:
                controls = vl_driver.ocr_image(
                    img, (region["left"], region["top"]))
            except Exception as exc:  # noqa: BLE001
                print("[ocr] error:", type(exc).__name__, str(exc)[:120])
                continue
            text = _normalize_ocr(controls)
            if text and text != last:
                # 同一句可能被连续 OCR 成相同文本；去重后仍保留首次出现
                if text not in lines:
                    lines.append(text)
                    print("[subtitle {}/{}] {}".format(
                        len(lines), min_lines, text), flush=True)
                last = text
            if poll.get("reason") == "aborted":
                break
        check("D1 OCR 至少读到 {} 条不同字幕".format(min_lines),
              len(lines) >= min_lines,
              "{} 条: {}".format(len(lines), lines[:5]))
        hit = [kw for kw in EXPECTED_KEYWORDS
               if any(kw in line for line in lines)]
        check("D2 字幕命中预期课程关键词", bool(hit), str(hit))
    finally:
        if proc is not None:
            _kill_tree(proc)
        if hwnd:
            time.sleep(0.2)
            check("C4 靶窗已清理（窗口不存在）",
                  not win32gui.IsWindow(int(hwnd)), "hwnd={}".format(hwnd))
    return lines


# ---------------------------------------------------------------------------
# E/F 导出与 GhostTutor 反读
# ---------------------------------------------------------------------------

def part_ef_export(tmp: Path, token: str, lines: List[str],
                   elapsed: float) -> None:
    print("\n-- E/F 导出与 GhostTutor 反读 --")
    if not lines:
        check("E1 有可导出字幕", False, "OCR 未收集到字幕")
        return
    inbox = tmp / "inbox"
    course = "v19自测_{}".format(token)
    chapter = "01_字幕链路"
    meta = ce.export_chapter_json(course, chapter, "\n".join(lines),
                                  duration_sec=int(elapsed), inbox_dir=inbox)
    target = inbox / course / (chapter + ".json")
    payload = json.loads(target.read_text(encoding="utf-8"))
    check("E1 落盘路径与格式正确",
          target.is_file()
          and payload.get("format") == "ghosttutor.chapter.v1",
          str(target))
    check("E2 capture_hash = md5(raw_text) 且与返回值一致",
          payload.get("capture_hash") == meta.get("capture_hash")
          == ce.capture_hash(payload.get("raw_text", "")),
          str(meta.get("capture_hash")))
    check("E3 无临时文件残留",
          not list(inbox.rglob("*.tmp")), str(list(inbox.rglob("*.tmp"))))

    bridge_file = GHOSTTUTOR_ROOT / "ghosttutor" / "collectors" / "ghost_bridge.py"
    if not bridge_file.exists():
        check("F1 GhostTutor 可导入", False, "缺少 " + str(bridge_file))
        return
    if str(GHOSTTUTOR_ROOT) not in sys.path:
        sys.path.insert(0, str(GHOSTTUTOR_ROOT))
    from ghosttutor.collectors.ghost_bridge import (  # noqa: E402
        GHOST_CHAPTER_FORMAT, collect_from_file)

    chapter_obj = collect_from_file(meta["path"])
    check("F2 接收端 format 一致",
          payload.get("format") == GHOST_CHAPTER_FORMAT,
          payload.get("format"))
    check("F3 课程/章节还原",
          chapter_obj.course == course and chapter_obj.chapter_id == "01",
          "{}/{}/{}".format(chapter_obj.course, chapter_obj.chapter_id,
                            chapter_obj.title))
    check("F4 capture_hash 原样透传",
          chapter_obj.capture_hash == meta.get("capture_hash"),
          chapter_obj.capture_hash)
    check("F5 字幕内容进入 GhostTutor",
          bool(chapter_obj.subtitles)
          and any(kw in line for line in chapter_obj.subtitles
                  for kw in EXPECTED_KEYWORDS),
          str(chapter_obj.subtitles[:3]))
    check("F6 源文件仍留在 inbox（collect 只读）", target.is_file())


# ---------------------------------------------------------------------------
# G/H 节流、退避、非幂等重试跳过、审计串联
# ---------------------------------------------------------------------------

def part_gh_pacing(audit_path: Path) -> None:
    print("\n-- G/H 节流、退避与决策审计 --")
    pacing.reset()
    old = config.ACTION_INTERVAL
    config.ACTION_INTERVAL = 0.05
    try:
        first = pacing.wait_action_slot()
        second = pacing.wait_action_slot()
    finally:
        config.ACTION_INTERVAL = old
        pacing.reset()
    check("G1 全局动作间隔生效（首次不等/第二次排队）",
          first["waited_ms"] == 0 and second["waited_ms"] >= 30,
          "{} / {}".format(first["waited_ms"], second["waited_ms"]))

    delays = [pacing.backoff_delay(i, base=0.1, factor=2.0, max_delay=0.35)
              for i in range(4)]
    check("G2 指数退避单调且封顶",
          delays[0] == 0.1 and delays[1] == 0.2 and delays[2] == 0.35
          and delays[3] == 0.35, str(delays))

    class _Task:
        task_id = "task-v19-retry"
        cancel_event = threading.Event()

    orig_step = task_runner._run_step
    try:
        task_runner._run_step = lambda task, step: (_ for _ in ()).throw(
            task_runner.StepFailure("INTERNAL_ERROR", "boom"))
        skipped_err: Optional[BaseException] = None
        try:
            task_runner._run_step_with_retry(
                _Task(), {"step_id": 1, "kind": "action",
                          "retry": {"max_attempts": 3, "base_ms": 10,
                                    "factor": 2.0, "max_ms": 50,
                                    "jitter": 0.0}},
                None)
        except BaseException as exc:  # noqa: BLE001
            skipped_err = exc
        check("G3 非幂等步骤拒绝自动重试",
              isinstance(skipped_err, task_runner.StepFailure), "")

        calls = {"n": 0}

        def _flaky(task, step):
            calls["n"] += 1
            if calls["n"] == 1:
                raise task_runner.StepFailure("INTERNAL_ERROR", "transient")
            return {"ok": True}

        task_runner._run_step = _flaky
        out, assert_out = task_runner._run_step_with_retry(
            _Task(), {"step_id": 2, "kind": "action", "idempotent": True,
                      "retry": {"max_attempts": 2, "base_ms": 10,
                                "factor": 2.0, "max_ms": 50, "jitter": 0.0}},
            None)
        check("G4 幂等步骤按退避重试成功",
              calls["n"] == 2 and out.get("ok") is True,
              "calls={}".format(calls["n"]))
    finally:
        task_runner._run_step = orig_step

    rows = _audit_rows(audit_path)
    skip_rows = [r for r in rows if r.get("event") == "step_retry_skipped"
                 and r.get("task_id") == "task-v19-retry"]
    retry_rows = [r for r in rows if r.get("event") == "step_retry"
                  and r.get("task_id") == "task-v19-retry"]
    ok_rows = [r for r in rows if r.get("event") == "step_retry_ok"
               and r.get("task_id") == "task-v19-retry"]
    check("H1 跳过重试决策已审计", bool(skip_rows),
          str(skip_rows[:1])[:160])
    check("H2 重试与重试成功均审计", bool(retry_rows) and bool(ok_rows),
          "retry={} ok={}".format(len(retry_rows), len(ok_rows)))
    waits = [r for r in rows if r.get("event") == "wait_state"
             and r.get("phase") in ("fixture_ready", "fixture_stable")]
    check("H3 wait_state 审计含 trace_id",
          bool(waits) and all(r.get("trace_id") for r in waits),
          "{} 行".format(len(waits)))


def _audit_rows(path: Path) -> List[Dict[str, Any]]:
    if not path.is_file():
        return []
    rows: List[Dict[str, Any]] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        try:
            rows.append(json.loads(raw))
        except ValueError:
            continue
    return rows


# ---------------------------------------------------------------------------

def main(argv: Optional[List[str]] = None) -> int:
    _force_utf8()
    parser = argparse.ArgumentParser(description="v0.19 字幕全链路自测")
    parser.add_argument("--duration", type=float, default=25.0,
                        help="字幕采集最长时间（秒）")
    parser.add_argument("--min-lines", type=int, default=3,
                        help="至少采集多少条不同字幕")
    args = parser.parse_args(argv)

    token = "v19" + os.urandom(4).hex()
    tmp = Path(tempfile.mkdtemp(prefix="ghost_v19_"))
    audit_path = tmp / "audit.jsonl"
    config.AUDIT_PATH = audit_path
    print("== v0.19 字幕全链路自测 ==")
    print("临时目录:", tmp)
    print("审计文件:", audit_path)
    started = time.monotonic()
    collected: List[str] = []
    try:
        with tracing.use("tr-" + token):
            part_a_privacy()
            part_b_trace_wait(audit_path)
            part_b2_gates(audit_path)
            collected = part_cd_fixture(
                token, duration=args.duration, min_lines=args.min_lines)
            part_ef_export(tmp, token, collected,
                           time.monotonic() - started)
            part_gh_pacing(audit_path)
            audit_sink.write("v19_subtitle_chain", ok=bool(collected),
                             subtitles=len(collected), token=token)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    passed = sum(1 for r in RESULTS if r)
    print("\n===== v0.19 字幕全链路：{}/{} PASS =====".format(
        passed, len(RESULTS)))
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
