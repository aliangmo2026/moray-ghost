"""可视化安全审计日志查看器（v0.19 比赛演示亮点）：实时滚动 data/ghost_audit.jsonl。

每行按语义着色：
- 红色   = 拦截/危险：403 PROTECTED_WINDOW / PRIVATE_WINDOW_FORBIDDEN /
           READ_ONLY_MODE / 409 PENDING_APPROVAL / UAC FATAL / 熔断 / 一切
           status>=400 与 *_block 事件——鼠标为什么没动，这里一目了然；
- 绿色   = 成功：status==200 / ok=true 的动作与决策；
- 黄色   = 告警：降级 / 等待未达 / 节流 / 重试跳过等值得留意的决策；
- 暗灰   = 普通信息（wait_state、guard 放行等）。

顶部实时累计 拦截/成功/告警 计数——演示时这就是"安全护城河"的记分牌。

「视觉防呆」（v0.19 赛博朋克化）：跟随模式下检测到拦截事件，除了红色日志，
还会短暂弹出全屏「⚠ ACCESS DENIED ⚠」贾维斯式红色警告（点击穿透、绝不
抢焦点、~2s 自动淡出）——评委肉眼可见"防御发生了"。覆盖层由独立进程渲染
（app/core/alert_overlay.py），查看器进程零 Tk 依赖、崩了也不互相拖累。

用法（标准库实现，零第三方依赖）：
    .venv\\Scripts\\python.exe scripts\\audit_viewer.py                # 跟随滚动 + 视觉防呆
    .venv\\Scripts\\python.exe scripts\\audit_viewer.py --lines 50    # 先回放 50 条
    .venv\\Scripts\\python.exe scripts\\audit_viewer.py --errors-only # 只看拦截
    .venv\\Scripts\\python.exe scripts\\audit_viewer.py --no-overlay  # 关闭全屏警告
    .venv\\Scripts\\python.exe scripts\\audit_viewer.py --overlay-test  # 预览警告效果后退出
    .venv\\Scripts\\python.exe scripts\\audit_viewer.py --no-follow   # 打完即退
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Windows 旧控制台启用 ANSI VT 序列（Windows Terminal 原生支持，此调用幂等）
os.system("")

AUDIT_PATH = ROOT / "data" / "ghost_audit.jsonl"

RESET = "\033[0m"
COLORS = {
    "red": "\033[1;91m",
    "green": "\033[1;92m",
    "yellow": "\033[1;93m",
    "dim": "\033[90m",
    "cyan": "\033[1;96m",
    "white": "\033[1;97m",
}

# 拦截/危险类审计事件（无 status 字段也判红）：后缀 _block 的事件按通配处理。
DENY_EVENTS = frozenset({
    "private_window_block", "protected_window_block", "read_only_block",
    "uac_fatal", "guard_pending", "guard_unavailable", "system1_refused",
    "rate_circuit_break", "source_denied", "estop_triggered",
})
# 告警类：值得注意但非拦截的决策。
WARN_EVENTS = frozenset({
    "virtual_fallback", "wait_before_unmet", "wait_after_unmet",
    "action_throttle", "action_skipped", "step_retry", "step_retry_skipped",
    "virtual_pointer_skipped",
})

# 「视觉防呆」：这些拦截事件除红色日志外，还弹全屏 ACCESS DENIED 覆盖层。
OVERLAY_KINDS = {
    "protected_window_block": "protected",
    "private_window_block": "private",
    "uac_fatal": "uac",
    "read_only_block": "read_only",
}

# 展示时按优先级挑的关键字段
_DETAIL_KEYS = ("action", "op", "channel", "x", "y", "process", "title",
                "reason", "detail", "trace_id", "hwnd", "rule")


def classify(row: Dict[str, Any]) -> Tuple[str, str]:
    """审计行 → (色键, 徽标)。红 > 黄 > 绿 > 暗灰（拦截信息绝不被冲淡）。"""
    event = str(row.get("event") or "")
    status = row.get("status")
    ok = row.get("ok")
    status_num: Optional[int] = None
    try:
        status_num = int(status)
    except (TypeError, ValueError):
        status_num = None
    if (status_num is not None and status_num >= 400) \
            or ok is False or event in DENY_EVENTS or event.endswith("_block"):
        label = "{} {}".format(status_num or "BLOCK", event)
        return "red", label
    if event in WARN_EVENTS:
        return "yellow", event
    if status_num == 200 or ok is True:
        label = ("{} {}".format(status_num, event)
                 if status_num is not None else event)
        return "green", label
    return "dim", event or "event"


def _short(value: Any, limit: int = 48) -> str:
    text = str(value)
    if len(text) > limit:
        return text[: limit - 3] + "..."
    return text


def render_row(row: Dict[str, Any], color: bool = True) -> str:
    """一行审计 → 一行人类可读的着色文本。"""
    key, label = classify(row)
    ts = str(row.get("ts") or "")[11:23] or "--:--:--.---"
    parts: List[str] = []
    for name in _DETAIL_KEYS:
        value = row.get(name)
        if value is None or value == "":
            continue
        if name == "trace_id":
            parts.append("trace=" + _short(value, 14))
        elif name == "title":
            parts.append("title=" + repr(_short(value, 40)))
        elif name in ("reason", "detail"):
            parts.append(_short(value, 72))
        else:
            parts.append("{}={}".format(name, _short(value, 24)))
    plain = "{} {:<34} {}".format(ts, label, " ".join(parts))
    if not color:
        return plain
    return COLORS[key] + plain + RESET


def _header(audit_path: Path, counts: Dict[str, int], following: bool,
            color: bool) -> str:
    text = ("== moray-ghost audit | {} | 拦截 {} | 成功 {} | 告警 {} | {} =="
            .format(_short(str(audit_path), 52), counts.get("red", 0),
                    counts.get("green", 0), counts.get("yellow", 0),
                    "跟随中 Ctrl+C 退出" if following else "快照"))
    if not color:
        return text
    return COLORS["cyan"] + text + RESET


def _fire_overlay(row: Dict[str, Any], overlay_duration: float) -> None:
    """「视觉防呆」：拦截事件 → 全屏 ACCESS DENIED 覆盖层（独立进程渲染）。"""
    try:
        from app.core import alert_overlay
        event = str(row.get("event") or "")
        kind = OVERLAY_KINDS.get(event, "protected")
        title = str(row.get("title") or row.get("tab_title") or "")
        if not title and row.get("action"):
            title = "action={!r} (blocked pre-execution)".format(
                str(row.get("action")))
        alert_overlay.show_access_denied(
            title=title,
            token="", kind=kind, detail=str(row.get("detail") or ""),
            duration=overlay_duration)
    except Exception:  # noqa: BLE001  安全 UI 绝不打断查看器本身
        pass


def run(audit_path: Path, follow: bool = True, initial_lines: int = 30,
        poll_seconds: float = 0.5, line_filter: str = "",
        errors_only: bool = False, color: bool = True,
        overlay: bool = True, overlay_duration: float = 1.9) -> None:
    """实时滚动展示审计文件；文件不存在时跟随模式会等待其出现。"""
    counts: Dict[str, int] = {"red": 0, "green": 0, "yellow": 0}
    if color:
        print(COLORS["white"] + "  Ghost 审计视图：红=拦截 绿=成功 黄=告警"
              + RESET)
    offset = 0
    printed_any = False

    def _consume(fh: Any) -> int:
        nonlocal offset, printed_any
        shown = 0
        while True:
            line = fh.readline()
            if not line:
                return shown
            offset += len(line.encode("utf-8"))
            raw = line.strip()
            if not raw:
                continue
            if line_filter and line_filter.lower() not in raw.lower():
                continue
            try:
                row = json.loads(raw)
            except ValueError:
                row = {"event": raw[:120]}
            key, _label = classify(row)
            if errors_only and key != "red":
                continue
            counts[key] = counts.get(key, 0) + 1
            print(render_row(row, color=color), flush=True)
            printed_any = True
            shown += 1
            if overlay and follow and str(row.get("event")) in OVERLAY_KINDS:
                _fire_overlay(row, overlay_duration)

    # 初始历史：整文件按行回放最后 N 条（计数从历史开始累计，演示时回放段
    # 同样进记分牌）。注意 initial_lines=0 时跳过——lst[-0:] 是整个文件的
    # Python 切片陷阱，会把全部历史回放出来。
    if initial_lines > 0 and audit_path.is_file():
        with open(audit_path, "r", encoding="utf-8", errors="replace") as fh:
            history = fh.readlines()
        for raw in history[-max(0, initial_lines):]:
            if not raw.strip():
                continue
            if line_filter and line_filter.lower() not in raw.lower():
                continue
            try:
                row = json.loads(raw.strip())
            except ValueError:
                row = {"event": raw.strip()[:120]}
            key, _label = classify(row)
            if errors_only and key != "red":
                continue
            counts[key] = counts.get(key, 0) + 1
            print(render_row(row, color=color), flush=True)
            printed_any = True
        offset = audit_path.stat().st_size
    elif audit_path.is_file():
        # --lines 0：不回放历史，只跟随"从现在起"的新事件（offset 必须先
        # 跳到文件末尾，否则下方跟随循环会把整个存量文件当成新事件重放）
        offset = audit_path.stat().st_size
    else:
        print("[audit] 文件尚不存在：{}".format(audit_path), flush=True)

    print(_header(audit_path, counts, follow, color), flush=True)

    if not follow:
        if not printed_any:
            print("[audit] （没有可展示的审计行）", flush=True)
        return

    try:
        while True:
            if not audit_path.is_file():
                time.sleep(poll_seconds)
                continue
            size = audit_path.stat().st_size
            if size < offset:  # 轮转/重建：从头再来
                offset = 0
            if size > offset:
                with open(audit_path, "r", encoding="utf-8",
                          errors="replace") as fh:
                    fh.seek(offset)
                    _consume(fh)
                print("\r" + _header(audit_path, counts, follow, color)
                      + "\033[K", flush=True)
            time.sleep(poll_seconds)
    except KeyboardInterrupt:
        print("\n" + _header(audit_path, counts, False, color), flush=True)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="moray-ghost 审计日志可视化：红=拦截 绿=成功 黄=告警")
    parser.add_argument("--file", default=str(AUDIT_PATH),
                        help="审计 JSONL 路径（默认 data/ghost_audit.jsonl）")
    parser.add_argument("--lines", type=int, default=30,
                        help="启动时回放最后 N 条历史（默认 30）")
    parser.add_argument("--no-follow", action="store_true",
                        help="只展示当前内容后退出（不滚动）")
    parser.add_argument("--interval", type=float, default=0.5,
                        help="跟随轮询间隔秒（默认 0.5）")
    parser.add_argument("--filter", default="",
                        help="只显示包含该子串的行（大小写不敏感）")
    parser.add_argument("--errors-only", action="store_true",
                        help="只显示红色拦截行")
    parser.add_argument("--plain", action="store_true",
                        help="禁用 ANSI 颜色（重定向到文件时用）")
    parser.add_argument("--no-overlay", action="store_true",
                        help="关闭「视觉防呆」全屏 ACCESS DENIED 警告")
    parser.add_argument("--overlay-duration", type=float, default=1.9,
                        help="全屏警告显示秒数（默认 1.9）")
    parser.add_argument("--overlay-test", action="store_true",
                        help="预览一次全屏警告效果后退出（不读审计文件）")
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    if args.overlay_test:
        from app.core import alert_overlay
        fired = alert_overlay.show_access_denied(
            title="微信支付 - 自建演示靶窗（预览）", token="微信",
            kind="protected", duration=max(0.8, args.overlay_duration))
        print("[overlay-test] 派发={}（全屏警告约 {}s 后自动淡出）"
              .format(fired, args.overlay_duration), flush=True)
        time.sleep(min(6.0, args.overlay_duration + 1.5))
        return 0
    run(Path(args.file), follow=not args.no_follow,
        initial_lines=max(0, args.lines), poll_seconds=max(0.05, args.interval),
        line_filter=args.filter, errors_only=args.errors_only,
        color=not args.plain, overlay=not args.no_overlay,
        overlay_duration=max(0.8, args.overlay_duration))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
